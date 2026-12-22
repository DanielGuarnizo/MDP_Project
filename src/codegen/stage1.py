"""Stage 1: any Conv workload -> a mapping that is feasible on the real device.

This is `./mdp map` from the specification, with its four functions:

  F1 validate   the request, and record it
  F2 candidates enumerate legal meshes, keep the feasible ones, rank them
  F3 search     run FactorFlow on the chosen candidate, recording the command
  F4 intake     parse the tagged block, validate, check the family rule, and
                check that the generator can build what came back

EXIT CODES (the specification BUN-6)
  0  a mapping bundle was written
  2  REFUSAL: the request cannot be built. Two kinds, and the distinction is
     the point of this stage:
       (a) it cannot exist on the device -- no legal mesh fits the budget, or
           the precision has no measured per-PE cost;
       (b) it can exist and FactorFlow mapped it, but THIS GENERATOR cannot
           build that mapping yet -- stride, dilation, batch, or a tiled output.
     Either way `failure.json` names the violated predicate. A feature the
     generator has not implemented is never silently substituted: building a
     strided layer as if stride were 1 would have produced a quietly wrong
     result, because the kernel reads whatever buffer the host hands it.
  3  a defect in the stage itself
  4  FactorFlow failed
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time

from .ff_arch_build import (build_arch, write_arch_file, banner, parse_workload,
                            from_config, max_pes, legal_meshes, PRECISION_BITS)
# The canonical dimension set lives with the parser, and includes the batch N.
# `ff_arch_build.DIMS` is deliberately the six CONV dims it needs to size a
# mesh; using it here rejected `N` and every stride key, so stride, dilation and
# batch were refused as "unknown workload dimension" rather than mapped. One
# definition for what a workload may contain.
from .ff_mapping import parse, MappingError, SCALE_KEYS, DIMS
from .mapping_check import (compare_geometry, expected_geometry,
                            unbuildable_features)
from .feasibility import check, extrapolation_note, PE_COST
from . import plan

REPO = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                    "..", ".."))
FF_DIR = os.path.join(REPO, "FactorFlow")


class Refusal(Exception):
    """The request cannot be satisfied. `predicate` names what failed."""

    def __init__(self, predicate: str, message: str, detail: dict = None):
        super().__init__(message)
        self.predicate, self.message, self.detail = predicate, message, detail or {}


def _write(out_dir: str, name: str, obj) -> None:
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, name), "w") as f:
        json.dump(obj, f, indent=2, default=str)


# ── F1 ─────────────────────────────────────────────────────────────────────

def validate_request(workload: dict, precision: str,
                     allow_unmeasured: bool = False) -> dict:
    missing = [d for d in ("M", "C", "P", "Q", "R", "S") if d not in workload]
    if missing:
        raise Refusal("S1.P1", f"workload is missing {missing}")
    for d, v in workload.items():
        if d not in DIMS and d not in SCALE_KEYS:
            raise Refusal("S1.P1", f"unknown workload dimension {d!r}; "
                                   f"known {list(DIMS)} and {list(SCALE_KEYS)}")
        if int(v) < 1:
            raise Refusal("S1.P1", f"{d} = {v} is not a positive extent")
    if precision not in PRECISION_BITS:
        raise Refusal("S1.P3", f"unknown precision {precision!r}; "
                               f"known {sorted(PRECISION_BITS)}")
    if not PE_COST[precision][2] and not allow_unmeasured:
        raise Refusal(
            "S1.P3",
            f"{precision} per-PE cost is INFERRED from the DSP48E2 width, not "
            f"synthesised. Measure one PE at this precision, or pass "
            f"--allow-unmeasured and treat the result as provisional.")
    return {"workload": dict(workload), "precision": precision,
            "allow_unmeasured": bool(allow_unmeasured)}


# ── F2 ─────────────────────────────────────────────────────────────────────

def derive_candidates(workload: dict, precision: str,
                      allow_unmeasured: bool = False, top: int = 4) -> dict:
    """Legal, feasible meshes ranked by the MEASURED board model.

    Ranks on the board model rather than on FactorFlow's Wart, because Wart's
    latency term cannot see the costs that dominate here: with the BRAM level
    declared FF predicts 662,006 cycles where the board measures 721,962, and
    the ranking between mesh SHAPES rests on terms measured at 12 rows only.
    `plan.rank` already encodes that caveat and protects the measured shape
    behind MODEL_OOS_ERROR.
    """
    budget = max_pes(precision, allow_unmeasured=allow_unmeasured)
    if not legal_meshes(workload, budget):
        crs = workload["C"] * workload["R"] * workload["S"]
        raise Refusal(
            "S1.Q6",
            f"no legal mesh fits a budget of {budget} {precision} PEs: rows must "
            f"divide Crs={crs} and cols must divide M={workload['M']}",
            {"budget": budget, "crs": crs, "M": workload["M"]})
    feasible, refused = plan.rank(workload, precision, allow_unmeasured, top=top)
    if not feasible:
        raise Refusal("S1.Q6", f"every legal mesh is infeasible on this device",
                      {"budget": budget,
                       "closest": [{"mesh": [r["rows"], r["cols"]],
                                    "binding": r["verdict"].worst,
                                    "over": round(r["verdict"].factor, 2)}
                                   for r in refused[:3]]})
    # ONE choice rule, shared with `plan.report`. Taking `feasible[0]` here --
    # the raw model ranking -- bypassed the rule that protects the measured
    # shape, because it used to live inside the report's string formatting.
    chosen, why, provisional = plan.choose(feasible)
    out = []
    for p in feasible:
        v = p.pop("verdict")
        out.append({**p, "feasible": True, "binding_resource": v.worst,
                    "need": {k: round(x) for k, x in v.need.items()},
                    "extrapolated": bool(extrapolation_note(p["pes"]))})
    return {"budget": budget, "candidates": out,
            "chosen": {"rows": chosen["rows"], "cols": chosen["cols"]},
            "why": why,
            "provisional": provisional,
            "ranked_by": "board model (src/codegen/plan.py), NOT FactorFlow's Wart",
            "model_caveat": ("every board coefficient was measured at rows=12, "
                             "cols=16; the rows and cols terms are extrapolations "
                             "until the E4 rows sweep is done")}


# ── F3 ─────────────────────────────────────────────────────────────────────

_COMP_TEMPLATE = '''"""AUTO-GENERATED by src/codegen/stage1.py -- do not hand-edit."""
import sys
sys.path.insert(0, {ff!r})
from computations import Shape, conv_coupling_with_stride_and_batches

coupling = conv_coupling_with_stride_and_batches
comp = Shape(**{shape!r})
'''


def write_comp_file(path: str, workload: dict) -> dict:
    """A FactorFlow computation file, rather than positional CLI arguments.

    TWO REASONS, both found by the E5 sweep.

    1. FACTORFLOW'S CLI CANNOT EXPRESS A BATCH. Its argument forms are 3 numbers
       (GEMM), 6 (conv) and 10 (conv with strides and dilations) -- there is no
       N. Batched convolutions exist only as named Shapes in
       `benchmark_convs_batched`. So a batched workload passed positionally came
       back with N allocated nowhere, and stage 1 refused it with
       "N: factors multiply to 1, workload says 4". The coupling supports N
       perfectly well; only the CLI does not.

    2. THE POSITIONAL ORDER IS A TRAP. FactorFlow's conv form is `M P Q C R S`
       while our workload convention is `M,C,P,Q,R,S`. The deleted
       `gen_ff_arch.from_config` got this wrong and computed `Crs = 504` instead
       of 576 for ex12 -- a mesh derived for a workload that does not exist.
       A file passes named fields and cannot be transposed.

    `main_cli.py` accepts a `.py` computation file and reads its `comp` and
    `coupling` attributes (verified at main_cli.py:192-201).
    """
    shape = {d: int(workload[d]) for d in ("N", "M", "C", "P", "Q", "R", "S")
             if d in workload}
    shape.setdefault("N", 1)
    for k in SCALE_KEYS:
        shape[k] = int(workload.get(k, 1))
    with open(path, "w") as f:
        f.write(_COMP_TEMPLATE.format(ff=FF_DIR, shape=shape))
    return shape


def run_factorflow(arch_file: str, workload: dict, out_dir: str,
                   timeout: int = 3600) -> dict:
    """Start FactorFlow on one candidate and record exactly how."""
    comp_file = os.path.join(out_dir, "comp.py")
    shape = write_comp_file(comp_file, workload)
    cmd = [sys.executable, "main_cli.py", arch_file, comp_file]
    t0 = time.time()
    r = subprocess.run(cmd, cwd=FF_DIR, capture_output=True, text=True,
                       timeout=timeout)
    elapsed = time.time() - t0
    with open(os.path.join(out_dir, "FF_output.txt"), "w") as f:
        f.write(r.stdout)
    if r.stderr:
        with open(os.path.join(out_dir, "FF_stderr.txt"), "w") as f:
            f.write(r.stderr)
    ff_commit, dirty, ff_diff_sha = _git_describe(FF_DIR)
    record = {
        "command": cmd, "cwd": FF_DIR, "returncode": r.returncode,
        "computation": shape,
        "seconds": round(elapsed, 3),
        "factorflow_commit": ff_commit, "factorflow_dirty": dirty,
        # S1.P5: a dirty tree is only reproducible if the diff is identified.
        "factorflow_diff_sha256": ff_diff_sha,
        # FactorFlow's search is MULTITHREADED (Settings.THREADS_COUNT = 8) and
        # its printed mapping is NOT reproducible run to run: five runs on one
        # architecture returned three different DRAM/BRAM splits of the
        # reduction. The mesh, both spatial assignments, all three DRAM traffic
        # totals and the predicted latency were identical every time. So this
        # bundle is reproducible in the quantities the build depends on, and not
        # in the printed block.
        "deterministic": False,
        "nondeterminism_note": ("multithreaded search; the temporal split between "
                                "DRAM and BRAM varies and is cost-neutral"),
    }
    _write(out_dir, "ff_run.json", record)
    if r.returncode != 0:
        raise SystemExit(f"[4] FactorFlow failed:\n{r.stdout[-3000:]}\n{r.stderr[-2000:]}")
    return record


def _git_describe(path: str) -> tuple:
    """(commit, dirty, diff_sha256) for S1.P5.

    the specification S1.P5 asks for the commit AND, when the tree is not clean,
    "the hash of its diff is recorded and the bundle is marked dirty". Recording
    only the boolean left a dirty bundle unreproducible -- and FactorFlow's tree
    is PERMANENTLY dirty here (it carries our `Wart` hook, `resource_model.py`
    and the settings flag), so `dirty: true` on its own conveyed nothing. The
    diff hash makes two bundles comparable: same commit and same diff hash means
    the same FactorFlow, whatever its tree state.
    """
    def g(*a):
        return subprocess.run(["git", "-C", path, *a], capture_output=True,
                              text=True).stdout
    commit = g("rev-parse", "HEAD").strip()
    status = g("status", "--porcelain", "--ignore-submodules=all").strip()
    diff = g("diff", "HEAD", "--ignore-submodules=all")
    sha = hashlib.sha256(diff.encode()).hexdigest()[:16] if status else None
    return commit, bool(status), sha


# ── F4 ─────────────────────────────────────────────────────────────────────

def intake(ff_output: str, workload: dict, rows: int, cols: int,
           precision: str = "fp32", declared_levels: list = None) -> tuple:
    """Parse, validate, and check that the generator can build the result."""
    try:
        m = parse(ff_output, workload)
    except MappingError as e:
        raise Refusal("S1.Q1", f"FactorFlow's output could not be read: {e}")

    # S1.Q4: only levels declared by the architecture may appear.
    #
    # This was missing, and it is the same class of defect as the one that cost
    # the most: `ff_mapping`'s level whitelist did not contain
    # `BRAM`, so a level the architecture DID declare could not be read at all.
    # The mirror case -- FactorFlow emitting a level the architecture does not
    # declare -- had nothing watching it, and would have produced a mapping
    # describing memory the device does not have. That is exactly the #68/#69
    # fictional-BRAM failure, which cost two bitstreams.
    #
    # Compared both ways on purpose: a MISSING declared level is also a
    # refusal, because the architecture builder put it there for a reason and a
    # mapping that ignores it is not the mapping that was asked for.
    if declared_levels is not None:
        got = [l for l in m.order]
        extra = [l for l in got if l not in declared_levels]
        missing = [l for l in declared_levels if l not in got]
        if extra or missing:
            raise Refusal(
                "S1.Q4",
                "the mapping's levels do not match the architecture's",
                {"declared": list(declared_levels), "parsed": got,
                 "undeclared_levels_in_mapping": extra,
                 "declared_levels_absent_from_mapping": missing,
                 "why": ("a level the architecture does not declare is memory "
                         "the device does not have (#68/#69 cost two bitstreams "
                         "to a fictional BRAM level); a declared level missing "
                         "from the mapping means the search ignored hardware it "
                         "was told about")})

    problems = m.validate()
    if problems:
        raise Refusal("S1.Q1", "the mapping is not self-consistent",
                      {"problems": problems})

    # Distinguish UNDER-FILL from DISAGREEMENT, because they have opposite
    # causes and opposite remedies.
    #
    # MEASURED 2026-10-16: FactorFlow UNDER-FILLS a fanout that carries several
    # dimensions. Asked for a 72-row mesh on ex12 at the int8 budget, with
    # `SARows dims=['S','C','R']`, it allocated `C:4, R:3` = 12 rows -- 16.7% of
    # the mesh -- although `S:3 x R:3 x C:8 = 72` is available and legal. Its own
    # `spatialUtilization` reported 0.1667, and `Wart` multiplies by that, so FF
    # penalised itself 6x and still did not fill. Setting
    # `ONLY_MAXIMIZE_ONE_FANOUT_DIM = False` changes nothing (both 12/72).
    #
    # This is invisible at the shipped 12-row mesh, which FF fills exactly
    # (S:3 x C:4 = 12), so it only appears once the budget grows -- i.e. at a
    # narrower precision. We refuse rather than quietly shrinking the design to
    # what FF filled: the specification says the pipeline re-derives an
    # architecture it can realise or refuses, and NEVER substitutes silently.
    fill = (m.rows * m.cols) / float(rows * cols)
    if (m.rows, m.cols) != (rows, cols) and m.rows <= rows and m.cols <= cols:
        raise Refusal(
            "S1.Q5",
            f"FactorFlow UNDER-FILLED the derived mesh: it mapped "
            f"{m.rows}x{m.cols} = {m.pes} PEs into a {rows}x{cols} = {rows*cols} "
            f"mesh, {fill*100:.1f}% utilisation",
            {"derived_mesh": [rows, cols], "filled_mesh": [m.rows, m.cols],
             "spatial_utilisation": round(fill, 4),
             "remedy": (f"re-run with --rows {m.rows} --cols {m.cols} to build what "
                        f"FactorFlow can fill, or constrain the architecture's fanout "
                        f"dims so the search space matches the mesh"),
             "note": ("FactorFlow's fanout maximisation does not fill a level "
                      "carrying three dimensions; ONLY_MAXIMIZE_ONE_FANOUT_DIM "
                      "makes no difference")})

    geom = compare_geometry(m, rows, cols)
    if geom:
        raise Refusal("S1.Q3", "the mapping does not fit the mesh that was "
                               "derived for it", {"problems": geom})

    v = check(rows, cols, n_pos=m.workload["P"] * m.workload["Q"], _suggest=False)
    if not v.feasible:
        raise Refusal("S1.Q2", f"the chosen mapping is infeasible: "
                               f"{v.worst} {v.factor:.2f}x over")

    cannot = unbuildable_features(m, precision)
    h, w = m.input_extent()
    mapping = {
        "workload": m.workload,
        "scales": {k: m.scale(k) for k in SCALE_KEYS},
        "coupling": m.coupling,
        "levels": m.levels,
        "level_order": m.order,
        "loop_order": {lvl: m.loop_order(lvl) for lvl in m.order},
        "rows": m.rows, "cols": m.cols, "pes": m.pes,
        "mac_floor": m.temporal_iterations(),
        "macs": m.macs(),
        "input_extent": {"H": h, "W": w},
        "n_chunk": m.workload["C"] * m.workload["R"] * m.workload["S"] // m.rows,
        "n_mb": m.workload["M"] // m.cols,
        "geometry": expected_geometry(m),
        "precision": precision,
        "rtl_buildable": not cannot,
        "unbuildable_features": cannot,
    }
    return m, mapping


# ── the stage ──────────────────────────────────────────────────────────────

def run(workload: dict, precision: str = "fp32", out_dir: str = "runs/stage1",
        allow_unmeasured: bool = False, rows: int = None, cols: int = None,
        top: int = 4, timeout: int = 3600,
        drain_accumulator: bool = True) -> dict:
    os.makedirs(out_dir, exist_ok=True)
    spec = validate_request(workload, precision, allow_unmeasured)
    _write(out_dir, "spec.json", spec)

    cands = derive_candidates(workload, precision, allow_unmeasured, top)
    if rows is None or cols is None:
        rows, cols = cands["chosen"]["rows"], cands["chosen"]["cols"]
    else:
        # An explicit mesh overrides the ranking, so the recorded rationale must
        # describe the mesh actually used, not the one the model preferred
        # (the specification S1.F2: an override and its reason are recorded).
        cands["override"] = {"rows": rows, "cols": cols}
        cands["chosen"] = {"rows": rows, "cols": cols}
        cands["why"] = (f"mesh {rows}x{cols} was given explicitly, overriding the "
                        f"model's choice of {cands['candidates'][0]['rows']}x"
                        f"{cands['candidates'][0]['cols']}")
        cands["provisional"] = (rows, cols) != plan.BOARD_MODEL_MESH
    _write(out_dir, "candidates.json", cands)

    # THE ARCHITECTURE MUST DESCRIBE THE PATH BEING BUILT. The structural
    # accelerator's drain holds partial sums in BRAM; Bambu has no drain and
    # keeps each PE's accumulator in registers. Declaring the wrong one does not
    # merely mis-price the design -- it makes FactorFlow choose a loop order the
    # target cannot build. See build_arch's `drain_accumulator`.
    arch, meta = build_arch(workload, precision=precision, rows=rows, cols=cols,
                            allow_unmeasured=allow_unmeasured,
                            drain_accumulator=drain_accumulator)
    meta["drain_accumulator"] = drain_accumulator
    meta["target"] = "structural" if drain_accumulator else "bambu"
    arch_file = os.path.join(out_dir, "arch.py")
    write_arch_file(arch_file, workload, meta, precision, rows, cols,
                    allow_unmeasured, drain_accumulator=drain_accumulator)
    _write(out_dir, "arch_meta.json", meta)

    run_factorflow(arch_file, workload, out_dir, timeout)
    with open(os.path.join(out_dir, "FF_output.txt")) as f:
        text = f.read()

    m, mapping = intake(text, workload, rows, cols, precision,
                        declared_levels=[l.name for l in arch])
    mapping["arch_meta"] = meta
    mapping["provisional"] = bool(cands.get("provisional"))
    mapping["mesh_choice_why"] = cands.get("why", "")
    _write(out_dir, "mapping.json", mapping)
    return mapping


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--workload", help="M,C,P,Q,R,S")
    src.add_argument("--config", help="a run config.json")
    ap.add_argument("--precision", default=None, choices=sorted(PRECISION_BITS))
    ap.add_argument("--out", default="runs/stage1")
    ap.add_argument("--rows", type=int, default=None)
    ap.add_argument("--cols", type=int, default=None)
    ap.add_argument("--top", type=int, default=4)
    ap.add_argument("--timeout", type=int, default=3600)
    ap.add_argument("--allow-unmeasured", action="store_true")
    ap.add_argument("--target", default="structural",
                    choices=("structural", "bambu"),
                    help="which hardware the architecture describes. "
                         "'structural' has a drain holding partial sums in "
                         "BRAM; 'bambu' has none and keeps each PE's "
                         "accumulator in registers. The two yield DIFFERENT "
                         "mappings for the same workload, and that is correct.")
    ap.add_argument("--Pstride", type=int, default=1)
    ap.add_argument("--Qstride", type=int, default=1)
    ap.add_argument("--Rdilation", type=int, default=1)
    ap.add_argument("--Sdilation", type=int, default=1)
    ap.add_argument("--N", type=int, default=1, help="batch")
    a = ap.parse_args(argv)

    # A config may pin the target and the mesh; an explicit flag still wins, so
    # one config can be swept without editing it.
    target = a.target
    rows, cols = a.rows, a.cols
    if a.config:
        c = from_config(a.config)
        wl, prec = c["workload"], a.precision or c["precision"]
        unmeas = a.allow_unmeasured or c["allow_unmeasured"]
        if "--target" not in (argv or sys.argv[1:]):
            target = c["target"]
        if rows is None:
            rows = c["rows"]
        if cols is None:
            cols = c["cols"]
    else:
        wl, prec = parse_workload(a.workload), a.precision or "fp32"
        unmeas = a.allow_unmeasured
    for k in SCALE_KEYS:
        if getattr(a, k) != 1:
            wl[k] = getattr(a, k)
    if a.N != 1:
        wl["N"] = a.N

    os.makedirs(a.out, exist_ok=True)
    try:
        drain_acc = (target == "structural")
        mapping = run(wl, prec, a.out, unmeas, rows, cols, a.top, a.timeout,
                      drain_accumulator=drain_acc)
    except Refusal as e:
        _write(a.out, "failure.json",
               {"predicate": e.predicate, "message": e.message,
                "detail": e.detail, "workload": wl, "precision": prec})
        print(f"REFUSED [{e.predicate}]: {e.message}", file=sys.stderr)
        for k, v in e.detail.items():
            print(f"  {k}: {v}", file=sys.stderr)
        return 2

    print(f"mesh        {mapping['rows']}x{mapping['cols']} = {mapping['pes']} PEs")
    print(f"rows carry  {mapping['geometry']['row_dims']}")
    print(f"cols carry  {mapping['geometry']['col_dims']}")
    print(f"MAC floor   {mapping['mac_floor']:,} cycles for {mapping['macs']:,} MACs")
    print(f"input       H={mapping['input_extent']['H']} W={mapping['input_extent']['W']}")
    print(f"n_pass      {mapping['n_chunk'] * mapping['n_mb']} "
          f"= n_chunk {mapping['n_chunk']} x n_mb {mapping['n_mb']}")
    if mapping.get("provisional"):
        print(f"PROVISIONAL  {mapping['mesh_choice_why']}")
    # WHICH BUILDABILITY IS REPORTED DEPENDS ON THE TARGET. `unbuildable_features`
    # carries the HAND-WRITTEN generator's limits -- rows <= 16 because a column's
    # weights are one 512-bit beat, cols dividing M, fp32 only. Bambu has none of
    # those: it has no feeder, so `SACols Q:2` is fine there and is not fine here.
    # Printing a way-2 verdict on a bambu-target bundle says nothing true about
    # whether that bundle can be built, so it is labelled by target instead.
    print(f"target      {'bambu (C -> Bambu -> Verilog)' if not drain_acc else 'structural (Python -> Verilog)'}")
    if drain_acc:
        if mapping["rtl_buildable"]:
            print("RTL         BUILDABLE")
        else:
            print("RTL         NOT BUILDABLE YET:")
            for r in mapping["unbuildable_features"]:
                print(f"  - {r}")
    else:
        # The authority on a Bambu mapping is the C generator itself, which
        # refuses with its own reason (S2.C1-accumulator-budget and friends).
        # Stage 1 does not second-guess it.
        print("C           run `codegen.stage2_bambu --stage1 <out>` to generate the C;")
        print("            the C generator is the authority on what it can build")
        if not mapping["rtl_buildable"]:
            print("            (way-2 limits, FYI only, do not apply to Bambu:)")
            for r in mapping["unbuildable_features"]:
                print(f"              - {r}")
    print(f"written to  {a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
