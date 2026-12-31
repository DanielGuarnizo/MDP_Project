"""Joining the modules, the Xilinx cores, and the last rewrites, on small modules with Bambu's kinds of ports."""
import re
import shutil
import subprocess

import pytest

from tests.bambu.common import bambu

from bambu import assemble, xilinx_cores
from steps import Refused

SOURCE = """module helper(a); input a; endmodule
module top_level(clock, reset, start_port, done_port, cache_reset, d0, _m_axi_gmem0_araddr, _m_axi_gmem0_rdata, _o_din, _o_full_n, _o_write);
  input clock;
  input reset;
  input start_port;
  output done_port;
  input cache_reset;
  input [31:0] d0;
  output [31:0] _m_axi_gmem0_araddr;
  input [511:0] _m_axi_gmem0_rdata;
  output [63:0] _o_din;
  input _o_full_n;
  output _o_write;
  helper h(.a(clock));
  reg [0:0] m [0:0];
  initial $readmemb("array_1.mem", m);
endmodule
"""
SINK = """module helper(a); input a; endmodule
module top_level(clock, reset, start_port, done_port, _i_dout, _i_empty_n, _i_read);
  input clock;
  input reset;
  input start_port;
  output done_port;
  input [63:0] _i_dout;
  input _i_empty_n;
  output _i_read;
  helper h(.a(clock));
endmodule
"""
TOPOLOGY = {"instances": [["s0", "source"], ["s1", "source"], ["k0", "sink"], ["k1", "sink"]],
            "links": [{"from": "s0.o", "to": "k0.i", "width_bits": 64, "depth": 32}, {"from": "s1.o", "to": "k1.i", "width_bits": 64, "depth": 64}]}


@pytest.fixture
def modules(tmp_path):
    for name, text in (("source", SOURCE), ("sink", SINK)):
        (tmp_path / name).mkdir()
        (tmp_path / name / "top_level.v").write_text(text)
    (tmp_path / "source" / "array_1.mem").write_text("0\n")
    (tmp_path / "source" / "array_2.mem").write_text("unused\n")
    return tmp_path


def test_the_kernel_wires_every_instance(modules, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    v = assemble.assemble(modules, TOPOLOGY, out)
    defined = re.findall(r"^module (\w+)", v, re.M)
    assert len(defined) == len(set(defined)) and {"s0_helper", "k0_helper", "s0_top_level", "k0_top_level", "dataflow_fifo", "top_level"} == set(defined)
    assert [f.name for f in out.iterdir()] == ["s0_array_1.mem"] and '"s0_array_1.mem"' in v
    assert re.findall(r"QUEUESIZE_LOG\((\d+)\)", v.split("module top_level(")[1]) == ["5", "6"]
    assert "s0_top_level s1_i (" in v and "._m_axi_gmem0_araddr(m_axi_gmem1_araddr)" in v and ".d0(dram_1)" in v
    if shutil.which("verilator"):
        (out / "v.v").write_text(v)
        r = subprocess.run(["verilator", "--lint-only", "-Wno-fatal", "-Wno-TIMESCALEMOD", "--top-module", "top_level", "v.v"], cwd=out, capture_output=True, text=True)
        assert not re.search(r"%Error|PINMISSING|IMPLICIT|WIDTH.*top_level", r.stderr), r.stderr


@pytest.mark.parametrize("change, why", [
    (lambda t: t["links"].pop(), "without a link"),
    (lambda t: t["instances"].__setitem__(2, ["k0", "nothing"]), "nothing")])
def test_a_topology_that_does_not_fit_is_refused(modules, tmp_path, change, why):
    t = {k: [dict(x) if isinstance(x, dict) else list(x) for x in v] for k, v in TOPOLOGY.items()}
    change(t)
    with pytest.raises((Refused, FileNotFoundError), match=why):
        assemble.assemble(modules, t, tmp_path)


def test_a_link_between_two_widths_is_refused(modules, tmp_path):
    f = modules / "sink" / "top_level.v"
    f.write_text(SINK.replace("[63:0]", "[31:0]"))
    with pytest.raises(Refused, match="64 bits into 32"):
        assemble.assemble(modules, TOPOLOGY, tmp_path)


GROUP = re.sub(r"(?<![\w$])(" + "|".join(re.findall(r"^module\s+(\w+)", bambu("compute_group_nd_1x8"), re.M)) + r")(?![\w$])", r"grp0_\1",
               bambu("compute_group_nd_1x8"))


def test_the_units_become_cores_and_some_adders_use_no_dsp():
    out, cores = xilinx_cores.insert(GROUP, 2)
    assert cores == ["fp_add_l0", "fp_mul_l0"]
    assert len(re.findall(r"^  fp_(?:add|mul)_l0 u \(", out, re.M)) == 2
    adder = r"\b(grp0___float_adde8m23b_127nih(?:_nodsp)?)\s+(?:#\([^;]*?\)\s*)?\w+\s*\("
    body = lambda t: t[t.index("module grp0_datapath_top_level("):]                         # noqa: E731
    total = len(re.findall(adder, body(out)))
    mixed, more = xilinx_cores.without_dsp(out, "grp0", 5)
    assert more == {xilinx_cores.ADD_NO_DSP}
    names = re.findall(adder, body(mixed))
    assert len(names) == total and sum(n.endswith("_nodsp") for n in names) == 5
    assert "fp_add_l0_nodsp Add_Subtract 0 false No_Usage" in xilinx_cores.create_tcl([*cores, *more])


@pytest.mark.parametrize("text, expected, why", [
    (GROUP, 3, "2 floating-point units replaced, 3 expected"),
    (GROUP.replace(".CONTROLLER_LENGTH(0)", ".CONTROLLER_LENGTH(1)"), 2, "latency-0")])
def test_a_unit_that_is_not_bambus_latency_0_one_is_refused(text, expected, why):
    with pytest.raises(Refused, match=why):
        xilinx_cores.insert(text, expected)


def test_a_link_between_regions_gets_its_registers_and_each_module_its_own_start_and_reset(modules, tmp_path):
    plain = assemble.assemble(modules, TOPOLOGY, tmp_path)
    links = [dict(f, regions=[2, 1, 0]) if k == 0 else f for k, f in enumerate(TOPOLOGY["links"])]
    far = assemble.assemble(modules, dict(TOPOLOGY, links=links, control_registers=3), tmp_path)
    assert "link_register" not in plain and "_reset_q" not in plain
    assert far.count("  link_register #(") == 3 and far.count("  far_fifo #(") == 1
    assert far.count("  dataflow_fifo #(") == plain.count("  dataflow_fifo #(") - 1
    for name, _ in TOPOLOGY["instances"]:
        assert f".reset({name}_reset_q[2]), .start_port({name}_start_q[2])" in far.replace(",\n      ", ", ")
    # what crosses regions passes three registers that no region holds: the links' resets, one chain a region, the modules' dones
    pieces = [far[i:far.index(";", i)] for i in range(len(far)) if far.startswith(("  link_register #(", "  far_fifo #("), i)]
    assert [re.search(r"\.reset\(([^)]*)\)", x)[1] for x in pieces] == [f"links{r}_reset_q[2]" for r in (2, 1, 0, 0)]
    top = far[far.index("module top_level("):]
    assert not re.search(r"\.(reset|start_port)\((reset|start_port)\)", top) and "if (!top_reset_q[2])" in top and "if (top_start_q[2])" in top
    assert all(f"if ({name}_done_r[2]) {name}_done_q <= 1'b1;" in top for name, _ in TOPOLOGY["instances"])
    near = assemble.assemble(modules, dict(TOPOLOGY, control_registers=3), tmp_path)      # a FIFO inside a region: its reader's reset
    fifos = [near[i:near.index(";", i)] for i in range(len(near)) if near.startswith("dataflow_fifo #", i)]
    assert fifos and all("_reset_q[2])" in x and ".reset(reset)" not in x for x in fifos)
    with pytest.raises(Refused, match="stays in one region"):
        assemble.assemble(modules, dict(TOPOLOGY, links=[dict(links[0], regions=[1]), *links[1:]]), tmp_path)


def _module(folder, name, outputs, inputs, address=False):
    """A module with FIFO ports {name: bits}, as Bambu declares them."""
    ports = [(f"_{p}_{s}", way, w) for p, bits in outputs.items() for s, way, w in (("din", "output", bits), ("full_n", "input", 1), ("write", "output", 1))]
    ports += [(f"_{p}_{s}", way, w) for p, bits in inputs.items() for s, way, w in (("dout", "input", bits), ("empty_n", "input", 1), ("read", "output", 1))]
    ports = [(p, "input", 1) for p in ("clock", "reset", "start_port")] + [("done_port", "output", 1)] + [("base", "input", 32)] * address + ports
    (folder / name).mkdir()
    (folder / name / "top_level.v").write_text(
        "module top_level(" + ", ".join(p for p, *_ in ports) + ");\n"
        + "".join(f"  {way} {f'[{w - 1}:0] ' if w > 1 else ''}{p};\n" for p, way, w in ports) + "endmodule\n")


STREAMED = {"instances": [["ask", "ask"], ["say", "say"], ["use", "use"]],
            "links": [{"from": "ask.a", "to": "memory0.requests", "width_bits": 40, "depth": 32},
                      {"from": "say.a", "to": "memory1.requests", "width_bits": 40, "depth": 32},
                      {"from": "memory0.data", "to": "use.d", "width_bits": 512, "depth": 32, "regions": [0, 1]},
                      {"from": "use.keep", "to": "use.back", "width_bits": 64, "depth": 64, "held": 44},
                      {"from": "use.o", "to": "use.i", "width_bits": 65, "depth": 32, "valid_bit": True, "pieces": 2, "regions": [1, 0]},
                      {"from": "use.q", "to": "memory1.data", "width_bits": 513, "depth": 32},
                      {"from": "ask.sum", "to": "say.sum", "width_bits": 40, "depth": 32},
                      {"from": "memory1.confirmations", "to": "say.b", "width_bits": 1, "depth": 32}]}


def test_memory_ports_as_streams_words_that_do_not_count_and_words_that_wait(tmp_path):
    _module(tmp_path, "ask", {"a": 40, "sum": 40}, {}, address=True)
    _module(tmp_path, "say", {"a": 40}, {"b": 1, "sum": 64}, address=True)
    _module(tmp_path, "use", {"keep": 64, "o": 65, "q": 513}, {"d": 512, "back": 64, "i": 64})
    v = assemble.assemble(tmp_path, STREAMED, tmp_path)
    top = v.split("module top_level(")[1]
    # a wire of its own for every use, declared before it: xsim refuses the other order, Verilator doesn't
    declared = set(re.findall(r"[\w$]+", top[:top.index(");")]))
    for line in top[top.index(");"):].splitlines():
        kind = re.match(r"\s*(?:\(\*.*\*\) )?(wire|reg|input|output)\b(?: \[[^\]]*\])?(.*)", line)
        names = set(re.findall(r"\b(?:f_|m_axi_|dram_)\w+", line)) - {m for m in re.findall(r"(\w+)_i \(", line)} - set(re.findall(r"(\w+_i) \(", line))
        if kind and "=" not in line:
            assert not (again := names & declared - set(re.findall(r"m_axi_\w+|dram_\w+", line))), again
            declared |= names
        else:
            assert names <= declared, (names - declared, line)
    assert "held_fifo #(.LOG(6), .BITS(64), .HELD(44))" in top and "link_pieces #(.BITS(64), .PIECES(2))" in top
    assert "assign f_use_o__use_i_write = f_use_o__use_i_sent & f_use_o__use_i_counts;" in top
    assert "._o_full_n(f_use_o__use_i_full_n | ~f_use_o__use_i_counts)" in top           # one that doesn't count needs no room
    assert "._sum_dout({24'b0, f_ask_sum__say_sum_dout})" in top           # Bambu reads whole 32-bit words
    assert "assign m_axi_gmem0_rready = f_memory0_data__use_d_full_n;" in top and "assign m_axi_gmem1_bready = f_memory1_confirmations__say_b_full_n;" in top
    if shutil.which("verilator"):
        (tmp_path / "v.v").write_text(v)
        r = subprocess.run(["verilator", "--lint-only", "-Wno-fatal", "-Wno-TIMESCALEMOD", "--top-module", "top_level", "v.v"], cwd=tmp_path, capture_output=True, text=True)
        assert not re.search(r"%Error|PINMISSING|IMPLICIT|WIDTH.*top_level", r.stderr), r.stderr
    with pytest.raises(Refused, match="has not all its links"):
        assemble.assemble(tmp_path, dict(STREAMED, links=[f for f in STREAMED["links"] if f["from"] != "memory0.data"]), tmp_path)
