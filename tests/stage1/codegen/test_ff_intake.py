"""Stage-1 intake: a mapping is read correctly, or refused — never half-read.

Each test here corresponds to a defect that was MEASURED on 2026-10-16, and the
worst of them returned a clean verdict on a mapping it had silently truncated.
"""
from __future__ import annotations

import json
import pathlib
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from codegen.ff_mapping import parse, parse_computation, MappingError, DIMS  # noqa: E402
from codegen.mapping_check import compare_geometry, unbuildable_features     # noqa: E402

WL = {"M": 64, "C": 64, "P": 56, "Q": 56, "R": 3, "S": 3}

DEPLOYED = """
DRAM ----------> M: 4
BRAM ----------> R: 3, C: 16, Q: 56, P: 56
SACols --------> M: 16
SARows --------> S: 3, C: 4
"""


# ── the batch bug: a silent truncation that reported itself valid ──────────

def test_an_unmodelled_dimension_is_an_error_not_a_drop():
    """THE WORST DEFECT. The dim regex was `[MCPQRS]`, so
        DRAM ---> N: 4, S: 3, ...
    parsed with N GONE and `validate()` returned [] -- clean. The build would
    then compute a quarter of the work and report the mapping self-consistent.
    The derived architectures' coupling IS conv_coupling_with_stride_and_batches,
    so FactorFlow does emit N.
    """
    blk = """
DRAM ----------> N: 4, S: 3, C: 16, M: 4, Q: 56, P: 56
SACols --------> M: 16
SARows --------> C: 4, R: 3
"""
    # N is modelled now, so it parses -- and is CAUGHT by validate(), because
    # the workload does not declare it.
    m = parse(blk, WL)
    problems = m.validate()
    assert problems, "a mapping allocating a dimension the workload lacks must not pass"
    assert any("does not declare N" in p for p in problems), problems
    assert any("!= MACs" in p for p in problems), problems

    # A dimension that is not modelled at all must raise, not be skipped.
    bad = blk.replace("N: 4", "Z: 4")
    with pytest.raises(MappingError, match="not a dimension this pipeline models"):
        parse(bad, WL)


def test_a_batched_mapping_is_consistent_when_the_batch_is_declared():
    blk = """
DRAM ----------> N: 4, S: 3, C: 16, M: 4, Q: 56, P: 56
SACols --------> M: 16
SARows --------> C: 4, R: 3
"""
    m = parse(blk, dict(WL, N=4))
    assert not m.validate(), m.validate()
    assert m.macs() == 4 * 115_605_504
    assert m.pes * m.temporal_iterations() == m.macs()


# ── levels come from the architecture, not from a literal list ─────────────

def test_the_bram_level_is_read():
    """The level list was a literal whitelist, so a level the architecture
    declares but the list omits vanished -- and then `validate()` failed with
    five confusing errors instead of reading the mapping."""
    m = parse(DEPLOYED, WL)
    assert "BRAM" in m.levels
    assert m.levels["BRAM"] == {"R": 3, "C": 16, "Q": 56, "P": 56}
    assert not m.validate(), m.validate()
    assert m.rows == 12 and m.cols == 16


def test_the_chosen_block_is_the_one_factorflow_labelled():
    """FactorFlow prints a mapping block every time the search improves, so
    picking "the last occurrence of each level" selected whichever block came
    last by POSITION rather than the chosen result. The routable output has
    three `DRAM ---->` blocks (lines 27, 73, 95). Position is not provenance.
    """
    text = """
DRAM ----------> M: 64, C: 64, Q: 56, P: 56, R: 3, S: 3
SACols --------
SARows --------

Mapping:
DRAM ----------> M: 2
SACols --------> M: 8
SARows --------> C: 2

Final MOPs per memory level:
DRAM:           1 In_R, 1 W_R, 0 Our_R, 2 Tot_R,

Mapping:
DRAM ----------> M: 4
BRAM ----------> R: 3, C: 16, Q: 56, P: 56
SACols --------> M: 16
SARows --------> S: 3, C: 4

Final MOPs per memory level:
DRAM:           7225344 In_R, 36864 W_R, 0 Our_R, 7262208 Tot_R,
"""
    m = parse(text, WL)
    assert m.rows == 12 and m.cols == 16, "must take the LAST Mapping: block"
    assert m.levels["SACols"] == {"M": 16}
    assert not m.validate(), m.validate()


def test_search_progress_lines_are_not_mistaken_for_levels():
    """FactorFlow logs `| Moving DRAM --M:4--> SARows` while searching. Those
    carry a level name, dashes and an arrow."""
    text = """
┌ Moving DRAM --M:4--> SARows
│ Moving DRAM --Q:8--> SACols
└ Moving DRAM --S:3--> SARows

Mapping:
DRAM ----------> M: 4
BRAM ----------> R: 3, C: 16, Q: 56, P: 56
SACols --------> M: 16
SARows --------> S: 3, C: 4
"""
    m = parse(text, WL)
    assert set(m.levels) == {"DRAM", "BRAM", "SACols", "SARows"}


# ── stride, dilation and batch reach the pipeline ──────────────────────────

def test_both_computation_line_formats_are_parsed():
    """FactorFlow prints this line two ways, and matching only one is a
    silent-wrong-answer bug: when stage 1 switched to passing a computation
    FILE, an anchored regex stopped matching, every stride defaulted to 1, and a
    STRIDE-2 LAYER WAS REPORTED BUILDABLE.
    """
    positional = "Computation: {M: 16, P: 224, Q: 224, C: 16, R: 3, S: 3, " \
                 "Pstride: 3, Qstride: 3, Rdilation: 4, Sdilation: 4}"
    from_file = "Computation: /tmp/x/comp.py -> comp: {M: 64, C: 3, P: 112, " \
                "Q: 112, R: 7, S: 7, N: 1, Pstride: 2, Qstride: 2, " \
                "Rdilation: 1, Sdilation: 1}"
    wl1, s1 = parse_computation(positional)
    assert wl1["P"] == 224 and s1 == {"Pstride": 3, "Qstride": 3,
                                      "Rdilation": 4, "Sdilation": 4}
    wl2, s2 = parse_computation(from_file)
    assert wl2["C"] == 3 and wl2["N"] == 1
    assert s2["Pstride"] == 2 and s2["Rdilation"] == 1


def test_the_input_extent_accounts_for_stride_and_dilation():
    """`HACC/gen_run_config.py` hardcodes `H = P + Rk - 1`, which is the
    stride-1, dilation-1 case only. For the dilated benchmark the true extent is
    3*(224-1) + 4*(3-1) + 1 = 678, not 226 -- a 3x under-allocation that the
    kernel could not detect, because it reads whatever buffer the host hands it.
    """
    text = ("Computation: {M: 16, P: 224, Q: 224, C: 16, R: 3, S: 3, "
            "Pstride: 3, Qstride: 3, Rdilation: 4, Sdilation: 4}\n"
            "Mapping:\nDRAM ----------> M: 16, C: 16, Q: 224, P: 224, R: 3, S: 3\n")
    m = parse(text)
    assert m.input_extent() == (678, 678)
    assert 224 + 3 - 1 == 226, "the naive form, for contrast"
    assert not m.is_trivially_coupled()

    plain = parse(DEPLOYED, WL)
    assert plain.input_extent() == (58, 58) == (56 + 3 - 1, 56 + 3 - 1)
    assert plain.is_trivially_coupled()


def test_the_workload_and_factorflows_own_computation_must_agree():
    """Disagreeing is the class of error that produced a mesh derived for a
    workload that does not exist: `from_config` transposed C and Q and computed
    Crs = 504 instead of 576."""
    text = ("Computation: {M: 64, P: 56, Q: 56, C: 64, R: 3, S: 3}\n"
            "Mapping:\nDRAM ----------> M: 64, C: 64, Q: 56, P: 56, R: 3, S: 3\n")
    with pytest.raises(MappingError, match="disagrees with FactorFlow"):
        parse(text, dict(WL, C=56, Q=64))
    assert parse(text, WL).workload["C"] == 64


# ── one family rule ────────────────────────────────────────────────────────

def test_columns_may_carry_only_the_output_channel():
    """A row broadcasts its activation east, so two columns see the same
    activation and can differ only by WEIGHT. `compare_geometry` used to accept
    any of (M,P,Q), so `SACols -> Q:2` passed both validate() and the gate --
    and the deleted arch_alveo_u55c_conv returned exactly that mapping (G21).
    """
    blk = """
DRAM ----------> R: 3, C: 16, M: 64, Q: 28, P: 56
SACols --------> Q: 2
SARows --------> S: 3, C: 4
"""
    m = parse(blk, WL)
    assert not m.validate(), "the mapping is self-consistent; the MESH is the problem"
    bad = compare_geometry(m, m.rows, m.cols)
    assert bad and "SACols carries ['Q']" in bad[0], bad
    # the deployed mapping still passes
    assert compare_geometry(parse(DEPLOYED, WL), 12, 16) == []


def test_rows_may_carry_only_the_reduction():
    blk = """
DRAM ----------> R: 3, C: 8, Q: 56, P: 56
SACols --------> M: 8
SARows --------> C: 8, M: 8
"""
    m = parse(blk, WL)
    bad = compare_geometry(m, m.rows, m.cols)
    assert any("SARows carries ['M']" in b for b in bad), bad


# ── a feature with no generator is a refusal, not a substitution ───────────

def test_the_deployed_mapping_is_buildable():
    assert unbuildable_features(parse(DEPLOYED, WL)) == []


def test_stride_dilation_and_batch_are_each_refused_by_name():
    base = ("Computation: {{M: 64, C: 64, P: 56, Q: 56, R: 3, S: 3, N: {n}, "
            "Pstride: {ps}, Qstride: 1, Rdilation: {rd}, Sdilation: 1}}\n"
            "Mapping:\nDRAM ----------> M: 4\n"
            "BRAM ----------> R: 3, C: 16, Q: 56, P: 56\n"
            "SACols --------> M: 16\nSARows --------> S: 3, C: 4\n")
    for kwargs, needle in ((dict(n=1, ps=2, rd=1), "stride along P"),
                           (dict(n=1, ps=1, rd=2), "dilation along R")):
        m = parse(base.format(**kwargs))
        reasons = unbuildable_features(m)
        assert any(needle in r for r in reasons), (kwargs, reasons)
        # and it is a refusal about the GENERATOR, not about the mapping
        assert not m.validate(), m.validate()

    batched = base.format(n=4, ps=1, rd=1).replace(
        "DRAM ----------> M: 4", "DRAM ----------> M: 4, N: 4")
    m = parse(batched)
    assert any("batch N = 4" in r for r in unbuildable_features(m))


def test_a_tiled_output_is_refused_because_the_drain_holds_one_tile():
    """`sdrain.v` allocates cols*2 arrays of n_pos words for ONE tile and the
    host invokes the kernel once, so a mapping that splits P or Q across the
    on-chip store would have to be run once per tile."""
    text = ("Computation: {M: 7, C: 7, P: 8, Q: 8, R: 1, S: 1}\n"
            "Mapping:\nDRAM ----------> Q: 2\n"
            "BRAM ----------> P: 8, Q: 4\n"
            "SACols --------> M: 7\nSARows --------> C: 7\n")
    m = parse(text)
    assert not m.validate(), m.validate()
    reasons = unbuildable_features(m)
    assert any("TILED" in r for r in reasons), reasons


# ── S1.Q1: the round trip ──────────────────────────────────────────────────

_RT_BUNDLES = [
    "/scratch/dguarnizo/stage1/e7a",
    "/scratch/dguarnizo/stage1/e8_6x32",
    "/scratch/dguarnizo/e5/vgg_conv1_1",
    "/scratch/dguarnizo/e5/stride2_stem",
    "/scratch/dguarnizo/e5/dilated_s3_d4",
    "/scratch/dguarnizo/e5/batched_N4",
]


@pytest.mark.parametrize("bundle", _RT_BUNDLES)
def test_parse_print_parse_is_a_fixed_point_on_real_factorflow_output(bundle):
    """the specification S1.Q1, the half that did not exist.

    S1.Q1 asks for both directions -- "`print(parse(tagged block))` equals the
    tagged block up to whitespace, and `parse(print(m)) == m`" -- and only parse
    existed. That is the wrong half to have alone: the parser is the component
    that produced the most defects in this project, and every one of them was
    information being LOST on the way in (a dropped `BRAM` level, a silently
    dropped batch N, an ignored `Coupling:` line, the wrong block selected,
    `SACols Q:2` accepted). A round trip is what detects loss -- whatever the
    parser drops cannot be printed back.

    It earned itself immediately. The first `to_block` emitted the factor block
    only, and the round trip failed on every real FactorFlow output because the
    `Computation:` and `Coupling:` lines were missing -- taking the workload
    extents, the batch and every stride and dilation with them. A round trip
    that omitted those would have exercised everything EXCEPT the bugs.

    The bundles here are deliberately the awkward ones: stride-2, dilated and
    batched, plus a 9x8 and a 6x32 geometry.
    """
    b = pathlib.Path(bundle)
    if not (b / "FF_output.txt").exists():
        pytest.skip(f"{bundle} absent")
    spec = json.loads((b / "mapping.json").read_text())
    wl = {k: v for k, v in spec["workload"].items() if k in "MCPQRS"}
    m = parse((b / "FF_output.txt").read_text(), wl)
    m2 = parse(m.to_block(), wl)

    nz = lambda mm: {k: v for k, v in mm.levels.items() if v}
    assert nz(m) == nz(m2), "a level's factors did not survive the round trip"
    assert [l for l in m.order if m.levels.get(l)] == \
           [l for l in m2.order if m2.levels.get(l)], "level ORDER changed"
    assert (m.rows, m.cols) == (m2.rows, m2.cols)
    assert m.workload == m2.workload, "the Computation line was lost"
    assert m.scales == m2.scales, "a stride or dilation was lost"
    assert m.input_extent() == m2.input_extent()


def test_the_round_trip_would_catch_a_dropped_stride():
    """Guards the guard: if `to_block` stopped emitting `Coupling:`, the strides
    would vanish and this test must notice. Built by printing without it."""
    m = parse(
        "Computation: x -> comp: {M: 64, C: 3, P: 112, Q: 112, R: 7, S: 7, "
        "N: 1, Pstride: 2, Qstride: 2, Rdilation: 1, Sdilation: 1}\n"
        "Coupling: x -> coupling: dims: NMPQCRS, in_coupling: "
        "[N][C][Pstride*P+Rdilation*R][Qstride*Q+Sdilation*S], "
        "w_coupling: [M][C][R][S], out_coupling: [N][M][P][Q]\n"
        "Mapping:\n"
        "DRAM ----------> M: 8\nSACols --------> M: 8\n"
        "SARows --------> S: 7, C: 3, R: 7\n",
        {"M": 64, "C": 3, "P": 112, "Q": 112, "R": 7, "S": 7})
    assert m.scale("Pstride") == 2
    # the full print keeps it
    assert parse(m.to_block(), m.workload).scale("Pstride") == 2
    # a print WITHOUT the coupling line loses it -- which is the failure mode
    factors_only = "Mapping:\n" + m.to_block().split("Mapping:\n", 1)[1]
    assert parse(factors_only, m.workload).scale("Pstride") == 1, \
        "if this ever returns 2, the stride is coming from somewhere else and " \
        "the round trip is no longer testing the Coupling line"
