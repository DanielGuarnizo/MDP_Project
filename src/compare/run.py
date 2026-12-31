#!/usr/bin/env python3
"""A finished design beside AutoSA's: both on the card in one session, and the four resources of the routed designs.

    python src/compare/run.py designs/L128/5_results        # writes designs/L128/5_results/comparison.txt

FactorFlow has chosen, and never sees this. Needs a booking of the card's host, like the card step: the two designs take
turns, after a warm-up round that does not count, and every output is checked. The comparison answers two questions:

    better overall   faster than AutoSA, with a smaller time / free part of the board (FactorFlow's own objective)
    the aim          as fast as AutoSA or faster, with no more LUT, registers, BRAM or DSP

The share of the board is the largest of a design's shares, each of the part of the resource that FactorFlow lets a design use
(AMD's guidelines, FactorFlow/boards). The memory channels and the wires between the regions are shown and count in it, but not in
the aim. The wires inside a region count in FactorFlow's objective too, but no report gives them.

Exit code: 0 better overall, 1 not, 2 there is nothing to compare with or the runs failed.
"""
import pathlib
import re
import shlex
import shutil
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.append(str(ROOT / "FactorFlow"))            # the objective and the board: one definition, FactorFlow's
import machine  # noqa: E402
import steps  # noqa: E402
from boards import get_board  # noqa: E402
from card import run as card  # noqa: E402
from compare import autosa  # noqa: E402
from design_space import objective_of  # noqa: E402

RESOURCES = (("LUT", "lut"), ("registers", "ff"), ("BRAM", "bram"), ("DSP", "dsp"))


def autosa_run(folder) -> str:
    """AutoSA's turn number $i; prints AUTOSA|number|verdict|time of its first kernel after loading, as for the
    design|mean time of the kernels after it."""
    f = shlex.quote(str(folder))
    return f"""timeout {card.LIMIT_S} {f}/host_program {f}/kernel0.xclbin 10 > autosa$i.log 2>&1
if grep -aq '^RESULT: EXACT' autosa$i.log; then verdict=exact; else verdict=wrong; fi
echo "AUTOSA|$i|$verdict|$(grep -a '^first run' autosa$i.log | sed 's/.*= *//; s/ .*//')|\
$(grep -a '^kernel time' autosa$i.log | sed 's/.*) = *//; s/ .*//')\""""


def session(results, record, other) -> tuple:
    """Both designs on the card, taking turns -> (our mean time, AutoSA's) in ms, then the same of the repeated kernels."""
    source, theirs = results.parent / "4_bitstream", pathlib.Path(machine.fact("autosa")) / other["folder"]
    for f in (source / "panda.xclbin", theirs / "host_program", theirs / "kernel0.xclbin"):
        steps.need(f.is_file(), f"{f} is missing")
    folder = steps.new_folder(results / "beside_autosa")
    shutil.copyfile(source / "xrt.ini", folder / "xrt.ini")
    code, out = card.ssh(card.script(folder, machine.fact("card", "xrt"), card.one_run(source, record["buffers"]), autosa_run(theirs)),
                         timeout=3600)
    ours = [(r["exact"], r["time_ms"], r["repeated_ms"]) for r in card.read_runs(out)]
    his = [(verdict == "exact", float(ms), float(again) if again else None)
           for verdict, ms, again in re.findall(r"^AUTOSA\|\d+\|(\w+)\|([\d.]+)(?:\|([\d.]*))?$", out, re.M)]
    for name, runs in (("our design", ours), ("AutoSA", his)):
        steps.need(len(runs) == card.RUNS + 1, f"{name}: {len(runs)} of {card.RUNS + 1} runs ended (logs in {folder}):\n{out[-800:]}")
        steps.need(all(exact for exact, *_ in runs), f"{name}: a run gave a wrong output (logs in {folder})")
    mean = lambda times: round(sum(times) / card.RUNS, 4) if None not in times else None         # noqa: E731
    return tuple(mean([r[k] for r in runs[1:]]) for k in (1, 2) for runs in (ours, his))


def compare(record, other, times) -> tuple:
    """-> (better overall, the table and the two answers as text). times: session()'s; the repeated kernels' are only shown."""
    ours = {"time_ms": times[0], **record["routed"]["resources"], "bundles": len(record["topology"]["axi"])}
    his = {**other, "time_ms": times[1]}
    board = get_board(record["board"]["name"])
    score = [objective_of(d, d["time_ms"], board, wires=w) for d, w in ((ours, record["routed"]["wires"]), (his, other["wires"]))]
    show = lambda v: f"{v:,.4f}" if isinstance(v, float) and v < 100 else f"{v:,}"          # noqa: E731
    row = lambda name, a, b: f"{name:<14}{show(a):>12}{show(b):>12}{a / b:>18.3f}"          # noqa: E731
    more = [name for name, key in RESOURCES if ours[key] > his[key]]
    better = ours["time_ms"] < his["time_ms"] and score[0]["score"] < score[1]["score"]
    aim = ours["time_ms"] <= his["time_ms"] and not more
    lines = ["Layer:   " + ", ".join(f"{k} {v}" for k, v in record["layer"].items()),
             f"Design:  {record['design']}, {record['kernel_mhz']} MHz",
             f"AutoSA:  {other['array']}, {other['clock_mhz']} MHz",
             f"Card:    one session, taking turns, {card.RUNS} runs each after a warm-up, every output exact", "",
             f"{'':<14}{'design':>12}{'AutoSA':>12}{'design / AutoSA':>18}", row("time [ms]", ours["time_ms"], his["time_ms"])]
    if len(times) == 4 and None not in times:           # the kernel started again at once: less of the host's own time
        lines.append(row("  repeated", *times[2:]))
    lines += [row(name, ours[key], his[key]) for name, key in RESOURCES]
    lines.append(row("channels", ours["bundles"], his["bundles"]))
    lines.append(f"{'wires between':<14}" + "".join(f"{s['shares']['boundary wires']:>12.1%}" for s in score))
    names = {**{key: name for name, key in RESOURCES}, "bundles": "channels", "boundary wires": "wires"}
    lines += [f"{'usable share':<14}" + "".join(f"{s['share']:>12.1%}" for s in score) + f"{score[0]['share'] / score[1]['share']:>18.3f}",
              f"{'  set by':<14}" + "".join(f"{names[s['binding_resource']]:>12}" for s in score),
              row("time / free", *(round(float(s["score"]), 4) for s in score)), "",
              f"Better overall: {'yes' if better else 'no'}. {his['time_ms'] / ours['time_ms']:.3f}x the speed, and "
              f"{score[1]['score'] / score[0]['score']:.3f}x better in time / free board.",
              "The aim, as fast or faster with no more LUT, registers, BRAM or DSP: "
              + ("reached." if aim else "not reached: " + ", ".join(
                  ["slower"] * (ours["time_ms"] > his["time_ms"]) + ([f"more {', '.join(more)}"] if more else [])) + ".")]
    if record["kind"] != "choice":
        lines.append(f"This design is a {record['kind']}: a person pinned some of its parameters. It is not FactorFlow's result.")
    return better, "\n".join(lines) + "\n"


def step(folder):
    record = steps.read(folder / steps.RECORD)
    other = autosa.design_for(record["layer"])
    steps.need(other, f"AutoSA has no design for the layer {record['layer']}")
    better, text = compare(record, other, session(folder, record, other))
    (folder / "comparison.txt").write_text(text)
    print(text, end="")
    return 0 if better else 1


if __name__ == "__main__":
    steps.main(step, reads="5_results", writes=None, doc=__doc__)
