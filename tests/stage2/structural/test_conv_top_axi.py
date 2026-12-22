"""The HACC AXI contract is DATA, not something parsed out of the Bambu files.

WHY THIS FILE EXISTS (the list of gaps G33 / A06)
  `gen_conv_top_struct` recovered its 132 AXI master port declarations by
  parsing `systolic_conv/feeder.v` and `drain.v` -- two outputs of the
  SUPERSEDED Bambu pipeline -- so the RTL generator, the path that actually ships, could
  not emit a top at all without them. The dependency was never on their logic,
  only on their port list, and that list is a constant of the HACC shell.

  It is now `mesh.HACC_AXI_PORTS`. These tests are what stops a transcription
  from drifting from its source: whenever the Bambu files are present, the
  table must equal what parsing them produces, and the emitted top must be
  BYTE-IDENTICAL either way.

  Byte-identity is the whole verification. If the text does not move, no
  simulation is needed to know the RTL did not move -- which is why this change
  could land while the xsim suite was unavailable.
"""
from __future__ import annotations

import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from codegen.systolic.mesh import (  # noqa: E402
    HACC_AXI_PORTS,
    _DRAIN_SCALARS,
    _parse_ports,
    gen_conv_top_struct,
)

SC = pathlib.Path("/home/dguarnizo/workspace/systolic_conv")
DEPLOY = pathlib.Path("/home/dguarnizo/workspace/deploy")

_needs_bambu = pytest.mark.skipif(
    not (SC / "feeder.v").exists() or not (SC / "drain.v").exists(),
    reason="Bambu feeder.v/drain.v absent (which is now allowed)")

GEOMS = [(12, 16), (12, 8), (6, 32), (3, 64), (1, 16), (16, 16)]


def test_the_contract_is_three_bundles_of_forty_four():
    assert len(HACC_AXI_PORTS) == 132
    bundles = {}
    for _d, _r, n in HACC_AXI_PORTS:
        assert n.startswith("m_axi_gmem_"), n
        bundles.setdefault(n.split("_")[3], []).append(n)
    assert sorted(bundles) == ["0", "1", "2"]
    assert all(len(v) == 44 for v in bundles.values()), \
        {k: len(v) for k, v in bundles.items()}
    assert len({n for _d, _r, n in HACC_AXI_PORTS}) == 132, "duplicate port"


@_needs_bambu
def test_the_table_equals_what_parsing_the_bambu_files_gives():
    """The transcription's source of truth, while it still exists."""
    fp = _parse_ports(str(SC / "feeder.v"), "feeder")
    dp = _parse_ports(str(SC / "drain.v"), "drain")
    got, seen = [], set()
    for d, rng, n in fp + dp:
        if n.startswith("m_axi_") and n not in seen:
            seen.add(n)
            got.append((d, rng, n))
    assert got == HACC_AXI_PORTS, "HACC_AXI_PORTS has drifted from the Bambu files"
    skip = {"clock", "reset", "start_port", "done_port", "cache_reset"}
    from codegen.systolic.mesh import _FIFO_EDGE_PREFIXES
    scal = [n for _d, _r, n in dp
            if not n.startswith("m_axi_") and n not in skip
            and not any(n.startswith(p + "_") for p in _FIFO_EDGE_PREFIXES)]
    assert scal == _DRAIN_SCALARS


@_needs_bambu
@pytest.mark.parametrize("rows,cols", GEOMS)
@pytest.mark.parametrize("counters", [False, True])
def test_the_emitted_top_is_byte_identical_without_the_bambu_files(
        rows, cols, counters):
    with_files = gen_conv_top_struct(
        rows, cols, str(SC / "feeder.v"), str(SC / "drain.v"),
        top_name="top_level", struct_drain=True, counters=counters)
    without = gen_conv_top_struct(
        rows, cols, None, None,
        top_name="top_level", struct_drain=True, counters=counters)
    assert with_files == without


@pytest.mark.skipif(not (DEPLOY / "systolic_m16db/src/top_level.v").exists(),
                    reason="shipped systolic_m16db absent")
def test_without_the_bambu_files_it_still_reproduces_the_shipped_top():
    """The strongest form: no Bambu input at all, and the output is the file
    that was synthesised, routed and run bit-exactly on the card."""
    shipped = (DEPLOY / "systolic_m16db/src/top_level.v").read_text()
    got = gen_conv_top_struct(12, 16, None, None, top_name="top_level",
                              struct_drain=True, counters=False)
    assert got == shipped


def test_the_legacy_bambu_path_still_requires_its_files():
    """`struct_drain=False` INSTANTIATES the Bambu drain, so it genuinely needs
    that module's ports. Only the structural path is freed, and the failure for
    the legacy one must stay loud rather than emitting a top with no drain."""
    with pytest.raises((TypeError, AttributeError, OSError, ValueError)):
        gen_conv_top_struct(12, 16, None, None, top_name="top_level",
                            struct_drain=False)


# ---------------------------------------------------------------------------
# The in-repo entry point must produce the SAME RTL as the out-of-repo script.
# ---------------------------------------------------------------------------

@pytest.mark.slow
def test_mapping_to_hw_reproduces_a_deploy_without_any_bambu_file(tmp_path):
    """`codegen.mapping_to_hw` is the in-repo path and it had drifted badly
    from `~/bin/mk_deploy.sh`, which is what actually built every board deploy
    (the list of gaps A11 / G04):

      * it required `--drain` and `--feeder`, two Bambu outputs;
      * it emitted NO structural drain at all -- it namespaced Bambu's
        `drain.v` into `drain_ns.v`, while mk_deploy generated `sdrain.v` from
        `gen_drain_struct`;
      * it could not express the RTL switches that select the shipped design,
        so `w_edge_depth` stayed at gen_mesh's default of 4 rather than the
        shipped 32, and `wt_pipeline`/`batch_guard` were unreachable.

    So the two entry points produced different designs, and only the one
    outside the repo was ever built. This checks they now agree byte for byte.
    """
    e7a = pathlib.Path("/scratch/dguarnizo/stage1/e7a")
    deploy = DEPLOY / "systolic_e7a/src"
    if not (e7a / "FF_output.txt").exists() or not deploy.exists():
        pytest.skip("the e7a stage-1 bundle or its deploy is absent")

    # Reproduce with the switches THAT deploy was made with, read from its own
    # provenance. `npos_max` matters here: it became mapping-derived on
    # 2026-10-17 (784 for this workload) and this deploy was generated before
    # that with the 3,136 default. Regenerating it is not an option -- its build
    # is a 4-8 h link -- so the comparison uses the recorded value, defaulting
    # to 3,136 for anything predating the field.
    import json as _json
    import subprocess
    prov = _json.loads((deploy.parent / "provenance.json").read_text())
    npos = str(prov.get("rtl_switches", {}).get("npos_max", 3136))
    r = subprocess.run(
        [sys.executable, "-m", "codegen.mapping_to_hw",
         str(e7a / "FF_output.txt"), "--workload", "128,128,28,28,3,3",
         "--out", str(tmp_path), "--K", "8",
         "--dual-gather", "--dbl-buffer", "--batch-guard",
         "--w-edge-depth", "32", "--wt-pipeline", "--counters",
         "--npos-max", npos],
        cwd=str(ROOT), capture_output=True, text=True,
        env=dict(__import__("os").environ, PYTHONPATH=str(ROOT / "src")),
        timeout=600)
    assert r.returncode == 0, r.stdout + r.stderr
    # no Bambu drain was namespaced, because none was given
    assert not (tmp_path / "drain_ns.v").exists()
    for f in ("mesh.v", "pe_fp.v", "sfeed.v", "sdrain.v", "top_level.v"):
        assert (tmp_path / f).read_text() == (deploy / f).read_text(), \
            f"{f} differs from the deploy mk_deploy.sh produced"


def test_the_bambu_drain_path_still_demands_its_file():
    """`--bambu-drain` instantiates that module, so a missing `--drain` must be
    a loud refusal rather than a deploy with no drain in it."""
    from codegen import mapping_to_hw
    with pytest.raises(SystemExit, match="--drain"):
        mapping_to_hw.build("/dev/null", {"M": 1, "C": 1, "P": 1, "Q": 1,
                                          "R": 1, "S": 1},
                            None, None, "/tmp/never", struct_drain=False)
