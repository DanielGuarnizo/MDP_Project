"""Simulate a whole kernel and compare every output word.

Verilator runs the kernel with Bambu's floating-point units; xsim runs the final Verilog, with the Xilinx cores. Both
are needed: Verilator is fast, but reads an undriven or uninitialised signal as 0, where xsim reports it."""
import pathlib
import re
import shutil

import machine
from steps import Refused, need, new_folder

from bambu import testbench

HERE = pathlib.Path(__file__).resolve().parent
STARTS = 2                  # runs of the kernel after one reset, in Verilator: xsim, much slower, does one
LATENCIES = (21, 100)       # cycles of the memory: one near the card's at 100 MHz, one that slow requests must survive
HOURS = 3600


def prepare(folder, kernel, memories, data, bundles, outputs=1, strips=None) -> int:
    """A folder to simulate `kernel` in, with its .mem files and the testbench -> the output words."""
    new_folder(folder)
    (folder / "top_level.v").write_text(kernel)
    for m in memories:
        shutil.copyfile(m, folder / m.name)
    shutil.copyfile(HERE / "axi_memory.v", folder / "axi_memory.v")
    return testbench.write(folder, kernel, data, bundles, outputs, strips)


def verilator(folder) -> list:
    """-> a result for every latency."""
    log = folder / "verilator.log"
    flags = "--cc --exe -O3 --top-module testbench --x-assign 0 --x-initial 0 -Wno-fatal -Wno-lint -Wno-style " \
            "-Wno-TIMESCALEMOD --output-split 20000 --output-split-cfuncs 20000 -CFLAGS -O1"
    code = machine.run(f"{machine.fact('verilator')} {flags} testbench.v top_level.v axi_memory.v {HERE / 'simulate.cpp'} && "
                       f"make -C obj_dir -f Vtestbench.mk -j {machine.fact('jobs', 'make')}", folder, log)
    need(code == 0, f"Verilator does not build the kernel ({log}):\n{machine.tail(log)}")
    out = []
    for lat in LATENCIES:
        run = folder / f"verilator_latency{lat}.log"
        code = machine.run(f"./obj_dir/Vtestbench +LAT={lat} +STARTS={STARTS}", folder, run, timeout=12 * HOURS)
        out.append(_result("Verilator", lat, code, run))
    shutil.rmtree(folder / "obj_dir")
    return out


def xsim(folder, cores, tcl, part) -> list:
    """cores: the names of the kernel's AMD cores; tcl: the commands that create them."""
    settings = [machine.fact("vivado_settings")]
    models = ""
    if cores:
        (folder / "cores.tcl").write_text(f"create_project -force cores cores -part {part}\n" + tcl + "generate_target {simulation} [get_ips]\n")
        code = machine.run("vivado -mode batch -nojournal -nolog -source cores.tcl", folder, folder / "cores.log", settings=settings)
        need(code == 0, f"Vivado does not create the cores' models:\n{machine.tail(folder / 'cores.log')}")
        models = " ".join(f"cores/cores.gen/sources_1/ip/{c}/sim/{c}.v" for c in cores)
    # the cores' libraries are compiled in the Vivado installation, their version in their name
    build = f"""set -e
LIBS=$(ls $XILINX_VIVADO/data/xsim/ip | grep -E '^(floating_point_v7_1|xbip_utils|axi_utils|xbip_pipe|xbip_dsp48_wrapper|mult_gen|axi_infrastructure)_' | sed 's/^/-L /')
xvlog -sv top_level.v axi_memory.v testbench.v clock.v {models} $XILINX_VIVADO/data/verilog/src/glbl.v
xelab --mt 8 clock glbl -s kernel -timescale 1ns/1ps -O2 $LIBS -L unisims_ver -L unimacro_ver -L secureip -L xpm
"""
    code = machine.run(build, folder, folder / "xsim_build.log", settings=settings)
    need(code == 0, f"xsim does not build the kernel:\n{machine.tail(folder / 'xsim_build.log')}")
    lat, run = LATENCIES[0], folder / "xsim.log"
    code = machine.run(f"xsim kernel -R -testplusarg LAT={lat}", folder, run, settings=settings, timeout=48 * HOURS)
    for d in ("cores", "xsim.dir"):
        shutil.rmtree(folder / d, ignore_errors=True)
    return [_result("xsim", lat, code, run)]


def _result(simulator, latency, code, log) -> dict:
    text = log.read_text(errors="replace")
    need(code != 124, f"{simulator}, memory latency {latency}: not finished within its time limit, so nothing is known about the kernel ({log})")
    m = re.search(r"RESULT words=(\d+) wrong=(\d+) cycles=(\d+)", text)
    if code != 0 or not m or int(m.group(2)):
        lines = [x for x in text.splitlines() if re.search(r"RESULT|MISMATCH|ILLEGAL|rror", x)]
        raise Refused(f"{simulator}, memory latency {latency}: the kernel is wrong (exit {code}, {log}):\n" + "\n".join(lines[-9:]))
    masters = [{"requests": int(r), "beats": int(b)} for r, b in re.findall(r"MASTER \d+ requests=(\d+) beats=(\d+)", text)]
    words, cycles = int(m.group(1)), int(m.group(3))
    print(f"  {simulator}, memory latency {latency}: {words} output words, all exact, {cycles} cycles", flush=True)
    return {"simulator": simulator, "memory_latency": latency, "words": words, "wrong": 0, "cycles": cycles, "reads": masters}
