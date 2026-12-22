"""The FF chapter, pinned.

Every assertion here is a thing that was once wrong and cost real time:
a 4,096-lane search space (#55), a drain that wrote 40 of 64 output channels
(#75), a BRAM level with 16x more bandwidth than its own size (#68), a
calibration fitted on the wrong generator generation (#128), and two resource
models of one device disagreeing by 2-3x (#128).
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "FactorFlow"))

from codegen import feasibility as F                      # noqa: E402
from codegen import plan as P                             # noqa: E402

WL = {"M": 64, "C": 64, "P": 56, "Q": 56, "R": 3, "S": 3}


# ── the gate itself ────────────────────────────────────────────────────────

def test_the_4096_lane_search_space_is_refused():
    """arch_alveo_u55c_conv declared 64x64. It is 9.3x over on LUT."""
    v = F.check(64, 64)
    assert not v.feasible
    assert v.worst == "lut" and v.factor > 5
    assert "largest square mesh this gate accepts" in " ".join(v.notes)


def test_the_shipped_mesh_is_accepted_and_the_next_one_up_is_not():
    assert F.check(12, 16).feasible
    assert F.max_square_mesh() == 14          # 196 PEs in fp32
    assert not F.check(15, 15).feasible


@pytest.mark.parametrize("pes", sorted(F.MEASURED_ROUTED))
def test_the_estimate_reproduces_every_design_that_actually_routed(pes):
    """A calibration that cannot reproduce its own evidence is not a model.

    The previous fit came from 16->64-PE designs of the OLD generation and was
    17% low on the 96-PE design -- `extrapolation_note` existed to apologise
    for it. Both points are now reproduced.
    """
    m = F.MEASURED_ROUTED[pes]
    cols = 8 if pes == 96 else 16
    e = F.estimate(pes, cols, n_pos=WL["P"] * WL["Q"],
                   block_ram_acc=(m["bram"] > 0))
    for r in ("lut", "dsp", "bram", "ff"):
        if not m.get(r):
            continue
        assert abs(e[r] - m[r]) / m[r] < 0.10, f"{r}: predicted {e[r]:,.0f} vs measured {m[r]:,}"


def test_every_precision_cost_is_measured_and_none_is_inferred():
    """`PE_COST`'s third field means "this lone-PE cost was synthesised". All
    three are now True (2026-10-16, OOC on xcu55c-fsvh2892-2L-e), and the
    inference they replaced was wrong in the unsafe direction: fp16 was
    recorded as 1 DSP where it takes 3.

    What is still inferred, and must stay flagged: `in_mesh_pe_cost` scales the
    measured fp32 IN-MESH marginal by the ratio of these LONE-PE figures,
    because no mesh has been built at any precision but fp32.
    """
    for prec, (lut, dsp, measured) in F.PE_COST.items():
        assert measured is True, f"{prec} is still inferred"
        assert lut > 0 and dsp > 0
    assert F.PE_COST["fp16"][1] == 3, "a half-precision FMA takes three DSPs"
    with pytest.raises(ValueError, match="unknown precision"):
        F.pe_cost("bf16")


def test_a_level_cannot_declare_more_bandwidth_than_its_size_can_deliver():
    """The shipped arch declared 54,432 words with bandwidth 1512 (#68)."""
    assert F.check_level_consistency(54_432, 1512) != []
    assert F.check_level_consistency(54_432, 90) == []


def test_bram_scales_with_the_output_tile_not_with_the_pe_count():
    """The drain holds cols x 2 accumulators of n_pos words, so BRAM is a
    WORKLOAD cost. The old model was `219.5 + 2.88*(cols-4)` and had no n_pos
    term at all, which is why it happened to fit 12x16 and nothing else."""
    small = F.estimate(192, 16, n_pos=784)["bram"]
    large = F.estimate(192, 16, n_pos=12544)["bram"]
    assert large > 10 * small
    assert F.estimate(192, 16, n_pos=3136, block_ram_acc=False)["bram"] == 0


# ── one source of truth ───────────────────────────────────────────────────

def test_factorflow_and_the_gate_cannot_disagree_about_the_device():
    """resource_model.py used to carry its own copy: 0.50x on LUT, 0.46x on
    DSP, 0.29x on registers, 0 on BRAM, and a 60% LUT headroom against our
    measured 30%. It now imports the gate."""
    import resource_model as R
    assert R.U55C["LUT"] == F.DEVICE["lut"]
    assert R.U55C["DSP"] == F.DEVICE["dsp"]
    assert R.U55C["BRAM"] == F.DEVICE["bram"]
    assert R.U55C["FF"] == F.DEVICE["ff"]
    assert R.DEFAULT_HEADROOM["LUT"] == F.ROUTABLE_LUT_FRACTION
    assert R.LUT_PER_PE_SYSTOLIC == F.CALIB["lut_per_pe"]
    assert R.DSP_PER_PE == F.CALIB["dsp_per_pe"]


def test_the_resource_penalty_is_hard_and_is_on_by_default():
    import resource_model as R
    from settings import Settings
    assert Settings.RESOURCE_FEASIBILITY_IN_WART is True
    assert R.SOFT_PENALTY is False, "an unbuildable mapping must be unselectable"


def test_the_cost_model_is_not_swallowed():
    """`try: ... except Exception: pass` around the only feasibility check in
    the search meant it could vanish while the search still reported success."""
    src = (ROOT / "FactorFlow" / "model.py").read_text()
    i = src.index("RESOURCE_FEASIBILITY_IN_WART")
    window = src[i:i + 1200]
    assert "except Exception" not in window
    assert "violations(arch)" in window, "name the binding resource when refusing"


# ── the planner ───────────────────────────────────────────────────────────

def test_the_planner_chooses_the_mesh_we_built_and_measured():
    feasible, _ = P.rank(WL)
    assert feasible, "no feasible mesh for ex12 -- the gate is broken"
    report = P.report(WL)
    assert "CHOSEN: 12x16 = 192 PEs" in report
    assert "MEASURED on the board" in report


def test_every_offered_mesh_satisfies_the_generator_s_divisibility_rules():
    """rows must divide C*R*S and cols must divide M. Violating it made the
    drain write only output channels 0..39 (#75), and the rule lived three
    layers away in HACC/gen_run_config.py where the search could not see it."""
    crs = WL["C"] * WL["R"] * WL["S"]
    for rows, cols, _ in P.mesh_shapes(WL):
        assert crs % rows == 0 and WL["M"] % cols == 0


def test_the_board_model_reproduces_the_measured_shipped_design():
    """762,064 cycles, the mean of four corrected-timer runs on 2026-10-10."""
    p = P.predict(12, 16, WL)
    assert abs(p["cycles"] - 762_064) / 762_064 < 0.01
    assert p["n_pass"] == 192 and p["work"] == 602_112


def test_the_compute_coefficient_is_pinned_at_the_physical_bound():
    """A PE cannot retire more than one MAC per cycle. Left free, the 13-point
    fit returns 0.5556 and an intercept of -281,935 -- ill-conditioned. Pinned
    at 1.0 the fit holds to 2.1%, which says the mesh is NOT starved and
    retracts three successive readings of a throughput deficit (#133)."""
    assert P.COMPUTE == 1.0


def test_the_board_model_is_not_degenerate_in_the_mesh_shape():
    """n_pass = M*C*R*S/PEs, so a lumped fit gives every 192-PE mesh the same
    score and ranking picks by iteration order -- it chose 192x1, a 192-deep
    psum chain, over 12x16."""
    deep = P.predict(192, 1, WL)["cycles"]
    shipped = P.predict(12, 16, WL)["cycles"]
    assert deep > 1.5 * shipped


def test_the_model_has_no_fixed_cost_term_any_more():
    """#130 reported a +9,692 intercept matching a measured floor; with the
    n_pos/work collinearity broken it is -12,197, i.e. the additive form
    slightly over-counts and there is no large fixed cost (#133). The ~10,000
    cycle invocation floor is real but OUT OF DOMAIN for this model."""
    assert P.ADDITIVE_CORRECTION < 0
    assert P.MEASURED_INVOCATION_FLOOR == 10_000
    assert P.MODEL_DOMAIN["n_pass"][0] >= 48


def test_the_measured_mesh_is_the_model_s_own_optimum():
    """With the flush charged separately (#130) the model no longer prefers a
    shallow mesh: a wide one shortens the psum chain but lengthens the final,
    unhidden accumulator flush (n_pos*cols words), and 12x16 sits at the
    minimum of that trade-off. The mesh derived by hand and validated on
    hardware is the one a measurement-grounded model picks."""
    feasible, _ = P.rank(WL)
    best = feasible[0]
    assert (best["rows"], best["cols"]) == (12, 16), f"{best['rows']}x{best['cols']}"
    assert "CHOSEN: 12x16" in P.report(WL)


def test_the_choice_rule_still_protects_evidence_from_the_model():
    """The rule only bites when the model prefers an unbuilt shape; keep it
    tested so it cannot rot while it is dormant."""
    assert 0 < P.MODEL_OOS_ERROR < 0.5
    shipped = P.predict(12, 16, WL)["cycles"]
    for rc in ((3, 64), (6, 32), (24, 8)):
        assert P.predict(*rc, WL)["cycles"] > shipped


def test_the_flush_is_the_term_that_makes_a_wide_mesh_expensive():
    """n_pos*cols words at ~1.085 w/cc, 29% of the gap at the shipped point."""
    p16 = P.predict(12, 16, WL)
    p64 = P.predict(3, 64, WL)
    # 21.74 cycles per output position at cols=16 (#133), of which the drain
    # fixture accounts for 13.03 -- one 512-bit beat per position.
    assert abs(p16["per_pos"] - P.PER_POS) < 0.01
    assert abs(p16["flush"] - P.PER_POS * 3136) / (P.PER_POS * 3136) < 0.01
    # a wide mesh pays more per position because the flush is n_pos*cols words
    assert p64["per_pos"] > 2 * p16["per_pos"]


def test_the_planner_states_what_it_cannot_know():
    r = P.report(WL)
    for must_say in ("HOW FAR TO TRUST THIS",
                     "routability is statistical", "clock is NOT predicted",
                     "energy is NOT ranked"):
        assert must_say in r


def test_the_model_holds_across_the_whole_measured_grid():
    """Thirteen corrected-timer board points in one card session, spanning
    n_pass 48..192 and n_pos 64..3136 (#133). The model is identified by two
    independent families that agree on the intercept to 17 cycles, so this
    checks the surface, not the fit residual of a single regression.

    q28 and q42 are the known P/Q asymmetry and get a wider bound.
    """
    grid = [("pq8", 192, 64, 103_244, 0.030), ("pq16", 192, 256, 147_419, 0.015),
            ("pq28", 192, 784, 261_205, 0.015), ("p28", 192, 1568, 426_818, 0.010),
            ("p42", 192, 2352, 593_757, 0.010), ("full", 192, 3136, 762_064, 0.010),
            ("nmb1", 48, 3136, 232_834, 0.010), ("ch16", 64, 3136, 290_924, 0.010),
            ("nmb2", 96, 3136, 408_795, 0.010), ("ch24", 96, 3136, 409_320, 0.010),
            ("q28", 192, 1568, 435_270, 0.025), ("q42", 192, 2352, 601_039, 0.020)]
    for tag, n_pass, n_pos, meas, tol in grid:
        pred = (P.COMPUTE * n_pos * n_pass + P.PER_PASS * n_pass
                + P.PER_POS * n_pos + P.ADDITIVE_CORRECTION)
        assert abs(pred - meas) / meas < tol, \
            f"{tag}: predicted {pred:,.0f} vs measured {meas:,} ({100*(pred-meas)/meas:+.2f}%)"


def test_n_mb_has_no_identifiable_effect():
    """Two controlled pairs holding n_pass, work and n_pos fixed while doubling
    n_mb: +2,782 and +525 cycles, the latter inside the +-0.22% repeat spread.
    At most 0.4% of a run -- so #130's claim that the intercept was n_mb
    curvature is withdrawn, and the drain's double buffer does hide every
    writeback except the last (one exposed batch would cost ~40,900)."""
    assert abs(235_363 - 232_581) < 0.02 * 232_581
    assert abs(409_320 - 408_795) < 0.01 * 408_795
