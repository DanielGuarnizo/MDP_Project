#!/usr/bin/env python3
"""A finished design beside AutoSA's: the time on the card and the four resources of the routed designs.

    python src/compare/run.py designs/L128/5_results        # writes designs/L128/5_results/comparison.txt

FactorFlow has chosen, and never sees this. The design passes when it is faster and uses no more of any resource.
Exit code: 0 it passes, 1 it does not, 2 there is nothing to compare with.
"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import steps  # noqa: E402
from compare import autosa  # noqa: E402

ROWS = (("time [ms]", "time_ms"), ("LUT", "lut"), ("registers", "ff"), ("BRAM", "bram"), ("DSP", "dsp"))


def compare(record, other) -> tuple:
    """-> (passes, the table and the verdict as text)."""
    ours = {"time_ms": record["time_ms"], **record["routed"]["resources"]}
    ratio = {name: ours[key] / other[key] for name, key in ROWS}
    worse = [name for name, r in ratio.items() if r > 1 or (name == "time [ms]" and r == 1)]
    show = lambda v: f"{v:,.4f}" if isinstance(v, float) and v < 100 else f"{v:,}"          # noqa: E731
    lines = ["Layer:   " + ", ".join(f"{k} {v}" for k, v in record["layer"].items()),
             f"Design:  {record['design']}, {len(record['runs']) - 1} exact runs on the card",
             f"AutoSA:  {other['array']}, {other['clock_mhz']} MHz, measured in another session ({other['session']})", "",
             f"{'':<12}{'design':>12}{'AutoSA':>12}{'design / AutoSA':>18}"]
    lines += [f"{name:<12}{show(ours[key]):>12}{show(other[key]):>12}{ratio[name]:>18.3f}" for name, key in ROWS]
    lines += ["", f"{1 / ratio['time [ms]']:.3f}x the speed. "
              + (f"It does not pass: worse in {', '.join(worse)}." if worse else "It passes: faster, with no more of any resource.")]
    if record["kind"] != "choice":
        lines.append(f"This design is a {record['kind']}: a person pinned some of its parameters. It is not FactorFlow's result.")
    return not worse, "\n".join(lines) + "\n"


def step(folder):
    record = steps.read(folder / steps.RECORD)
    other = autosa.design_for(record["layer"])
    steps.need(other, f"AutoSA has no measured design for the layer {record['layer']}")
    passes, text = compare(record, other)
    (folder / "comparison.txt").write_text(text)
    print(text, end="")
    return 0 if passes else 1


if __name__ == "__main__":
    steps.main(step, reads="5_results", writes=None, doc=__doc__)
