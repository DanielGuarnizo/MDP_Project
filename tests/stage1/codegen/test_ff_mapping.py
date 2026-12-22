"""The mapping parser and the equivalence checker.

THE FIXTURE CHANGED ON 2026-10-16, AND WHY MATTERS
  This file used to use one recorded FactorFlow output for every case:

      SACols --------> Q: 7, M: 2

  That is a real FactorFlow output, but it came from the `mesh=14`
  architecture with a staging BRAM level -- the one deleted in Step 0 because
  it declared `SACols dims=['Q','M']`. **Columns cannot carry Q.** A row
  broadcasts its activation east, so two columns see the same activation and
  can differ only by weight, i.e. only by M.

  And the test asserted `compare_geometry(m, 12, 14) == []`, i.e. that this
  mapping is ACCEPTABLE. So a test was pinning the permissive bug in place:
  `compare_geometry` allowed columns to carry any of (M,P,Q), the architecture
  produced exactly such a mapping, and the test certified it. That is the
  G21 class of failure with a green tick on it.

  So the recorded block is kept, as a NEGATIVE fixture -- it is the most
  valuable example in the file precisely because it is what must be refused --
  and the positive cases now use the deployed mapping.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[3] / "src"))
from codegen.ff_mapping import parse
from codegen.mapping_check import (expected_geometry, compare_geometry,
                                   assignment_table, gen_mapping_header,
                                   unbuildable_features)
from codegen.feasibility import check_mapping

WL = dict(M=64, C=64, P=56, Q=56, R=3, S=3)

# The deployed 192-PE mapping: 12 rows reducing (C,R,S), 16 columns of M.
DEPLOYED = """
DRAM ----------> M: 4
BRAM ----------> R: 3, C: 16, Q: 56, P: 56
SACols --------> M: 16
SARows --------> S: 3, C: 4
"""

# A real FactorFlow output from the DELETED mesh=14 architecture. Columns carry
# Q, which this mesh family cannot host. Kept as the negative case.
UNBUILDABLE_Q_ON_COLS = """
DRAM ----------> P: 4, Q: 8
BRAM ----------> C: 2, M: 2, P: 14
SACols --------> Q: 7, M: 2
SARows --------> S: 3, C: 4
InRegister ----
WRegister -----> C: 8, R: 3
OutRegister ---> M: 16
Compute -------
"""


# ── the deployed mapping ───────────────────────────────────────────────────

def test_mapping_is_self_consistent():
    m = parse(DEPLOYED, WL)
    assert m.validate() == [], m.validate()
    assert m.rows == 12 and m.cols == 16 and m.pes == 192


def test_the_temporal_count_is_the_mac_floor_not_factorflows_latency():
    """This used to be called `test_temporal_iterations_match_ffs_own_latency`
    and its comment read "FF reported Max Latency: 688128cc ... confirms FF's
    latency IS the temporal iteration count".

    THAT GENERALISATION IS FALSE. FactorFlow's `Latency` is the maximum over
    levels of a bandwidth-bound cost. It equals the temporal count only when no
    level is bandwidth-bound. For the architecture that models this hardware it
    is 662,006 against a temporal count of 602,112, and the board's hardware
    `run` counter is 721,962 -- three different quantities.
    """
    m = parse(DEPLOYED, WL)
    assert m.temporal_iterations() == 602_112 == m.macs() // m.pes
    assert m.pes * m.temporal_iterations() == m.macs() == 115_605_504


def test_spatial_levels_split_reduction_from_output():
    m = parse(DEPLOYED, WL)
    assert set(m.levels["SARows"]) <= {"C", "R", "S"}
    assert set(m.levels["SACols"]) == {"M"}, "columns carry M and nothing else"
    assert compare_geometry(m, 12, 16) == []


def test_checker_rejects_a_mesh_that_does_not_match_the_mapping():
    """The 4x4 that ran bit-exact on hardware does NOT implement this mapping.
    A golden comparison cannot see that; this must."""
    m = parse(DEPLOYED, WL)
    problems = compare_geometry(m, 4, 4)
    assert len(problems) == 2 and all("!=" in p for p in problems), problems


def test_per_pe_assignment_covers_every_pe_once():
    m = parse(DEPLOYED, WL)
    t = assignment_table(m)
    assert len(t) == 192
    assert len({(r, c) for r, c, _ in t}) == 192
    for _, _, a in t:
        assert 0 <= a["row_S"] < 3 and 0 <= a["row_C"] < 4
        assert 0 <= a["col_M"] < 16


def test_header_carries_the_geometry_into_verilog():
    m = parse(DEPLOYED, WL)
    h = gen_mapping_header(m)
    for want in ("localparam FF_ROWS = 12;", "localparam FF_COLS = 16;",
                 "FF_ROW_S = 3", "FF_COL_M = 16", "FF_BRAM_C = 16"):
        assert want in h, want


def test_the_deployed_mapping_is_feasible():
    assert check_mapping(parse(DEPLOYED, WL)).feasible


# ── the negative case: what must be refused ────────────────────────────────

def test_columns_carrying_q_are_refused():
    """The mapping the deleted mesh=14 architecture produced. It parses, it is
    self-consistent, and it fits the device -- and it still cannot be built,
    because a row broadcasts its activation east."""
    m = parse(UNBUILDABLE_Q_ON_COLS, WL)
    assert m.validate() == [], "self-consistent; the MESH FAMILY is the problem"
    assert m.rows == 12 and m.cols == 14
    assert check_mapping(m).feasible, "and it fits the device, which is the trap"

    problems = compare_geometry(m, 12, 14)
    assert problems, "this must NOT be accepted"
    assert any("SACols carries ['Q']" in p for p in problems), problems


def test_a_mapping_the_device_cannot_hold_is_refused():
    shipped = parse(UNBUILDABLE_Q_ON_COLS.replace("Q: 7, M: 2", "Q: 8, M: 8")
                                         .replace("S: 3, C: 4", "C: 16, M: 4"), WL)
    assert not check_mapping(shipped).feasible
