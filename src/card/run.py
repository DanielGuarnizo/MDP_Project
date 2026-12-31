#!/usr/bin/env python3
"""Bitstream -> checked, timed runs on the card.

    python src/card/run.py designs/L128/4_bitstream        # writes designs/L128/5_results

Needs a booking of the card's host (machine.json: card). The kernel runs once to warm the card up, which does not
count, and then RUNS times; after every run the whole memory is compared byte for byte with what it must hold. Any
difference makes this step fail.

    design.json            the design, the runs, and the mean time
    run<n>.log, output/    the host program's output, and the memory after the last run

The folder of the design must be visible from the card's host. The time is the host program's: from writing the buffers' addresses
and the start into the kernel's registers until it reads there that the kernel has ended. The card is not reset: a reset can take it
off the bus until the host reboots.
"""
import os
import pathlib
import re
import shlex
import shutil
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import machine  # noqa: E402
import steps  # noqa: E402
from vitis import clock  # noqa: E402

RUNS = 5
LIMIT_S = 60        # for the runs of one start of a host program, which take a second: a kernel that hangs would hold the card


def ssh(command, timeout=120):
    """A command on the card's host -> (exit code, output)."""
    host, socket = machine.fact("card", "host"), machine.fact("card", "ssh_socket")
    options = ["-S", socket] if socket else ["-o", "BatchMode=yes"]
    try:
        r = subprocess.run(["ssh", *options, host, command], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, f"no answer in {timeout} s"
    return r.returncode, r.stdout + r.stderr


def find_card(text):
    """The card's address on the bus, from `xbutil examine`."""
    m = re.search(r"\[([0-9a-fA-F]{4}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.\d)\]", text)
    return m.group(1) if m else None


def one_run(bitstream, buffers) -> str:
    """Run number $i on the card's host; prints RUN|number|verdict|exit code|kernel time|clock|mean time of the repeated runs."""
    b = shlex.quote(str(bitstream))
    same = " && ".join(f"cmp -s output/{x}.bin {b}/input_data/golden_{x}.bin" for x in buffers)
    field = lambda name: f"$(grep '{name}' run$i.log | sed 's/.*: *//; s/ .*//')"           # noqa: E731
    return f"""rm -rf output; mkdir output
timeout {LIMIT_S} {b}/host_program {b}/panda.xclbin {b}/accel_config.json {b}/input_data output > run$i.log 2>&1; code=$?
if {same}; then verdict=exact; else verdict=wrong; fi
if [ $code = 124 ]; then echo "run $i: no end within {LIMIT_S} s, stopped"; exit 1; fi
echo "RUN|$i|$verdict|$code|{field('Kernel execution')}|{field('DATA_CLK achieved')}|{field('Kernel repeated')}\""""


def script(results, xrt, *runs) -> str:
    """What runs on the card's host, in the folder results: a warm-up round (0) and RUNS more, each doing every one of runs."""
    return "\n".join([f"source {xrt}/setup.sh >/dev/null 2>&1", f"cd {shlex.quote(str(results))} || exit 1",
                      f"for i in $(seq 0 {RUNS}); do", *runs, "done"])


def read_runs(text) -> list:
    """The RUN lines -> the runs, the warm-up first."""
    number = lambda s: float(s) if re.fullmatch(r"[\d.]+", s) else None                     # noqa: E731
    return [{"run": int(i), "exact": verdict == "exact" and code == "0", "time_ms": number(ms), "clock_mhz": number(mhz),
             "repeated_ms": number(again or "")}
            for i, verdict, code, ms, mhz, again in re.findall(r"^RUN\|(\d+)\|(\w+)\|(\d+)\|([^|]*)\|([^|\n]*)(?:\|(.*))?$", text, re.M)]


def step(source, folder):
    record, xclbin, xrt = steps.read(source / steps.RECORD), source / "panda.xclbin", machine.fact("card", "xrt")
    declared = clock.declared_mhz(xclbin)
    steps.need(declared == record["routed"]["runs_at_mhz"],
               f"{xclbin} runs at {declared:g} MHz, the design's record says {record['routed']['runs_at_mhz']} MHz")
    code, out = ssh("hostname")
    steps.need(code == 0, f"the card's host {machine.fact('card', 'host')} does not answer: {out.strip()[:200]}\n"
                          f"The booking may have ended, or the ssh agent holds no key (ssh-add -l)")
    code, out = ssh(f"source {xrt}/setup.sh >/dev/null 2>&1; xbutil examine")
    card = find_card(out)
    steps.need(card, f"no card on {machine.fact('card', 'host')}:\n{out[-600:]}")
    steps.need(ssh(f"test -s {shlex.quote(str(xclbin))}")[0] == 0, f"{xclbin} is not visible from the card's host")
    if folder.exists():                             # an earlier session's results are kept
        n = 1
        while (old := folder.with_name(f"{folder.name}_{n}")).exists():
            n += 1
        os.rename(folder, old)
    folder.mkdir()
    shutil.copyfile(source / "xrt.ini", folder / "xrt.ini")
    code, out = ssh(script(folder, xrt, one_run(source, record["buffers"])), timeout=3600)
    runs = read_runs(out)
    steps.need(len(runs) == RUNS + 1, f"{len(runs)} of {RUNS + 1} runs ended:\n{out[-800:]}")
    for r in runs:
        print(f"  run {r['run']}{' (warm-up)' if r['run'] == 0 else ''}: {'exact' if r['exact'] else 'WRONG'}, {r['time_ms']} ms, {r['clock_mhz']} MHz")
    wrong = [r["run"] for r in runs if not r["exact"]]
    steps.need(not wrong, f"runs {wrong}: the memory differs from the expected output (run<n>.log)")
    times = [r["time_ms"] for r in runs[1:]]
    steps.write(folder / steps.RECORD, {**record, "card": {"host": machine.fact("card", "host"), "address": card}, "runs": runs,
                                        "time_ms": round(sum(times) / len(times), 4)})
    print(f"{RUNS} runs, all exact: {sum(times) / len(times):.4f} ms on average ({min(times):.4f} to {max(times):.4f})")


if __name__ == "__main__":
    steps.main(step, reads="4_bitstream", writes="5_results", doc=__doc__)
