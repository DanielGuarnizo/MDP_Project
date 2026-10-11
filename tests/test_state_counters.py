"""The per-FSM-state counter instrument (docs/BOTTLENECK_LOG.md #136).

What these tests defend, in order of what would hurt most:

1. The instrument must not perturb what it measures. In `sfeed` and `sdrain`
   the ONLY difference is an added port and a continuous assign from a register
   that already existed -- no always block changes -- so the cycle behaviour
   cannot move. With counters off, the shipped RTL must come back byte for byte.
2. The readout order is a WIRE PROTOCOL. One AXI-Lite address hands the host
   counters in `STATE_COUNTERS` order; if that list and the host's name list
   drift apart, every board number silently becomes a different quantity and
   nothing crashes. The host's array is parsed and compared here.
3. The patcher for the two static wrapper files must be idempotent and must
   refuse rather than guess.
"""
import pathlib
import re
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))

from codegen.systolic.kernel_regs import (  # noqa: E402
    ADDR_DBG,
    patch_deploy,
    patch_translator,
)
from codegen.systolic.mesh import (  # noqa: E402
    STATE_COUNTERS,
    gen_conv_top_struct,
    gen_drain_struct,
    gen_feeder_struct,
    gen_state_hist,
)

DEPLOY = pathlib.Path("/home/dguarnizo/workspace/deploy")
SHIPPED = DEPLOY / "systolic_m16db" / "src"
BASE = DEPLOY / "systolic_nb_fix"
SC = pathlib.Path("/home/dguarnizo/workspace/systolic_conv")

_needs_deploy = pytest.mark.skipif(
    not (SHIPPED / "sdrain.v").exists(),
    reason="deploy/systolic_m16db not present")
_needs_bambu = pytest.mark.skipif(
    not (SC / "feeder.v").exists(),
    reason="Bambu feeder.v/drain.v absent; the top parses them for AXI ports")


def _body_diff(a: str, b: str):
    """Lines that differ, ignoring the port list and the added assigns."""
    added = [l.strip() for l in b.splitlines() if l not in a.splitlines()]
    removed = [l.strip() for l in a.splitlines() if l not in b.splitlines()]
    return added, removed


# ---------------------------------------------------------------- 1. no perturbation
@_needs_deploy
def test_drain_counters_off_is_byte_identical_to_shipped():
    assert gen_drain_struct(16, dual_gather=True, dbl_buffer=True) == \
        (SHIPPED / "sdrain.v").read_text()


@_needs_bambu
@_needs_deploy
def test_top_counters_off_is_byte_identical_to_shipped():
    assert gen_conv_top_struct(12, 16, str(SC / "feeder.v"), str(SC / "drain.v"),
                               top_name="top_level", struct_drain=True) == \
        (SHIPPED / "top_level.v").read_text()


def test_drain_gains_only_a_port_and_two_assigns():
    off = gen_drain_struct(16, dual_gather=True, dbl_buffer=True)
    on = gen_drain_struct(16, dual_gather=True, dbl_buffer=True, counters=True)
    added, removed = _body_diff(off, on)
    assert added == ["input  wire bvalid, output wire bready,",
                     "output wire [2:0] dbg_state, output wire [2:0] dbg_wstate",
                     "assign dbg_state  = state;",
                     "assign dbg_wstate = wstate;"], added
    # the only thing removed is the same port line without its comma
    assert removed == ["input  wire bvalid, output wire bready"], removed


def test_feeder_gains_only_a_port_and_one_assign():
    off = gen_feeder_struct(12, 16, K=8, wt_pipeline=True)
    on = gen_feeder_struct(12, 16, K=8, wt_pipeline=True, counters=True)
    added, removed = _body_diff(off, on)
    assert added == [
        "output wire [WIDTH-1:0] w15_din, output reg w15_write, input wire w15_full_n,",
        "output wire [3:0] dbg_state",
        "assign dbg_state = state;"], added
    assert len(removed) == 1


def test_drain_without_double_buffer_ties_wstate_off():
    on = gen_drain_struct(16, dual_gather=True, dbl_buffer=False, counters=True)
    assert "assign dbg_wstate = 3'd0;" in on


# ---------------------------------------------------------------- 2. the protocol
def test_counter_order_is_unique_and_run_is_first():
    assert STATE_COUNTERS[0] == "run", "counter 0 is the true hardware cycle count"
    assert len(set(STATE_COUNTERS)) == len(STATE_COUNTERS)


def test_every_counter_is_incremented_by_the_module():
    v = gen_state_hist()
    for i, name in enumerate(STATE_COUNTERS):
        assert f"c[{i}] <= c[{i}] + 32'd1;" in v, f"{name} is never incremented"
    # and nothing beyond the list is touched
    assert f"c[{len(STATE_COUNTERS)}]" not in v


def test_counters_clear_on_start_not_only_on_reset():
    # #53: XRT does not reset between runs, so a counter that cleared only on
    # reset would accumulate across runs and read as a plausible wrong number.
    v = gen_state_hist()
    assert "else if (start_port) begin" in v
    assert v.count(f"for (i = 0; i < {len(STATE_COUNTERS)}; i = i + 1) c[i] <= 32'd0;") == 2


def test_read_pointer_rewinds_on_start_and_advances_on_read():
    v = gen_state_hist()
    assert "if (dbg_rd) ptr <= ptr + 1'b1;" in v
    assert "assign dbg_val = c[ptr];" in v


@pytest.mark.skipif(not (BASE / "host/src/harness.cpp").exists(),
                    reason="base deploy host source absent")
def test_host_name_list_matches_the_generator_order():
    """The host's array IS the protocol on the other side of the wire."""
    src = (BASE / "host/src/harness.cpp").read_text()
    m = re.search(r"static const char\* kNames\[\] = \{(.*?)\};", src, re.S)
    assert m, "the DUMP_COUNTERS name array is gone from the harness"
    names = re.findall(r'"([a-z0-9_]+)"', m.group(1))
    assert names == STATE_COUNTERS, (
        "host readout order has drifted from STATE_COUNTERS; every counter "
        "after the first difference would be misattributed")


# ---------------------------------------------------------------- 3. the patcher
@_needs_deploy
def test_patcher_is_idempotent_and_inserts_the_window(tmp_path):
    for f in ("top_level_translator.v", "panda_wrapper.v"):
        (tmp_path / f).write_text((SHIPPED / f).read_text())
    first = patch_deploy(tmp_path)
    assert first == {"translator": True, "wrapper": True}
    assert patch_deploy(tmp_path) == {"translator": False, "wrapper": False}
    tr = (tmp_path / "top_level_translator.v").read_text()
    assert f"ADDR_DBG = 8'h{ADDR_DBG:02X}," in tr
    assert "ADDR_DBG: rdata <= dbg_val;" in tr
    assert "assign dbg_rd = ar_hs && (raddr == ADDR_DBG);" in tr
    wr = (tmp_path / "panda_wrapper.v").read_text()
    assert wr.count(".dbg_rd(dbg_rd),") == 2      # translator out, core in
    assert wr.count(".dbg_val(dbg_val),") == 2


def test_patcher_refuses_a_moved_anchor(tmp_path):
    f = tmp_path / "top_level_translator.v"
    f.write_text("module top_level_translator(); endmodule\n")
    with pytest.raises(ValueError, match="anchor"):
        patch_translator(f)


@_needs_bambu
def test_counters_require_the_structural_drain():
    with pytest.raises(ValueError, match="structural drain"):
        gen_conv_top_struct(12, 16, str(SC / "feeder.v"), str(SC / "drain.v"),
                            struct_drain=False, counters=True)
