"""The PE datapath compiled from C by Bambu, instead of the Xilinx fp_mac IP.

WHY THIS EXISTS
  `gen_pe_fp`'s docstring records that Bambu cannot pipeline a PE, over six
  attempts (#35, #36), its PE running at II=8. That is still true of a PE whose
  function contains the loop and the blocking FIFO I/O -- Bambu's pipeliner
  refuses anything that is not a DAG, in those words:

      error -> A pipelined function should always generate a DAG

  The way through is to give Bambu ONLY the arithmetic and keep the loop in the
  fabric. MEASURED 2026-10-17 on xcu55c-fsvh2892-2L-e:

  | | Bambu | Xilinx fp_mac |
  |---|---|---|
  | II | 1 (24 starts -> 24 done pulses in xsim) | 1 |
  | DSP | 2 | 4 |
  | MAC LUT | 453 | — |
  | 12x16 mesh LUT | 138,306 | 200,602 |
  | 12x16 mesh FF | 75,092 | 260,076 |
  | 12x16 mesh DSP | 384 | 768 |
  | WNS @110 MHz | +4.852 ns, 0 failing of 320,150 | meets |

  So the constraint "code generation + Bambu" costs nothing and buys 31% of the
  mesh's LUT, 71% of its flops and half its DSPs.
"""
from __future__ import annotations

import pathlib
import re
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from codegen.systolic.mesh import (  # noqa: E402
    bambu_mac_cmd,
    gen_mac_c,
    gen_mesh,
    gen_pe_bambu,
    gen_pe_fp,
)


def test_the_c_given_to_bambu_is_loop_free():
    """The whole point. A loop over FIFO reads is what makes a PE non-DAG, and
    Bambu refuses to pipeline a non-DAG -- which is why six earlier attempts
    ended at II=8."""
    c = gen_mac_c()
    assert "for" not in c and "while" not in c, c
    assert "psum + a * w" in c
    # one function, one statement
    assert c.count("float mac(") == 1


def test_the_bambu_command_carries_the_load_bearing_flag():
    """Without `--pipelining` Bambu emits a 16-state FSM at II>1 and the mesh
    runs at a fraction of rate. The flag is not optional and must not be lost."""
    cmd = bambu_mac_cmd("/tmp")
    joined = " ".join(cmd)
    assert "--pipelining=mac,__float" in joined
    assert "--top-fname=mac" in joined
    assert "mac.c" == cmd[-1]


def test_the_pe_contains_no_vendor_ip():
    v = gen_pe_bambu()
    assert "fp_mac" not in v, "the point is to remove the Xilinx IP"
    assert "mac u_mac" in v
    assert re.search(r"^module pe\b", v, re.M), "the mesh instantiates `pe`"


def test_validity_comes_from_the_mac_not_from_a_guessed_latency():
    """My first wrapper tracked validity with a LAT-deep shift register and
    paired `return_port` with it. **18 of 32 psums came out wrong under
    backpressure, and sweeping LAT 2/3/4 changed nothing** -- the tell that it
    was sampling a signal it had no right to. Validity must come from the MAC's
    own `done_port`, which Bambu guarantees, so the PE stays correct whatever
    latency a future Bambu run picks."""
    v = gen_pe_bambu()
    assert ".done_port(res_valid)" in v
    assert "LAT" not in v, "a guessed latency must not reappear in the interface"
    # the matching activation must ride a FIFO popped by the same signal
    assert "if (res_valid) af_rd" in v


def test_the_skid_absorbs_results_that_arrive_during_a_stall():
    """`fp_mac` had `aclken` so the PE froze coherently. Bambu's MAC has no
    clock enable: work already in flight completes DURING a stall and must not
    be dropped. Verified in simulation at 35% backpressure, 32/32 outputs, 0
    mismatches."""
    v = gen_pe_bambu()
    assert "sk_p" in v and "sk_a" in v
    # draining must take priority or psums leave out of order
    assert "wire pop  = sk_ne && !stall;" in v
    assert "wire pass = res_valid && !stall && !sk_ne;" in v
    # and `fire` must be bounded by the skid's capacity
    assert "room" in v and "inflight" in v


@pytest.mark.parametrize("skid", [4, 8, 16])
def test_the_skid_index_is_narrower_than_its_counter(skid):
    """A 4-entry array indexed by the full 3-bit counter addresses 4..7. That
    duplicated a psum under backpressure on the first simulation."""
    v = gen_pe_bambu(skid=skid)
    idxw = max(1, (skid - 1).bit_length())
    assert f"reg [{idxw}:0] sk_wr, sk_rd;" in v            # counter: idxw+1 bits
    assert f"sk_p[sk_wr[{idxw}-1:0]]" in v                 # index: idxw bits
    assert f"sk_p[sk_rd[{idxw}-1:0]]" in v


def test_the_mesh_needs_no_change_to_use_it():
    """Both PE generators emit `module pe`, and `gen_mesh` already takes
    `pe_module`. Swapping the datapath must not touch the fabric."""
    assert re.search(r"^module pe\b", gen_pe_fp(), re.M)
    assert re.search(r"^module pe\b", gen_pe_bambu(), re.M)
    m = gen_mesh(4, 4)
    assert "pe pe_0_0 (" in m


# --------------------------------------------------------------------------
# mac_dly: the drain's adder. Its DATA path must be exactly `lat` cycles.
# --------------------------------------------------------------------------
# WHY THESE ARE STRUCTURAL CHECKS AND NOT A SIMULATION
#   The latency contract was got wrong twice, and both times a simulation of
#   the composed design DID run to completion and deliver every output -- it
#   just delivered wrong numbers. What actually settled it was a 30-line
#   standalone trace (/scratch/dguarnizo/mac_dly_lat/tb3.v) showing the Bambu
#   `mac` returning at +3 and HOLDING. These tests pin the two facts that
#   trace established, so a future edit cannot quietly reintroduce either bug.


def test_the_mac_latency_is_the_measured_one_not_the_initiation_interval():
    """MAC_LATENCY is 3, measured start_port -> return_port valid.

    It was once recorded as 2, inferred from counting `done_port` pulses under
    back-to-back starts. That counts the INITIATION INTERVAL (1 -- which is the
    real achievement) and tells you nothing about latency. Every accumulation
    in the drain is mis-paired if this number is wrong.
    """
    from codegen.systolic.mesh import MAC_LATENCY

    assert MAC_LATENCY == 3


@pytest.mark.parametrize("lat", [19, 20, 4, 3])
def test_the_drain_adders_data_path_is_exactly_lat_cycles(lat):
    """`MAC_LATENCY + EXTRA == lat`, for the latency the drain budgets.

    The drain writes `acc[kdl[LAT-1]] <= sum` on `vsr[LAT-1]`, i.e. exactly
    `lat` cycles after the `take` that presented the operands. One cycle either
    way silently pairs a result with the wrong position.
    """
    from codegen.systolic.mesh import MAC_LATENCY, gen_mac_dly

    v = gen_mac_dly(lat)
    extra = int(re.search(r"localparam EXTRA = (\d+);", v).group(1))
    assert MAC_LATENCY + extra == lat, (
        f"data path is {MAC_LATENCY + extra} cycles, drain budgets {lat}"
    )


def test_the_drain_adder_does_not_re_hold_an_already_held_output():
    """No hold register on Bambu's `return_port`.

    Measured: `return_port` keeps its last result across idle cycles, exactly
    as the Xilinx fp_mac did. A hold register on top cost one cycle, which put
    the data at `lat + 1` while the valid stayed at `lat` -- the composed
    fixture then read 309.5 where it wanted 355.6.
    """
    from codegen.systolic.mesh import gen_mac_dly

    v = gen_mac_dly(19)
    assert "held" not in v, "a hold register reappeared; it costs one cycle"
    assert "wire [WIDTH-1:0] raw = raw_c;" in v


def test_the_valid_and_the_data_are_padded_by_the_same_amount():
    """`done_port` and `return_port` leave the wrapper on the same cycle.

    The drain ignores `done_port`, but the PE's sibling path does not, and a
    wrapper whose valid leads its data by a cycle is a trap for the next user.
    """
    from codegen.systolic.mesh import gen_mac_dly

    v = gen_mac_dly(19)
    # both come off the last stage of their respective chains
    assert "assign return_port = dl[EXTRA-1];" in v
    assert "assign done_port   = vl[EXTRA-1];" in v
    # and the two chains are clocked in the same block, so they cannot skew
    assert "dl[0] <= raw; vl <= {vl[EXTRA-2:0], raw_done};" in v
