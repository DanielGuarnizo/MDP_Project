"""One entry point: workload + precision -> a mesh and a mapping that are
feasible by construction, ranked by the MEASURED board model.

WHY THIS EXISTS
  "FactorFlow proposes a feasible mapping" used to be true only because a human
  ran `gen_ff_arch.py --rows 12 --cols 16` first, having worked out by hand that
  192 PEs fit. FactorFlow itself has no notion of a DSP, a LUT, a RAMB36 or a
  wire -- its levels carry operands and lanes -- so nothing in it could have
  refused an infeasible mesh, and `arch_alveo_u55c_conv`'s 4,096 lanes went
  unchallenged for months (BOTTLENECK_LOG #55, #128).

  This module makes the mesh a SEARCH VARIABLE under the measured gate, so the
  search space is bounded by what has been built rather than by what was typed.

THE KEY OBSERVATION
  The board's cost model (#128) depends only on (rows, cols) and the workload:

      n_mb    = M / cols          n_chunk = C*R*S / rows
      n_pass  = n_mb * n_chunk    work    = MACs / (rows*cols)
      cycles  = FIXED + PER_PASS*n_pass + COMPUTE*work

  Nothing in it depends on the loop ORDER. So the mesh can be chosen in closed
  form and FactorFlow run ONCE on the winner, rather than running a full search
  per candidate. FF's job is the mapping inside the mesh -- which is exactly
  what it is good at, and what #127 showed it gets right.
"""
from __future__ import annotations

from .feasibility import (DEVICE, CALIB, PE_COST, PLATFORM_LUT, PLATFORM_FF,
                          ROUTABLE_LUT_FRACTION, MEASURED_ROUTED, check,
                          extrapolation_note, in_mesh_pe_cost)

# ── The measured board model (BOTTLENECK_LOG #128) ─────────────────────────
# Fitted on 8 board points of systolic_m16db in one card session, with p28/q28/
# p42 breaking the work-vs-n_pass collinearity (work = P*Q*n_pass always, so
# only varying P or Q separates them). Corrected-timer coefficients.
#
#   cycles = 55,964 + 180.5*n_pass + 1.1159*work        <= 0.21% on 4 points
#
# PROVENANCE, and it matters for how far these may be trusted:
#   COMPUTE  1.1159  the mesh retires 0.896 MAC/PE/cycle. Corroborated twice
#                    independently: the feeder delivers 10.97 words/cycle where
#                    the mesh wants 12 (#116), and the per-row turnaround is
#                    5.3 cycles (#123).
#   PER_PASS 180.5   pass-boundary cost. Of it, only 16.5 is the weight fetch
#                    (measured by the preload A/B, #128) -- the rest is the
#                    exposed part of the psum-chain fill.
#   FIXED    55,964  NOT a startup cost. MEASURED DIRECTLY (#129): a near-null
#                    invocation of the same xclbin (n_pass=1, 4x4 output tile,
#                    Crs=12) takes 11,840 and 9,627 cycles -- so the real
#                    per-invocation floor is ~10,000 cycles = ~90 us of XRT
#                    start/wait, and this 55,964 is the 3-term fit absorbing
#                    CURVATURE it cannot express. The identified source is
#                    n_mb: the gap over the floor is 1,720 cycles/pass at
#                    n_mb=1 and 836 at n_mb=4, because the drain's writeback
#                    amortises over the batch loop (#107). The model has no
#                    n_mb term, so the intercept carries it.
#
# VALIDITY DOMAIN -- this is a local fit, not a law:
#     n_mb = 4, n_chunk = 48 (the shipped configuration), n_pass 48..192,
#     work 150k..602k, P and Q swept 28..56.
# Inside it the model holds to 0.5%. At n_pass=1 it over-predicts 4.7x. Ranking
# meshes for the full workload is inside the domain; anything small is not.
# ── The board model, four terms (BOTTLENECK_LOG #130) ─────────────────────
#
#   cycles = FLOOR + per_pass(rows)*n_pass + COMPUTE*work + n_pos*cols/FLUSH_RATE
#
# The 3-term fit of #128 was wrong in two ways, both now fixed:
#
# 1. DEGENERATE IN THE MESH SHAPE. n_pass = M*C*R*S/PEs, so every 192-PE mesh
#    scored identically and ranking picked 192x1 -- a 192-deep psum chain -- on
#    iteration order. The per-pass term is decomposed per mesh ROW instead.
# 2. A 55,964-cycle INTERCEPT THAT DOES NOT EXIST. Adding a term in n_pos (the
#    output tile, P*Q) collapses it to 9,692 -- which independently matches the
#    MEASURED per-invocation floor of ~10,000 cycles from two near-null runs
#    (11,840 and 9,627 cycles, #129). Fitted on the four large board points it
#    holds to 0.22%, against 9.2% for the 3-term form.
#
# TERM BY TERM, with provenance:
#
#   FLOOR 9,692     XRT start()/wait(). MEASURED directly, twice, and recovered
#                   independently by this fit. ~90 us.
#   per_pass        22*rows + 157.5. The rows part is mechanism: psum-chain fill
#                   19 (fp_mac latency, instrumented #122) + S_LANE 2 + S_WPUSH
#                   1 (feeder profiler, exact, #125). The 157.5 constant holds
#                   the 16.5-cycle weight fetch (preload A/B, #128) and 141
#                   cycles per pass that are measured but NOT attributed.
#   COMPUTE 1.038   the mesh retires 0.963 MAC/PE/cycle. NOTE this replaces the
#                   1.1159 of #128: once the flush is charged separately the
#                   apparent throughput deficit falls from 11.6% to 3.8%, so
#                   "the mesh is starved" was partly the drain's final flush
#                   being attributed to compute.
#   FLUSH_RATE 1.085 words/cycle. The drain is double-buffered (#120), so every
#                   accumulator flush is hidden behind the next pass EXCEPT THE
#                   LAST, which has nothing after it. The exposed cost is one
#                   buffer, n_pos*cols = 50,176 words at 12x16, and the fitted
#                   14.75 cycles per output position is 16/14.75 = 1.085 words
#                   per cycle -- about HALF the dual-port gather's 2 w/cc.
#                   46,256 cycles at the shipped point, 29% of the whole gap.
PE_LAT = 19                                  # fp_mac latency, instrumented
PER_ROW_STRUCTURAL = PE_LAT + 2 + 1          # 22 cycles per mesh row per pass
PER_PASS_CONSTANT = 157.5                    # 16.5 weight fetch + 141 unattributed
WEIGHT_FETCH_PER_PASS = 16.5                 # measured, #128
COMPUTE = 1.0380
FLUSH_RATE = 1.085                           # words/cycle on the final, exposed flush
BOARD_MODEL = {"floor": 9_692.0, "per_row": PER_ROW_STRUCTURAL,
               "per_pass_const": PER_PASS_CONSTANT, "compute": COMPUTE,
               "flush_rate": FLUSH_RATE}
BOARD_MODEL_MESH = (12, 16)      # every coefficient was measured on this mesh
BOARD_MODEL_CLOCK_MHZ = 111.1    # observed 107.5-111.1 across 7 builds
# Measured, not fitted: the floor of one kernel invocation on this flow.
MEASURED_INVOCATION_FLOOR = 10_000      # cycles, ~90 us; two near-null runs (#129)
MODEL_DOMAIN = {"n_pass": (48, 192), "work": (150_528, 602_112), "n_mb": 4}
# Out-of-sample error, measured once: this model predicts the 96-PE systolic_s4
# (12x8) at 1,444,655 against 1,696,152 measured -- 14.8% low, in a direction we
# understand, since s4 predates the dual gather, the double buffer and the
# weight pipelining that the calibration design has. It is the yardstick for
# whether a predicted gain is worth displacing a measured shape.
MODEL_OOS_ERROR = 0.148

def mesh_shapes(workload: dict, precision: str = "fp32",
                allow_unmeasured: bool = False) -> list:
    """Every (rows, cols) the GENERATOR can emit and the DEVICE can hold.

    Two structural rules, both learned the hard way:
      * cols must divide M        -- violating it made the drain write only
      * rows must divide C*R*S       output channels 0..39 (#75)
    They are enforced here, at the point where the mesh is chosen, instead of
    three layers away in HACC/gen_run_config.py where nothing can act on them.
    """
    M, C, R, S = workload["M"], workload["C"], workload["R"], workload["S"]
    crs = C * R * S
    out = []
    for cols in (c for c in range(1, M + 1) if M % c == 0):
        for rows in (r for r in range(1, crs + 1) if crs % r == 0):
            if rows * cols > 4096:          # nothing near this is buildable
                continue
            v = check(rows, cols, precision=precision,
                      allow_unmeasured=allow_unmeasured,
                      n_pos=workload["P"] * workload["Q"], _suggest=False)
            out.append((rows, cols, v))
    return out


def predict(rows: int, cols: int, workload: dict) -> dict:
    """Board cycles for a mesh. Four terms, each with its own provenance above.

    The cols dependence is REAL and it comes from the flush: the drain holds one
    accumulator per column, so the last, unhidden flush is n_pos*cols words.
    That is why a wide shallow mesh is not free -- it shortens the psum chain
    and lengthens the flush.
    """
    M, C, P, Q, R, S = (workload[k] for k in ("M", "C", "P", "Q", "R", "S"))
    pes = rows * cols
    macs = M * C * P * Q * R * S
    n_pass = (M // cols) * ((C * R * S) // rows)
    n_pos = P * Q
    work = macs / pes
    per_pass = PER_PASS_CONSTANT + PER_ROW_STRUCTURAL * rows
    flush = n_pos * cols / FLUSH_RATE
    cycles = BOARD_MODEL["floor"] + per_pass * n_pass + COMPUTE * work + flush
    lo, hi = MODEL_DOMAIN["n_pass"]
    in_domain = (lo <= n_pass <= hi) and (M // cols == MODEL_DOMAIN["n_mb"])
    return {"rows": rows, "cols": cols, "pes": pes, "n_pass": n_pass,
            "n_mb": M // cols, "in_model_domain": in_domain,
            "work": work, "floor": work, "cycles": cycles,
            "per_pass": per_pass, "flush": flush, "n_pos": n_pos,
            "ms": cycles / (BOARD_MODEL_CLOCK_MHZ * 1e6) * 1e3,
            "over_floor": cycles / work,
            "measured_shape": (rows, cols) == BOARD_MODEL_MESH,
            "rows_extrapolated": rows != BOARD_MODEL_MESH[0],
            "cols_unmeasured": cols != BOARD_MODEL_MESH[1]}


def rank(workload: dict, precision: str = "fp32", allow_unmeasured: bool = False,
         top: int = 10) -> tuple:
    """Feasible meshes ranked by predicted BOARD cycles (not by Wart).

    Wart is not used because FactorFlow's own latency model prices fetch and
    drain at ZERO: it predicts temporal_iterations = MACs/PE = 602,112 for the
    shipped mapping, where the board measures 762,557 (1.27x, #128). Ranking on
    a model that cannot see the dominant cost would pick the wrong mesh.
    """
    feasible, refused = [], []
    for rows, cols, v in mesh_shapes(workload, precision, allow_unmeasured):
        p = predict(rows, cols, workload)
        p["verdict"] = v
        (feasible if v.feasible else refused).append(p)
    feasible.sort(key=lambda p: p["cycles"])
    refused.sort(key=lambda p: p["cycles"])
    return feasible[:top], refused[:top]


def _fmt(rows_list, workload) -> str:
    L = [f"{'mesh':>9} {'PEs':>5} {'n_pass':>7} {'floor':>10} {'predicted':>11} "
         f"{'x floor':>8} {'ms':>7}  evidence / binding constraint"]
    for p in rows_list:
        v = p["verdict"]
        if not v.feasible:
            tag = f"REFUSED: {v.worst} {v.factor:.2f}x over"
        elif p["measured_shape"]:
            tag = "MEASURED on the board"
        elif p["cols_unmeasured"] and p["rows_extrapolated"]:
            tag = "both axes outside the evidence"
        elif p["rows_extrapolated"]:
            tag = f"rows={p['rows']} extrapolated from rows=12"
        else:
            tag = f"cols={p['cols']} unmeasured"
        L.append(f"{p['rows']:>4}x{p['cols']:<4} {p['pes']:>5} {p['n_pass']:>7} "
                 f"{p['floor']:>10,.0f} {p['cycles']:>11,.0f} {p['over_floor']:>8.3f} "
                 f"{p['ms']:>7.3f}  {tag}")
    return "\n".join(L)


def report(workload: dict, precision: str = "fp32",
           allow_unmeasured: bool = False) -> str:
    feasible, refused = rank(workload, precision, allow_unmeasured)
    lut_pe, dsp_pe = in_mesh_pe_cost(precision, allow_unmeasured)
    out = [
        f"workload  M={workload['M']} C={workload['C']} P={workload['P']} "
        f"Q={workload['Q']} R={workload['R']} S={workload['S']}  "
        f"({workload['M']*workload['C']*workload['P']*workload['Q']*workload['R']*workload['S']:,} MACs)",
        f"precision {precision}: {lut_pe:,.0f} LUT + {dsp_pe} DSP per PE in-mesh "
        f"({'MEASURED' if PE_COST[precision][2] else 'INFERRED -- not synthesised'})",
        f"device    {DEVICE['lut']:,} LUT ({ROUTABLE_LUT_FRACTION*100:.0f}% routable = "
        f"{DEVICE['lut']*ROUTABLE_LUT_FRACTION:,.0f}), {DEVICE['dsp']:,} DSP, "
        f"{DEVICE['bram']:,} BRAM, {DEVICE['ff']:,} FF; shell takes {PLATFORM_LUT:,} LUT",
        "",
        "FEASIBLE MESHES, ranked by the measured board model:",
        _fmt(feasible, workload),
    ]
    if refused:
        out += ["", "REFUSED (would be faster if they fit -- this is the gate doing its job):",
                _fmt([r for r in refused if r["cycles"] < feasible[0]["cycles"]][:6], workload)]
    # CHOICE RULE. The ranking is a model; the model's own out-of-sample error is
    # 13.4%. A candidate only displaces the shape we have actually built and
    # measured if its predicted gain EXCEEDS that error -- otherwise "faster" is
    # indistinguishable from noise in the model, and the measured shape wins.
    measured = next((p for p in feasible if p["measured_shape"]), None)
    best = feasible[0]
    chosen, why = best, "best predicted, and no measured shape is in the feasible set"
    if measured is not None:
        gain = (measured["cycles"] - best["cycles"]) / measured["cycles"]
        if best is measured:
            chosen, why = measured, "the measured shape is also the best predicted"
        elif gain > MODEL_OOS_ERROR:
            chosen = best
            why = (f"predicted {gain*100:.1f}% faster than the measured 12x16, which "
                   f"exceeds the model's {MODEL_OOS_ERROR*100:.1f}% out-of-sample error")
        else:
            chosen = measured
            why = (f"{best['rows']}x{best['cols']} is predicted only {gain*100:.1f}% faster, "
                   f"inside the model's {MODEL_OOS_ERROR*100:.1f}% out-of-sample error, so the "
                   f"MEASURED shape wins; building {best['rows']}x{best['cols']} is the experiment "
                   f"that would settle it")
    best = chosen
    note = extrapolation_note(best["pes"])
    out += ["", f"WHY: {why}",
            "", f"CHOSEN: {best['rows']}x{best['cols']} = {best['pes']} PEs, "
                f"predicted {best['cycles']:,.0f} cycles = {best['ms']:.3f} ms "
                f"({best['over_floor']:.3f}x the compute floor)",
            f"   {best['verdict']}".replace("\n", "\n   ")]
    if note:
        out += [f"   {note}"]
    out += [
        "",
        "HOW FAR TO TRUST THIS",
        f"  * the board model was measured on {BOARD_MODEL_MESH[0]}x{BOARD_MODEL_MESH[1]}; its "
        f"per-pass and compute terms are PROPERTIES OF THAT FEEDER and are",
        "    extrapolated to other meshes here. A different mesh changes the per-row turnaround.",
        "  * the fixed term (55,964 cc = 504 us) still contains XRT launch/wait time (#128).",
        "    Rank on the slope terms; treat the absolute ms as indicative.",
        f"  * routability is statistical: {ROUTABLE_LUT_FRACTION*100:.0f}% is a line between <=17% "
        f"successes and >=35% failures. The chosen",
        f"    design sits at {100*(best['verdict'].need['lut'])/(DEVICE['lut']*ROUTABLE_LUT_FRACTION):.1f}% of it.",
        "  * the clock is NOT predicted (107.5-111.1 MHz observed; +86 BRAM cost 3%). Rank in CYCLES.",
        "  * energy is NOT ranked: value_access_energy is a 65 nm SRAM placeholder.",
        "  * the model has NO term for the P/Q asymmetry: measured in two exact swap pairs, twice",
        "    each, reducing Q instead of P costs 1.2-2.1% (#130). It is sub-linear in the extra rows,",
        "    so it is a partial-hiding effect and not a rate. Expect ~2% optimism at small Q.",
        f"  * the model's VALIDITY DOMAIN is n_mb=4, n_pass {MODEL_DOMAIN['n_pass'][0]}-"
        f"{MODEL_DOMAIN['n_pass'][1]}, work {MODEL_DOMAIN['work'][0]:,}-{MODEL_DOMAIN['work'][1]:,}.",
        f"    Inside it the fit holds to 0.5%; at n_pass=1 it over-predicts 4.7x, because the",
        f"    55,964 intercept is curvature (an n_mb effect), not a startup cost. The MEASURED",
        f"    per-invocation floor is {MEASURED_INVOCATION_FLOOR:,} cycles (~90 us of XRT start/wait).",
    ]
    if not best["in_model_domain"]:
        out += ["  * WARNING the chosen point is OUTSIDE the model's validity domain."]
    if best["n_mb"] < 4:
        out += [f"  * WARNING n_mb = M/cols = {best['n_mb']}: the drain's writeback amortises over "
                f"this batch loop, and",
                "    going 8 -> 4 is the suspected cause of efficiency falling 71% -> 54% when the "
                "mesh doubled (#107).",
                "    The model does not capture it. Treat a wide mesh's prediction as optimistic."]
    return "\n".join(out)


def main(argv=None):
    import argparse, json
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--workload", default="64,64,56,56,3,3", help="M,C,P,Q,R,S")
    ap.add_argument("--config", help="read workload+precision from a config.json")
    ap.add_argument("--precision", default="fp32", choices=sorted(PE_COST))
    ap.add_argument("--allow-unmeasured", action="store_true")
    a = ap.parse_args(argv)
    if a.config:
        from .gen_ff_arch import from_config
        c = from_config(a.config)
        wl, prec = c["workload"], a.precision or c["precision"]
    else:
        M, C, P, Q, R, S = (int(x) for x in a.workload.split(","))
        wl, prec = {"M": M, "C": C, "P": P, "Q": Q, "R": R, "S": S}, a.precision
    print(report(wl, prec, a.allow_unmeasured))


if __name__ == "__main__":
    main()
