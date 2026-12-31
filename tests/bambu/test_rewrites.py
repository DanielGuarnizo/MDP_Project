"""The rewrites of the compute group's Verilog, on Bambu's output for a group of 1 column and blocks of 8 with nd
control. Whole kernels with every rewrite are simulated by src/bambu/run.py."""
import re

import pytest

from tests.bambu.common import bambu, controller, datapath, states

from bambu import coalesce_registers, fuse_write, hold_enable, onehot_states, zero_reset
from bambu.bambu_verilog import block, drivers

GROUP = bambu("compute_group_nd_1x8")


def _operand_multiplexers(verilog) -> int:
    insts, _, _ = datapath(verilog)
    by = drivers(insts)
    return sum(insts[by[it["ports"][p]]]["typ"] == "MUX_GATE" for it in insts.values() if it["typ"].startswith("__float_")
               for p in ("a", "b") if it["ports"][p] in by)


def test_coalesce_merges_every_pair_and_touches_only_the_datapath():
    out, report = coalesce_registers.rewrite(GROUP)
    assert _operand_multiplexers(GROUP) == 46 and _operand_multiplexers(out) == 0
    assert "merged 46 of 46 register pairs" in report[0]
    assert controller(out) == controller(GROUP)


def test_coalesce_declares_its_wires_before_their_first_use():
    out, _ = coalesce_registers.rewrite(GROUP)
    for n in set(re.findall(r"\bcoal_(?:in|we)_reg_\d+\b", out)):
        line = out[out.rfind("\n", 0, re.search(rf"\b{n}\b", out).start()) + 1:]
        assert line.startswith("  wire"), n


def test_coalesce_leaves_a_pair_it_cannot_prove():
    out, _ = coalesce_registers.rewrite(GROUP)
    k, d = re.search(r"assign coal_we_reg_(\d+) = wrenable_reg_\1 \| wrenable_reg_(\d+);", out).groups()
    at = GROUP.index("module controller_top_level(")        # write D wherever K is written: one register cannot hold both
    both = GROUP[:at] + re.sub(rf"(\n(\s+)wrenable_reg_{k} = 1'b1;)", rf"\1\n\2wrenable_reg_{d} = 1'b1;", GROUP[at:])
    out, report = coalesce_registers.rewrite(both)
    assert "merged 45 of 46" in report[0] and f"coal_we_reg_{k}" not in out and f"coal_we_reg_{d}" not in out


def test_coalesce_reads_the_original_of_a_copy_only_while_both_are_the_same():
    """The flow group's weights: Bambu copies each for the second position. The original changes after it."""
    flow = bambu("compute_group_flow_weights")
    out, report = coalesce_registers.rewrite(flow)
    assert _operand_multiplexers(flow) == 248 and _operand_multiplexers(out) == 0
    assert "merged 152 of 184 register pairs, read the original of 32 copies" in report[0]
    assert controller(out) == controller(flow)
    dp = coalesce_registers.Datapath(flow[slice(*block(flow, "module datapath_top_level("))])
    weight, copy = next((a, b) for o in dp.operands() for a, b in ((o.reg0, o.reg1), (o.reg1, o.reg0)) if coalesce_registers._copies(dp, a, b))
    at = flow.index("module controller_top_level(")         # the original changes when the copy is taken: they differ then
    early = flow[:at] + re.sub(rf"(\n(\s+)wrenable_{copy} = 1'b1;)", rf"\1\n\2wrenable_{weight} = 1'b1;", flow[at:])
    out, report = coalesce_registers.rewrite(early)
    assert "read the original of 31 copies, removed 246 of 248" in report[0]


def test_fuse_write_puts_the_write_in_the_state_that_computes_the_beat():
    before = states(GROUP)
    assert "S_10" in {e.get("_next_state") for e, _ in before["S_2"]}
    out, report = fuse_write.rewrite(GROUP)
    assert "fused 1 of 1 write states (S_10 into S_2, wait S_11); 128 data bits multiplexed, 128 read" in report[0]
    after = states(out)
    assert not any(e.get("_next_state") == "S_10" for ps in after.values() for e, _ in ps)
    start = re.search(r"\.start_port\(\{(\w+)\}\)", out[out.index("o0_bambu_artificial_ParmMgr_Write_fifo_modgen #("):]).group(1)
    assert {e["_next_state"] for e, _ in after["S_2"] if e.get(start) == 1} == {"S_0", "S_11"}
    assert all(after[s] == before[s] for s in before if s != "S_2")


def test_fuse_write_leaves_a_beat_register_that_is_written_elsewhere():
    reg = re.search(r"\.in2\(out_(reg_\d+)_\1\)", GROUP[GROUP.index("o0_bambu_artificial_ParmMgr_Write_fifo_modgen #("):]).group(1)
    at = GROUP.index("module controller_top_level(")
    twice = GROUP[:at] + re.sub(r"(\n(\s+)S_0 :\n\s+begin\n)", rf"\1\2    wrenable_{reg} = 1'b1;\n", GROUP[at:], count=1)
    out, report = fuse_write.rewrite(twice)
    assert out == twice and "fused 0 of 1" in report[0] and reg in report[1]


def test_zero_reset_resets_exactly_where_the_multiplexer_picked_the_zero():
    before, _, _ = datapath(GROUP)
    by = drivers(before)
    out, report = zero_reset.rewrite(GROUP)
    after, _, assigns = datapath(out)
    registers = [n for n, it in after.items() if it["typ"] == "register_SE_zr"]
    assert len(registers) == 42 and "42 registers (1344 bits)" in report[0] and out.count("module register_SE_zr(") == 1
    for n in registers:
        mux = before[by[before[n]["ports"]["in1"]]]["ports"]
        first = zero_reset.is_zero(mux["in1"], before, by)
        assert first != zero_reset.is_zero(mux["in2"], before, by)
        assert after[n]["ports"]["in1"] == mux["in2" if first else "in1"]
        assert assigns[f"zr_{n}"] == ("" if first else "~") + mux["sel"]
    assert controller(out) == controller(GROUP)


def test_zero_reset_ignores_what_only_dead_logic_reads():
    """coalesce_registers leaves the other register of a pair, which only the multiplexers read whose unit no longer reads them."""
    def it(typ, **ports):
        return {"typ": typ, "ports": ports}
    insts = {"other": it("register_SE", out1="d"), "wider": it("UUdata_converter_FU", in1="d", out1="e"), "choice": it("MUX_GATE", in1="e", in2="k", out1="f"),
             "kept": it("register_SE", out1="k"), "unit": it("f_low", a="k", out1="p"), "sent": it("register_SE", in1="p", out1="q")}
    readers = {"d": ["wider"], "e": ["choice"], "k": ["choice", "unit"], "p": ["sent"]}
    assert zero_reset._dead(insts, readers, {"q"}) == {"other", "wider", "choice"}


def test_the_rewrites_compose_in_the_order_the_step_applies_them():
    out, _ = coalesce_registers.rewrite(GROUP)
    out, report = fuse_write.rewrite(out)
    assert "fused 1 of 1" in report[0]
    out, report = zero_reset.rewrite(out)
    assert "(30 of them merged by coalesce_registers)" in report[0]
    _, _, assigns = datapath(out)
    for n, x in assigns.items():
        if n.startswith("zr_") and "?" in x:                # the write enable that picks the leg also picks its reset
            assert assigns[f"coal_in_{n[3:]}"].split(" ?")[0] == x.split(" ?")[0]


REGISTER = """module datapath_top_level(clock, reset, c, x, we, q);
  input clock, reset, we; input [0:0] c; input [7:0] x; output [7:0] q;
  wire [7:0] out_sel, out_q;
  ui_cond_expr_FU #(.BITSIZE_in1(1), .BITSIZE_in2(8), .BITSIZE_in3(8), .BITSIZE_out1(8)) sel (.out1(out_sel), .in1(c), .in2({}), .in3({}));
  register_SE #(.BITSIZE_in1(8), .BITSIZE_out1(8)) r (.out1(out_q), .clock(clock), .reset(reset), .in1(out_sel), .wenable(we));
  assign q = out_q;
endmodule
"""


@pytest.mark.parametrize("legs, enable", [(("x", "out_q"), "|c"), (("out_q", "x"), "~(|c)")])
def test_hold_enable_enables_the_register_when_a_new_value_is_picked(legs, enable):
    insts, _, assigns = datapath(hold_enable.rewrite(REGISTER.format(*legs))[0])
    assert insts["r"]["typ"] == "register_SE_he" and insts["r"]["ports"]["in1"] == "x" and assigns["he_r"] == enable


def test_hold_enable_leaves_a_select_between_two_new_values():
    t = REGISTER.format("x", "y")
    assert hold_enable.rewrite(t)[0] == t


def test_onehot_states_tests_the_bit_each_constant_sets():
    out, n = onehot_states.rewrite(GROUP)
    assert n == len(re.findall(r"\(\* parallel_case \*\) case \(1'b1\)", out)) > 0
    constants = dict(re.findall(r"\b(S_\d+)\s*=\s*\d+'b([01]+)", GROUP))
    labels = re.findall(r"(?m)^\s*(S_\d+)\s*:", controller(GROUP))
    bits = [int(b) for b in re.findall(r"(?m)^\s*_present_state\[(\d+)\]\s*:", controller(out))]
    assert bits == [len(constants[s]) - 1 - constants[s].index("1") for s in labels]
    assert out.count("_next_state = S_") == GROUP.count("_next_state = S_")


def test_fuse_write_follows_every_bit_of_the_widest_beat():
    """A block of 56 positions is a beat of 1,792 bits."""
    insts, _, assigns = datapath("""module datapath_top_level(a);
  register_SE #(.BITSIZE_in1(1792), .BITSIZE_out1(1792)) r (.out1(q), .in1(a));
  UUdata_converter_FU #(.BITSIZE_in1(1792), .BITSIZE_out1(1792)) c (.out1(b), .in1(q));
  ui_bit_ior_expr_FU #(.BITSIZE_in1(1792), .BITSIZE_in2(32), .BITSIZE_out1(1792)) o (.out1(d), .in1(b), .in2(x));
endmodule
""")
    bits = fuse_write.Cone(insts, assigns).bits("d")
    assert len(bits) == 1792 and bits[1791] == {"r"} and bits[0] == {"r", "x"} and bits[32] == {"r"}
