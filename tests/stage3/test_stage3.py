"""Stage 3: measured routability of the RTL that was actually generated.

These tests do not run Vivado. They pin the parts that decide what a
measurement MEANS -- how the report is read, what the measurement is judged
against, and which modules are included -- because those are the parts that
have been got wrong before and that a synthesis run cannot catch.
"""
from __future__ import annotations

import json
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from codegen import feasibility  # noqa: E402
from codegen import stage3  # noqa: E402


# --------------------------------------------------------------------------
# reading the report
# --------------------------------------------------------------------------
# REAL Vivado output, copied verbatim from
# deploy/systolic_bpe12b/stage3/util_systolic_mesh.rpt (2024.2, OOC).
#
# The previous version of this test used a report I had written myself, and so
# confirmed only my own assumption about the format. It missed the one thing
# that mattered: Vivado labels the LUT row `CLB LUTs*`, with a footnote
# asterisk. The parser matched the label exactly, read LUT = 0, and stage 3
# called a 192-PE design ROUTABLE at 27.6% of the ceiling without having
# measured it. Fixtures for a tool's output must come FROM the tool.
OOC_RPT = """
1. CLB Logic
------------

+----------------------------+--------+-------+------------+-----------+-------+
|          Site Type         |  Used  | Fixed | Prohibited | Available | Util% |
+----------------------------+--------+-------+------------+-----------+-------+
| CLB LUTs*                  | 159691 |     0 |          0 |   1303680 | 12.25 |
|   LUT as Logic             | 135451 |     0 |          0 |   1303680 | 10.39 |
|   LUT as Memory            |  24240 |     0 |          0 |    600960 |  4.03 |
|     LUT as Distributed RAM |  24240 |     0 |            |           |       |
|     LUT as Shift Register  |      0 |     0 |            |           |       |
| CLB Registers              |  81236 |     0 |          0 |   2607360 |  3.12 |
|   Register as Flip Flop    |  81236 |     0 |          0 |   2607360 |  3.12 |
|   Register as Latch        |      0 |     0 |          0 |   2607360 |  0.00 |
| CARRY8                     |  10200 |     0 |          0 |    162960 |  6.26 |
+----------------------------+--------+-------+------------+-----------+-------+
* Warning! The Final LUT count, after physical optimizations and full implementation, is typically lower.
Warning! LUT value is adjusted to account for LUT combining.

+-----------+------+-------+------------+-----------+-------+
| Site Type | Used | Fixed | Prohibited | Available | Util% |
+-----------+------+-------+------------+-----------+-------+
| DSPs      |  384 |     0 |          0 |      9024 |  4.26 |
+-----------+------+-------+------------+-----------+-------+

+-------------------+------+-------+------------+-----------+-------+
|     Site Type     | Used | Fixed | Prohibited | Available | Util% |
+-------------------+------+-------+------------+-----------+-------+
| Block RAM Tile    |    0 |     0 |          0 |      2016 |  0.00 |
+-------------------+------+-------+------------+-----------+-------+
"""

# The same data with an implementation run's column layout: the second data
# column is `Fixed`, not `Available`. An index-based parser reads 10,000 LUT
# here and reports a design 16x smaller than it is.
IMPL_RPT = """
| CLB LUTs*     | 159691 | 10000 | 0 | 1303680 | 12.25 |
| CLB Registers |  81236 | 20000 | 0 | 2607360 |  3.12 |
| DSPs          |    384 |     0 | 0 |    9024 |  4.26 |
| Block RAM Tile|      0 |     0 | 0 |    2016 |  0.00 |
"""


def test_the_footnote_asterisk_on_the_lut_label_is_tolerated(tmp_path):
    """`CLB LUTs*` must read as the LUT count.

    This is the defect that produced a false ROUTABLE verdict: it missed ONLY
    the LUT row, because Registers, DSPs and Block RAM carry no marker, so the
    report looked parsed and the dominant resource read as zero.
    """
    p = tmp_path / "m.rpt"
    p.write_text(OOC_RPT)
    u = stage3.parse_util(p)
    assert u["lut"] == 159691, "the asterisked LUT label was not read"
    assert u["lut_logic"] == 135451
    assert u["lut_mem"] == 24240
    assert u["ff"] == 81236
    assert u["dsp"] == 384


def test_the_report_is_read_by_label_not_by_column(tmp_path):
    """Both layouts must give the same `Used` figures.

    The second report's second data column is `Fixed`, not `Available`. An
    index-based parser reads 10,000 LUT there and reports a design 14x smaller
    than it is.
    """
    a = tmp_path / "ooc.rpt"
    b = tmp_path / "impl.rpt"
    a.write_text(OOC_RPT)
    b.write_text(IMPL_RPT)
    ua, ub = stage3.parse_util(a), stage3.parse_util(b)
    for k in ("lut", "ff", "dsp", "bram"):
        assert ua[k] == ub[k], f"{k} differs between column layouts"
    assert ua["lut"] == 159691
    assert ua["dsp"] == 384


def test_a_missing_row_reads_as_zero_not_as_an_exception(tmp_path):
    """`Block RAM Tile` is absent from some OOC reports; 0 is the honest read.

    It must not raise: a module genuinely using no BRAM and a module whose row
    is missing are the same measurement here, and the mesh legitimately uses
    none.
    """
    p = tmp_path / "x.rpt"
    p.write_text("| CLB LUTs | 10 | 0 | 0 | 100 | 1.0 |\n")
    assert stage3.parse_util(p)["bram"] == 0.0
    assert stage3.parse_util(p)["lut"] == 10.0


# --------------------------------------------------------------------------
# what the measurement is judged against
# --------------------------------------------------------------------------
def _measured(lut: float, ff: float = 75_092.0, dsp: float = 384.0,
              bram: float = 323.0) -> dict:
    return {"systolic_mesh": {"lut": lut, "ff": ff, "dsp": dsp, "bram": 0.0},
            "sfeed": {"lut": 0.0, "ff": 0.0, "dsp": 6.0, "bram": 0.0},
            "sdrain": {"lut": 0.0, "ff": 0.0, "dsp": 0.0, "bram": bram}}


def test_the_platform_share_is_added_before_the_ceiling_is_applied():
    """The kernel does not get the whole device.

    `PLATFORM_LUT` is the `Fixed` column of the in-shell routed reports. Judging
    a kernel-only measurement against the full ceiling would pass a design that
    has no room for the shell it has to live in.
    """
    v = stage3.routability(_measured(138_306.0), rows=12, cols=16)
    assert v["measured_lut_with_platform"] == (
        138_306.0 + feasibility.PLATFORM_LUT)
    assert v["lut_ceiling"] == (
        feasibility.DEVICE["lut"] * feasibility.ROUTABLE_LUT_FRACTION)


def test_the_ceiling_is_the_measured_routable_fraction_not_capacity():
    """A design at 60% of raw LUT capacity must be refused, not accepted.

    Capacity is not routability: builds at or above ~35% device LUT failed on
    WIRES. `ROUTABLE_LUT_FRACTION` is that measurement, and stage 3 may not
    quietly use a looser bound than the one the routed anchors were judged by.
    """
    huge = feasibility.DEVICE["lut"] * 0.60 - feasibility.PLATFORM_LUT
    v = stage3.routability(_measured(huge), rows=12, cols=16)
    assert not v["routable"]
    assert v["worst"] == "lut"


def test_a_refusal_names_the_worst_resource_and_by_how_much():
    # a plausible LUT figure with an impossible DSP count, so the verdict turns
    # on DSP rather than tripping the "that is not a measurement" guard
    v = stage3.routability(_measured(159_691.0, dsp=99_999.0), rows=12, cols=16)
    assert not v["routable"]
    assert v["worst"] == "dsp"
    assert v["factor"] > 1.0


def test_a_lut_total_of_zero_is_refused_as_a_failed_measurement():
    """Zero is the most comfortable number there is: it passes every ceiling.

    A parse that misses the LUT row returns 0, and stage 3 then reported a
    192-PE design ROUTABLE at 27.6% without having measured it. A mesh cannot
    cost no LUTs, and it cannot cost fewer LUTs than it has DSPs.
    """
    v = stage3.routability(_measured(0.0), rows=12, cols=16)
    assert not v["routable"]
    assert v["worst"] == "measurement"
    assert "not parsed" in v["measurement_failed"]

    # and the subtler form: a nonzero but impossible reading
    v2 = stage3.routability(_measured(100.0, dsp=424.0), rows=12, cols=16)
    assert not v2["routable"]
    assert v2["worst"] == "measurement"


def test_the_bambu_datapath_measures_cheaper_than_the_fp32_model_predicts():
    """The model is calibrated on fp_mac designs and over-prices Bambu RTL.

    Measured for systolic_bpe12b: 203,650 LUT for the kernel against the
    model's 262,870 -- a ratio of 1.291x. The ratio is recorded rather than
    hidden, because a biased model that REFUSES routable designs is the failure
    mode here, and the bias is a re-calibration input, not an error.
    """
    v = stage3.routability(_measured(138_306.0), rows=12, cols=16)
    assert v["model_over_measured_lut"] > 1.0, (
        "the fp_mac-calibrated model should over-price the Bambu datapath")
    assert v["predicted"]["lut"] == feasibility.estimate(192, 16)["lut"]


# --------------------------------------------------------------------------
# which modules are measured
# --------------------------------------------------------------------------
def test_platform_glue_is_not_synthesised_out_of_context():
    """`top_level` and the translator are already inside PLATFORM_LUT.

    Measuring them again and adding them to the total double-counts the AXI
    plumbing, which is the largest single block of fixed logic in the design.
    """
    assert stage3.DESIGN_TOPS == ("systolic_mesh", "sfeed", "sdrain")
    for glue in ("top_level", "top_level_translator", "panda_wrapper"):
        assert glue not in stage3.DESIGN_TOPS


def test_the_vendor_ip_is_read_only_when_the_rtl_uses_it():
    """A Bambu design has no vendor IP; `read_ip` would be dead work.

    It is not merely slow -- `generate_target` on an IP nothing references
    fails outright if the IP directory has moved, which would turn a clean
    measurement into an unexplained synthesis error.
    """
    with_ip = stage3._tcl("systolic_mesh", need_fp_mac=True)
    without = stage3._tcl("systolic_mesh", need_fp_mac=False)
    assert "read_ip" in with_ip and "generate_target" in with_ip
    assert "read_ip" not in without and "generate_target" not in without
    # the rest of the script must be identical
    assert "synth_design -top systolic_mesh" in without
    assert "-mode out_of_context" in without


# --------------------------------------------------------------------------
# the CLI's contract
# --------------------------------------------------------------------------
def test_it_refuses_a_deploy_with_no_provenance(tmp_path):
    """rows/cols/n_pos come from the deploy's own provenance, never guessed.

    Re-deriving them would let stage 3 measure one geometry and judge it as
    another -- the class of inconsistency that put `n_pos = 50,176` against
    `[0:3135]` arrays in a VGG deploy.
    """
    d = tmp_path / "dep"
    (d / "src").mkdir(parents=True)
    (d / "src" / "x.v").write_text("module x; endmodule\n")
    with pytest.raises(SystemExit) as e:
        stage3.main(["--deploy", str(d)])
    assert "provenance" in str(e.value)


def test_skip_ooc_needs_a_previous_measurement(tmp_path):
    d = tmp_path / "dep"
    (d / "src").mkdir(parents=True)
    (d / "src" / "x.v").write_text("module x; endmodule\n")
    (d / "provenance.json").write_text(json.dumps(
        {"rows": 12, "cols": 16, "precision": "fp32",
         "rtl_switches": {"npos_max": 3136}}))
    with pytest.raises(SystemExit) as e:
        stage3.main(["--deploy", str(d), "--skip-ooc"])
    assert "ooc.json" in str(e.value)


def test_a_refusal_is_exit_2_and_a_json_naming_it(tmp_path):
    """The stage-1 convention: exit 2 plus a file naming what failed."""
    d = tmp_path / "dep"
    (d / "src").mkdir(parents=True)
    (d / "src" / "x.v").write_text("module x; endmodule\n")
    (d / "provenance.json").write_text(json.dumps(
        {"rows": 12, "cols": 16, "precision": "fp32",
         "rtl_switches": {"npos_max": 3136}}))
    out = d / "stage3"
    out.mkdir()
    (out / "ooc.json").write_text(json.dumps(
        _measured(feasibility.DEVICE["lut"] * 0.60)))
    rc = stage3.main(["--deploy", str(d), "--skip-ooc"])
    assert rc == 2
    v = json.loads((out / "stage3.json").read_text())
    assert v["routable"] is False
    assert v["worst"] == "lut"


def test_a_pass_is_exit_0_and_does_not_build_unless_asked(tmp_path):
    """Measuring must never start a 4-8 hour build as a side effect."""
    d = tmp_path / "dep"
    (d / "src").mkdir(parents=True)
    (d / "src" / "x.v").write_text("module x; endmodule\n")
    (d / "provenance.json").write_text(json.dumps(
        {"rows": 12, "cols": 16, "precision": "fp32",
         "rtl_switches": {"npos_max": 3136}}))
    out = d / "stage3"
    out.mkdir()
    (out / "ooc.json").write_text(json.dumps(_measured(138_306.0)))
    rc = stage3.main(["--deploy", str(d), "--skip-ooc"])
    assert rc == 0
    v = json.loads((out / "stage3.json").read_text())
    assert v["routable"] is True
    assert "bitstream" not in v, "measuring must not launch a build"
