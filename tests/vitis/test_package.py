"""3_verilog -> the Vitis project, and the build's STATUS, with the tools standing in."""
import fcntl
import json
import re
import zipfile

import pytest

from tests.common import spec

import machine
import steps
from generator import read_spec
from vitis import clock, floorplan, package, resources, run


def _kernel(masters, instances=(), fifos=()) -> str:
    signals = [f"m_axi_gmem{i}_{s}" for i in range(masters) for s in ("araddr", "rdata")]
    drams = [f"dram_{i}" for i in range(masters)]
    body = "".join(f"  output [31:0] {s};\n" if s.endswith("araddr") else f"  input [511:0] {s};\n" for s in signals)
    cells = "".join(f"  unit {n}_i (.clock(clock));\n" for n in [*instances, *fifos])
    return (f"module top_level(clock, reset, start_port, done_port, cache_reset, {', '.join(signals + drams)});\n  input clock;\n"
            + body + "".join(f"  input [31:0] {d};\n" for d in drams) + cells + "endmodule\n")


@pytest.fixture
def verilog(tmp_path):
    """A 3_verilog folder of the small flow design, its kernel reduced to its ports and cells."""
    s = spec("flow_small")
    plan = read_spec.read(s)
    d = tmp_path / "L" / "3_verilog"
    (d / "input_data").mkdir(parents=True)
    sizes = {b["name"]: b["bytes"] for b in s["host_buffers"]}
    fifos = [f"f_{f['from']}__{f['to']}".replace(".", "_") for f in s["fifos"]]
    (d / "top_level.v").write_text(_kernel(len(sizes), [n for n, _ in plan["topology"]["instances"]], fifos))
    (d / "afeed0_array_1.mem").write_text("0\n")
    (d / "cores.tcl").write_text("# cores\n")
    (d / "input_data" / "dram_0.bin").write_bytes(b"x")
    record = {"design": "x", "kind": "choice", "board": s["board"], "kernel_mhz": 100, "layer": plan["data"]["layer"],
              "topology": plan["topology"], "buffers": sizes, "modules": {}}
    steps.write(d / "design.json", record)
    steps.write(d / "ff_arch.json", s)
    return d


def _write(source, folder):
    folder.mkdir()
    package.write(source, folder, steps.read(source / "design.json"), steps.read(source / "ff_arch.json"))
    return folder


def test_the_project_has_one_register_bank_and_buffer_a_master(verilog, tmp_path):
    p = _write(verilog, tmp_path / "p")
    sizes = steps.read(verilog / "design.json")["buffers"]
    n = len(sizes)
    link = (p / "link.sh").read_text()
    assert re.findall(r"m_axi_gmem(\d+):HBM\[(\d+)\]", link) == [(str(i), str(i % 8)) for i in range(n)]
    assert re.findall(r"ADDR_DRAM_(\d+) = 8'h(\w+)", (p / "src/control_slave.v").read_text()) == [(str(i), f"{16 + 4 * i:02X}") for i in range(n)]
    assert [(b["name"], b["size_bytes"], b["group_id"]) for b in json.loads((p / "accel_config.json").read_text())["buffers"]] \
        == [(k, v, i) for i, (k, v) in enumerate(sizes.items())]
    for f in ("src/top_level.v", "src/panda.v", "src/cores.tcl", "src/afeed0_array_1.mem", "kernel_clock.tcl", "floorplan.tcl",
              "fold_constants.tcl", "after_place.tcl", "after_route.tcl", "package_kernel.tcl", "host/src/harness.cpp", "input_data/dram_0.bin", "ff_arch.json"):
        assert (p / f).is_file(), f
    for hook in ("kernel_clock.tcl", "fold_constants.tcl", "floorplan.tcl", "after_place.tcl", "after_route.tcl"):
        assert f'$HERE/{hook}"' in link


def test_the_host_program_learns_of_the_strips(verilog, tmp_path):
    assert "start" not in (_write(verilog, tmp_path / "whole") / "accel_config.json").read_text()
    n = len(steps.read(verilog / "design.json")["buffers"])
    _change(verilog, "design.json", lambda d: d.update(strips={"count": 4, "bytes": [[4096 * (i + 1), 64] for i in range(n)]}))
    config = json.loads((_write(verilog, tmp_path / "p") / "accel_config.json").read_text())
    assert config["starts"] == 4 and [b["start_bytes"] for b in config["buffers"]] == [4096 * (i + 1) for i in range(n)]


def test_every_memory_port_goes_to_the_bank_factorflow_chose(verilog, tmp_path):
    _change(verilog, "ff_arch.json", lambda d: d["axi"][0].update(hbm_bank=5))
    _write(verilog, tmp_path / "p")
    link = (tmp_path / "p" / "link.sh").read_text()
    assert "m_axi_gmem0:HBM[5]" in link and "m_axi_gmem1:HBM[1]" in link


def test_every_module_goes_where_factorflow_put_it_and_every_fifo_to_its_reader(verilog, tmp_path):
    s = steps.read(verilog / "ff_arch.json")
    put = {n: int(slr) for slr, names in re.findall(r"^_fp_put (\d) \{(.*)\}$", (_write(verilog, tmp_path / "p") / "floorplan.tcl").read_text(), re.M)
           for n in names.split()}
    asked = s["predicted"]["floorplan"]["assignment"]
    assert {n: put[n] for n in asked} == asked and len(put) == len(asked) + len(s["fifos"])
    for f in s["fifos"]:
        assert put[f"f_{f['from']}__{f['to']}".replace(".", "_")] == asked[f["to"].split(".")[0]]


def _change(folder, file, change):
    d = steps.read(folder / file)
    change(d)
    steps.write(folder / file, d)


@pytest.mark.parametrize("file, change, why", [
    ("ff_arch.json", lambda d: d["predicted"]["floorplan"].pop("assignment"), "no floorplan"),
    ("ff_arch.json", lambda d: d["axi"][1].pop("hbm_bank"), "HBM bank"),
    ("ff_arch.json", lambda d: d["predicted"]["floorplan"]["assignment"].pop("grp0"), "differ in"),
    ("design.json", lambda d: d["board"].update(name="another"), "no Vitis platform"),
    ("design.json", lambda d: d.update(kernel_mhz=97), "steps of 5 MHz"),
    ("design.json", lambda d: d["buffers"].update(dram_0=600 << 20), "more than its"),
    ("design.json", lambda d: d["buffers"].popitem(), "are not the design's")])
def test_a_design_that_does_not_fit_is_refused(verilog, tmp_path, file, change, why):
    _change(verilog, file, change)
    with pytest.raises(steps.Refused, match=why):
        _write(verilog, tmp_path / "p")


def test_synthesis_keeps_every_floorplanned_cell_whole_and_nothing_else_changes(verilog, tmp_path):
    """Otherwise it moves logic out of the modules, where the floorplan doesn't hold it."""
    s = steps.read(verilog / "ff_arch.json")
    packed = (_write(verilog, tmp_path / "p") / "src" / "top_level.v").read_text()
    assert packed.count(floorplan.WHOLE) == len(s["predicted"]["floorplan"]["assignment"]) + len(s["fifos"])
    assert packed.replace(floorplan.WHOLE, "") == (verilog / "top_level.v").read_text()


def test_a_kernel_without_one_of_the_cells_is_refused():
    t = {"instances": [["a", "m"], ["b", "m"]], "links": []}
    with pytest.raises(steps.Refused, match="exactly one cell"):
        floorplan.whole(t, "module top_level();\n  m a_i (.x(y));\nendmodule")


def test_a_cell_that_is_not_in_the_kernel_is_refused():
    t = {"instances": [["a", "m"]], "links": []}
    with pytest.raises(steps.Refused, match="no cells"):
        floorplan.tcl({"a": 0}, t, "module top_level(); endmodule")


def test_the_registers_of_a_link_go_to_the_regions_it_passes():
    """One to each, also where no module sits, and what cuts a word into pieces stays with the module that writes it, once for all its readers. They also
    share the registers in the regions they pass."""
    t = {"instances": [["a", "m"], ["b", "m"]],
         "links": [{"from": "a.o", "to": "b.i", "pieces": 2, "regions": [0, 1, 2]}, {"from": "a.p", "to": "b.j", "pieces": 2}, {"from": "b.o", "to": "a.i"},
                   {"from": "a.q", "to": "b.k", "pieces": 2, "burst": 2, "regions": [0, 1, 2]}, {"from": "a.q", "to": "a.k", "pieces": 2, "burst": 2},
                   {"from": "a.w", "to": "b.w", "on_demand": "take"}]}
    cells = ["a", "b", "f_a_o__b_i", *(f"f_a_o__b_i_{x}" for x in ("p", "r0", "r1", "r2")), "f_a_p__b_j", "f_a_p__b_j_p", "f_b_o__a_i",
             "f_a_q_p", "f_a_q__b_k", *(f"f_a_q__b_k_r{k}" for k in range(3)), "f_a_q__a_k", "f_a_q_t0", "f_a_q_t1", "f_a_q_t2", "f_a_w__b_w", "f_a_w__b_w_given"]
    out = floorplan.tcl({"a": 0, "b": 2}, t, "".join(f"  m {c}_i (.clock(clock));\n" for c in cells))
    put = {n: int(slr) for slr, names in re.findall(r"^_fp_put (\d) \{(.*)\}$", out, re.M) for n in names.split()}
    assert put == {"a": 0, "b": 2, "f_a_o__b_i": 2, "f_a_o__b_i_p": 0, "f_a_o__b_i_r0": 0, "f_a_o__b_i_r1": 1, "f_a_o__b_i_r2": 2,
                   "f_a_p__b_j": 2, "f_a_p__b_j_p": 2, "f_b_o__a_i": 0,
                   "f_a_q_p": 0, "f_a_q__b_k": 2, "f_a_q__b_k_r0": 0, "f_a_q__b_k_r1": 1, "f_a_q__b_k_r2": 2, "f_a_q__a_k": 0, "f_a_q_t0": 0, "f_a_q_t1": 1, "f_a_q_t2": 2,
                   "f_a_w__b_w": 2, "f_a_w__b_w_given": 2}


# ---------------------------------------------------------------- the unattended build
@pytest.fixture
def tools(monkeypatch, tmp_path):
    """Vivado, Vitis and cmake replaced by what they leave behind; the routed kernel reaches tools['fmax']."""
    state = {"fmax": 101.0, "fail": None, "lose": None}

    def tool(command, folder, log, what, stalled=None):
        if state["fail"] and state["fail"] in what:
            raise steps.Refused(f"{what} failed")
        if "package_kernel" in command:
            with zipfile.ZipFile(folder / "build/panda.xo", "w") as z:
                for f in (folder / "src").iterdir():
                    if f.name != state["lose"]:
                        z.write(f, f"ip/src/{f.name}")
        elif "cmake" in command:
            (folder / "build/host").mkdir()
            (folder / "build/host/bambu_application").write_text("host")
    monkeypatch.setattr(run, "tool", tool)
    monkeypatch.setattr(machine, "fact", lambda *k: {"build_disk": str(tmp_path / "disk"), "vitis_platforms": "p", "jobs": 8}[k[0]])
    monkeypatch.setattr(run, "FREE_GB", 0)
    monkeypatch.setattr(clock, "routed", lambda folder, mhz: {"fmax_mhz": state["fmax"]})
    monkeypatch.setattr(resources, "routed", lambda folder: {"lut": 400000, "ff": 1, "bram": 2.5, "dsp": 3})
    monkeypatch.setattr(resources, "wires", lambda folder: {"boundary wires": 0.5})
    monkeypatch.setattr(clock, "set_clock", lambda source, mhz, target: target.write_text(str(mhz)))
    return state


def _last(folder) -> str:
    return (folder / "STATUS").read_text().splitlines()[-1]


def test_a_build_that_meets_the_clock_ends_with_the_bitstream(verilog, tools):
    out = verilog.parent / "4_bitstream"
    run.step(verilog, out)
    assert re.search(r"^TIMING 100 MHz: .* 10.000 ns", (out / "STATUS").read_text(), re.M)
    assert _last(out).startswith("DONE 100 MHz") and (out / "panda.xclbin").read_text() == "100"
    assert steps.read(out / "design.json")["routed"]["resources"]["lut"] == 400000 and steps.read(out / "design.json")["kind"] == "choice"
    with pytest.raises(steps.Refused, match="move it away"):
        run.step(verilog, out)


def test_a_kernel_that_reaches_less_runs_at_that(verilog, tools):
    tools["fmax"] = 99.9
    out = verilog.parent / "4_bitstream"
    run.step(verilog, out)
    assert _last(out).startswith("DONE 95 MHz (FactorFlow chose 100, the routed kernel reaches 99.9)") and (out / "panda.xclbin").read_text() == "95"
    record = steps.read(out / "design.json")
    assert (record["kernel_mhz"], record["routed"]["runs_at_mhz"], record["routed"]["fmax_mhz"]) == (100, 95, 99.9)


@pytest.mark.parametrize("change, why", [
    (dict(fail="Vitis"), "Vitis failed"),
    (dict(lose="afeed0_array_1.mem"), "afeed0_array_1.mem")])
def test_a_build_that_fails_says_so_and_leaves_no_bitstream(verilog, tools, change, why):
    tools.update(change)
    out = verilog.parent / "4_bitstream"
    with pytest.raises(steps.Refused, match=why):
        run.step(verilog, out)
    assert _last(out).startswith("FAILED") and why in _last(out)
    assert not (out / "panda.xclbin").exists() and not (out / "design.json").exists()


def test_the_resources_are_the_routed_reports(tmp_path):
    f = tmp_path / resources.REPORT
    f.parent.mkdir(parents=True)
    f.write_text("| CLB LUTs | 421057 | 0 |\n| CLB Registers | 430875 | 0 |\n| Block RAM Tile | 454.5 | 0 |\n| DSPs | 2116 | 0 |\n")
    assert resources.routed(tmp_path) == {"lut": 421057, "ff": 430875, "bram": 454.5, "dsp": 2116}
    f.write_text("| CLB LUTs | 421057 | 0 |\n")
    with pytest.raises(steps.Refused, match="CLB Registers"):
        resources.routed(tmp_path)


def test_the_current_is_vivados_estimate_and_optional(tmp_path):
    f = tmp_path / resources.POWER
    f.parent.mkdir(parents=True)
    assert resources.current(tmp_path) == {}
    f.write_text("| 0V85_VCCINT_IO |  0.850 |  3.655 |  1.910 |\n|    Vccint_io   |  0.850 |  3.052 |  1.700 |\n|    Vccint      |  0.850 |  59.432 |  43.536 |\n")
    assert resources.current(tmp_path) == {"milliamps": 59432}
    f.write_text("ERROR: no power\n")
    assert resources.current(tmp_path) == {}


def test_a_build_waits_for_a_slot_and_for_memory(monkeypatch, tmp_path):
    monkeypatch.setattr(machine, "fact", lambda *k: {"vitis": 1, "vitis_memory_gb": 80}[k[1]])
    free, said = iter([10, 10, 90]), []
    monkeypatch.setattr(run, "free_memory_gb", lambda: next(free))

    class Status:
        write = staticmethod(said.append)
    with run.turn(tmp_path, Status, pause=0):
        assert said == ["WAITING for 80 GB of free memory"]              # said once, then it started at 90 GB
        with pytest.raises(BlockingIOError):                              # the only slot is held during the build
            fcntl.flock(open(tmp_path / "slot0.lock", "w"), fcntl.LOCK_EX | fcntl.LOCK_NB)
    fcntl.flock(open(tmp_path / "slot0.lock", "w"), fcntl.LOCK_EX | fcntl.LOCK_NB)       # and free after it


def test_a_build_whose_jobs_stop_is_ended(tmp_path):
    log = tmp_path / "link.log"
    line = "[06:15:24] Block-level synthesis in progress, {} of 161 jobs complete, {} running.\n"
    log.write_text(line.format(32, "1 job") + line.format(33, "0 jobs") * 60)
    assert run.stalled(log)
    log.write_text(line.format(33, "0 jobs") * 59 + line.format(33, "2 jobs"))
    assert not run.stalled(log)
    log.write_text(line.format(161, "0 jobs") * 60)
    assert not run.stalled(log)
    assert machine.run("sleep 300", tmp_path, tmp_path / "x.log", stalled=lambda _: True) == 125


def test_the_wires_are_those_of_the_boundary_crossed_most(tmp_path):
    f = tmp_path / resources.REGIONS
    f.parent.mkdir(parents=True)
    f.write_text("| SLR2 <-> SLR1 | 8743 |       | 23040 | 37.95 |\n| SLR1 <-> SLR0 | 10001 |       | 23040 | 43.41 |\n")
    assert resources.wires(tmp_path) == {"boundary wires": 0.4341}
    f.write_text("")
    with pytest.raises(steps.Refused, match="no row of a boundary"):
        resources.wires(tmp_path)
