"""The built architecture must be a model of the REAL accelerator.

WHY THIS EXISTS
  `tests/test_ff_mapping_fidelity.py` claims to pin FactorFlow's agreement with
  the shipped mapping, but it compares two hard-coded strings and never runs
  FactorFlow -- so it cannot detect drift in FF, in the architecture, or in the
  mesh choice. This file runs the real thing.

WHAT IS AND IS NOT STABLE (measured, 5 consecutive runs)
  FactorFlow's search is MULTITHREADED (Settings.THREADS_COUNT = 8) and its
  output is NOT deterministic in the printed mapping: the split of the reduction
  loops between DRAM and BRAM came back three different ways
  (`DRAM M:4,R:3`/`BRAM C:16,Q,P`; `DRAM M:4,C:16`/`BRAM R:3,Q,P`;
  `DRAM M:4,C:8`/`BRAM R:3,C:2,Q,P`).

  Everything the BUILD depends on was invariant to the cycle and the word:
  the mesh, both spatial assignments, all three DRAM traffic totals and the
  predicted latency. So this file pins those, and never the printed block.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "FactorFlow"))

from codegen.ff_arch_build import (build_arch, choose_mesh, max_pes,       # noqa: E402
                                   max_bram_positions, write_arch_file,
                                   PRECISION_BITS)
from codegen.feasibility import MEASURED_ROUTED, DEVICE, PE_COST            # noqa: E402
import resource_model as R                                                  # noqa: E402

EX12 = {"M": 64, "C": 64, "P": 56, "Q": 56, "R": 3, "S": 3}


def impose(arch, workload: dict, target: dict):
    """Put `target`'s factors on their levels, as FactorFlow's search would.

    `resource_model.spatial_shape` deliberately bills the CURRENT MAPPING, not
    the declared mesh, because a mapping may under-fill the mesh and billing the
    declaration would over-charge. So it reads 1x1 on a freshly built arch and
    needs an imposed mapping to mean anything -- the same reason the list of gaps section
    5 withdraws a penalty check that was run on an uninitialised architecture.
    """
    from computations import Shape
    import utils
    comp = Shape(**{k: v for k, v in workload.items()})
    comp.fitToCoupling(arch.coupling)
    arch.initFactors(comp)
    arch.setupBypasses()
    arch.setupSpatialLevelPointers()
    names = [l.name for l in arch]
    for lvl, dims in target.items():
        for d, n in dims.items():
            for prime in utils.prime_factors_list(n):
                assert arch.moveFactor(0, names.index(lvl), d, prime, 1), \
                    f"could not move {d}x{prime} to {lvl}"
    return arch

# The deployed design, from deploy/systolic_m16db and BOTTLENECK_LOG #128/#140.
DEPLOYED_ROWS, DEPLOYED_COLS = 12, 16
# Hardware `run` counter for the shipped fabric, #148. NOT host time: the host
# metric overstates by ~3.6% because XRT quantises the kernel clock to 5 MHz
# and xbutil prints the REQUEST, not the achieved clock.
BOARD_RUN_CYCLES = 721_962
MAC_FLOOR = 602_112

# What the hardware actually moves over its three AXI masters, by construction
# of the RTL: 12 taps x 3,136 positions x 192 passes of activations, every
# weight exactly once, every output exactly once.
HW_ACT_WORDS = 12 * 56 * 56 * 192          # 7,225,344
HW_WEIGHT_WORDS = 12 * 16 * 192            # 36,864
HW_OUTPUT_WORDS = 64 * 56 * 56             # 200,704


# ── the builder, without running FactorFlow ────────────────────────────────

def test_the_builder_derives_the_deployed_mesh():
    arch, meta = build_arch(EX12)
    assert (meta["rows"], meta["cols"]) == (DEPLOYED_ROWS, DEPLOYED_COLS)
    assert meta["pes"] == 192 and meta["pes"] in MEASURED_ROUTED
    assert meta["n_pass"] == 192 and meta["n_chunk"] == 48 and meta["n_mb"] == 4


def test_the_mesh_choice_is_legal_not_merely_largest():
    """rows | C*R*S and cols | M. Violating it made the drain write only
    output channels 0..39 (BOTTLENECK_LOG #75)."""
    for wl in (EX12,
               {"M": 64, "C": 3, "P": 112, "Q": 112, "R": 7, "S": 7},
               {"M": 256, "C": 64, "P": 56, "Q": 56, "R": 1, "S": 1},
               {"M": 128, "C": 128, "P": 28, "Q": 28, "R": 3, "S": 3}):
        rows, cols = choose_mesh(wl, max_pes("fp32"))
        assert (wl["C"] * wl["R"] * wl["S"]) % rows == 0, (wl, rows)
        assert wl["M"] % cols == 0, (wl, cols)


def test_the_bram_level_describes_the_measured_drain():
    """326 BRAM tiles measured on the routed 192-PE design (#128).

    The shipped architecture declared NO such level, and that omission alone
    put FactorFlow's latency 7.80x above the board.
    """
    arch, meta = build_arch(EX12)
    bram = next(l for l in arch if l.name == "BRAM")
    # cols * 2 arrays of n_pos words -- sdrain.v, with ram_style = "block"
    assert meta["bram_words"] == 2 * 16 * 3136 == 100_352
    assert bram.size == meta["bram_words"]
    # FactorFlow's usable capacity is size/multiple_buffering (levels.py:698),
    # so the TOTAL goes in size and the second buffer in multiple_buffering.
    assert bram.multiple_buffering == 2
    assert bram.size / bram.multiple_buffering == 16 * 3136
    measured = MEASURED_ROUTED[192]["bram"]
    assert abs(meta["bram_tiles"] - measured) / measured < 0.02, \
        f"{meta['bram_tiles']} tiles modelled vs {measured} measured"
    assert sorted(bram.bypasses) == ["in", "w"], "outputs only live here"


def test_no_level_uses_the_halving_bandwidth_shorthand():
    """`MemLevel(bandwidth=N)` becomes read = write = N/2 (levels.py:274).

    The generated store said `bandwidth = 2  # dual-port gather` and reached the
    model as 1.0 -- which made the on-chip store the binding level for every
    workload in the E0 suite. Always pass both explicitly.
    """
    arch, _ = build_arch(EX12)
    for lvl in arch:
        if hasattr(lvl, "read_bandwidth"):
            assert lvl.read_bandwidth > 0 and lvl.write_bandwidth > 0
    bram = next(l for l in arch if l.name == "BRAM")
    # 16 columns read-modify-write + the 2-word gather (#111/#118)
    assert bram.read_bandwidth == 18.0 and bram.write_bandwidth == 16.0


def test_no_staging_buffer_is_declared():
    """The accelerator stages nothing on chip: the feeder reads HBM straight
    into per-lane line buffers. The fictional 54,432-word staging level is what
    caused the routing failures of #68 and #69. The only BRAM here is the
    drain's, and it bypasses 'in' and 'w' -- it cannot hold them."""
    arch, _ = build_arch(EX12)
    names = [l.name for l in arch]
    assert names == ["DRAM", "BRAM", "SACols", "SARows",
                     "InRegister", "WRegister", "OutRegister", "Compute"]
    bram = next(l for l in arch if l.name == "BRAM")
    assert "in" in bram.bypasses and "w" in bram.bypasses


def test_the_family_rule_is_in_the_search_space_itself():
    """A row broadcasts its activation east, so columns can differ only by
    weight -- only by M. Rows reduce over the flattened (C,R,S).

    The deleted `arch_alveo_u55c_conv` declared `SACols dims=['Q','M']` and
    `SARows dims=['S','C','M']`, which is how FactorFlow came to return
    `SARows C:8 M:8` (the list of gaps G21) -- a mapping the RTL generator cannot build.
    """
    arch, _ = build_arch(EX12)
    cols = next(l for l in arch if l.name == "SACols")
    rows = next(l for l in arch if l.name == "SARows")
    assert list(cols.dims) == ["M"]
    assert set(rows.dims) <= {"C", "R", "S"} and "M" not in rows.dims


def test_the_arch_opts_into_the_resource_model():
    """`Settings.RESOURCE_FEASIBILITY_IN_WART` is global, so the penalty used to
    be applied to Eyeriss, Simba, TPU and Gemmini as well -- billing them
    against the U55C's LUT budget and our drain's BRAM replication. The model is
    now opt-in, and an architecture that does not opt in gets 1.0, meaning
    'no opinion', NOT 'feasible'."""
    arch, meta = build_arch(EX12)
    assert R.is_modelled(arch), "the gate would be silently OFF for our own arch"
    assert meta["resource_family"] == R.MODELLED_FAMILY

    # On the deployed mapping the gate must pass and name nothing.
    impose(arch, EX12, {"SACols": {"M": 16}, "SARows": {"S": 3, "C": 4}})
    assert R.feasibility_penalty(arch) == 1.0
    assert R.violations(arch) == []
    # rows and cols come from the DIMS, not from the level name -- and `cols` is
    # exactly what bills the drain's BRAM, so a wrong split mis-bills it.
    _, rows, cols, systolic = R.spatial_shape(arch)
    assert (rows, cols) == (12, 16) and systolic


def test_the_gate_refuses_a_mesh_that_cannot_route():
    """The penalty must be HARD: an unbuildable mapping is unselectable, not
    merely unattractive. 48x64 = 3,072 PEs is ~7x over the routable LUT line."""
    assert R.SOFT_PENALTY is False, "an unbuildable mapping must score 0, not 0.0001"
    from codegen.feasibility import check
    assert check(12, 16).feasible, "the mesh that routed must pass"
    refused = check(48, 64)
    assert not refused.feasible and refused.worst == "lut", refused
    assert refused.factor > 5.0, f"only {refused.factor:.2f}x over"


def test_an_unmodelled_architecture_gets_no_opinion_rather_than_a_verdict():
    class Foreign:
        name = "Eyeriss (conv)"
    assert not R.is_modelled(Foreign())
    assert R.feasibility_penalty(Foreign()) == 1.0
    assert "not modelled" in R.violations(Foreign())[0]


def test_the_bram_level_is_sized_by_the_device_not_the_workload():
    """`gen_ff_arch.py` sized the level at the full P*Q and RAISED when it did
    not fit: "the drain accumulator needs 3957 BRAM tiles for cols=16,
    n_pos=50176, and the device has 2016". A memory level states what the device
    HAS; FactorFlow then tiles the loops into it. Sizing by the workload turns a
    tiling problem into a refusal."""
    big = {"M": 16, "C": 16, "P": 224, "Q": 224, "R": 3, "S": 3}
    arch, meta = build_arch(big)                      # must NOT raise
    assert meta["bram_tiled"] is True
    assert meta["bram_positions"] == meta["bram_positions_max"] < meta["n_pos"]
    bram = next(l for l in arch if l.name == "BRAM")
    from codegen.feasibility import drain_bram_tiles
    assert drain_bram_tiles(meta["cols"], meta["bram_positions"]) <= DEVICE["bram"]
    # and the whole tile does fit for ex12, so nothing changes for the deployed design
    _, ex12_meta = build_arch(EX12)
    assert ex12_meta["bram_tiled"] is False


def test_precision_changes_the_budget_and_the_bus_in_operands():
    """Different precisions consume different LUT/DSP per PE, so a different
    number of PEs fits; and a fixed 512-bit beat carries more OPERANDS at a
    narrower precision, so DRAM bandwidth in operands/cycle scales too."""
    fp32, fp16, int8 = (max_pes(p) for p in ("fp32", "fp16", "int8"))
    # CHANGED 2026-10-17 by E4, from (216, 355, 1292). `max_pes` used to divide
    # the LUT budget by the per-PE cost ALONE, which omitted the drain entirely
    # -- over-stating the device, the unsafe direction. It now also charges
    # `CALIB["lut_per_col"]` at the fewest columns the generator permits
    # (`cols >= pes / feeder_max_rows()`, because a column's weights are one
    # 512-bit beat), so it stays an upper bound over shapes while costing
    # hardware the mesh cannot be built without.
    #
    # int8 falls furthest, 1,292 -> 1,017, and that is deliberate: the drain is
    # NOT narrowed by the PE precision. It gathers and accumulates 32-bit
    # partial sums whatever the multipliers are, so its per-column cost carries
    # over unscaled. At int8's 159-LUT PEs the drain is the dominant term, and
    # pretending otherwise is what would authorise a mesh that cannot route.
    assert (fp32, fp16, int8) == (220, 349, 1017), (fp32, fp16, int8)
    _, m32 = build_arch(EX12, precision="fp32")
    _, m8 = build_arch(EX12, precision="int8", rows=12, cols=16)
    assert m8["dram_read_bw"] == m32["dram_read_bw"] * 4      # 32/8 bits
    # ALL THREE ARE NOW MEASURED (2026-10-16, OOC on xcu55c-fsvh2892-2L-e).
    assert m32["precision_measured"] and m8["precision_measured"]


def test_the_inferred_per_pe_costs_were_wrong_and_are_now_measured():
    """int8 and fp16 used to be INFERRED from the DSP48E2's 27x18 width, and
    `pe_cost` refused them. Measured 2026-10-16 by OOC synthesis, with fp32 as
    the control (it reproduced 950 LUT / 4 DSP exactly):

        precision | LUT | DSP | lat | had been inferred as
        fp32      | 950 |   4 |  19 | (950, 4)  <- control
        fp16      | 578 |   3 |  17 | (300, 1)
        int8      | 159 |   1 |   4 | (120, 1)

    The inference was wrong in the UNSAFE direction: fp16 takes THREE DSPs, not
    one, so a budget built on it would have authorised ~3x too many PEs.
    """
    from codegen.feasibility import PE_MAC_LATENCY
    assert PE_COST["fp32"] == (950, 4, True)
    assert PE_COST["fp16"] == (578, 3, True)
    assert PE_COST["int8"] == (159, 1, True)
    assert PE_MAC_LATENCY == {"fp32": 19, "fp16": 17, "int8": 4}
    for prec in ("fp32", "fp16", "int8"):
        build_arch(EX12, precision=prec, rows=12, cols=16)   # must NOT raise


def test_a_measured_cost_is_not_a_licence_to_build():
    """Measuring int8's cost stopped `pe_cost` refusing it -- so without this
    the gate would have let an int8 mapping through to a build that generates
    fp32 RTL. The RTL generator takes no precision argument at all and `mk_deploy.sh`
    hardcodes `"precision": "fp32"` into the provenance (the list of gaps G32)."""
    from codegen.mapping_check import RTL_PRECISIONS, unbuildable_features
    from codegen.ff_mapping import parse
    assert RTL_PRECISIONS == ("fp32",)
    m = parse("""
DRAM ----------> M: 4
BRAM ----------> R: 3, C: 16, Q: 56, P: 56
SACols --------> M: 16
SARows --------> S: 3, C: 4
""", EX12)
    assert unbuildable_features(m, "fp32") == []
    for prec in ("int8", "fp16"):
        reasons = unbuildable_features(m, prec)
        assert any(f"precision {prec}" in r for r in reasons), reasons


def test_the_builder_refuses_an_illegal_mesh_rather_than_adjusting_it():
    with pytest.raises(ValueError, match="illegal for this workload"):
        build_arch(EX12, rows=5, cols=16)          # 5 does not divide 576
    with pytest.raises(ValueError, match="illegal for this workload"):
        build_arch(EX12, rows=12, cols=24)         # 24 does not divide 64
    with pytest.raises(ValueError, match="exceeds"):
        build_arch(EX12, rows=48, cols=64)         # 3,072 PEs


def test_the_emitted_file_is_a_call_not_a_copy(tmp_path):
    """Nine hand-copied 220-line architecture files meant nine chances to
    disagree about one device, and their banners drifted: the committed 12x16
    file still claims 'budget 203 PEs, 1225 LUT per PE' while the calibration it
    imports now yields 216 and 833.9."""
    _, meta = build_arch(EX12)
    p = tmp_path / "a.py"
    write_arch_file(str(p), EX12, meta, "fp32", 12, 16)
    src = p.read_text()
    assert "build_arch" in src and "MemLevel" not in src
    assert len(src.splitlines()) < 30, "an architecture file must not be a copy"


# ── running FactorFlow for real ────────────────────────────────────────────

def _run_ff(arch_file: Path, workload: dict) -> str:
    args = [str(workload[d]) for d in ("M", "P", "Q", "C", "R", "S")]
    r = subprocess.run([sys.executable, "main_cli.py", str(arch_file)] + args,
                       cwd=str(ROOT / "FactorFlow"), capture_output=True,
                       text=True, timeout=1800)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-2000:]
    return r.stdout


@pytest.mark.slow
def test_factorflow_returns_the_deployed_design_on_the_built_architecture(tmp_path):
    """E1. The headline: with the BRAM level declared, FactorFlow's own search
    arrives at the mesh and lane assignment that are on the board, and its DRAM
    traffic is EXACTLY what the hardware moves.

    Pins invariants only -- the DRAM/BRAM split of the reduction varies between
    runs and is cost-neutral (verified: 5 runs, 3 different splits, identical
    latency and traffic)."""
    _, meta = build_arch(EX12)
    p = tmp_path / "ex12.py"
    write_arch_file(str(p), EX12, meta, "fp32", 12, 16)
    out = _run_ff(p, EX12)

    assert "no opinion" not in out, "the feasibility gate was not applied"
    assert "REFUSED" not in out, "FF returned a mapping the gate refuses"

    assert re.search(r"^SACols\s*-+>\s*M: 16\s*$", out, re.M), out[-2000:]
    rows = re.search(r"^SARows\s*-+>\s*(.+)$", out, re.M).group(1)
    assert {k: int(v) for k, v in re.findall(r"([MCPQRS]): (\d+)", rows)} == \
        {"S": 3, "C": 4}, rows

    m = re.search(r"^DRAM:\s+(\d+) In_R, (\d+) W_R, (\d+) Our_R", out, re.M)
    in_r, w_r, our_r = (int(x) for x in m.groups())
    assert in_r == HW_ACT_WORDS, f"{in_r} vs hardware {HW_ACT_WORDS}"
    assert w_r == HW_WEIGHT_WORDS, f"{w_r} vs hardware {HW_WEIGHT_WORDS}"
    assert our_r == 0, "the hardware never reads partial sums back from HBM"
    out_w = int(re.search(r"^DRAM:\s+Out_R = \d+ \(reads\) \+ \d+ \(drains\), "
                          r"Out_W = (\d+)", out, re.M).group(1))
    assert out_w == HW_OUTPUT_WORDS, f"{out_w} vs hardware {HW_OUTPUT_WORDS}"

    lat = int(re.search(r"Max Latency:\s*(\d+)cc", out).group(1))
    # 662,006 measured. Under the board, and the residual is the pass-boundary
    # fill FactorFlow structurally cannot express -- see plan.py's note on why
    # switching the mesh-fill term on would double-count.
    assert MAC_FLOOR <= lat <= BOARD_RUN_CYCLES, lat
    assert abs(lat / BOARD_RUN_CYCLES - 1) < 0.10, \
        f"{lat} is {lat/BOARD_RUN_CYCLES:.3f}x the board's {BOARD_RUN_CYCLES}"


@pytest.mark.slow
def test_declaring_bram_removes_the_weight_versus_output_false_choice(tmp_path):
    """E2. Without an on-chip output store, FactorFlow must choose between
    re-reading every weight and writing every partial sum back to HBM. Measured
    on the shipped architecture, same printed factor block, DRAM loop order the
    only change:

        P,Q innermost : W_R     36,864   Out_W  9,633,792   latency  5,633,796
        P,Q outermost : W_R 115,605,504  Out_W    200,704   latency 21,739,973

    3,136x in weight traffic, 48x in output traffic, 3.86x in latency. The
    hardware does neither. With BRAM declared, both minima are available at
    once, which is what this asserts.
    """
    _, meta = build_arch(EX12)
    p = tmp_path / "ex12.py"
    write_arch_file(str(p), EX12, meta, "fp32", 12, 16)
    out = _run_ff(p, EX12)
    m = re.search(r"^DRAM:\s+(\d+) In_R, (\d+) W_R", out, re.M)
    w_r = int(m.group(2))
    out_w = int(re.search(r"Out_W = (\d+)", out).group(1))
    assert w_r == HW_WEIGHT_WORDS and out_w == HW_OUTPUT_WORDS, \
        f"both must be minimal simultaneously, got W_R={w_r} Out_W={out_w}"


# ── migrated from tests/test_gen_ff_arch.py, which tested the regex generator ──

def test_one_cost_definition_is_shared_by_sizing_and_checking():
    """Sizing with the lone-PE figure (950 LUT) while checking with the in-mesh
    figure produced a budget the gate then rejected. Pin the IDENTITY, not the
    number -- the value moved 1,224.6 -> 833.9 when CALIB was refitted."""
    from codegen.feasibility import CALIB, check, in_mesh_pe_cost
    lut, dsp = in_mesh_pe_cost("fp32")
    assert lut == CALIB["lut_per_pe"], "sizing and checking must use ONE definition"
    assert dsp == 4
    rows, cols = choose_mesh(EX12, max_pes("fp32"))
    assert check(rows, cols).feasible


def test_every_derived_mesh_passes_the_gate_at_any_aspect():
    from codegen.feasibility import check
    for aspect in (0.25, 0.5, 1.0, 2.0, 4.0):
        _, meta = build_arch(EX12, aspect=aspect)
        v = check(meta["rows"], meta["cols"], n_pos=meta["bram_positions"])
        assert v.feasible, (aspect, meta["rows"], meta["cols"], v)
        assert meta["pes"] <= meta["pe_budget"]


def test_the_budget_that_matches_the_12x8_design_derives_it():
    """The rule must reproduce the mesh validated bit-exact on 2026-10-02: at a
    budget of 112 PEs the largest legal mesh is exactly the 12x8 we built."""
    assert choose_mesh(EX12, 112) == (12, 8)
    assert 96 in MEASURED_ROUTED


def test_dram_bandwidth_follows_the_interface_we_actually_build():
    """The deleted arch's 5.65 words/cycle was an 8-bundle figure rescaled to 3.
    Bandwidth is a property of the AXI interface the kernel instantiates, so it
    must follow the master count."""
    _, three = build_arch(EX12, axi_masters=3)
    _, eight = build_arch(EX12, axi_masters=8)
    assert abs(three["dram_read_bw"] / eight["dram_read_bw"] - 3 / 8) < 1e-9
    assert three["dram_read_bw"] == 10.97      # the measured feeder rate, #116


def test_max_pes_accepts_every_measured_precision():
    for prec in ("fp32", "fp16", "int8"):
        assert max_pes(prec) > 0
    with pytest.raises(ValueError, match="unknown precision"):
        max_pes("bf16")


def test_no_mesh_is_chosen_without_a_workload():
    """The old chooser had a no-workload fallback that returned the
    nearest-to-square shape -- 14x14 for a budget of 203, and 14 divides neither
    576 nor 64, so the toolchain could emit a mesh that cannot be built at all.
    There is no such fallback now: the workload is required."""
    import inspect
    sig = inspect.signature(choose_mesh)
    assert list(sig.parameters)[0] == "workload"
    assert sig.parameters["workload"].default is inspect.Parameter.empty
