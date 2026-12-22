#!/usr/bin/env python3
"""Stage 1 of the design flow: workload + precision + board -> mapping.

    python src/design_flow/stage1.py --config my_layer.json --out runs/my_layer

The configuration file holds exactly three entries:

    {"workload":  {"M": 64, "C": 64, "P": 56, "Q": 56, "R": 3, "S": 3},
     "precision": "fp32",
     "board":     "alveo-u55c"}

M output channels, C input channels, P x Q output positions, R x S filter.
The workload may also state N (batch), Pstride/Qstride and Rdilation/Sdilation;
any value other than 1 is refused, because the generator cannot build it yet.

WHAT IT DOES
  1. Describes the hardware to FactorFlow, once per hardware template
     (templates.py: the dataflow designs D/B/A; template_rowsplit.py: rsp80,
     rsn, rsl). Every array configuration a generator can emit for the
     workload, with the resources it needs, becomes one candidate of that
     template's architecture space (<out>/<template>/arch_space.py), and the
     board's routed limits (boards.py) become the space's budget.
  2. Runs FactorFlow through its command line, once:
         python main_cli.py arch_space.py comp.py --threads 1 \\
                --objective latency --json ff_result.json
     FactorFlow drops the candidates over budget and maps every other one.
     One thread makes the result reproducible.
  2b. Chooses by TIME, across templates: every mapped candidate's cycles on the
     card (FactorFlow's latency plus the template's fixed cycles) over the clock
     its template runs at. FactorFlow compares cycles, and templates do not share
     a clock, so the cross-template choice is stage 1's. On a tie the earlier
     candidate wins: measured configurations first, then fewer LUTs, then fewer
     BRAM tiles. The result is set against AutoSA's measured time for the same
     layer when one exists (baselines.py).
  3. Checks that every mapping FactorFlow returned is one the generator builds
     (a violation is a defect of the hardware description, never silently
     repaired) and writes the bundle for stage 2.

OUTPUT (in --out)
  mapping.json        the chosen mapping and every number stage 2 needs
  candidates.json     every configuration: excluded (why), over budget (which
                      resource), or mapped (latency, traffic, loop nest)
  arch_space.py, comp.py   FactorFlow's two inputs, exactly as given to it
  FF_output.txt, ff_result.json   FactorFlow's output, as printed and as JSON
  failure.json        only when the request is refused, naming the reason

EXIT CODES
  0  a mapping was written
  2  refused: the request cannot be built (failure.json says why)
  3  a defect in stage 1: FactorFlow returned a mapping the generator cannot build
  4  FactorFlow failed (its output is in FF_output.txt / FF_stderr.txt)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FF_DIR = os.path.join(os.path.dirname(SRC), "FactorFlow")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from design_flow.baselines import autosa_for              # noqa: E402
from design_flow.boards import BOARDS, get_board          # noqa: E402
from design_flow.templates import CONV_DIMS, TEMPLATES    # noqa: E402
CONFIG_KEYS = {"workload", "precision", "board"}
# Workload entries the generator cannot build at any value but 1.
UNSUPPORTED_AT_NOT_ONE = {
    "N": "batch",
    "Pstride": "stride", "Qstride": "stride",
    "Rdilation": "dilation", "Sdilation": "dilation",
}
# How stage 1 runs FactorFlow. One thread: with several, tied candidates come
# back in thread-completion order and the printed mapping changes run to run.
# Latency: the templates do not model energy.
FF_OPTIONS = ["--threads", "1", "--objective", "latency"]
# Largest error of FactorFlow's latency against the card on the designs the
# template is calibrated on (tests/stage1/design_flow/test_calibration.py).
# Configurations predicted within this margin of the best are reported as
# near-optimal.
MODEL_ERROR = 0.031

EXIT_OK, EXIT_REFUSED, EXIT_DEFECT, EXIT_FF_FAILED = 0, 2, 3, 4


class Refusal(Exception):
    """The request cannot be built; `reason` says why, `detail` shows the evidence."""

    def __init__(self, reason: str, detail=None):
        super().__init__(reason)
        self.reason, self.detail = reason, detail


class FactorFlowFailed(Exception):
    pass


# ------------------------------------------------------------------ inputs
def load_request(cfg: dict, templates=None) -> tuple:
    """Validate the three inputs; return (workload, precision, board, templates):
    every template (or every one named in `templates`) with a generator for the
    precision, in the order stage 1 prefers them on a tie."""
    if not isinstance(cfg, dict):
        raise Refusal("the configuration must be a JSON object")
    extra, missing = set(cfg) - CONFIG_KEYS, CONFIG_KEYS - set(cfg)
    if missing or extra:
        raise Refusal(f"the configuration takes exactly {sorted(CONFIG_KEYS)}",
                      {"missing": sorted(missing), "unknown": sorted(extra)})
    wl = cfg["workload"]
    if not isinstance(wl, dict):
        raise Refusal("workload must be an object such as "
                      '{"M": 64, "C": 64, "P": 56, "Q": 56, "R": 3, "S": 3}')
    unknown = set(wl) - set(CONV_DIMS) - set(UNSUPPORTED_AT_NOT_ONE)
    if unknown:
        raise Refusal(f"unknown workload entries {sorted(unknown)}; a convolution is "
                      f"{list(CONV_DIMS)} plus optional N, Pstride, Qstride, Rdilation, "
                      f"Sdilation")
    absent = [d for d in CONV_DIMS if d not in wl]
    if absent:
        raise Refusal(f"workload is missing {absent}")
    for k, val in wl.items():
        if not isinstance(val, int) or isinstance(val, bool) or val < 1:
            raise Refusal(f"workload {k} must be a positive integer, got {val!r}")
    for k, what in UNSUPPORTED_AT_NOT_ONE.items():
        if wl.get(k, 1) != 1:
            raise Refusal(f"{what} is not supported by any generator: "
                          f"{k} = {wl[k]}; only 1 can be built")
    try:
        board = get_board(cfg["board"])
    except KeyError:
        raise Refusal(f"unknown board {cfg['board']!r}", {"known": sorted(BOARDS)})
    names = list(templates) if templates else list(TEMPLATES)
    unknown_t = [n for n in names if n not in TEMPLATES]
    if unknown_t:
        raise Refusal(f"unknown template(s) {unknown_t}", {"known": sorted(TEMPLATES)})
    chosen = [TEMPLATES[n] for n in names if cfg["precision"] in TEMPLATES[n].variants]
    if not chosen:
        raise Refusal(f"precision {cfg['precision']!r} has no generator in "
                      f"{names}", {n: sorted(TEMPLATES[n].variants) for n in names})
    workload = {d: wl[d] for d in CONV_DIMS}
    return workload, cfg["precision"], board, chosen


# ------------------------------------------------------------------ FactorFlow's inputs
def ordered_configs(template, workload, precision, board, only=None) -> tuple:
    """The legal configurations in preference order, and the exclusions."""
    configs, excluded = template.legal_configs(workload, precision, board)
    if only:
        configs = [c for c in configs if c.key == only]
        if not configs:
            raise Refusal(f"--only {only}: no legal configuration has that key")
    if not configs:
        raise Refusal("the template cannot emit any configuration for this workload",
                      {"excluded": excluded})

    def preference(c):
        need = template.resources(c, workload, board)["need"]
        return (len(c.extrapolations), need["lut"], need["bram"], c.key)
    return sorted(configs, key=preference), excluded


SPACE_PY = '''"""FactorFlow's input, written by stage 1 of the design flow: an architecture space.

Every candidate is one array configuration of the {template!r} generator for
this workload. FactorFlow drops those whose `resources` exceed `resource_budget`,
maps the others and keeps the best; on a tie the earlier candidate wins, so the
order below is stage 1's preference (measured costs first, then fewer LUTs,
then fewer BRAM tiles).

Rerun by hand, from the FactorFlow directory of the MDP repository:
    python main_cli.py <this folder>/arch_space.py <this folder>/comp.py {options}
"""
import os
import sys

# The hardware description lives in the MDP repository's src/, next to FactorFlow.
import arch as _factorflow
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(_factorflow.__file__))), "src"))
del _factorflow

from design_flow.boards import get_board
from design_flow.templates import TEMPLATES

board = get_board({board!r})
template = TEMPLATES[{template!r}]
workload = {workload!r}

CANDIDATES = [
{candidates}
]

arch_space = [template.candidate(template.make_config(**c), workload, board)
              for c in CANDIDATES]
resource_budget = {budget}
'''

COMP_PY = '''"""The workload, as FactorFlow's computation file (written by stage 1)."""
from computations import Shape, conv_coupling_with_stride_and_batches

coupling = conv_coupling_with_stride_and_batches
comp = Shape(**{shape!r})
'''



def budget_for(template, board, workload, mode: str = "routed") -> dict:
    """The space's resource budget. "routed": the largest design that has routed on the
    board (feasibility). "autosa": additionally no more of any resource than AutoSA's
    accelerator for this layer uses (to beat it on resources, not only on time)."""
    b = dict(template.budget(board))
    if mode == "autosa":
        base = autosa_for(workload)
        if base is None:
            raise Refusal("--budget autosa: no AutoSA baseline is measured for this layer")
        b = {k: min(v, base[k]) for k, v in b.items()}
    elif mode != "routed":
        raise Refusal(f"unknown budget {mode!r}: routed or autosa")
    return b


def write_inputs(out_dir, workload, board, template, configs, budget=None) -> tuple:
    space = os.path.join(out_dir, "arch_space.py")
    comp = os.path.join(out_dir, "comp.py")
    rows = ",\n".join("    " + repr({k: getattr(c, k) for k in template.config_fields})
                      for c in configs)
    _write(out_dir, "arch_space.py", SPACE_PY.format(
        template=template.name, options=" ".join(FF_OPTIONS), board=board.name,
        workload=workload, candidates=rows,
        budget="template.budget(board)" if budget is None else repr(budget)))
    shape = {**workload, "N": 1, "Pstride": 1, "Qstride": 1, "Rdilation": 1,
             "Sdilation": 1}
    _write(out_dir, "comp.py", COMP_PY.format(shape=shape))
    return space, comp


def run_factorflow(out_dir, space, comp) -> dict:
    """FactorFlow's command line on the space; returns its JSON result."""
    result = os.path.join(out_dir, "ff_result.json")
    if os.path.exists(result):
        os.remove(result)
    cmd = [sys.executable, "main_cli.py", space, comp, *FF_OPTIONS, "--json", result]
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}   # keep the bundle clean
    r = subprocess.run(cmd, cwd=FF_DIR, capture_output=True, text=True, env=env)
    _write(out_dir, "FF_output.txt", r.stdout)
    if r.stderr:
        _write(out_dir, "FF_stderr.txt", r.stderr)
    if r.returncode != 0 or not os.path.exists(result):
        raise FactorFlowFailed(f"exit {r.returncode}: {(r.stderr or r.stdout)[-1500:]}")
    with open(result) as f:
        ff = json.load(f)
    ff["command"] = {"argv": cmd, "cwd": FF_DIR}
    return ff


# ------------------------------------------------------------------ FactorFlow's output
def template_of(c):
    """The template a configuration belongs to."""
    return next(t for t in TEMPLATES.values() if isinstance(c, t.config_class))


def check_structure(f: dict, c, workload: dict) -> list:
    """What the configuration's generator needs from a mapping; returns the violations."""
    return template_of(c).check_structure(f, c, workload)


def factors_of(record: dict) -> dict:
    """{level: {dim: factor}} from FactorFlow's JSON, loops in order, outermost first."""
    return {lv["name"]: dict(lv.get("factors", {})) for lv in record["levels"]}


def collect(ff: dict, configs, workload, board, template) -> dict:
    """Every candidate of one template's space: status, and for the mapped ones the
    cycles on the card and the time at the template's clock."""
    by_name = {template.name_of(c): c for c in configs}
    candidates, defects = [], []
    for rec in ff["candidates"]:
        c = by_name[rec["name"]]
        entry = {"template": template.name, "key": c.key, **c.as_dict(),
                 "status": rec["status"], "resources": rec.get("resources")}
        if rec["status"] == "over budget":
            entry["over"] = rec["over"]
        elif rec["status"] == "mapped":
            f = factors_of(rec)
            dram = rec["levels"][0]
            fixed = template.fixed_cycles(c, workload, board)
            card = rec["latency"] + fixed
            clock = template.clock_mhz(c)
            entry.update(latency_cycles=round(rec["latency"]), fixed_cycles=round(fixed),
                         card_cycles=round(card), clock_mhz=clock,
                         time_ms=round(card / clock / 1e3, 4), factors=f,
                         traffic_words={"in_reads": dram["reads"]["in"],
                                        "w_reads": dram["reads"]["w"],
                                        "out_writes": dram["writes"]["out"]})
            bad = template.check_structure(f, c, workload)
            if bad:
                entry.update(status="DEFECT", violations=bad)
                defects.append(entry)
        candidates.append(entry)
    chosen = by_name[ff["chosen"]].key if ff["chosen"] is not None else None
    return {"candidates": candidates, "defects": defects, "chosen": chosen}


def summarise(mapped: list) -> dict:
    """The fastest candidate on the card across templates, its ties and its
    near-optimal alternatives. `mapped` is in stage 1's preference order."""
    best = min(mapped, key=lambda e: e["time_ms"])          # first of equals wins
    t = best["time_ms"]
    others = [e for e in mapped if e is not best]
    ties = [e["key"] for e in others if e["time_ms"] == t]
    near = [e["key"] for e in sorted(others, key=lambda e: e["time_ms"])
            if e["key"] not in ties and e["time_ms"] <= t * (1 + MODEL_ERROR)]
    per_template = {}
    for e in mapped:
        cur = per_template.get(e["template"])
        if cur is None or e["time_ms"] < cur["time_ms"]:
            per_template[e["template"]] = e
    return {"best": best, "ties": ties, "near": near,
            "per_template": {k: {"key": e["key"], "card_cycles": e["card_cycles"],
                                 "clock_mhz": e["clock_mhz"], "time_ms": e["time_ms"]}
                             for k, e in per_template.items()}}


def mapping_record(workload, precision, board, template, configs, ff, summary,
                   budget=None) -> dict:
    best = summary["best"]
    c = next(c for c in configs if c.key == best["key"])
    rec = next(r for r in ff["candidates"] if r["name"] == template.name_of(c))
    v = template.variants[precision]
    crs = workload["C"] * workload["R"] * workload["S"]
    n_pos = workload["P"] * workload["Q"]
    d = template.describe(c, workload)
    dram = rec["levels"][0]
    paths = {k: round(t) for k, t in dram.get("read_channel_cycles", {}).items()}
    if dram["write_bandwidth"] < 1e8:
        paths["writes"] = round(dram["writes"]["out"] / dram["write_bandwidth"])
    paths["compute"] = round(template.stream_cycles(c, workload))
    f = best["factors"]
    base = autosa_for(workload)
    baseline = None
    if base:
        baseline = {**base, "predicted_ms": best["time_ms"],
                    "speedup": round(base["time_ms"] / best["time_ms"], 3),
                    "beats_autosa_time": best["time_ms"] < base["time_ms"]}
    return {
        "inputs": {"workload": workload, "precision": precision, "board": board.name},
        "template": template.name,
        "generator": getattr(v, "generator", v),
        "workload": {**workload, "N": 1},
        "scales": {"Pstride": 1, "Qstride": 1, "Rdilation": 1, "Sdilation": 1},
        "input_extent": {"H": workload["P"] + workload["R"] - 1,
                         "W": workload["Q"] + workload["S"] - 1},
        **{k: d[k] for k in ("rows", "cols", "pes", "n_pos", "n_mb", "n_chunk", "n_pass")},
        "macs": workload["M"] * crs * n_pos,
        "config": c.as_dict(),
        "levels": f,
        "level_order": [lv["name"] for lv in rec["levels"]],
        # The loops that iterate, outermost first (factors of 1 are not loops).
        "loop_order": {name: list(dims) for name, dims in f.items() if dims},
        "interface": d["interface"],
        "precision": precision,
        "predicted": {
            "latency_cycles": best["latency_cycles"],
            "fixed_cycles": best["fixed_cycles"],
            "card_cycles": best["card_cycles"],
            "clock_mhz": best["clock_mhz"],
            "time_ms": best["time_ms"],
            "what": "cycles on the card: FactorFlow's latency on this architecture "
                    "(memory latency included) plus the template's fixed cycles; time at "
                    "the clock the template's builds run at",
            "traffic_words": best["traffic_words"],
            "cycles_by_path": paths,
            "binding": max(paths, key=paths.get),
            "model_error": f"within {MODEL_ERROR:.1%} on the dataflow calibration designs; "
                           f"see the template's provenance for its own",
        },
        "baseline": baseline,
        "per_template_best": summary["per_template"],
        "resources": {"need": best["resources"],
                      "limit": budget if budget is not None else template.budget(board)},
        "extrapolations": list(c.extrapolations),
        "provisional": bool(getattr(v, "provisional", False) or c.extrapolations),
        "ties": summary["ties"],
        "near_optimal": summary["near"],
        "factorflow": {"command": ff["command"], "revision": factorflow_revision(),
                       "settings": ff.get("settings")},
        "provenance": {"template": getattr(v, "provenance", getattr(template, "provenance", {})),
                       "board": board.provenance},
    }


# ------------------------------------------------------------------ helpers
def factorflow_revision() -> dict:
    def git(*a):
        r = subprocess.run(["git", "-C", FF_DIR, *a], capture_output=True, text=True)
        return r.stdout if r.returncode == 0 else ""
    diff = git("diff", "HEAD")
    return {"commit": git("rev-parse", "HEAD").strip() or None,
            "dirty": bool(diff.strip()),
            "diff_sha256": hashlib.sha256(diff.encode()).hexdigest() if diff else None}


def _write(out_dir: str, name: str, obj) -> None:
    with open(os.path.join(out_dir, name), "w") as f:
        if isinstance(obj, str):
            f.write(obj)
        else:
            json.dump(obj, f, indent=2)
            f.write("\n")


# ------------------------------------------------------------------ the stage
FF_FILES = ("arch_space.py", "comp.py", "FF_output.txt", "FF_stderr.txt", "ff_result.json")


def run(cfg: dict, out_dir: str, only: str = None, config_path: str = None,
        templates=None, budget: str = "routed") -> int:
    out_dir = os.path.abspath(out_dir)
    os.makedirs(out_dir, exist_ok=True)
    # Record the inputs, unless the configuration file IS that record.
    if not (config_path and os.path.abspath(config_path) == os.path.join(out_dir, "config.json")):
        _write(out_dir, "config.json", cfg)
    for stale in ("failure.json", "mapping.json") + FF_FILES:
        if os.path.exists(os.path.join(out_dir, stale)):
            os.remove(os.path.join(out_dir, stale))
    try:
        workload, precision, board, tmpls = load_request(cfg, templates)
        spaces, refused, excluded_all, cands, defects = [], {}, {}, [], []
        for template in tmpls:
            try:
                configs, excluded = ordered_configs(template, workload, precision, board, only)
            except Refusal as r:
                refused[template.name] = {"refused": r.reason, "detail": r.detail}
                continue
            tdir = os.path.join(out_dir, template.name)
            os.makedirs(tdir, exist_ok=True)
            bud = None if budget == "routed" else budget_for(template, board, workload, budget)
            space, comp = write_inputs(tdir, workload, board, template, configs, bud)
            ff = run_factorflow(tdir, space, comp)
            col = collect(ff, configs, workload, board, template)
            spaces.append((template, configs, ff, bud))
            excluded_all[template.name] = excluded
            cands += col["candidates"]
            defects += col["defects"]
        if not spaces:
            raise Refusal("no template can emit a configuration for this workload", refused)
        _write(out_dir, "candidates.json", {"excluded": excluded_all, "refused": refused,
                                            "candidates": cands, "defects": defects})
        if defects:
            raise RuntimeError(f"FactorFlow returned {len(defects)} mapping(s) the "
                               f"generator cannot build, e.g. {defects[0]['template']} "
                               f"{defects[0]['key']}: {defects[0]['violations']}")
        mapped = [e for e in cands if e["status"] == "mapped"]
        if not mapped:
            raise Refusal(f"no configuration fits {board.name}",
                          {"over": {f"{e['template']} {e['key']}": e.get("over")
                                    for e in cands}})
        summary = summarise(mapped)
    except Refusal as r:
        _write(out_dir, "failure.json", {"refused": r.reason, "detail": r.detail})
        print(f"REFUSED: {r.reason}")
        if r.detail:
            print("         " + json.dumps(r.detail)[:600])
        return EXIT_REFUSED
    except RuntimeError as e:
        _write(out_dir, "failure.json", {"defect": str(e)})
        print(f"DEFECT: {e}")
        return EXIT_DEFECT
    except FactorFlowFailed as e:
        _write(out_dir, "failure.json", {"factorflow_failed": str(e)})
        print(f"FACTORFLOW FAILED: {e}")
        return EXIT_FF_FAILED

    best = summary["best"]
    template, configs, ff, bud = next(s for s in spaces if s[0].name == best["template"])
    # The chosen template's FactorFlow inputs and outputs, also at the top of the
    # bundle: "rerun by hand" uses these.
    tdir = os.path.join(out_dir, template.name)
    for name in FF_FILES:
        if os.path.exists(os.path.join(tdir, name)):
            with open(os.path.join(tdir, name)) as src:
                _write(out_dir, name, src.read())
    rec = mapping_record(workload, precision, board, template, configs, ff, summary, bud)
    _write(out_dir, "mapping.json", rec)
    p, r = rec["predicted"], rec["resources"]["need"]
    print(f"template    {template.name} ({rec['generator']})")
    print(f"array       {rec['pes']} MACs: {best['key']} ({precision})")
    print(f"passes      {rec['n_pass']} = {rec['n_mb']} output-channel groups x "
          f"{rec['n_chunk']} reduction chunks, {rec['n_pos']} positions each")
    print(f"predicted   {p['card_cycles']:,} cycles on the card at {p['clock_mhz']:g} MHz = "
          f"{p['time_ms']:.3f} ms, bound by {p['binding']} ("
          + ", ".join(f"{k} {v:,}" for k, v in p["cycles_by_path"].items()) + ")")
    for name, e in summary["per_template"].items():
        print(f"  {name:16s} best {e['key']}: {e['card_cycles']:,} cycles at "
              f"{e['clock_mhz']:g} MHz = {e['time_ms']:.3f} ms")
    for name, why in refused.items():
        print(f"  {name:16s} refused: {why['refused']}")
    b = rec["baseline"]
    if b:
        verdict = "BEATS" if b["beats_autosa_time"] else "does NOT beat"
        print(f"vs {b['name']}  {b['time_ms']:.3f} ms measured: predicted {verdict} it "
              f"({b['speedup']:.3f}x)")
    lim = rec["resources"]["limit"]
    print(f"resources   LUT {r['lut']:,}  DSP {r['dsp']:,}  BRAM {r['bram']:,} "
          f"(budget {budget}: {lim['lut']:,} / {lim['dsp']:,} / {lim['bram']:,})")
    print(f"searched    {len(mapped)} mapped of {len(cands)} configurations"
          + (f"; tied with {summary['ties']}" if summary["ties"] else ""))
    if summary["near"]:
        print(f"near        within {MODEL_ERROR:.1%}: {summary['near'][:6]}")
    if rec["extrapolations"]:
        print("CAUTION     " + "\n            ".join(rec["extrapolations"]))
    print(f"written to  {out_dir}")
    return EXIT_OK


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", required=True, help="JSON file: workload, precision, board")
    ap.add_argument("--out", required=True, help="directory for the mapping bundle")
    ap.add_argument("--only", help="give FactorFlow one configuration only, e.g. 16x32/line16")
    ap.add_argument("--template", action="append",
                    help=f"restrict to this template (repeatable): {sorted(TEMPLATES)}")
    ap.add_argument("--budget", default="routed", choices=["routed", "autosa"],
                    help="routed: what has routed on the board (default); autosa: also no more "
                         "LUT/DSP/BRAM than AutoSA's accelerator for this layer")
    a = ap.parse_args(argv)
    with open(a.config) as fh:
        cfg = json.load(fh)
    return run(cfg, a.out, a.only, a.config, a.template, a.budget)


if __name__ == "__main__":
    sys.exit(main())
