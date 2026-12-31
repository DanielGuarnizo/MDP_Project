#!/usr/bin/env python3
"""Verilog -> bitstream.

    python src/vitis/run.py designs/L128/3_verilog        # writes designs/L128/4_bitstream (8 to 16 hours)

Packages the kernel, builds it with the clock and the floorplan FactorFlow chose, and sets that clock. The timing the
implementation must meet follows from that clock alone, and the step checks that Vivado used it. A kernel that reaches
less than that clock runs at what it reaches, and design.json says both. It can be left alone: closing the terminal does
not stop it, and it waits for its turn when other builds are running. STATUS says what it is doing, one line for each
step; the last line starts with DONE or FAILED when it has ended.

    panda.xclbin       the bitstream, at FactorFlow's clock or, if the routed kernel reaches less, at that
    host_program       the program that runs it on the card, with accel_config.json and input_data/
    routed.json        the clock the routed kernel reaches, the four resources, the wires between the regions and Vivado's estimate of the current
    link.sh, *.tcl, src/, host/    the Vitis project; reports/ and build/ (on the build disk): what Vivado wrote
    design.json        the design, its clock and its resources
"""
import contextlib
import datetime
import fcntl
import os
import pathlib
import re
import shutil
import signal
import socket
import sys
import time
import zipfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import machine  # noqa: E402
import steps  # noqa: E402
from vitis import clock, package, resources  # noqa: E402

FREE_GB = 60                                        # a build tree and Vivado's temporary files


class Status:
    """The file STATUS: one line per event."""

    def __init__(self, folder):
        self.file = folder / "STATUS"
        self.doing = "start"

    def write(self, line):
        with open(self.file, "a") as f:
            f.write(f"{line}  [{datetime.datetime.now():%Y-%m-%d %H:%M:%S}]\n")
        try:
            print(line, flush=True)
        except OSError:                             # the terminal is gone
            pass

    def start(self, what):
        self.doing = what
        self.write(f"RUNNING {what}")


def check_disk(folder):
    """A full quota shows only when data reaches the disk, and then it kills a build in its last hour."""
    probe = folder / ".probe"
    try:
        with open(probe, "wb") as f:
            f.write(os.urandom(64 << 20))
            f.flush()
            os.fsync(f.fileno())
    except OSError as e:
        raise steps.Refused(f"cannot write to {folder}: {e}") from e
    finally:
        probe.unlink(missing_ok=True)


def stalled(log) -> bool:
    """Vitis has said for half an hour (a line every half minute) that jobs are left and none is running."""
    said = re.findall(r"(\d+) of (\d+) jobs complete, (\d+) jobs? running", machine.tail(log, 60))
    return len(said) == 60 and all(done != total and running == "0" for done, total, running in said)


def tool(command, folder, log, what, stalled=None):
    xrt = machine.fact("xrt")
    environment = f"export XILINX_XRT={xrt} LD_LIBRARY_PATH={xrt}/lib:$LD_LIBRARY_PATH PATH={xrt}/bin:$PATH PYTHONPATH={xrt}/python\n"
    code = machine.run(environment + command, folder, folder / log, settings=[machine.fact("vivado_settings"), machine.fact("vitis_settings")],
                       stalled=stalled)
    steps.need(code != 125, f"{what} stalled: it launches no more of its jobs ({folder / log}). Build again.")
    steps.need(code == 0, f"{what} failed (exit {code}, {folder / log}):\n{machine.tail(folder / log)}")


def free_memory_gb() -> int:
    return next(int(line.split()[1]) for line in open("/proc/meminfo") if line.startswith("MemAvailable")) >> 20


@contextlib.contextmanager
def turn(builds, status, pause=300):
    """Wait until one of the machine's build slots and the memory Vitis needs are free, and hold the slot. The machine may
    be shared: running it out of memory kills other people's work too."""
    slots, memory = machine.fact("jobs", "vitis"), machine.fact("jobs", "vitis_memory_gb")
    held, told = None, None
    while True:
        for k in range(slots) if held is None else ():
            slot = open(builds / f"slot{k}.lock", "w")
            try:
                fcntl.flock(slot, fcntl.LOCK_EX | fcntl.LOCK_NB)
                held = slot
                break
            except OSError:
                slot.close()
        why = "a build slot" if held is None else f"{memory} GB of free memory" if free_memory_gb() < memory else None
        if why is None:
            break
        if why != told:
            status.write(f"WAITING for {why}")
            told = why
        time.sleep(pause)
    try:
        yield
    finally:
        held.close()


def build(source, folder, status):
    record, spec = steps.read(source / steps.RECORD), steps.read(source / "ff_arch.json")
    status.write(f"TIMING {clock.describe(record['kernel_mhz'])}")
    status.start("packaging")
    platform = package.write(source, folder, record, spec)
    disk = pathlib.Path(machine.fact("build_disk"))
    tree = disk / "vitis_builds" / f"{folder.parent.name}_{datetime.datetime.now():%Y%m%d_%H%M%S}"
    tree.mkdir(parents=True)
    (folder / "build").symlink_to(tree)
    check_disk(folder)
    check_disk(tree)
    free = shutil.disk_usage(tree).free >> 30
    steps.need(free >= FREE_GB, f"{free} GB free on {disk}, a build needs {FREE_GB}")
    tool(f"vivado -mode batch -nojournal -nolog -source package_kernel.tcl -tclargs {record['board']['part']} {len(record['buffers'])}",
         folder, "reports/package.log", "packaging the kernel")
    packed = {pathlib.PurePath(n).name for n in zipfile.ZipFile(folder / "build/panda.xo").namelist()}
    lost = [f.name for f in (folder / "src").iterdir() if f.suffix in (".v", ".mem") and f.name not in packed]
    steps.need(not lost, f"the packaged kernel has not {lost}: it would compute garbage")

    status.start("host program")
    tool(f"cmake -S host -B build/host -DVITIS_PLATFORM_PATH={package.platform_file(platform)} && cmake --build build/host -j {machine.fact('jobs', 'make')}",
         folder, "reports/host.log", "building the host program")
    shutil.copy2(folder / "build/host/bambu_application", folder / "host_program")

    with turn(disk / "vitis_builds", status):
        status.start("Vitis: synthesis, placement, routing (8 to 16 hours)")
        tool("bash link.sh", folder, "reports/link.log", "Vitis", stalled)

    status.start("clock and resources")
    asked = record["kernel_mhz"]
    reached, used, wires = clock.routed(folder, asked), {**resources.routed(folder), **resources.current(folder)}, resources.wires(folder)
    runs_at = min(asked, clock.step_below(reached["fmax_mhz"]))
    steps.write(folder / "routed.json", {"kernel_mhz": asked, "runs_at_mhz": runs_at, "clock": reached, "resources": used, "wires": wires})
    clock.set_clock(folder / "build/panda.xclbin", runs_at, folder / "panda.xclbin")
    steps.write(folder / steps.RECORD, {**record, "routed": {"fmax_mhz": reached["fmax_mhz"], "runs_at_mhz": runs_at, "resources": used, "wires": wires}})
    status.write(f"DONE {runs_at} MHz (FactorFlow chose {asked}, the routed kernel reaches {reached['fmax_mhz']}), "
                 + ", ".join(f"{v:,} {k}" for k, v in used.items()))


def step(source, folder):
    steps.need(not folder.exists(), f"{folder} exists (see its STATUS): move it away to build again")
    folder.mkdir()
    status = Status(folder)
    signal.signal(signal.SIGHUP, signal.SIG_IGN)    # a closed terminal does not stop a build
    status.write(f"STARTED process {os.getpid()} on {socket.gethostname()}")
    try:
        build(source, folder, status)
    except BaseException as e:
        status.write(f"FAILED {status.doing}: {str(e) or type(e).__name__}")
        raise


if __name__ == "__main__":
    steps.main(step, reads="3_verilog", writes="4_bitstream", doc=__doc__)
