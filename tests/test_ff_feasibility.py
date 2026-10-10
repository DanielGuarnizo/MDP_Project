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

ROOT = Path(__file__).resolve().parents[1]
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


def test_unmeasured_precisions_are_refused_by_default():
    """int8 is 1 DSP/PE INFERRED from the DSP48E2 width, never synthesised."""
    for prec in ("int8", "fp16"):
        assert F.PE_COST[prec][2] is False
        with pytest.raises(ValueError, match="not measured"):
            F.pe_cost(prec)
        F.pe_cost(prec, allow_unmeasured=True)      # explicit opt-in works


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
    """762,557 cycles measured on 2026-10-10 with a corrected host timer."""
    p = P.predict(12, 16, WL)
    assert abs(p["cycles"] - 762_557) / 762_557 < 0.01
    # and the intercept must stay near the MEASURED invocation floor, not drift
    # back into absorbing curvature (#129, #130)
    assert abs(P.BOARD_MODEL["floor"] - P.MEASURED_INVOCATION_FLOOR) < 1_000
    assert p["n_pass"] == 192 and p["work"] == 602_112


def test_the_board_model_is_not_degenerate_in_the_mesh_shape():
    """n_pass = M*C*R*S/PEs, so a lumped fit gives every 192-PE mesh the same
    score and ranking picks by iteration order -- it chose 192x1, a 192-deep
    psum chain, over 12x16."""
    deep = P.predict(192, 1, WL)["cycles"]
    shipped = P.predict(12, 16, WL)["cycles"]
    assert deep > 1.5 * shipped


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
    assert abs(p16["flush"] - 46_256) / 46_256 < 0.02
    assert p64["flush"] / p16["flush"] == pytest.approx(4.0, rel=0.01)


def test_the_planner_states_what_it_cannot_know():
    r = P.report(WL)
    for must_say in ("HOW FAR TO TRUST THIS", "XRT launch/wait",
                     "routability is statistical", "clock is NOT predicted",
                     "energy is NOT ranked"):
        assert must_say in r


def test_the_board_model_holds_on_points_it_was_not_fitted_on():
    """ch24, nmb2, q28 and p42 were taken with the OLD host timer, so the mean
    measured host overhead (7,568 cycles over four paired runs) is subtracted.
    Three of four land within 0.3%; q28 is the P/Q asymmetry (#123, #128, #130).
    """
    HOST = 7_568
    held = [("ch24", 96, 3136, 301_056, 414_685, 0.01),
            ("nmb2", 96, 3136, 301_056, 415_628, 0.01),
            ("q28", 192, 1568, 301_056, 442_768, 0.03),
            ("p42", 192, 2352, 451_584, 600_285, 0.01)]
    for tag, n_pass, n_pos, work, old_timer, tol in held:
        pred = (P.BOARD_MODEL["floor"] + P.BOARD_MODEL["per_pass_const"] * n_pass
                + P.PER_ROW_STRUCTURAL * 12 * n_pass + P.COMPUTE * work
                + n_pos * 16 / P.FLUSH_RATE)
        corrected = old_timer - HOST
        assert abs(pred - corrected) / corrected < tol, (
            f"{tag}: predicted {pred:,.0f} vs {corrected:,} corrected")
