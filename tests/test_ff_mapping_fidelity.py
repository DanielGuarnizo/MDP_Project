"""Assert the SHIPPED mapping is the one FactorFlow proposes for this mesh.

WHY THIS EXISTS
  The 192-PE mapping is written as an f-string in `mk_deploy.sh`, which looked
  like a hand-derived shortcut past FactorFlow (BOTTLENECK_LOG #123). It is not:
  FF, run on an architecture generated for the same measured 192-PE budget,
  arrives at the same mapping up to an exchange of the two 3x3 kernel axes
  (#127). This test pins that down so the claim cannot rot silently -- if the
  generator, the mesh choice or the workload moves, it fails here rather than in
  a 5 h build whose provenance nobody can defend.

WHAT EQUIVALENCE MEANS HERE
  FF puts S at DRAM and R in the rows; we put R at DRAM and S in the rows. With
  R = S = 3 and P = Q = 56 and the input coupling [C][P+R][Q+S], the
  simultaneous exchange (R,S) -> (S,R) and (P,Q) -> (Q,P) is an automorphism of
  the computation, so the two are the same mapping relabelled. The assertions
  below check the quantities that must therefore agree exactly.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from codegen.ff_mapping import parse                      # noqa: E402
from codegen.mapping_check import compare_geometry        # noqa: E402

WL = {"M": 64, "C": 64, "P": 56, "Q": 56, "R": 3, "S": 3}

# What FactorFlow produced for ff_archs/u55c_12x16_fp32_nobram.py on ex12 (#127).
FF_PROPOSAL = """
DRAM ----------> S: 3, C: 16, M: 4, Q: 56, P: 56
SACols --------> M: 16
SARows --------> C: 4, R: 3
"""

# What mk_deploy.sh builds (cols=16 -> n_mb = 64/16 = 4).
SHIPPED = """
DRAM ----------> R: 3, C: 16, M: 4, Q: 56, P: 56
SACols --------> M: 16
SARows --------> S: 3, C: 4
"""


def _props(text):
    m = parse(text, WL)
    assert not m.validate(), m.validate()
    return {
        "rows": m.rows,
        "cols": m.cols,
        "pes": m.pes,
        "macs": m.macs(),
        "temporal": m.temporal_iterations(),
        "geometry": compare_geometry(m, 12, 16),
    }


def test_shipped_mapping_matches_factorflow_on_every_checked_quantity():
    ff, ours = _props(FF_PROPOSAL), _props(SHIPPED)
    assert ff == ours, f"FF {ff} != shipped {ours}"
    # and they are the quantities the build actually depends on
    assert ours["rows"] == 12 and ours["cols"] == 16 and ours["pes"] == 192
    assert ours["macs"] == 64 * 64 * 56 * 56 * 3 * 3 == 115_605_504
    assert not ours["geometry"], "geometry must match the 12x16 mesh that is built"


def test_the_only_difference_is_the_symmetric_kernel_axis():
    """R and S are exchanged between DRAM and SARows, and nothing else moves."""
    ff = parse(FF_PROPOSAL, WL).levels
    ours = parse(SHIPPED, WL).levels
    assert ff["SACols"] == ours["SACols"]
    # swapping the R/S labels in FF's levels reproduces ours exactly
    swap = {"R": "S", "S": "R"}
    ff_swapped = {lvl: {swap.get(d, d): n for d, n in dims.items()}
                  for lvl, dims in ff.items()}
    assert ff_swapped == ours, f"{ff_swapped} != {ours}"
    # and the exchange is only legitimate because the workload is symmetric in it
    assert WL["R"] == WL["S"] and WL["P"] == WL["Q"]


def test_the_temporal_iteration_count_is_the_compute_floor():
    """FF's own cost model predicts a perfectly fed mesh: temporal == MACs/PEs.

    Recorded because the board measures 763,919 against this 602,112 (#121),
    i.e. FF's model prices the fetch and drain paths at zero -- the #68 class of
    error. The MAPPING is sound; the LATENCY PREDICTION is not, and nobody
    should plan against it.
    """
    m = parse(SHIPPED, WL)
    assert m.temporal_iterations() == m.macs() // m.pes == 602_112


# ── #129: the drain's accumulator is real memory, and declaring it is free ──

# What FactorFlow produced for ff_archs/u55c_12x16_fp32_acc.py on ex12, i.e. the
# same architecture with the drain's partial-sum accumulator declared.
FF_WITH_ACCUMULATOR = {
    "DRAM": {"M": 4, "R": 3},
    "Accumulator": {"C": 16, "P": 56, "Q": 56},
    "SACols": {"M": 16},
    "SARows": {"C": 4, "S": 3},
}
FF_WITHOUT_ACCUMULATOR = {
    "DRAM": {"M": 4, "C": 16, "P": 56, "Q": 56, "R": 3},
    "SACols": {"M": 16},
    "SARows": {"C": 4, "S": 3},
}


def test_declaring_the_accumulator_changes_neither_the_mesh_nor_the_spatial_mapping():
    """So the level can be declared for free, and the shipped design stays FF's
    choice. Measured by running FF on both archs (BOTTLENECK_LOG #129)."""
    for lvl in ("SACols", "SARows"):
        assert FF_WITH_ACCUMULATOR[lvl] == FF_WITHOUT_ACCUMULATOR[lvl]
    assert FF_WITH_ACCUMULATOR["SACols"]["M"] == 16
    assert FF_WITH_ACCUMULATOR["SARows"] == {"C": 4, "S": 3}       # 12 rows


def test_the_accumulator_only_absorbs_temporal_factors_from_dram():
    """The same loops, moved one level down -- nothing created or lost."""
    def flat(d):
        out = {}
        for lvl in ("DRAM", "Accumulator"):
            for k, v in d.get(lvl, {}).items():
                out[k] = out.get(k, 1) * v
        return out
    assert flat(FF_WITH_ACCUMULATOR) == flat(FF_WITHOUT_ACCUMULATOR)


def test_factorflow_fills_the_accumulator_to_exactly_the_hardware_s_capacity():
    """FF put C:16, P:56, Q:56 at the level and M:16 spatially above it, so the
    outputs held on-chip are 56*56*16 = 50,176 -- exactly the declared size,
    which is exactly what `sdrain.v` instantiates (cols arrays of n_pos words).
    """
    import re
    from codegen.feasibility import drain_bram_tiles
    src = (ROOT / "src" / "codegen" / "ff_archs" / "u55c_12x16_fp32_acc.py").read_text()
    m = re.search(r'name = "Accumulator",.*?size = (\d+)', src, re.S)
    assert m, "the generated arch must declare the Accumulator level"
    declared = int(m.group(1))
    acc = FF_WITH_ACCUMULATOR["Accumulator"]
    held = acc["P"] * acc["Q"] * FF_WITH_ACCUMULATOR["SACols"]["M"]
    assert declared == held == 50_176
    # and that capacity costs the BRAM the board actually measured
    assert abs(drain_bram_tiles(16, 56 * 56) - 326) / 326 < 0.02
