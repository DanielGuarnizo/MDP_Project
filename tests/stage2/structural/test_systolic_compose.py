"""Structural checks on the systolic composition.

These do not simulate -- they guard the three properties whose violation cost a
Vivado run each (see docs/BOTTLENECK_LOG.md #29-#30):

  1. the top's ports are parsed from the NAMED module, not from whatever module
     happens to precede the first `endmodule` (Bambu emits the top LAST, so the
     naive slice yields a library module and leaks `[BITSIZE_out1-1:0]` widths
     into the top, which Vivado rejects);
  2. namespacing actually removes the cross-file module collisions;
  3. every mesh edge is driven -- a missing `a_west_15` would elaborate happily
     and produce silent garbage.
"""
import os
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[3] / "src"))

from codegen.systolic.mesh import (
    _collector, _distributor, _parse_ports, gen_conv_top, namespace_modules,
)

BUILD = "/home/dguarnizo/workspace/systolic_conv"
FEEDER, DRAIN = os.path.join(BUILD, "feeder.v"), os.path.join(BUILD, "drain.v")
needs_build = pytest.mark.skipif(
    not (os.path.exists(FEEDER) and os.path.exists(DRAIN)),
    reason="Bambu-generated feeder.v/drain.v not present",
)


def test_distributor_drives_every_edge():
    v = _distributor("dist_rows", 16)
    for i in range(16):
        assert f"assign o{i}_write = write && (sel == {i});" in v
    assert v.count("assign o") == 32          # din + write per edge


def test_collector_reads_every_edge():
    v = _collector("coll_cols", 16)
    for i in range(16):
        assert f"assign i{i}_read = read && (sel == {i});" in v


@needs_build
def test_parse_ports_finds_the_named_top_not_a_library_module():
    ports = _parse_ports(FEEDER, "feeder")
    names = {n for _, _, n in ports}
    assert {"dram_in", "dram_w", "n_pos", "n_chunk", "n_mb",
            "m_axi_gmem_0_araddr"} <= names
    # the failure mode this guards: parameterised widths from a library module
    assert not any("BITSIZE" in r or "PORTSIZE" in r for _, r, _ in ports)


@needs_build
def test_namespacing_removes_all_cross_file_collisions(tmp_path):
    mods = {}
    for src, pfx, top in ((os.path.join(BUILD, "pe.v"), "pe_", "pe"),
                          (FEEDER, "fd_", "feeder"), (DRAIN, "dr_", "drain")):
        out = tmp_path / f"{top}_ns.v"
        namespace_modules(src, str(out), pfx, top)
        mods[top] = set(re.findall(r"^module\s+(\w+)", out.read_text(), re.M))
        assert top in mods[top], "the top must keep its name so callers still resolve"
    assert not mods["pe"] & mods["feeder"]
    assert not mods["pe"] & mods["drain"]
    assert not mods["feeder"] & mods["drain"]


@needs_build
def test_conv_top_wires_every_mesh_edge():
    v = gen_conv_top(16, 16, FEEDER, DRAIN)
    for i in range(16):
        assert f".a_west_{i}_din(aw{i}_din)" in v
        assert f".w_north_{i}_din(wn{i}_din)" in v
        # psum_north is gone: every pass seeds the chain with zero, so the
        # mesh drives its own north edge and the feeder no longer streams them
        # (BOTTLENECK_LOG #44). Assert it stays gone -- re-adding it would put a
        # third of the feeder's writes back on the critical path.
        assert "psum_north" not in v
        assert f".psum_south_{i}_dout(ps{i}_dout)" in v
    # Bambu emits done_port as a ONE-CYCLE PULSE, and the feeder and drain
    # finish at different times. ANDing the raw signals leaves done_port low
    # forever even after every output is written (BOTTLENECK_LOG #42), so both
    # must be latched.
    assert "if (feeder_done) fd_done_q <= 1'b1;" in v
    assert "if (drain_done)  dr_done_q <= 1'b1;" in v
    assert "assign done_port = fd_done_q & dr_done_q;" in v
    # The latches must also clear on start_port. Clearing only on reset made the
    # kernel run exactly ONCE per bitstream load: XRT saw every later run finish
    # instantly and the host read back stale HBM that looked like real output
    # (BOTTLENECK_LOG #53).
    assert "else if (start_port) begin fd_done_q <= 1'b0; dr_done_q <= 1'b0; end" in v
    assert "feeder_done & drain_done" not in v, "raw pulses ANDed again"


def test_mesh_fill_model_matches_simulation():
    """The fill model is calibrated against two measured xsim passes.

    A mapper that ignores fill will pick a short innermost stream and lose half
    the machine: at 512 steps the 16x16 mesh runs at 44% of its ceiling, at
    2,048 at 76%. These are the numbers from docs/BOTTLENECK_LOG.md #40.
    """
    # Moved out of FactorFlow/resource_model.py on 2026-10-16: a fill model
    # inside the RESOURCE model read as though FactorFlow charged the fill,
    # and it does not. It lives with the board model it competes with.
    from codegen.plan import mesh_efficiency, mesh_pass_cycles

    for steps, measured in ((512, 1160), (2048, 2696)):
        predicted = mesh_pass_cycles(steps, 16, 16)
        assert abs(predicted - measured) / measured < 0.05, (steps, predicted, measured)

    # Longer passes must always be more efficient, and never exceed the ceiling.
    effs = [mesh_efficiency(n, 16, 16) for n in (512, 2048, 8192)]
    assert effs == sorted(effs)
    assert all(0.0 < e < 1.0 for e in effs)


@needs_build
def test_top_declares_every_port_the_hacc_wrapper_drives(tmp_path):
    """The generated top must match panda_wrapper.v's instantiation exactly.

    A port the wrapper names but the top does not declare fails at SYNTHESIS,
    hours into a v++ link, as `named port connection 'X' does not exist`. That
    happened with cache_reset (BOTTLENECK_LOG #43): it is driven by the wrapper
    for Bambu's AXI cache, and tying it off internally passed packaging and
    every local route before dying in the link.
    """
    import re
    sys.path.insert(0, str(Path(__file__).parents[3] / "HACC"))
    from hacc_gen.gen_wrapper import gen_wrapper_v
    from hacc_gen.parser import parse_interface

    top_v = tmp_path / "top_level.v"
    top_v.write_text(gen_conv_top(16, 16, FEEDER, DRAIN, top_name="top_level"))
    iface = parse_interface(str(top_v))
    wrapper = gen_wrapper_v(iface)

    inst = re.search(r"\bcore\s*\((.*?)\);", wrapper, re.S)
    assert inst, "wrapper does not instantiate the top as `core`"
    wrapper_ports = set(re.findall(r"\.([A-Za-z_][A-Za-z_0-9]*)\s*\(", inst.group(1)))

    body = top_v.read_text()
    body = body[re.search(r"^module\s+top_level\s*\(", body, re.M).start():]
    body = body[:body.index("endmodule")]
    top_ports = set(re.findall(
        r"^\s*(?:input|output)\s+(?:\[[^\]]*\]\s*)?([A-Za-z_][A-Za-z_0-9]*)\s*;",
        body, re.M))

    assert not (wrapper_ports - top_ports), \
        f"wrapper drives ports the top lacks: {sorted(wrapper_ports - top_ports)}"
