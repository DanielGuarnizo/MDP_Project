"""Why FactorFlow's printed mapping and the deployed one differ only by a relabelling.

SCOPE, STATED HONESTLY
  This file does NOT run FactorFlow. It compares two RECORDED mapping blocks and
  checks that the difference between them is a symmetry of the computation. Its
  previous docstring claimed it "pins that down so the claim cannot rot
  silently -- if the generator, the mesh choice or the workload moves, it fails
  here". That was false: comparing two literals cannot detect drift in any of
  those. `tests/test_ff_arch_build.py` runs the real search and checks the
  invariants, and that is where drift is caught.

  What this file is still good for is the ARGUMENT -- that putting S in the rows
  and R at DRAM is the same mapping as the reverse, which is not obvious and
  which a reader of the paper will want justified.

WHAT EQUIVALENCE MEANS HERE
  FactorFlow puts S at DRAM and R in the rows; we put R at DRAM and S in the
  rows. With R = S = 3 and P = Q = 56 and the input coupling [C][P+R][Q+S], the
  simultaneous exchange (R,S) -> (S,R) and (P,Q) -> (Q,P) is an automorphism of
  the computation, so the two are the same mapping relabelled. The assertions
  check the quantities that must therefore agree exactly.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from codegen.ff_mapping import parse                      # noqa: E402
from codegen.mapping_check import compare_geometry        # noqa: E402

WL = {"M": 64, "C": 64, "P": 56, "Q": 56, "R": 3, "S": 3}

# Recorded from a FactorFlow run on the derived 192-PE architecture (#127).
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


def test_the_temporal_count_is_the_mac_floor_and_nothing_more():
    """602,112 = MACs / PEs.

    This is the number `mapping_to_hw.py` records as `predicted_cycles` and that
    the paper calls "the count the mapping predicts". It is an arithmetic
    identity, NOT a prediction of FactorFlow's cost model: FF's own `Latency`
    for the architecture that models this hardware is 662,006 (see
    tests/test_ff_arch_build.py), and the board's hardware `run` counter is
    721,962. Conflating the three is how the project came to believe FF's
    latency was the temporal count.
    """
    m = parse(SHIPPED, WL)
    assert m.temporal_iterations() == m.macs() // m.pes == 602_112
