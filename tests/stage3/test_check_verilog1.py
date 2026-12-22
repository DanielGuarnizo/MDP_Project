"""Tests for the parametric verilog-1 checker.

Every fixture here is SYNTHETIC Verilog written for the test. The point of the
checker is that it reads any design, so pinning it against one real design
would test the opposite of what it claims; and the structural path's RTL is
reference material that this must not depend on.

The cases that matter are the ones that were wrong before being written down:
hierarchy multiplication, nested arithmetic units, and the three ways a
measurement can be implausible while passing every ceiling.
"""
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "src"))

from codegen import check_verilog1 as cv  # noqa: E402
from codegen import feasibility  # noqa: E402


def write(d: pathlib.Path, name: str, body: str) -> None:
    (d / name).write_text(body)


# --------------------------------------------------------------- the fixtures

# Shape of the Bambu design: a top holding 16 lanes, each lane holding 12
# multipliers, each multiplier holding one integer mantissa multiply. The
# counts are deliberately the real ones, because 16*12 = 192 and
# 16 + 16*11 = 192 coincide and a parser can get one right while botching the
# other.
BAMBU_SHAPE = """
module ui_mult_expr_FU (input clk, input [23:0] a, input [23:0] b,
                        output [47:0] y);
  assign y = a * b;
endmodule

module __float_mule8m23b_127nih (input clk, input [31:0] a, input [31:0] b,
                                 output [31:0] y);
  ui_mult_expr_FU mant (.clk(clk), .a(a[23:0]), .b(b[23:0]), .y());
  assign y = a;
endmodule

module __float_adde8m23b_127nih (input clk, input [31:0] a, input [31:0] b,
                                 output [31:0] y);
  assign y = a;  // behavioural stand-in
endmodule

module col_dot (input clk, output [31:0] y);
  // 12 multipliers and 11 adders per lane
  __float_mule8m23b_127nih m0 (.clk(clk), .a(32'd0), .b(32'd0), .y());
  __float_mule8m23b_127nih m1 (.clk(clk), .a(32'd0), .b(32'd0), .y());
  __float_mule8m23b_127nih m2 (.clk(clk), .a(32'd0), .b(32'd0), .y());
  __float_mule8m23b_127nih m3 (.clk(clk), .a(32'd0), .b(32'd0), .y());
  __float_mule8m23b_127nih m4 (.clk(clk), .a(32'd0), .b(32'd0), .y());
  __float_mule8m23b_127nih m5 (.clk(clk), .a(32'd0), .b(32'd0), .y());
  __float_mule8m23b_127nih m6 (.clk(clk), .a(32'd0), .b(32'd0), .y());
  __float_mule8m23b_127nih m7 (.clk(clk), .a(32'd0), .b(32'd0), .y());
  __float_mule8m23b_127nih m8 (.clk(clk), .a(32'd0), .b(32'd0), .y());
  __float_mule8m23b_127nih m9 (.clk(clk), .a(32'd0), .b(32'd0), .y());
  __float_mule8m23b_127nih mA (.clk(clk), .a(32'd0), .b(32'd0), .y());
  __float_mule8m23b_127nih mB (.clk(clk), .a(32'd0), .b(32'd0), .y());
  __float_adde8m23b_127nih a0 (.clk(clk), .a(32'd0), .b(32'd0), .y());
  __float_adde8m23b_127nih a1 (.clk(clk), .a(32'd0), .b(32'd0), .y());
  __float_adde8m23b_127nih a2 (.clk(clk), .a(32'd0), .b(32'd0), .y());
  __float_adde8m23b_127nih a3 (.clk(clk), .a(32'd0), .b(32'd0), .y());
  __float_adde8m23b_127nih a4 (.clk(clk), .a(32'd0), .b(32'd0), .y());
  __float_adde8m23b_127nih a5 (.clk(clk), .a(32'd0), .b(32'd0), .y());
  __float_adde8m23b_127nih a6 (.clk(clk), .a(32'd0), .b(32'd0), .y());
  __float_adde8m23b_127nih a7 (.clk(clk), .a(32'd0), .b(32'd0), .y());
  __float_adde8m23b_127nih a8 (.clk(clk), .a(32'd0), .b(32'd0), .y());
  __float_adde8m23b_127nih a9 (.clk(clk), .a(32'd0), .b(32'd0), .y());
  __float_adde8m23b_127nih aA (.clk(clk), .a(32'd0), .b(32'd0), .y());
  assign y = 32'd0;
endmodule

module panda (input ap_clk, input ap_rst_n, output [31:0] o);
"""  + "".join(f"  col_dot c{i} (.clk(ap_clk), .y());\n" for i in range(16)) \
   + "".join(f"  __float_adde8m23b_127nih t{i} (.clk(ap_clk), .a(32'd0), "
             f".b(32'd0), .y());\n" for i in range(16)) + """
  assign o = 32'd0;
endmodule
"""


@pytest.fixture
def bambu_like(tmp_path):
    write(tmp_path, "design.v", BAMBU_SHAPE)
    return tmp_path


# ------------------------------------------------------------------ hierarchy

def test_parses_every_module(bambu_like):
    g = cv.parse_modules(bambu_like)
    assert set(g) == {"ui_mult_expr_FU", "__float_mule8m23b_127nih",
                      "__float_adde8m23b_127nih", "col_dot", "panda"}


def test_top_is_the_module_nobody_instantiates(bambu_like):
    assert cv.find_tops(cv.parse_modules(bambu_like)) == ["panda"]


def test_elaboration_multiplies_down_the_hierarchy(bambu_like):
    """16 lanes x 12 multipliers = 192, not the 12 a flat text count sees."""
    c = cv.elaborate(cv.parse_modules(bambu_like), "panda")
    assert c["col_dot"] == 16
    assert c["__float_mule8m23b_127nih"] == 192
    # 16 instantiated directly at the top + 16 lanes x 11 nested
    assert c["__float_adde8m23b_127nih"] == 16 + 16 * 11 == 192
    assert c["ui_mult_expr_FU"] == 192


def test_elaboration_from_a_mid_level_module(bambu_like):
    """Counts are relative to the top asked for, not to the file."""
    g = cv.parse_modules(bambu_like)
    assert cv.elaborate(g, "col_dot")["__float_mule8m23b_127nih"] == 12


def test_comments_do_not_create_instances(tmp_path):
    write(tmp_path, "d.v", """
module leaf (input c); endmodule
module top (input ap_clk);
  // leaf commented_out (.c(ap_clk));
  /* leaf block_commented (.c(ap_clk)); */
  leaf real_one (.c(ap_clk));
endmodule
""")
    assert cv.elaborate(cv.parse_modules(tmp_path), "top")["leaf"] == 1


def test_parameterised_instantiation_is_counted(tmp_path):
    write(tmp_path, "d.v", """
module fifo #(parameter DEPTH = 4) (input c); endmodule
module top (input ap_clk);
  fifo #(.DEPTH(32)) a (.c(ap_clk));
  fifo #(.DEPTH(8))  b (.c(ap_clk));
endmodule
""")
    assert cv.elaborate(cv.parse_modules(tmp_path), "top")["fifo"] == 2


def test_keywords_are_not_mistaken_for_modules(tmp_path):
    """An unrestricted regex reads `else`/`generate` as instantiated modules."""
    write(tmp_path, "d.v", """
module leaf (input c); endmodule
module top (input ap_clk, input s);
  generate if (1) begin : g
    leaf l (.c(ap_clk));
  end else begin
    leaf m (.c(ap_clk));
  end endgenerate
endmodule
""")
    c = cv.elaborate(cv.parse_modules(tmp_path), "top")
    assert "else" not in c and "generate" not in c
    assert c["leaf"] == 2


# ------------------------------------------------------------------ arithmetic

def test_nested_arithmetic_is_not_double_counted(bambu_like):
    """The mantissa multiply inside a float multiply is not a second MAC.

    Counting it gives 384 multipliers on a 192-MAC design, which turns a
    measured 2.00 DSP/MAC into 1.00 and hides the whole finding.
    """
    g = cv.parse_modules(bambu_like)
    ar = cv.arithmetic(cv.elaborate(g, "panda"), g)
    assert ar["nested"] == {"ui_mult_expr_FU": "__float_mule8m23b_127nih"}
    assert ar["mults"] == 192
    assert ar["adds"] == 192
    # still reported, just not counted again
    assert ar["by_module"]["ui_mult_expr_FU"] == 192


def test_precision_is_read_out_of_the_module_name(bambu_like):
    g = cv.parse_modules(bambu_like)
    p = cv.arithmetic(cv.elaborate(g, "panda"), g)["precision"]
    assert (p["exp_bits"], p["mant_bits"], p["bias"]) == (8, 23, 127)
    assert p["total_bits"] == 32
    assert "binary32" in p["name"]


def test_fp16_precision_is_recognised_too(tmp_path):
    """Nothing about fp32 is special-cased."""
    write(tmp_path, "d.v", """
module __float_mule5m10b_15nih (input c); endmodule
module top (input ap_clk);
  __float_mule5m10b_15nih m (.c(ap_clk));
endmodule
""")
    g = cv.parse_modules(tmp_path)
    p = cv.arithmetic(cv.elaborate(g, "top"), g)["precision"]
    assert p["total_bits"] == 16 and "binary16" in p["name"]


def test_control_only_design_reports_no_arithmetic(tmp_path):
    write(tmp_path, "d.v", """
module reg_std (input c); endmodule
module top (input ap_clk);
  reg_std r (.c(ap_clk));
endmodule
""")
    g = cv.parse_modules(tmp_path)
    ar = cv.arithmetic(cv.elaborate(g, "top"), g)
    assert ar["mults"] == 0 and ar["by_module"] == {}


# -------------------------------------------------------------------- verdict

def _util(lut, ff=1000, dsp=0, bram=0):
    return {"lut": lut, "lut_logic": lut, "lut_mem": 0, "ff": ff,
            "dsp": dsp, "bram": bram}


def test_routable_below_the_measured_ceiling():
    v = cv.verdict(_util(92_491, ff=27_593, dsp=384, bram=28))
    assert v["routable"] and v["worst"] == "lut"
    assert v["lut_with_platform"] == 92_491 + feasibility.PLATFORM_LUT
    assert 0.50 < v["factor"] < 0.52


def test_above_the_calibrated_line_is_REPORTED_not_refused():
    """F42: the 30% line is calibrated on 2-D fp_mac meshes whose failures were
    WIRE congestion. AutoSA ROUTED at 528,024 LUT = 40.5% of this device, so a
    design above the line is a risk to report, not an impossibility.

    This previously asserted the opposite and refused a design SMALLER than one
    known to route.
    """
    v = cv.verdict(_util(400_000))
    assert v["routable"], "above the calibrated line must not be refused"
    assert v["lut_vs_calibrated_line"] > 1.0      # still flagged
    assert v["device_fraction"]["lut"] < 1.0      # but physically fine


def test_above_the_DEVICE_is_refused():
    """The device itself is the only hard limit."""
    v = cv.verdict(_util(1_400_000))
    assert not v["routable"]
    assert any("DEVICE" in w for w in v["implausible"])


def test_the_432_mac_design_is_not_refused():
    """The real case that exposed F42: 348,323 kernel LUT -> 456,212 with the
    platform = 35.0% of device, which is BELOW AutoSA's routed 40.5%."""
    v = cv.verdict(_util(348_323, ff=270_153, dsp=864))
    assert v["routable"], "a design smaller than one known to route was refused"
    assert 0.34 < v["device_fraction"]["lut"] < 0.36


def test_routed_anchors_are_real_measurements():
    """The anchors must stay tied to designs that actually routed on this card."""
    names = dict(cv.ROUTED_ANCHORS)
    assert any("AutoSA" in n for n in names)
    assert max(names.values()) == 528_024          # autosa_build/FINDINGS.md
    assert max(names.values()) / 1_303_680 > 0.40  # above the 30% line


def test_zero_lut_is_refused_not_celebrated():
    """A folded design reports ~0 LUT and passes every ceiling."""
    v = cv.verdict(_util(0))
    assert not v["routable"] and v["implausible"]


def test_lut_below_dsp_is_refused():
    v = cv.verdict(_util(90, dsp=384))
    assert not v["routable"] and v["implausible"]


def test_multipliers_in_rtl_but_no_dsp_is_refused():
    """The cross-check that catches a hollowed-out top.

    Resource numbers alone cannot distinguish this from a genuinely cheap
    design; the RTL's own instance count can.
    """
    v = cv.verdict(_util(50_000, dsp=0), arith={"mults": 192, "adds": 192})
    assert not v["routable"]
    assert any("0 DSP" in w for w in v["implausible"])


def test_no_multipliers_and_no_dsp_is_fine():
    v = cv.verdict(_util(50_000, dsp=0), arith={"mults": 0, "adds": 0})
    assert v["routable"]


# --------------------------------------------------------------- parametricity

def test_a_completely_different_design_needs_no_flags(tmp_path):
    """No PE count, mesh shape or n_pos is baked in anywhere."""
    write(tmp_path, "other.v", """
module fp_mac (input c); endmodule
module row (input c);
  fp_mac p0 (.c(c)); fp_mac p1 (.c(c)); fp_mac p2 (.c(c));
endmodule
module my_kernel (input ap_clk);
  row r0 (.c(ap_clk)); row r1 (.c(ap_clk));
endmodule
""")
    g = cv.parse_modules(tmp_path)
    assert cv.find_tops(g) == ["my_kernel"]
    ar = cv.arithmetic(cv.elaborate(g, "my_kernel"), g)
    assert ar["mults"] == 6          # 2 rows x 3 MACs, derived, not configured


def test_ambiguous_top_refuses_rather_than_guessing(tmp_path, capsys):
    write(tmp_path, "d.v", """
module leaf (input c); endmodule
module top_a (input ap_clk); leaf l (.c(ap_clk)); endmodule
module top_b (input ap_clk); leaf l (.c(ap_clk)); endmodule
""")
    assert cv.find_tops(cv.parse_modules(tmp_path)) == ["top_a", "top_b"]
    with pytest.raises(SystemExit) as e:
        cv.main(["--src", str(tmp_path), "--list-modules"])
    assert "ambiguous" in str(e.value)


def test_list_modules_runs_no_synthesis(bambu_like, capsys):
    assert cv.main(["--src", str(bambu_like), "--list-modules"]) == 0
    out = capsys.readouterr().out
    assert "192 x __float_mule8m23b_127nih" in out
    assert "binary32" in out


def test_missing_source_dir_is_a_named_refusal(tmp_path):
    with pytest.raises(SystemExit) as e:
        cv.main(["--src", str(tmp_path / "nope"), "--list-modules"])
    assert "not a directory" in str(e.value)


def test_no_modules_is_a_named_refusal(tmp_path):
    with pytest.raises(SystemExit) as e:
        cv.main(["--src", str(tmp_path), "--list-modules"])
    assert "no Verilog modules" in str(e.value)


def test_mem_files_are_collected(tmp_path):
    """The bug this check was written with: copying only *.v left 28 .mem
    files behind and synthesised uninitialised arrays."""
    write(tmp_path, "d.v", "module top (input ap_clk); endmodule")
    write(tmp_path, "array_ref_1.mem", "00000000\n")
    write(tmp_path, "array_ref_2.mem", "00000000\n")
    counts = cv.collect(tmp_path, tmp_path / "w")
    assert counts["*.mem"] == 2
    assert (tmp_path / "w" / "array_ref_1.mem").exists()


# ------------------------------------------------------------- black boxes

def test_undeclared_module_is_reported_as_a_black_box(tmp_path):
    """A black box builds clean and computes garbage, reporting cheap resources.

    `parse_modules` only counts children it can resolve, so without this check
    a design full of black boxes elaborates "cleanly".
    """
    write(tmp_path, "d.v", """
module top (input ap_clk);
  some_missing_ip u0 (.clk(ap_clk));
  some_missing_ip u1 (.clk(ap_clk));
endmodule
""")
    g = cv.parse_modules(tmp_path)
    assert cv.undeclared_refs(tmp_path, set(g)) == {"some_missing_ip": 2}


def test_black_box_makes_the_verdict_refuse(tmp_path):
    v = cv.verdict(_util(50_000), arith={"mults": 0, "adds": 0},
                   blackbox={"some_missing_ip": 2})
    assert not v["routable"]
    assert any("declared" in w for w in v["implausible"])


def test_gate_primitives_are_not_black_boxes(tmp_path):
    """`and a (x, y);` is a primitive. Flagging it buries the real finding."""
    write(tmp_path, "d.v", """
module top (input a, input b, output y, output z);
  and  g0 (y, a, b);
  nand g1 (z, a, b);
  reg signed [7:0] counter;
  assign counter = 0;
endmodule
""")
    assert cv.undeclared_refs(tmp_path, set(cv.parse_modules(tmp_path))) == {}


def test_a_self_contained_design_reports_no_black_boxes(bambu_like):
    assert cv.undeclared_refs(bambu_like,
                              set(cv.parse_modules(bambu_like))) == {}


# --- integer-only arithmetic: 0 DSP is correct, not folding (F139/F144) ---------
# Bambu maps an int8 multiply into LUTs, never a DSP48, so the fp32-era rule
# "multipliers in the RTL but 0 DSP => folded" refuses a perfectly good int8
# design. The folding question still has to be answered, but with LUT evidence.

def test_int_only_arithmetic_with_enough_lut_is_not_folding():
    # the measured i8_c64 design: 4,096 int8 multipliers, 306,994 logic LUTs, 0 DSP
    u = {"lut": 317_938, "lut_logic": 306_994, "lut_mem": 10_944,
         "ff": 180_000, "dsp": 0, "bram": 256}
    v = cv.verdict(u, arith={"mults": 4096, "adds": 0,
                             "by_kind": {"int_mul": 4096}})
    assert v["routable"], v["implausible"]
    assert any("0 DSP is CORRECT" in n for n in v["notes"])


def test_int_only_arithmetic_with_no_lut_is_still_folding():
    v = cv.verdict({"lut": 900, "lut_logic": 900, "lut_mem": 0, "ff": 10,
                    "dsp": 0, "bram": 0},
                   arith={"mults": 4096, "adds": 0,
                          "by_kind": {"int_mul": 4096}})
    assert not v["routable"]
    assert any("below the" in w and "folded" in w for w in v["implausible"])


def test_float_multipliers_with_no_dsp_are_still_refused():
    # the fp32 rule must survive: a float design reporting 0 DSP is folded
    v = cv.verdict(_util(50_000, dsp=0),
                   arith={"mults": 192, "adds": 192,
                          "by_kind": {"fp_mul": 192, "fp_add": 192}})
    assert not v["routable"]
    assert any("was folded or the wrong top" in w for w in v["implausible"])


def test_unknown_precision_falls_back_to_the_strict_refusal():
    # no by_kind => we know nothing about precision => must NOT be waved through
    v = cv.verdict(_util(50_000, dsp=0), arith={"mults": 192, "adds": 192})
    assert not v["routable"]
