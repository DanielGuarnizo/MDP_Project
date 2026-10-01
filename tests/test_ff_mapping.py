"""The mapping parser and equivalence checker, pinned to FF's real ex12 output."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parents[1] / "src"))
from codegen.ff_mapping import parse
from codegen.mapping_check import (expected_geometry, compare_geometry,
                                   assignment_table, gen_mapping_header)
from codegen.feasibility import check_mapping

# FF's actual output for ex12 on the mesh=14 architecture.
FF_EX12 = """
DRAM ----------> P: 4, Q: 8
BRAM ----------> C: 2, M: 2, P: 14
SACols --------> Q: 7, M: 2
SARows --------> S: 3, C: 4
InRegister ----
WRegister -----> C: 8, R: 3
OutRegister ---> M: 16
Compute -------
"""
WL = dict(M=64, C=64, P=56, Q=56, R=3, S=3)


def test_mapping_is_self_consistent():
    m = parse(FF_EX12, WL)
    assert m.validate() == [], m.validate()
    # Every dimension's factors must multiply back to its extent.
    assert m.rows == 12 and m.cols == 14 and m.pes == 168


def test_temporal_iterations_match_ffs_own_latency():
    # FF reported "Max Latency: 688128cc" for this mapping. Deriving the same
    # number independently from the factors confirms FF's latency IS the
    # temporal iteration count, i.e. it assumes 100% PE utilisation.
    m = parse(FF_EX12, WL)
    assert m.temporal_iterations() == 688_128
    assert m.pes * m.temporal_iterations() == m.macs() == 115_605_504


def test_spatial_levels_split_reduction_from_output():
    # Rows must carry only reduction dims and cols only output dims, or a
    # reducing-rows mesh cannot host the mapping.
    m = parse(FF_EX12, WL)
    assert set(m.levels["SARows"]) <= {"C", "R", "S"}
    assert set(m.levels["SACols"]) <= {"M", "P", "Q"}
    assert compare_geometry(m, 12, 14) == []


def test_checker_rejects_the_mesh_we_actually_built():
    # The 4x4 that ran bit-exact on hardware does NOT implement this mapping.
    # A golden comparison cannot see that; this must.
    m = parse(FF_EX12, WL)
    problems = compare_geometry(m, 4, 4)
    assert len(problems) == 2 and all("!=" in p for p in problems)


def test_per_pe_assignment_covers_every_pe_once():
    m = parse(FF_EX12, WL)
    t = assignment_table(m)
    assert len(t) == 168
    assert len({(r, c) for r, c, _ in t}) == 168
    # Indices must stay inside the factors they decode.
    for _, _, a in t:
        assert 0 <= a["row_S"] < 3 and 0 <= a["row_C"] < 4
        assert 0 <= a["col_Q"] < 7 and 0 <= a["col_M"] < 2


def test_header_carries_the_geometry_into_verilog():
    m = parse(FF_EX12, WL)
    h = gen_mapping_header(m)
    for want in ("localparam FF_ROWS = 12;", "localparam FF_COLS = 14;",
                 "FF_ROW_S = 3", "FF_COL_Q = 7", "FF_OUTREGISTER_M = 16"):
        assert want in h, want


def test_mapping_is_feasible_but_the_shipped_arch_is_not():
    m = parse(FF_EX12, WL)
    assert check_mapping(m).feasible
    shipped = parse(FF_EX12.replace("Q: 7, M: 2", "Q: 8, M: 8")
                           .replace("S: 3, C: 4", "C: 16, M: 4"), WL)
    assert not check_mapping(shipped).feasible
