#!/usr/bin/env python3
"""C -> Verilog, simulated.

    python src/bambu/run.py designs/L128/2_c        # writes designs/L128/3_verilog

For the design, and under check/ for the same architecture on a small layer: Bambu 2024.10 compiles every module; the
rewrites the design asks for are applied to a module's Verilog; the modules and the FIFOs between them are joined into
one kernel, which gets the Xilinx floating-point cores, the last rewrites and the registers of its memory ports. The small kernel is then simulated: every
output word must be exact, in Verilator and, in the final form, in xsim. Otherwise this step stops and leaves no record.

    top_level.v, *.mem     the kernel, as it goes to the card
    cores.tcl              the Vivado commands that create its AMD cores: floating-point units, port registers
    modules/<module>/      Bambu's output (bambu.v) and the rewritten module (top_level.v)
    input_data/, ff_arch.json      carried on from 2_c
    design.json            the design and the results of the simulations
"""
import concurrent.futures
import functools
import pathlib
import re
import shutil
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import machine  # noqa: E402
import steps  # noqa: E402
from bambu import (assemble, coalesce_registers, fuse_write, hold_enable, one_line_cache,  # noqa: E402
                   onehot_states, pipeline_units, simulate, xilinx_cores, zero_reset)

REWRITES = {"coalesce_registers": coalesce_registers.rewrite, "fuse_write": fuse_write.rewrite,
            "zero_reset": zero_reset.rewrite, "hold_enable": hold_enable.rewrite,
            **{f"pipeline_units_{n}": functools.partial(pipeline_units.rewrite, cycles=n) for n in pipeline_units.CYCLES}}


# Bambu numbers its signals differently in every run, and sometimes gives two of them one name (s_unit_1 + 64, s_unit_16 + 4)
NAMED_TWICE, TRIES = "is already present in Datapath_i", 5
# a module of src/generator/one_state.py has the state before its loop, the loop's and the one after it. A loop of two is half as fast, and only the
# log says so: the check's module has smaller counters
ONE_STATE, STATES = "#pragma HLS interface port = zero ", 3


def unconnected(verilog) -> list:
    """The ports that a module reads without using what it gets. From one of more than 512 bits Bambu 2024.10 takes pieces of up to 64 bits; with a larger piece it leaves the whole
    value unconnected, and says nothing."""
    return [port for port, ends in re.findall(r"^  (\w+?)_bambu_artificial_ParmMgr_Read_\w+ #\(.*?\)\) \w+ \((.*?)\);", verilog, re.S | re.M) if ".out1(" not in ends]


def compile_module(source, folder, m):
    """Bambu on one module, then the module's rewrites."""
    folder.mkdir(parents=True)
    shutil.copyfile(source / "conv.c", folder / "conv.c")
    log = folder / "bambu.log"
    for _ in range(TRIES):
        code = machine.run(m["bambu"], folder, log, path=[machine.fact("bambu_bin")], timeout=4 * 3600)
        if code == 0 or NAMED_TWICE not in log.read_text(errors="replace"):
            break
    verilog = folder / "top_level.v"
    steps.need(code == 0 and verilog.is_file() and verilog.stat().st_size, f"Bambu fails on {folder.name} ({log}):\n{machine.tail(log)}")
    if ONE_STATE in (folder / "conv.c").read_text():
        states = int(re.findall(r"Number of states: (\d+)", log.read_text(errors="replace"))[-1])
        steps.need(states == STATES, f"the loop of {folder.name} takes {states - STATES + 1} states, not one ({log})")
    verilog.rename(folder / "bambu.v")
    text, report = (folder / "bambu.v").read_text(), []
    steps.need(not (lost := unconnected(text)), f"Bambu reads {', '.join(lost)} of {folder.name} and does nothing with the value ({folder / 'bambu.v'})")
    for name in m["rewrites"]:
        text, lines = REWRITES[name](text)
        report += lines
    verilog.write_text(text)
    if report:
        (folder / "rewrites.txt").write_text("\n".join(report) + "\n")
    for f in folder.iterdir():                      # Bambu's own scripts and temporary files
        if f.is_dir():
            shutil.rmtree(f)
        elif f.suffix == ".sh":
            f.unlink()


def join(record, modules, out) -> tuple:
    """The rewritten modules -> (the kernel with Bambu's floating-point units, the final kernel, the Tcl that creates its cores,
    their names)."""
    topology, specs = record["topology"], record["modules"]
    text, _ = one_line_cache.correct(assemble.assemble(modules, topology, out))
    kernel, cores = text, []
    expected = sum(m["vendor_units"] for m in specs.values())
    if expected:
        text, cores = xilinx_cores.insert(text, expected)
        first = {}
        for instance, m in topology["instances"]:
            first.setdefault(m, instance)
        for name, m in specs.items():
            if m["lut_adders"]:
                text, more = xilinx_cores.without_dsp(text, first[name], m["lut_adders"])
                cores = sorted({*cores, *more})
    final, _ = onehot_states.rewrite(text)
    return kernel, final, xilinx_cores.create_tcl(cores) * bool(cores), cores


def build(source, folder) -> dict:
    """One design's folder of C -> its kernel. Returns its record and the kernel with Bambu's units."""
    record = steps.read(source / steps.RECORD)
    modules = folder / "modules"
    with concurrent.futures.ThreadPoolExecutor(machine.fact("jobs", "bambu")) as pool:
        for job in [pool.submit(compile_module, source / name, modules / name, m) for name, m in record["modules"].items()]:
            job.result()
    kernel, final, tcl, cores = join(record, modules, folder)
    (folder / "top_level.v").write_text(final)
    if cores:
        (folder / "cores.tcl").write_text(tcl)
    shutil.copytree(source / "input_data", folder / "input_data")
    shutil.copyfile(source / "ff_arch.json", folder / "ff_arch.json")
    print(f"  {folder.name}: {len(record['modules'])} modules compiled and joined, {len(final) / 1e6:.1f} MB of Verilog, "
          f"cores {cores or 'none'}", flush=True)
    return {**record, "cores": cores}, kernel, final


def check(folder, record, kernel, final) -> list:
    """The simulations of the small kernel."""
    memories, data, bundles = sorted(folder.glob("*.mem")), folder / "input_data", len(record["topology"]["axi"])
    part = steps.read(folder / "ff_arch.json")["board"]["part"]
    outputs = sum(a["instance"].startswith("writer") for a in record["topology"]["axi"])
    simulate.prepare(folder / "simulation_verilator", kernel, memories, data, bundles, outputs, record.get("strips"))
    results = simulate.verilator(folder / "simulation_verilator")
    simulate.prepare(folder / "simulation_xsim", final, memories, data, bundles, outputs, record.get("strips"))
    return results + simulate.xsim(folder / "simulation_xsim", record["cores"], (folder / "cores.tcl").read_text() if record["cores"] else "", part)


def step(source, folder):
    steps.read(source / steps.RECORD)
    steps.new_folder(folder)
    (folder / "check").mkdir()
    small = build(source / "check", folder / "check")
    results = check(folder / "check", *small)
    steps.write(folder / "check" / steps.RECORD, {**small[0], "simulations": results})
    record, _, _ = build(source, folder)
    steps.write(folder / steps.RECORD, {**record, "simulations_of_check": results})
    print(f"the kernel is in {folder}")


if __name__ == "__main__":
    steps.main(step, reads="2_c", writes="3_verilog", doc=__doc__)
