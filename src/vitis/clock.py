"""The kernel clock FactorFlow chose: what the implementation is asked for, what it reached, and setting it.

The platform constrains the kernel clock at 300 MHz, whatever Vitis is asked for. timing() turns FactorFlow's clock,
and nothing else, into the constraint that asks for exactly its period: the paths inside the kernel get the fewest
platform cycles that hold the period, less an uncertainty for the rest. 100 MHz: 3 cycles, 10 ns; 120 MHz: 3 cycles
less 1.667 ns, 8.333 ns. The paths through an adder whose operands hold for two cycles of the kernel
(src/bambu/pipeline_units.py proves which) get two such periods. So do, in a kernel whose memory ports have registers,
those from the buffers' addresses: the host writes them before it starts the kernel, at least four cycles earlier
(kernel_ports.py: a write takes the control port three cycles, and the start is the last one). After the build, routed() checks that Vivado timed the kernel at that period.

The bitstream keeps declaring 300 MHz, at which its output cannot be right: the clock the card runs at is a field of
the xclbin file, and set_clock() writes FactorFlow's into it. The bitstream itself does not change."""
import hashlib
import json
import pathlib
import re
import tempfile

import machine
from steps import need

CLOCK = "clk_kernel_00_unbuffered_net"
PLATFORM_MHZ = 300
STEP_MHZ = 5            # the card's clocks go in steps of 5 MHz
REPORT = "build/vpp/reports/link/imp/impl_1_hw_bb_locked_timing_summary_postroute_physopted.rpt"
LOG = "build/vpp/logs/link/imp/impl_1_runme.log"
ROUNDING_NS = 0.01      # the reports print three decimals of each term


def timing(mhz) -> dict:
    """What the implementation is asked for at this clock: {"requirement_ns", "cycles", "uncertainty_ns"}."""
    need(isinstance(mhz, (int, float)) and 0 < mhz < PLATFORM_MHZ and mhz % STEP_MHZ == 0,
         f"kernel clock {mhz!r} MHz: the card sets its clocks in steps of {STEP_MHZ} MHz, below {PLATFORM_MHZ}")
    cycles = int(-(-PLATFORM_MHZ // mhz))
    return {"requirement_ns": round(1000 / mhz, 3), "cycles": cycles,
            "uncertainty_ns": round(cycles * 1000 / PLATFORM_MHZ - 1000 / mhz, 3)}


def step_below(mhz) -> int:
    """The card's clock at or below this one."""
    return int(mhz // STEP_MHZ * STEP_MHZ)


def _held_ns(t) -> float:
    """Two periods, and the uncertainty that Vivado takes away again."""
    return round(2 * t["requirement_ns"] + t["uncertainty_ns"], 3)


def describe(mhz) -> str:
    t = timing(mhz)
    return (f"{mhz} MHz: every path inside the kernel must take at most {t['requirement_ns']:.3f} ns ({t['cycles']} cycles of the "
            f"platform's {1000 / PLATFORM_MHZ:.3f} ns, less {t['uncertainty_ns']:.3f} ns)")


def constraints(mhz, held=0, still_addresses=False) -> str:
    """The Tcl to run before the implementation. held: the units of the kernel whose paths may take two cycles;
    still_addresses: so may those from the buffers' addresses."""
    t = timing(mhz)
    tcl = f"""# Written by src/vitis/clock.py for FactorFlow's {mhz} MHz: {t['requirement_ns']:.3f} ns.
set MC {t['cycles']}
set c [get_clocks -quiet {CLOCK}]
if {{[llength $c] != 1}} {{
  error "kernel_clock.tcl: expected exactly 1 clock named {CLOCK}, got [llength $c]: $c"
}}
set per [get_property PERIOD $c]
if {{abs($per - {1000 / PLATFORM_MHZ:.4f}) > 0.001}} {{ error "kernel_clock.tcl: the platform's clock has a period of $per ns, not {1000 / PLATFORM_MHZ:.3f}" }}
set_multicycle_path $MC       -setup -from $c -to $c
set_multicycle_path [expr {{$MC-1}}] -hold  -from $c -to $c
"""
    if held:
        tcl += f"""set held [get_cells -quiet -hierarchical -filter {{ORIG_REF_NAME =~ *_held || REF_NAME =~ *_held}}]
if {{[llength $held] != {held}}} {{ error "kernel_clock.tcl: expected {held} units held for two cycles, got [llength $held]" }}
set_max_delay {_held_ns(t):.3f} -from $c -through $held -to $c
"""
    if still_addresses:
        tcl += f"""set addresses [get_cells -quiet -hierarchical -filter {{NAME =~ */translator/reg_dram_*_reg* && IS_SEQUENTIAL}}]
if {{[llength $addresses] == 0}} {{ error "kernel_clock.tcl: found no register of a buffer's address" }}
set_max_delay {_held_ns(t):.3f} -from $addresses -to $c
"""
    if t["uncertainty_ns"] > 0:
        tcl += f"""set REQ {t['requirement_ns']}
set_clock_uncertainty -setup [expr {{$per*$MC - $REQ}}] -from $c -to $c
"""
    return tcl + f'puts "KERNEL CLOCK: {t["cycles"]} cycles of $per ns, required {t["requirement_ns"]:.3f} ns"\n'


def routed(folder, mhz) -> dict:
    """The clock the routed kernel reaches. Vivado must have timed its paths at the period of this clock: the
    constraints must have run, and the report's requirement less its uncertainty must be that period."""
    report, log, asked = folder / REPORT, folder / LOG, timing(mhz)
    need(report.is_file() and log.is_file(), f"no routed timing report {report}, or no log {log}")
    text = report.read_text(errors="replace")
    ran = set(re.findall(r"^KERNEL CLOCK: .* required ([\d.]+) ns", log.read_text(errors="replace"), re.M))
    need(ran == {f"{asked['requirement_ns']:.3f}"},
         f"the implementation was asked for {sorted(ran) or 'no period'}, FactorFlow's {mhz} MHz is {asked['requirement_ns']:.3f} ns ({log})")
    slack = re.search(rf"^\s*{CLOCK}\s+(-?[\d.]+)", _section(text, "Intra Clock Table", "Inter Clock Table"), re.M)
    path = re.search(rf"^From Clock:\s+{CLOCK}\s*\n\s*To Clock:\s+{CLOCK}\s*\n(.{{0,6000}})", text, re.S | re.M)
    need(slack and path, f"{report} shows no path inside the kernel")
    uncertainty = re.search(r"User Uncertainty\s+\(UU\):\s+([\d.]+)\s*ns", path.group(1))
    used = float(re.search(r"Requirement:\s+([\d.]+)ns", path.group(1)).group(1)) - (float(uncertainty.group(1)) if uncertainty else 0)
    if abs(used - (_held_ns(asked) - asked["uncertainty_ns"])) <= ROUNDING_NS:
        used = 1000 / mhz                           # the worst path is one through a held unit: its slack counts for one period
    need(abs(used - 1000 / mhz) <= ROUNDING_NS,
         f"Vivado timed the kernel at {used:.3f} ns ({1000 / used:.0f} MHz), FactorFlow's {mhz} MHz is {asked['requirement_ns']:.3f} ns")
    wns = float(slack.group(1))
    return {"fmax_mhz": round(1000 / (1000 / mhz - wns), 2), "worst_slack_ns": wns, "requirement_ns": round(used, 3), "report": REPORT}


def _section(text, start, end) -> str:
    i = text.find(start)
    j = text.find(end, i)
    need(0 <= i < j, f"the timing report has no section {start!r}")
    return text[i:j]


def _xclbinutil(arguments, log):
    code = machine.run(f"{machine.fact('xrt')}/bin/xclbinutil {arguments} --force", log.parent, log)
    need(code == 0, f"xclbinutil fails:\n{machine.tail(log)}")


def bitstream_md5(xclbin) -> str:
    with tempfile.TemporaryDirectory(dir=xclbin.parent) as t:
        t = pathlib.Path(t)
        _xclbinutil(f"--dump-section BITSTREAM:RAW:{t / 'bits'} --input {xclbin}", t / "log")
        return hashlib.md5((t / "bits").read_bytes()).hexdigest()


def set_clock(source, mhz, target):
    """Copy an xclbin with another kernel clock (DATA_CLK) in its three sections that name it: CLOCK_FREQ_TOPOLOGY,
    which XRT programs; EMBEDDED_METADATA, which the host program prints; SYSTEM_METADATA, a record. Every
    replacement must match exactly once."""
    with tempfile.TemporaryDirectory(dir=target.parent) as t:
        t = pathlib.Path(t)
        sections = {"CLOCK_FREQ_TOPOLOGY:JSON": t / "clocks.json", "EMBEDDED_METADATA:RAW": t / "embedded.xml",
                    "SYSTEM_METADATA:RAW": t / "system.json"}
        _xclbinutil(" ".join(f"--dump-section {s}:{f}" for s, f in sections.items()) + f" --input {source}", t / "dump.log")
        clocks, embedded, system = sections.values()
        d = json.loads(clocks.read_text())
        entry = [c for c in d["clock_freq_topology"]["m_clock_freq"] if c["m_name"] == "DATA_CLK"]
        need(len(entry) == 1, f"{source} has {len(entry)} clocks named DATA_CLK")
        entry[0]["m_freq_Mhz"] = str(int(mhz))
        clocks.write_text(json.dumps(d, indent=4))
        label = f"{int(mhz)}.0".encode()
        blob, tag = embedded.read_bytes(), re.compile(rb'(<clock port="DATA_CLK" frequency=")([0-9.]+)(MHz")')
        need(len(tag.findall(blob)) >= 1, "EMBEDDED_METADATA names no DATA_CLK")
        old = tag.search(blob).group(2)
        embedded.write_bytes(tag.sub(lambda m: m.group(1) + label + m.group(3), blob, count=1))
        whole = old[:-2] if old.endswith(b".0") else old
        blob, tag = system.read_bytes(), re.compile(rb'("achieved_frequency":\s*)(' + re.escape(whole) + rb'(?:\.0+)?)\b')
        need(len(tag.findall(blob)) == 1, f"SYSTEM_METADATA names {len(tag.findall(blob))} clocks of {old.decode()} MHz, expected 1")
        system.write_bytes(tag.sub(lambda m: m.group(1) + label, blob))
        _xclbinutil(f"--input {source} " + " ".join(f"--replace-section {s}:{f}" for s, f in sections.items())
                    + f" --output {target}", t / "write.log")
    need(bitstream_md5(target) == bitstream_md5(source), f"setting the clock changed the bitstream: do not use {target}")


def declared_mhz(xclbin) -> float:
    """The kernel clock an xclbin makes the card run at."""
    with tempfile.TemporaryDirectory(dir=xclbin.parent) as t:
        t = pathlib.Path(t)
        _xclbinutil(f"--dump-section CLOCK_FREQ_TOPOLOGY:JSON:{t / 'clocks.json'} --input {xclbin}", t / "log")
        entries = json.loads((t / "clocks.json").read_text())["clock_freq_topology"]["m_clock_freq"]
    clocks = [float(c["m_freq_Mhz"]) for c in entries if c["m_name"] == "DATA_CLK"]
    need(len(clocks) == 1, f"{xclbin} declares {len(clocks)} kernel clocks")
    return clocks[0]
