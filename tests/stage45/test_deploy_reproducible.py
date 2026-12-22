"""A deploy must be regenerable from its own provenance, byte for byte.

WHY (found 2026-10-17)
  `~/bin/mk_deploy.sh` could not reproduce the SHIPPED design. `gen_mesh`
  defaults `w_edge_depth` to 4 and `gen_drain_struct` defaults `batch_guard`
  off, and the script passed neither -- so a fresh build silently produced the
  depth-4 weight FIFO, the variant #144 measured on the card as 3.15% slower
  and which was masking a latent drain deadlock. The script's own guard could
  not see it, because its `mesh.v` byte-compare is skipped whenever cols != 8
  and its baseline is the depth-4 12x8 design.

  `provenance.json` now records `rtl_switches`, so a deploy states the design it
  IS. This test closes the loop: for every deploy that carries that record, the
  generator must reproduce its RTL exactly. If the generator moves, a deploy
  that was built from older code is caught here rather than by a 4-8 h link or,
  worse, by a board result that silently measures a different design.

  Deploys from before `rtl_switches` existed are skipped -- their switch set is
  not recorded, so the check is not available for them, and guessing it is how
  the original bug happened.
"""
from __future__ import annotations

import json
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from codegen.ff_mapping import parse                           # noqa: E402
from codegen.systolic.mesh import (                            # noqa: E402
    gen_conv_top_struct,
    gen_drain_struct,
    gen_feeder_struct,
    gen_mesh,
    gen_pe_bambu,
    gen_pe_fp,
)

DEPLOY = pathlib.Path("/home/dguarnizo/workspace/deploy")


def _with_switches():
    if not DEPLOY.is_dir():
        return []
    out = []
    for p in sorted(DEPLOY.glob("*/provenance.json")):
        try:
            d = json.loads(p.read_text())
        except Exception:
            continue
        if "rtl_switches" in d and "mapping" in d and "workload" in d:
            out.append(p.parent.name)
    return out


CANDIDATES = _with_switches()


@pytest.mark.skipif(not CANDIDATES,
                    reason="no deploy yet carries provenance.rtl_switches")
@pytest.mark.parametrize("name", CANDIDATES)
def test_the_deploy_regenerates_from_its_own_provenance(name):
    d = DEPLOY / name
    prov = json.loads((d / "provenance.json").read_text())
    sw = prov["rtl_switches"]
    wl = {k: v for k, v in prov["workload"].items() if k in "MCPQRS"}
    m = parse(prov["mapping"], wl)
    assert (m.rows, m.cols) == (prov["rows"], prov["cols"])

    # WHICH ARITHMETIC. With BAMBU_PE the PE and every drain adder come from
    # Bambu-generated C instead of the Xilinx fp_mac IP. That is a different
    # circuit, not a switch on the same one, so checking a Bambu deploy against
    # the fp_mac generators fails every one of them -- which is what happened
    # before `bambu_pe` was recorded. A deploy whose provenance omits the key
    # predates it and is fp_mac by construction.
    bambu = bool(sw.get("bambu_pe", False))
    want = {
        "mesh.v": gen_mesh(m.rows, m.cols, w_edge_depth=sw["w_edge_depth"]),
        "pe_fp.v": gen_pe_bambu() if bambu else gen_pe_fp(),
        "sfeed.v": gen_feeder_struct(
            m.rows, m.cols, mapping=m, K=prov["run_ahead_K"],
            wt_pipeline=sw["wt_pipeline"], wt_preload=sw["wt_preload"],
            row_fuse=sw["row_fuse"], counters=sw["counters"]),
        # npos_max became mapping-derived on 2026-10-17; deploys generated
        # before that used gen_drain_struct's 3,136 default, which is ex12's
        # P*Q. Fall back to it rather than guessing, so an older deploy is
        # still checked against what actually produced it.
        # The drain's `lat` stays 19 whichever adder it uses: `gen_mac_dly`
        # pads the Bambu MAC to it, because the drain writes
        # `acc[kdl[LAT-1]] <= sum` on `vsr[LAT-1]` and one cycle either way
        # mis-pairs every accumulation.
        "sdrain.v": gen_drain_struct(
            m.cols, npos_max=sw.get("npos_max", 3136), lat=19,
            bambu_add=bambu,
            dual_gather=sw["dual_gather"], dbl_buffer=sw["dbl_buffer"],
            wb_fuse=sw["wb_fuse"], wb_pipe=sw["wb_pipe"],
            counters=sw["counters"], batch_guard=sw["batch_guard"]),
        # No Bambu file: the AXI contract is HACC_AXI_PORTS (G33).
        "top_level.v": gen_conv_top_struct(
            m.rows, m.cols, None, None, top_name="top_level",
            struct_drain=True, counters=sw["counters"]),
    }
    moved = [f for f, text in want.items()
             if (d / "src" / f).exists() and (d / "src" / f).read_text() != text]
    assert not moved, (
        f"{name} was built from a generator that no longer produces its RTL: "
        f"{moved}. Either the generator moved without the deploy being "
        f"regenerated, or provenance.rtl_switches does not describe it.")


@pytest.mark.skipif(not (DEPLOY / "systolic_m16wd/src/mesh.v").exists(),
                    reason="shipped systolic_m16wd absent")
def test_the_shipped_design_is_still_reproducible_with_the_recorded_switches():
    """m16wd predates `rtl_switches`, so its switch set is asserted here from
    the audit that recovered it: dual_gather + wt_pipeline + dbl_buffer from
    `provenance.stages`, plus w_edge_depth=32 and batch_guard=True, which were
    established by byte-comparison on 2026-10-17 and are the two the deploy
    script could not pass."""
    d = DEPLOY / "systolic_m16wd"
    prov = json.loads((d / "provenance.json").read_text())
    stages = " ".join(prov["stages"])
    assert "dual_gather" in stages and "wt_pipeline" in stages \
        and "dbl_buffer" in stages
    m = parse(prov["mapping"], {k: v for k, v in prov["workload"].items()
                                if k in "MCPQRS"})
    assert (m.rows, m.cols) == (12, 16)
    assert gen_mesh(12, 16, w_edge_depth=32) == (d / "src/mesh.v").read_text()
    assert gen_drain_struct(16, dual_gather=True, dbl_buffer=True,
                            counters=True, batch_guard=True) == \
        (d / "src/sdrain.v").read_text()
    assert gen_feeder_struct(12, 16, mapping=m, K=prov["run_ahead_K"],
                             wt_pipeline=True, counters=True) == \
        (d / "src/sfeed.v").read_text()
    # and the DEFAULTS do not reproduce it -- the bug this test exists for
    assert gen_mesh(12, 16) != (d / "src/mesh.v").read_text(), \
        "if the default now reproduces m16wd, this guard is obsolete"


# --------------------------------------------------------------------------
# A deploy must also be INTERNALLY consistent, not merely regenerable.
# --------------------------------------------------------------------------
# WHY (found 2026-10-17 on VGG conv1_1 at 9x8)
#   `gen_drain_struct`'s `npos_max` default is 3,136 -- ex12's P*Q -- and both
#   entry points took it, so for any workload with a larger output tile the
#   deploy was INCONSISTENT: accel_config told the kernel n_pos = 50,176 while
#   the generated drain's arrays were `[0:3135]`. The kernel would have written
#   past the end of every accumulator, and nothing would have failed until the
#   golden comparison after a 4-8 h build.
#
#   Regenerability does not catch this. The RTL and the config can each be
#   exactly what their generator produces and still disagree with each other.
#   These are the relations that must hold BETWEEN them.


def _scalars(d: pathlib.Path) -> dict:
    c = json.loads((d / "accel_config.json").read_text())
    return {x["name"]: x["value"] for x in c["scalars"]}


def _buffers(d: pathlib.Path) -> dict:
    c = json.loads((d / "accel_config.json").read_text())
    return {b["name"]: b["size_bytes"] for b in c["buffers"]}


CONSISTENT = [n for n in CANDIDATES
              if (DEPLOY / n / "accel_config.json").exists()
              and (DEPLOY / n / "src" / "sdrain.v").exists()]


@pytest.mark.skipif(not CONSISTENT, reason="no deploy with an accel_config")
@pytest.mark.parametrize("name", CONSISTENT)
def test_the_deploy_is_internally_consistent(name):
    import re

    d = DEPLOY / name
    prov = json.loads((d / "provenance.json").read_text())
    s, buf, sw = _scalars(d), _buffers(d), prov["rtl_switches"]
    wl = prov["workload"]
    drain = (d / "src" / "sdrain.v").read_text()
    cols = len(re.findall(r"(?:mac_dly #|fp_mac u_add)", drain))
    arr = int(re.search(r"\[0:(\d+)\]", drain).group(1)) + 1

    # THE TWO DIRECTIONS ARE NOT THE SAME DEFECT.
    #   array < n_pos  -- the kernel addresses past the end of every
    #                     accumulator. This is the VGG conv1_1 case and it is
    #                     a hard failure.
    #   array > n_pos  -- over-allocated BRAM. Wasteful, not wrong, and
    #                     `systolic_e7a` shipped like this: arrays of 3,136
    #                     against an n_pos of 784, 4x over, and it ran
    #                     bit-exact on the board. Requiring equality here would
    #                     report a working design as broken.
    # Equality is demanded only of deploys whose provenance records npos_max,
    # i.e. those generated after it became mapping-derived.
    checks = {
        "the drain's arrays reach the kernel's n_pos": arr >= s["n_pos"],
        "n_pos is the output tile": s["n_pos"] == s["P"] * s["Q"],
        # the family rule, as the hardware sees it
        "n_mb * cols covers M": s["n_mb"] * cols == wl["M"],
        "n_chunk * rows covers Crs": s["n_chunk"] * prov["rows"] == s["Crs"],
        "Crs is C*R*S": s["Crs"] == wl["C"] * wl["R"] * wl["S"],
        "n_pass is n_mb * n_chunk": s["n_pass"] == s["n_mb"] * s["n_chunk"],
        # input extent -- `H = s(P-1) + d(R-1) + 1`, stride/dilation 1 here
        "H matches the halo": s["H"] == s["P"] + wl["R"] - 1,
        # every buffer must hold what the kernel will address
        "dram_out holds M*n_pos words": buf["dram_out"] == wl["M"] * s["n_pos"] * 4,
        "dram_in holds C*H*W words": buf["dram_in"] == wl["C"] * s["H"] * s["W"] * 4,
        "dram_w holds M*Crs words": buf["dram_w"] == wl["M"] * s["Crs"] * 4,
        # and the drain must have been generated for the mapping's mesh
        "the drain has one adder per column": cols == prov["cols"],
    }
    if "npos_max" in sw:
        checks["npos_max is mapping-derived, so it equals n_pos"] = (
            sw["npos_max"] == s["n_pos"] == arr)
    bad = [k for k, v in checks.items() if not v]
    assert not bad, f"{name} is internally inconsistent: {bad}"


@pytest.mark.skipif(not CONSISTENT, reason="no deploy with an accel_config")
@pytest.mark.parametrize("name", CONSISTENT)
def test_no_deploy_under_allocates_its_accumulators(name):
    """The one relation whose violation corrupts silently, on its own.

    Separated from the consistency bundle because it is the only check there
    whose failure means the kernel writes outside an array. Everything else in
    that test is a mismatch between two descriptions of the design; this one is
    memory corruption, and it must not be able to hide behind a long list.
    """
    import re

    d = DEPLOY / name
    drain = (d / "src" / "sdrain.v").read_text()
    arr = int(re.search(r"\[0:(\d+)\]", drain).group(1)) + 1
    n_pos = _scalars(d)["n_pos"]
    assert arr >= n_pos, (
        f"{name}: the drain's accumulators hold {arr} positions but the kernel "
        f"is told n_pos = {n_pos}; it would write {n_pos - arr} words past the "
        f"end of every one")
