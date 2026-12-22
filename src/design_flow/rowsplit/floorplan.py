#!/usr/bin/env python3
"""floorplan.py <stage-2 dir> <deploy dir> [--sizes HIER_RPT] [--search] [--fill F] [--sll F]
(design flow, stage 4; gap G39: making a large design route is the flow's job)

SLR floorplan of a row-split deploy, computed from the topology the deploy already knows
(<stage-2 dir>/ff_arch.json: the module instances, every FIFO link with its width, every AXI
bundle with its width and owner). Writes two files into the deploy:

  floorplan.json  instance -> SLR, and what the assignment costs: LUT/DSP/BRAM per SLR against
                  the dynamic region's capacity there, and SLLs per SLR boundary. These are the
                  numbers FactorFlow's target can price (a point whose best floorplan needs more
                  SLLs or a fuller SLR than a routed design ever had is a routing risk).
  floorplan.tcl   a PLACE_DESIGN.TCL.PRE hook: every module instance into the platform's own
                  pblock_dynamic_SLR<k> (the pblocks Vitis itself uses for --connectivity.slr),
                  every FIFO into its consumer's SLR. It refuses (error) when a cell is missing.

The model, every constant with its source:
  * U55C = 3 SLRs in a column, HBM at the bottom of SLR0: every AXI bundle's channels run down
    to SLR0 (hmss_0 and the HBM ports are there).
  * A FIFO link between SLR a and SLR b costs width_bits + 2 handshake wires on every boundary
    between a and b; an AXI bundle of an instance in SLR s costs its data width + AXI_CTRL on
    every boundary below s (a read master: R data + AR channel; a write master: W + AW + B).
  * WHOLE-DESIGN basis (2026-12-22): an SLR's fill = (the kernel's use there + the platform's own
    footprint there, platform(bundles)) / the SLR's sites (SITES_U55C), per resource (LUT, DSP,
    BRAM), against ENVELOPE; a boundary's SLLs = the kernel's + PLATFORM_SLL. This is the basis of
    report_utilization -slr, so the price and the envelope compare like with like. (Until then the
    kernel alone was divided by CAPACITY_U55C, the dynamic region's room: p8g7c priced 0.60 there and
    failed at 72.3% LUT / 85.1% BRAM of its whole SLR0.)
  * WIRE demand (2026-12-22): an SLR's fill is also its net wirelength (module_wire() of every instance
    there + the platform's, which grows with the AXI bundles in SLR0) over WIRE_ENVELOPE. LUT, BRAM, DSP
    and SLLs did not separate p8g7c_fp2 (25 bundles, not routable) from g8c8n128 (19 bundles, routed); the
    wirelength does, because hmss_0 (the AXI bundles' HBM paths) is its largest owner in SLR0.
  * Module sizes: a hierarchical utilization report of the kernel synthesis (--sizes, measured),
    else FactorFlow's own price of the point ff_arch.json names (targets/rowsplit.py
    floorplan_sizes(): the measured g8c8m2l2 table SIZES_2410 scaled by the model's ratio, so a
    128-bit-link drain is its own size, not the 512-bit table's), else SIZES_2410 itself.
DEFAULTS = WHAT FACTORFLOW PRICED (2026-12-17): without --sizes and --search the assignment is
FactorFlow's own counted floorplan of the point (RowSplitPrice.expand of predicted.floorplan's
state), its cost evaluated here with the same sizes, so stage 4 applies what FF priced with no
hand flag; --fill / --sll default to the envelope FF prices against (ENVELOPE (LUT, DSP, BRAM) =
(0.7116, 0.5167, 0.6101) of an SLR, WIRE_ENVELOPE, SLL_ENVELOPE = 15,734 / 23,040, whole design: the largest
ROUTED design's, not a measured failure threshold; --fill is in units of ENVELOPE). --search (or --sizes)
runs the instance-level search below instead.
Search (deterministic): local search over instance -> SLR, single moves and pair swaps, from
fixed-seed random starts. Score = the worst PRESSURE, min-max: each SLR's fill / --fill and each
boundary's SLLs / (--sll x SLLs), then their sum. pressure <= 1.0 = within both limits.

FactorFlow's price (2026-12-15): RowSplitPrice / price_rowsplit() search the SAME cost in module
COUNTS (the row-split topology is symmetric), ~10-80 ms a shape against this search's ~40 s, so
src/design_flow/targets/rowsplit.py prices every point against the ROUTED ENVELOPE
(ENVELOPE, SLL_ENVELOPE; whole-design basis). On g8c8m2l2 (128-bit links, measured sizes) both
searches found the same 10,636 / 9,834 kernel SLLs (kernel-only basis, 2026-12-15);
tests/stage2/rowsplit/test_link_width.py checks that the counted cost
equals evaluate() of the instance assignment it expands to.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import random
import re
import sys

# ---------------------------------------------------------------------- the board (U55C)
N_SLR, HBM_SLR = 3, 0
# SLLs per SLR boundary: report_utilization -slr of every U55C build ("Available" 23,040 for
# SLR2 <-> SLR1 and SLR1 <-> SLR0; g8c8m2l2 impl_1_slr_util_placed.rpt).
SLL_PER_BOUNDARY = 23_040
# Dynamic-region capacity per SLR, xilinx_u55c_gen3x16_xdma_3_202210_1: report_utilization
# -pblocks pblock_dynamic_SLR<k>, Available minus Used after place_design -unplace (Used = the
# platform's own fixed cells there, hmss_0 in SLR0), on g8c8m2l2's checkpoint, 2026-11-22
# (polar_fp/probe/place_probe2.tcl + pblock_usable.tcl; probe/p1/pblock_SLR<k>.rpt).
CAPACITY_U55C = {  # (CLB LUT, DSP, BRAM tile) per SLR
    0: (304_993, 2_664, 600), 1: (350_645, 2_784, 576), 2: (385_251, 2_928, 600)}
# WHOLE-DESIGN BASIS (2026-12-22, polar_fp2/calib/CALIBRATION.txt). CAPACITY_U55C above is where the
# kernel's cells may go; it is NOT what routes: p8g7c (dRP9, 512-ch 8g7c, 25 bundles) priced at kernel fill
# 0.60 / 0.65 / 0.16 against it and failed with SLR0 at 72.3% LUT, 85.1% BRAM, 99.2% CLB of the WHOLE SLR
# (shell + hmss_0 + kernel). Every pricing below adds the platform's own per-SLR footprint to the kernel and
# divides by the whole SLR's sites, the basis of report_utilization -slr, so the envelope and the price
# compare like with like.
# Sites per SLR (CLB LUT, DSP, BRAM tile): Used / % of every impl_1_slr_util_placed.rpt (sum 1,303,680 LUT).
SITES_U55C = {0: (439_680, 2_880, 672), 1: (432_000, 3_072, 672), 2: (432_000, 3_072, 672)}
# The platform's footprint per SLR (everything placed that is not the kernel), as FactorFlow must add it to
# its own priced kernel: the five FF-floorplanned builds (dRP7/g4c8w8free, dRP8/g4c8w16lean, dRP6/g8c4free,
# dRP6/g8c8n128, dRP9/p8g7c; 10/10/18/19/25 bundles), placed whole minus floorplan.json's priced kernel in
# that SLR, mean. LUT grows in SLR0 (hmss_0, beside the HBM) by PLATFORM_LUT_PER_BUNDLE: the synthesized HBM
# block design (bd_85ad_*) is 53,150 / 92,142 / 96,948 / 125,784 LUT at 10 / 18 / 19 / 25 bundles. BRAM: 60 /
# 90 / 50 = p8g7c, whose floorplan holds no kernel BRAM in SLR1/2 (SLR0: 572 placed - 512 kernel synthesis);
# residual <= 2 tiles on the other four; whole minus kernel synthesis is 198..200 on all 16 placed builds.
PLATFORM_U55C = {0: (9_732, 0, 60), 1: (37_972, 0, 90), 2: (18_698, 4, 50)}     # (LUT, DSP, BRAM) at 0 bundles
PLATFORM_LUT_PER_BUNDLE = 4_842                                                  # SLR0
# SLLs the platform adds on each boundary (SLR1|0, SLR2|1): placed minus FF's priced kernel SLLs, the same
# five builds, mean (5,188..5,391 and 5,119..5,144: FF's kernel SLL model is right, the offset is constant).
PLATFORM_SLL = (5_322, 5_129)


def platform(bundles: int) -> dict:
    """{SLR: (LUT, DSP, BRAM)} the platform places there, at this many AXI bundles."""
    return {s: (v[0] + (PLATFORM_LUT_PER_BUNDLE * bundles if s == HBM_SLR else 0), v[1], v[2])
            for s, v in PLATFORM_U55C.items()}
# AXI channel wires besides the data bus (AXI4 at Bambu's widths, 32-bit address): AR or AW
# (addr 32 + len 8 + size 3 + burst 2 + lock 1 + cache 4 + prot 3 + qos 4 + region 4 + id 1 +
# valid/ready 2 = 64) plus R (resp 2 + last 1 + id 1 + valid/ready 2 = 6) or W+B (strb 64 +
# last 1 + valid/ready 2, B resp 2 + id 1 + valid/ready 2 = 72).
AXI_CTRL = {"read": 64 + 6, "write": 64 + 72}
HANDSHAKE = 2     # write + full_n (or read + empty_n): the FIFO's control across the cut

# Per-kind kernel-synthesis sizes (LUT, DSP, RAMB36): g8c8m2l2's kernel synthesis,
# report_utilization -hierarchical (polar_fp/diag/ooc_hier.rpt), Bambu 2024.10, vendor pe.
SIZES_2410 = {"grp": (57_843, 496, 0), "drain": (17_139, 18, 16), "afeed": (7_798, 0, 64),
              "wfeed": (4_899, 0, 32), "merge": (2_169, 0, 0), "writer": (859, 0, 0),
              "fifo1024": (618, 0, 0), "fifo512": (318, 0, 0)}


def fifo_size(width: int) -> tuple:
    # dataflow_fifo after fifo_nozero, 32 deep: 30 LUT + 296 LUTRAM per 512 bits (ooc_hier.rpt)
    return (round(30 + 296 * width / 512), 0, 0)


def parse_hier(rpt: pathlib.Path, names: list[str]) -> dict:
    """Instance sizes from report_utilization -hierarchical: '| <name>_i | ... |' rows."""
    out = {}
    for line in rpt.read_text(errors="ignore").splitlines():
        m = re.match(r"\|\s+(\w+)_i\s+\|\s*\S+\s*\|\s*(\d+)\s*\|(.*)", line)
        if not m or m.group(1) not in names:
            continue
        cols = [c.strip() for c in m.group(3).split("|")]
        # Total LUTs | Logic LUTs | LUTRAMs | SRLs | FFs | RAMB36 | RAMB18 | URAM | DSP Blocks
        lut, ramb36, ramb18, dsp = int(m.group(2)), int(cols[4]), int(cols[5]), int(cols[7])
        out[m.group(1)] = (lut, dsp, ramb36 + ramb18 / 2)
    return out


def _target():
    src = pathlib.Path(__file__).resolve().parents[2]
    if str(src) not in sys.path:
        sys.path.insert(0, str(src))
    from design_flow.targets import rowsplit
    return rowsplit


def ff_priced(a: dict):
    """FactorFlow's price of the point ff_arch.json names: ({kind: size}, {instance: SLR} or None),
    or None when the target does not floorplan it (another release, or no point)."""
    pt = (a.get("point") or {}).get("params")
    if not pt:
        return None
    T = _target()
    wl = {k: a["workload"][k] for k in ("M", "C", "P", "Q", "R", "S")}
    fp = T.floorplan_price(pt, wl)
    if fp is None:
        return None
    sizes = T.floorplan_sizes(pt, wl)
    lb, _ = T.link_words(pt)
    asg = None if fp.get("bound") else RowSplitPrice(
        pt["groups"], pt["cols"], pt["p_w"], pt["masters_per_afeed"], lb, sizes,
        chain=T.knob(pt, "reduce") == "chain").expand(fp["state"])
    return sizes, asg


def load(stage2: pathlib.Path, sizes_rpt: pathlib.Path | None):
    """-> (kind, links, axi, size, size source, FF's assignment or None)."""
    a = json.loads((stage2 / "ff_arch.json").read_text())
    # a size kind per instance: the module kind, or a grp instance's module (reduce chain: grp / grpc)
    kind = {i["name"]: (i.get("module", "grp") if mod["kind"] == "grp" else mod["kind"])
            for mod in a["modules"] for i in mod["instances"]}
    links = [(f["from"].split(".")[0], f["to"].split(".")[0], f["width_bits"]) for f in a["fifos"]]
    axi = [(b["instance"], b["width_bits"] + AXI_CTRL[b["direction"]]) for b in a["axi"]]
    for x in [l[0] for l in links] + [l[1] for l in links] + [b[0] for b in axi]:
        if x not in kind:
            sys.exit(f"REFUSED: ff_arch.json names {x!r}, not a module instance")
    meas = parse_hier(sizes_rpt, list(kind)) if sizes_rpt else {}
    ff = ff_priced(a)
    table = ff[0] if ff else SIZES_2410
    # a flow grp's weight pacer sits with its grp: FactorFlow's grp size holds it (rowsplit.py module_sizes)
    pacer = {i["name"]: f"grp{i['group']}" for mod in a["modules"] if mod["kind"] == "wpace" for i in mod["instances"]}
    if pacer and "wpace" not in table:
        table = dict(table, wpace=(0, 0, 0))
    size = {n: meas.get(n) or tuple(table["grp" if k == "grpc" and k not in table else k]) for n, k in kind.items()}
    src = {n: ("measured" if n in meas else "factorflow" if ff else "table") for n in kind}
    asg = {**ff[1], **{n: ff[1][g] for n, g in pacer.items() if g in ff[1]}} if ff and ff[1] else None
    asg = asg if asg and set(asg) == set(kind) else None
    return kind, links, axi, size, src, asg


def evaluate(asg, inst, links, axi, size, cap=None, plat=None):
    """-> (SLLs per boundary, platform included; kernel use per SLR [LUT, DSP, BRAM, wire]; pressure per SLR =
    the worst of its whole-design (kernel + platform) LUT / DSP / BRAM / wire over the envelope's capacity
    there). cap / plat default to envelope_basis(len(axi)) (one AXI entry per bundle)."""
    dcap, dplat = envelope_basis(len(axi))
    cap, plat = cap or dcap, plat or dplat
    bnd = list(PLATFORM_SLL)
    use = [[0.0, 0.0, 0.0, 0.0] for _ in range(N_SLR)]
    for n in inst:
        for r in range(3):
            use[asg[n]][r] += size[n][r]
        use[asg[n]][3] += module_wire(n, size[n])
    for p, c, w in links:
        a, b = sorted((asg[p], asg[c]))
        for k in range(a, b):
            bnd[k] += w + HANDSHAKE
        fs = fifo_size(w)
        for r in range(3):
            use[asg[c]][r] += fs[r]
    for n, w in axi:
        a, b = sorted((asg[n], HBM_SLR))
        for k in range(a, b):
            bnd[k] += w
    fill = [max((use[s][r] + plat[s][r]) / cap[s][r] if cap[s][r] else (0 if use[s][r] == 0 else 9.9)
                for r in range(min(4, len(cap[s])))) for s in range(N_SLR)]
    return bnd, use, fill


def whole_fill(use, plat=None, bundles=0) -> list:
    """Per SLR, [LUT, DSP, BRAM] of the WHOLE design (kernel use + platform) as a fraction of the SLR's
    sites: the numbers report_utilization -slr prints (placed)."""
    plat = plat or platform(bundles)
    return [[round((use[s][r] + plat[s][r]) / SITES_U55C[s][r], 4) for r in range(3)] for s in range(N_SLR)]


def score(asg, inst, links, axi, size, cap, fill_max, sll_max, plat=None):
    """Minimax pressure: every SLR's fill over fill_max and every boundary's SLLs over sll_max
    are ratios (1.0 = at the limit); minimise the worst, then their sum."""
    bnd, _, fill = evaluate(asg, inst, links, axi, size, cap, plat)
    pr = [f / fill_max for f in fill] + [b / SLL_PER_BOUNDARY / sll_max for b in bnd]
    return (round(max(pr), 4), round(sum(pr), 4))


def search(inst, links, axi, size, cap, fill_max, sll_max, starts=160, seed=2026):
    rng = random.Random(seed)
    best = None
    for st in range(starts):
        asg = {n: (rng.randrange(N_SLR) if st else HBM_SLR) for n in inst}
        cur = score(asg, inst, links, axi, size, cap, fill_max, sll_max)
        improved = True
        while improved:
            improved = False
            for n in inst:                                  # single moves
                for s in range(N_SLR):
                    if s == asg[n]:
                        continue
                    old = asg[n]; asg[n] = s
                    sc = score(asg, inst, links, axi, size, cap, fill_max, sll_max)
                    if sc < cur:
                        cur, improved = sc, True
                    else:
                        asg[n] = old
            for i, n in enumerate(inst):                    # pair swaps
                for m in inst[i + 1:]:
                    if asg[n] == asg[m]:
                        continue
                    asg[n], asg[m] = asg[m], asg[n]
                    sc = score(asg, inst, links, axi, size, cap, fill_max, sll_max)
                    if sc < cur:
                        cur, improved = sc, True
                    else:
                        asg[n], asg[m] = asg[m], asg[n]
        if best is None or cur < best[0]:
            best = (cur, dict(asg))
    return best


# ---------------------------------------------------------------------- pricing (FactorFlow)
# THE ROUTED ENVELOPE on this platform, WHOLE-DESIGN basis (2026-12-22, polar_fp2/calib/CALIBRATION.txt and
# polar_route/calib/CALIBRATION.txt): per SLR, kernel + platform over the SLR's sites, per resource; SLLs per
# boundary, platform included. Placed = impl_1_slr_util_placed.rpt; FF = floorplan.json's kernel + platform(bundles).
# Each limit is the LARGEST ROUTED design's, placed or as FactorFlow prices its floorplan, whichever is higher;
# beside it the SMALLEST FAILED. A NECESSARY condition, not a measured threshold:
#   LUT  routed 0.6775 placed = 0.7116 as FF prices it (g8c8n128 SLR0) | failed 0.6844 placed (dRP9/p8g7c_fp2 SLR0),
#        0.6925 (p8g6c SLR0), 0.7233 (p8g7c SLR0). LUT does NOT separate them: 0.007 of an SLR placed, and FF's
#        per-SLR LUT price errs by -0.03 .. +0.045. The WIRE limit below is what separates them.
#   BRAM routed 0.6101 (rsn SLR1, unfloorplanned) | failed 0.7887 (s2rs SLR1: 17,396 overlaps with its LUT
#        and SLLs inside what routed) and 0.8512 (p8g7c SLR0; p8g7c_fp2 0.5655 and p8g6c 0.5149 failed without it).
#   DSP  routed 0.5167 (s2n1, g64_ffpick, g8c8n128 SLR0; FF prices DSP exactly) | no failure attributable.
#   SLL  routed 15,600 placed / 15,734 FF (g8c8n128 SLR1|0) | no failure attributable (failed at 14,220..15,370).
# The 2026-12-17 envelope (fill 0.73 of CAPACITY_U55C, SLL 10,624) was on the KERNEL-only basis and
# priced p8g7c at 0.60 / 0.65 / 0.16 and 9,600 / 3,822 SLLs, inside; the build did not route.
ENVELOPE = (0.7116, 0.5167, 0.6101)            # (LUT, DSP, BRAM) of an SLR's sites, whole design
SLL_ENVELOPE = 15_734 / SLL_PER_BOUNDARY       # of a boundary's SLLs, whole design
# WIRE DEMAND per SLR (2026-12-22; polar_route/diag: diag.tcl, wire.py; polar_route/calib/CALIBRATION.txt): the
# half-perimeter wirelength, in CLB lengths (1 column or 1 row), of every net of a PLACED design, by the module that owns
# the net, clipped to the SLR. MEASURED on the two failed builds' checkpoints (level0_wrapper_routed_error.dcp):
#   SLR0                       total   hmss_0        grps          in the 128 x 128 windows the router gave up on
#   dRP9/p8g7c_fp2 (level 7)  11.83 M  5.90 (49.9%)  1.85 (15.6%)  hmss_0 63%, grp 17%
#   dRP9/p8g6c (1,722 ovl.)    9.54 M  3.49 (36.6%)  2.39 (25.0%)  hmss_0 47%, grp 28%
# hmss_0 (the AXI bundles' HBM paths) is SLR0's largest owner of wire in both, 26-44 CLB per LUT cell against the grps'
# 11-13: LUT fill cannot see it. Each constant is the mean of the two builds (p8g7c_fp2 / p8g6c):
#   platform: shell + control, SLR0 1,765 / 1,553 K, SLR1 2,222 / 2,300, SLR2 725 / 709; per AXI bundle in SLR0 (hmss_0,
#   the bundles' nets to the kernel, the kernel's AXI adapters) 257.4 / 169.9 K;
#   modules: per instance afeed 150.2 / 169.3, wfeed 50.9 / 48.7, drain 72.6 / 63.6, merge 29.2 / 22.4, writer 38.1 /
#   11.3 K; the grp per priced LUT 12.67 / 15.32. The links between modules (5% of SLR0's wire) are left out.
# The model reads 10.23 M and 10.24 M where 11.83 and 9.54 M were measured (-14%, +7%): the placer, not only the module
# counts, sets hmss_0's wire, so this is a ranking of demand, not a prediction of one build.
WIRE_PLATFORM = (1_659_000, 2_261_000, 717_000)
WIRE_PER_BUNDLE = 213_600
WIRE_MODULE = {"afeed": 159_700, "wfeed": 49_800, "drain": 68_100, "merge": 25_800, "writer": 24_700}
WIRE_PER_GRP_LUT = 14.0
# The limit: g8c8n128's SLR0 (19 bundles, the largest demand that ROUTED), as this model prices it at the floorplan it was
# built with (its checkpoint is gone: never measured). The three 25-bundle builds that failed are 15-21% above it.
WIRE_ENVELOPE = 8_865_000
FILL_ENVELOPE = 1.0                            # fill = pressure: 1.0 = an SLR at ENVELOPE in its worst resource


def envelope_basis(bundles: int, env=ENVELOPE) -> tuple:
    """-> (cap, plat): per SLR, the envelope's capacity (SITES_U55C x env, per resource, absolute) and the
    platform's own use there (platform(bundles)). A kernel's fill of an SLR = max over resources of
    (kernel + plat) / cap: 1.0 = the whole design at the envelope. The fourth resource is the wire demand."""
    pl = platform(bundles)
    return ({s: tuple(SITES_U55C[s][r] * env[r] for r in range(3)) + (WIRE_ENVELOPE,) for s in range(N_SLR)},
            {s: pl[s] + (WIRE_PLATFORM[s] + (WIRE_PER_BUNDLE * bundles if s == HBM_SLR else 0),) for s in range(N_SLR)})


def module_wire(kind: str, size) -> float:
    """The wire demand of one module instance (CLB lengths, see WIRE_MODULE); kind may be an instance's name."""
    k = kind.rstrip("0123456789")
    return WIRE_PER_GRP_LUT * size[0] if k in ("grp", "grpc") else WIRE_MODULE.get(k, 0)


def wire_demand(use_wire, bundles: int) -> list:
    """Per SLR, the whole design's wire demand over WIRE_ENVELOPE (kernel's use_wire + the platform's)."""
    plat = envelope_basis(bundles)[1]
    return [round((use_wire[s] + plat[s][3]) / WIRE_ENVELOPE, 4) for s in range(N_SLR)]


READ_AXI = BEAT_AXI = 512


def _compositions(n: int, k: int = 3) -> list:
    """Every k-tuple of non-negative ints summing to n, in lexicographic order."""
    if k == 1:
        return [(n,)]
    return [(i,) + r for i in range(n + 1) for r in _compositions(n - i, k - 1)]


class RowSplitPrice:
    """The best SLR floorplan of a row-split kernel, from its SHAPE (the module counts, the link
    widths, the per-instance sizes), searched in counts instead of instances so FactorFlow can
    price every point: the row-split topology is symmetric (every grp the same size, every drain,
    every afeed), so an assignment is (a) which SLR holds each group's afeed and grp (9 classes,
    counted), (b) how many drains each SLR holds, (c) the SLR of each weight feeder, the merge and
    the writer. The cost model is evaluate()'s EXACTLY (the same FIFO, handshake and AXI wires),
    and expand() turns a counted state into an instance assignment that evaluate() scores the same
    (tests/stage2/rowsplit/test_link_width.py checks both on real ff_arch.json files).
    Search: (1) exhaustive over the grp counts x the drain counts x the merge's SLR x the single
    feeder's SLR (p_w = 1; more feeders sit where their groups' links are cheapest) x six afeed
    policies (each SLR's afeeds beside their grps, or all moved down toward the HBM), the writer
    in SLR0; (2) from the best few, local search over single moves (a group's class, a drain, a
    feeder, the merge, the writer) until none improves -- only when (1) ends near the envelope.
    Deterministic. Score as score(): (worst pressure, sum of pressures)."""

    def __init__(self, G, cols, p_w, masters, link, sizes, cap=None,
                 fill_max=FILL_ENVELOPE, sll_max=SLL_ENVELOPE, afeed_bits=1024, wfeed_bits=512, chain=False,
                 plat=None):
        self.G, self.cols, self.p_w, self.m_af, self.link = G, cols, p_w, masters, link
        # reduce chain (2026-12-18): grp g-1 -> grp g hops (cols links each) and the last grp -> every drain
        # instead of the all-to-all grp -> drain links; group 0 is the plain grp, groups 1..G-1 the chained
        # 'grpc' (sizes['grpc']), which consume the hop FIFOs; a drain consumes one FIFO. The chain runs in
        # group order through the groups sorted by their grp's SLR, upward (d = 0: group 0 lowest) or
        # downward (d = 1), the state's sixth entry.
        self.chain = bool(chain)
        # whole-design basis: the platform's per-SLR use rides on the kernel's (envelope_basis); the AXI
        # bundles are the stage-2 count (afeeds x masters + weight feeders + the writer)
        self.bundles = G * masters + p_w + 1
        dcap, dplat = envelope_basis(self.bundles)
        cap = {k: tuple(v) + dcap[k][len(v):] for k, v in cap.items()} if cap else dcap
        self.cap, self.plat = cap, plat or dplat
        self.fill_max, self.sll_max = fill_max, sll_max
        z = (0, 0, 0)
        s = {k: tuple(sizes.get(k, z)) for k in ("grp", "drain", "afeed", "wfeed", "merge", "writer")}
        s = {k: v + (module_wire(k, v),) for k, v in s.items()}          # the fourth resource: wire demand
        fa, fw, fl, f5 = (fifo_size(b) + (0,) for b in (afeed_bits, wfeed_bits, link, BEAT_AXI))
        res = range(4)
        # per instance, with the FIFOs it CONSUMES (evaluate(): a FIFO sits in its consumer's SLR)
        self.u_grp = [s["grp"][r] + fa[r] + fw[r] for r in res]
        self.u_drain = [s["drain"][r] + (1 if self.chain else G) * fl[r] for r in res]
        # the chained grp, with the cols hop FIFOs it consumes (= the grp when not chained)
        sc = tuple(sizes.get("grpc", s["grp"]))[:3] if self.chain else s["grp"]
        sc = sc[:3] + (module_wire("grpc", sc),)
        self.u_grpc = [sc[r] + fa[r] + fw[r] + (cols * fl[r] if self.chain else 0) for r in res]
        self.u_afeed, self.u_wfeed = list(s["afeed"]), list(s["wfeed"])
        self.u_merge = [s["merge"][r] + cols * f5[r] for r in res]
        self.u_writer = [s["writer"][r] + f5[r] for r in res]
        self.w_gd, self.w_ag, self.w_wg = link + HANDSHAKE, afeed_bits + HANDSHAKE, wfeed_bits + HANDSHAKE
        self.w_dm = self.w_mw = BEAT_AXI + HANDSHAKE
        self.axi_r, self.axi_w = READ_AXI + AXI_CTRL["read"], BEAT_AXI + AXI_CTRL["write"]
        self.gf = G // p_w

    # ---- the cost of a counted state: A[a][r] groups with afeed in SLR a and grp in SLR r,
    # y[s] drains, F[k] the SLR of feeder k (it feeds sorted groups k*gf .. (k+1)*gf - 1, the
    # groups ordered by their grp's SLR), m and w the merge's and the writer's SLR
    def feeder_counts(self, x, d=0):
        rs = [r for r in range(N_SLR) for _ in range(x[r])]
        if d:                             # a downward chain: group 0 is the highest grp
            rs = rs[::-1]
        return [[rs[k * self.gf:(k + 1) * self.gf].count(r) for r in range(N_SLR)] for k in range(self.p_w)]

    @staticmethod
    def chain_ends(x, d):
        """(the head's SLR, the last group's SLR) of a chain through x[r] grps per SLR, direction d."""
        occ = [r for r in range(N_SLR) if x[r]]
        return (occ[0], occ[-1]) if not d else (occ[-1], occ[0])

    def cost(self, A, y, F, m, w, d=0):
        x = [A[0][r] + A[1][r] + A[2][r] for r in range(N_SLR)]
        na = [sum(A[a]) for a in range(N_SLR)]
        head, last = self.chain_ends(x, d) if self.chain else (None, None)
        fill = []
        for s_ in range(N_SLR):
            nf = sum(1 for f in F if f == s_)
            u = [(x[s_] * self.u_grp[r] if not self.chain else
                  x[s_] * self.u_grpc[r] + (head == s_) * (self.u_grp[r] - self.u_grpc[r]))
                 + na[s_] * self.u_afeed[r] + y[s_] * self.u_drain[r]
                 + nf * self.u_wfeed[r] + (m == s_) * self.u_merge[r] + (w == s_) * self.u_writer[r]
                 for r in range(4)]
            c, pl = self.cap[s_], self.plat[s_]
            fill.append(max((u[r] + pl[r]) / c[r] if c[r] else (0 if u[r] == 0 else 9.9) for r in range(4)))
        fc = self.feeder_counts(x, d)
        sll = []
        for b in range(N_SLR - 1):
            xl, yl = sum(x[:b + 1]), sum(y[:b + 1])
            v0 = PLATFORM_SLL[b]
            if self.chain:                # one hop across b (the chain is monotone), the last grp's drain links
                v = v0 + self.w_gd * self.cols * (0 < xl < self.G) + self.w_gd * (
                    (self.cols - yl) if last <= b else yl)
            else:
                v = v0 + self.w_gd * (xl * (self.cols - yl) + (self.G - xl) * yl)
            v += self.w_ag * sum(A[a][r] for a in range(N_SLR) for r in range(N_SLR) if (a <= b) != (r <= b))
            for k, f in enumerate(F):
                v += self.w_wg * (sum(fc[k][b + 1:]) if f <= b else sum(fc[k][:b + 1]))
            v += self.w_dm * (sum(y[b + 1:]) if m <= b else yl) + self.w_mw * ((m <= b) != (w <= b))
            v += self.axi_r * (self.m_af * sum(na[b + 1:]) + sum(1 for f in F if f > b)) + self.axi_w * (w > b)
            sll.append(v)
        return fill, sll

    def score(self, fill, sll):
        pr = [f / self.fill_max for f in fill] + [v / SLL_PER_BOUNDARY / self.sll_max for v in sll]
        return (round(max(pr), 4), round(sum(pr), 4))

    def _feeders(self, x, d=0):
        """Each feeder in the SLR where its own wires (links to its groups + its AXI) are fewest."""
        out = []
        for cnt in self.feeder_counts(x, d):
            best = None
            for f in range(N_SLR):
                c = sum(self.w_wg * (sum(cnt[b + 1:]) if f <= b else sum(cnt[:b + 1])) + self.axi_r * (f > b)
                        for b in range(N_SLR - 1))
                if best is None or c < best[0]:
                    best = (c, f)
            out.append(best[1])
        return out

    def phase1(self, keep=4):
        import numpy as np
        X = np.array(_compositions(self.G), dtype=float)
        Y = np.array(_compositions(self.cols), dtype=float)
        cap = np.array([self.cap[s] for s in range(N_SLR)], dtype=float)          # (slr, res)
        ug, ua, ud = (np.array(v, dtype=float) for v in (self.u_grp, self.u_afeed, self.u_drain))
        uw, um, uwr = (np.array(v, dtype=float) for v in (self.u_wfeed, self.u_merge, self.u_writer))
        ugc = np.array(self.u_grpc, dtype=float)
        nx, ny = len(X), len(Y)
        M = np.arange(3)
        xl = [X[:, :b + 1].sum(1) for b in range(2)]                                   # grps at or below b
        yl = [Y[:, :b + 1].sum(1) for b in range(2)]
        # merge-dependent terms, (ny, 3 merge) per boundary: drain->merge links and merge->writer (writer in SLR0)
        DM = [self.w_dm * np.where(M[None, :] <= b, (self.cols - yl[b])[:, None], yl[b][:, None])
              + self.w_mw * ((M <= b) != (0 <= b))[None, :] for b in range(2)]
        if not (cap > 0).all():           # a resource absent from an SLR: the exact scalar cost decides
            return [self._fallback_state()]
        icap = 1.0 / cap
        cmw = np.zeros((3, 3, 4))                                                       # (merge SLR, slr, res)
        for m in range(3):
            cmw[m, m, :] += um * icap[m]
        cmw[:, 0, :] += uwr * icap[0]                                                    # the writer in SLR0
        cmw += (np.array([self.plat[s_] for s_ in range(N_SLR)], dtype=float) * icap)[None, :, :]   # the platform
        cands = []
        for d in ((0, 1) if self.chain else (0,)):
            # the feeders: p_w = 1 tried in each SLR; more feeders where their own wires are fewest
            if self.p_w > 1:
                rule = [self._feeders(tuple(int(v) for v in X[i]), d) for i in range(nx)]
                fcs = [self.feeder_counts(tuple(int(v) for v in X[i]), d) for i in range(nx)]
                NF = np.array([[sum(1 for f in rule[i] if f == s_) for s_ in range(3)] for i in range(nx)], float)
                WG = [np.array([sum(self.w_wg * (sum(c[b + 1:]) if f <= b else sum(c[:b + 1])) + self.axi_r * (f > b)
                                    for f, c in zip(rule[i], fcs[i])) for i in range(nx)]) for b in range(2)]
                feeds = [(NF, WG, None)]
            else:
                feeds = []
                for f in range(3):
                    NF = np.zeros((nx, 3)); NF[:, f] = 1
                    WG = [self.w_wg * (X[:, b + 1:].sum(1) if f <= b else xl[b]) + self.axi_r * (f > b) for b in range(2)]
                    feeds.append((NF, WG, f))
            # the grp -> drain wires, (nx, ny) per boundary: all-to-all, or (chain) one hop + the last grp's links
            if self.chain:
                ends = [self.chain_ends(tuple(int(v) for v in X[i]), d) for i in range(nx)]
                HD = np.zeros((nx, 3))
                for i, (h, _) in enumerate(ends):
                    HD[i, h] = 1
                SL = np.array([l_ for _, l_ in ends])
                GD = [(self.w_gd * self.cols * ((xl[b] > 0) & (xl[b] < self.G)))[:, None]
                      + self.w_gd * np.where((SL <= b)[:, None], (self.cols - yl[b])[None, :], yl[b][None, :])
                      for b in range(2)]
                gx, gh = ugc, (HD[:, :, None] * (ug - ugc))
            else:
                GD = [self.w_gd * (xl[b][:, None] * (self.cols - yl[b])[None, :]
                                   + (self.G - xl[b])[:, None] * yl[b][None, :]) for b in range(2)]
                gx, gh = ug, 0.0
            for pol1 in (1, 0):
                for pol2 in (2, 1, 0):
                    NA = np.zeros((nx, 3)); NA[:, 0] += X[:, 0]; NA[:, pol1] += X[:, 1]; NA[:, pol2] += X[:, 2]
                    AG = [sum(X[:, r] for r, a_ in ((1, pol1), (2, pol2)) if (a_ <= b) != (r <= b)) + 0 * X[:, 0]
                          for b in range(2)]
                    base_x = X[:, :, None] * gx + gh + NA[:, :, None] * ua                   # (nx, slr, res)
                    for NF, WG, f in feeds:
                        # use / capacity, term by term: (x terms) + (drain terms) + (merge, writer)
                        fr = (((base_x + NF[:, :, None] * uw) * icap)[:, None, None, :, :]
                              + (Y[:, :, None] * ud * icap)[None, :, None, :, :] + cmw[None, None, :, :, :])
                        pr = [fr.max(axis=4) / self.fill_max]                                # (nx, ny, m, slr)
                        for b in range(2):
                            v = GD[b][:, :, None]
                            v = v + (self.w_ag * AG[b] + WG[b] + self.axi_r * self.m_af * NA[:, b + 1:].sum(1))[:, None, None]
                            v = v + DM[b][None, :, :] + self.axi_w * (0 > b) + PLATFORM_SLL[b]
                            pr.append((v / SLL_PER_BOUNDARY / self.sll_max)[..., None])
                        pr = np.concatenate(pr, axis=3)
                        mx, sm = np.round(pr.max(3), 4).ravel(), np.round(pr.sum(3), 4).ravel()
                        key = mx * 1e6 + sm
                        top = np.argpartition(key, min(keep, key.size - 1))[:keep] if key.size > keep else np.arange(key.size)
                        order = top[np.lexsort((sm[top], mx[top]))]
                        for o in order:
                            i, rest = divmod(int(o), ny * 3)
                            j, m = divmod(rest, 3)
                            x = [int(v) for v in X[i]]
                            A = [[0] * 3 for _ in range(3)]
                            A[0][0] = x[0]; A[pol1][1] += x[1]; A[pol2][2] += x[2]
                            Fs = rule[i] if self.p_w > 1 else [f]
                            cands.append(((float(mx[o]), float(sm[o])),
                                          (A, [int(v) for v in Y[j]], list(Fs), m, 0) + ((d,) if self.chain else ())))
        cands.sort(key=lambda e: e[0])
        out, seen = [], set()
        for sc, st in cands:
            k = json.dumps(st)
            if k not in seen:
                seen.add(k); out.append(st)
            if len(out) == keep:
                break
        return out

    def _fallback_state(self):
        A = [[self.G, 0, 0], [0, 0, 0], [0, 0, 0]]
        return (A, [self.cols, 0, 0], [0] * self.p_w, 0, 0) + ((0,) if self.chain else ())

    def local(self, st):
        A, y, F, m, w = [list(map(list, st[0])), list(st[1]), list(st[2]), st[3], st[4]]
        d = st[5] if self.chain else 0          # the chain's direction stays as phase 1 chose it
        tail = (d,) if self.chain else ()
        cur = self.score(*self.cost(A, y, F, m, w, d))
        while True:
            cand = []
            for a in range(3):
                for r in range(3):
                    if not A[a][r]:
                        continue
                    for a2 in range(3):
                        for r2 in range(3):
                            if (a2, r2) != (a, r):
                                cand.append(("A", a, r, a2, r2))
            cand += [("y", s_, t) for s_ in range(3) for t in range(3) if s_ != t and y[s_]]
            cand += [("F", k, t) for k in range(len(F)) for t in range(3) if t != F[k]]
            cand += [("m", t) for t in range(3) if t != m] + [("w", t) for t in range(3) if t != w]
            best = None
            for mv in cand:
                A2, y2, F2, m2, w2 = [r_[:] for r_ in A], y[:], F[:], m, w
                if mv[0] == "A":
                    A2[mv[1]][mv[2]] -= 1; A2[mv[3]][mv[4]] += 1
                elif mv[0] == "y":
                    y2[mv[1]] -= 1; y2[mv[2]] += 1
                elif mv[0] == "F":
                    F2[mv[1]] = mv[2]
                elif mv[0] == "m":
                    m2 = mv[1]
                else:
                    w2 = mv[1]
                sc = self.score(*self.cost(A2, y2, F2, m2, w2, d))
                if sc < cur and (best is None or sc < best[0]):
                    best = (sc, (A2, y2, F2, m2, w2))
            if best is None:
                return cur, (A, y, F, m, w) + tail
            cur, (A, y, F, m, w) = best

    def best(self, refine=(0.97, 1.35)):
        """-> {pressure, sum, fill [3], sll [2], state, inside}. A kernel needing more of a
        resource than fill_max of the whole dynamic region is outside without a search."""
        tot = [(self.G * (self.u_grp[r] + self.u_afeed[r]) if not self.chain else
                self.u_grp[r] + (self.G - 1) * self.u_grpc[r] + self.G * self.u_afeed[r])
               + self.cols * self.u_drain[r]
               + self.p_w * self.u_wfeed[r] + self.u_merge[r] + self.u_writer[r] for r in range(4)]
        tot = [tot[r] + sum(self.plat[s_][r] for s_ in range(N_SLR)) for r in range(4)]
        capt = [sum(self.cap[s_][r] for s_ in range(N_SLR)) for r in range(4)]
        lb = max(tot[r] / capt[r] for r in range(4) if capt[r]) / self.fill_max
        if lb > 1.0:
            return {"pressure": round(lb, 4), "bound": True, "inside": False, "fill_total": [
                round(tot[r] / capt[r], 4) for r in range(4)]}
        starts = self.phase1()
        res = [(self.score(*self.cost(*s_)), s_) for s_ in starts]
        if refine[0] < res[0][0][0] <= refine[1]:
            res = [self.local(s_) for s_ in starts]
        res.sort(key=lambda e: e[0])
        sc, st = res[0]
        fill, sll = self.cost(*st)
        return {"pressure": sc[0], "sum": sc[1], "fill": [round(f, 4) for f in fill], "sll": sll,
                "whole": self.whole(st), "wire": self.wire(st), "bundles": self.bundles,
                "sll_frac": [round(v / SLL_PER_BOUNDARY, 4) for v in sll], "state": st,
                "inside": sc[0] <= 1.0, "bound": False}

    def use(self, st) -> list:
        """Kernel use per SLR [LUT, DSP, BRAM, wire] of a counted state (cost()'s terms)."""
        A, y, F, m, w = st[:5]
        d = st[5] if self.chain and len(st) > 5 else 0
        x = [A[0][r] + A[1][r] + A[2][r] for r in range(N_SLR)]
        na = [sum(A[a]) for a in range(N_SLR)]
        head, _ = self.chain_ends(x, d) if self.chain else (None, None)
        return [[(x[s_] * self.u_grp[r] if not self.chain else
                  x[s_] * self.u_grpc[r] + (head == s_) * (self.u_grp[r] - self.u_grpc[r]))
                 + na[s_] * self.u_afeed[r] + y[s_] * self.u_drain[r]
                 + sum(1 for f in F if f == s_) * self.u_wfeed[r] + (m == s_) * self.u_merge[r]
                 + (w == s_) * self.u_writer[r] for r in range(4)] for s_ in range(N_SLR)]

    def whole(self, st) -> list:
        """Per SLR, [LUT, DSP, BRAM] of the WHOLE design (kernel + platform) over the SLR's sites."""
        return whole_fill(self.use(st), self.plat)

    def wire(self, st) -> list:
        """Per SLR, the WHOLE design's wire demand over WIRE_ENVELOPE."""
        return wire_demand([u[3] for u in self.use(st)], self.bundles)

    def expand(self, st) -> dict:
        """A counted state -> {instance: SLR} in the names of the ff_arch.json the shape builds
        (groups ordered by their grp's SLR, so feeder k's groups k*gf.. are the counted slice; a
        downward chain numbers them from the top)."""
        A, y, F, m, w = st[:5]
        cls = sorted((r, a) for a in range(3) for r in range(3) for _ in range(A[a][r]))
        if self.chain and st[5]:
            cls = cls[::-1]
        asg = {}
        for g, (r, a) in enumerate(cls):
            asg[f"afeed{g}"], asg[f"grp{g}"] = a, r
        ds = [s_ for s_ in range(3) for _ in range(y[s_])]
        for c, s_ in enumerate(ds):
            asg[f"drain{c}"] = s_
        names = ["wfeed"] if self.p_w == 1 else [f"wfeed{f}" for f in range(self.p_w)]
        for n, f in zip(names, F):
            asg[n] = f
        asg["merge"], asg["writer"] = m, w
        return asg


_PRICE_CACHE = {}


def price_rowsplit(G, cols, p_w, masters, link, sizes, cap=None, chain=False) -> dict:
    """RowSplitPrice(...).best(), memoised on the shape (FactorFlow prices every legal point)."""
    k = (G, cols, p_w, masters, link, tuple(sorted((n, tuple(round(v) for v in s)) for n, s in sizes.items())),
         json.dumps(cap, sort_keys=True) if cap else None) + (("chain",) if chain else ())
    if k not in _PRICE_CACHE:
        _PRICE_CACHE[k] = RowSplitPrice(G, cols, p_w, masters, link, sizes, cap, chain=chain).best()
    return _PRICE_CACHE[k]


TCL_HEAD = """\
# floorplan.tcl -- written by src/design_flow/rowsplit/floorplan.py (G39), DO NOT EDIT BY HAND:
# rerun floorplan.py. PLACE_DESIGN.TCL.PRE hook: each module instance of the kernel, and each
# FIFO with its consumer, into the platform's pblock_dynamic_SLR<k>. Assignment and its
# predicted cost: floorplan.json next to this file.
set _core [get_cells -quiet -hier -filter {NAME =~ */panda_1/inst/core}]
if {[llength $_core] != 1} { error "floorplan.tcl: expected one kernel core cell, got [llength $_core]: $_core" }
proc _fp_put {slr names} {
  global _core
  set pb [get_pblocks -quiet pblock_dynamic_SLR$slr]
  if {[llength $pb] != 1} { error "floorplan.tcl: no pblock_dynamic_SLR$slr in this platform" }
  set cells {}
  foreach n $names {
    set c [get_cells -quiet $_core/${n}_i]
    if {[llength $c] != 1} { error "floorplan.tcl: cell $_core/${n}_i not found" }
    lappend cells $c
  }
  add_cells_to_pblock $pb $cells
  puts "FLOORPLAN: [llength $cells] cells -> $pb"
}
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("stage2", type=pathlib.Path)
    ap.add_argument("deploy", type=pathlib.Path)
    ap.add_argument("--sizes", type=pathlib.Path, help="report_utilization -hierarchical of the kernel")
    ap.add_argument("--fill", type=float, default=FILL_ENVELOPE,
                    help="max fill of an SLR, whole design, in units of ENVELOPE (default 1.0: FactorFlow's envelope)")
    ap.add_argument("--sll", type=float, default=SLL_ENVELOPE,
                    help="max SLL use of a boundary, a fraction of SLL_PER_BOUNDARY (default: FactorFlow's envelope)")
    ap.add_argument("--search", action="store_true",
                    help="search the instance assignment instead of applying FactorFlow's priced one")
    ap.add_argument("--pin", action="append", default=[], help="instance=SLR, fixed")
    ap.add_argument("--what-if-narrow", metavar="PKIND-CKIND=N",
                    help="evaluation only (writes nothing): price every PKIND -> CKIND link at "
                         "N bits + handshake, i.e. a serialiser/deserialiser pair on it")
    ap.add_argument("--capacity", type=pathlib.Path,
                    help='JSON {"0": [lut, dsp, bram(, wire)], ...}: the whole-design limit per SLR (default SITES_U55C x ENVELOPE, WIRE_ENVELOPE)')
    a = ap.parse_args()
    kind, links, axi, size, src, ff_asg = load(a.stage2, a.sizes)
    inst = list(kind)
    if a.what_if_narrow:
        kk, nb = a.what_if_narrow.split("="); pk, ck = kk.split("-")
        links = [(p, c, min(w, int(nb)) if (kind[p], kind[c]) == (pk, ck) else w) for p, c, w in links]
    dcap, plat = envelope_basis(len(axi))
    cap = ({int(k): tuple(v) for k, v in json.loads(a.capacity.read_text()).items()}
           if a.capacity else dcap)
    if any(not all(cap[s]) for s in range(N_SLR)):
        sys.exit(f"REFUSED: no capacity for some SLR: {cap}")
    pins = dict(p.split("=") for p in a.pin)
    if ff_asg is not None and not (a.search or a.sizes or a.capacity):
        asg, how = dict(ff_asg), "factorflow"      # what FF priced (predicted.floorplan)
    else:
        sc, asg = search(inst, links, axi, size, cap, a.fill, a.sll)
        how = "search"
    for n, s in pins.items():
        asg[n] = int(s)
    bnd, use, fill = evaluate(asg, inst, links, axi, size, cap, plat)
    sc = score(asg, inst, links, axi, size, cap, a.fill, a.sll, plat)
    whole = whole_fill(use, plat)
    wire = wire_demand([u[3] for u in use], len(axi))
    rec = {"tool": "src/design_flow/rowsplit/floorplan.py", "fill_max": a.fill, "sll_max": a.sll,
           "assignment_source": how + (" + pins" if pins else ""),
           "assignment": asg, "sizes": {n: list(size[n]) for n in inst}, "size_source": src,
           "basis": "whole design (kernel + platform) per SLR, against ENVELOPE of the SLR's sites",
           "bundles": len(axi), "envelope": {"lut": ENVELOPE[0], "dsp": ENVELOPE[1], "bram": ENVELOPE[2],
                                             "sll": round(SLL_ENVELOPE * SLL_PER_BOUNDARY), "wire": WIRE_ENVELOPE},
           "slr_use": [[round(x) for x in u] for u in use], "slr_platform": [list(plat[s]) for s in range(N_SLR)],
           "slr_capacity": [[round(v) for v in cap[s]] for s in range(N_SLR)],
           "slr_fill": [round(f, 4) for f in fill], "slr_whole_fill_lut_dsp_bram": whole,
           "slr_wire_demand": wire, "boundary_sll": bnd,
           "boundary_sll_frac": [round(b / SLL_PER_BOUNDARY, 4) for b in bnd],
           "pressure": sc[0], "feasible": sc[0] <= 1.0}
    if a.what_if_narrow:
        for s in range(N_SLR):
            print(f"  SLR{s}: fill {fill[s]:.3f}: {' '.join(n for n in inst if asg[n] == s)}")
        print(f"  WHAT-IF {a.what_if_narrow}: SLL per boundary {bnd} = "
              f"{[f'{b / SLL_PER_BOUNDARY:.1%}' for b in bnd]} (nothing written)")
        return
    (a.deploy / "floorplan.json").write_text(json.dumps(rec, indent=1) + "\n")
    by = {s: [n for n in inst if asg[n] == s] for s in range(N_SLR)}
    fifo_by = {s: [] for s in range(N_SLR)}
    a2 = json.loads((a.stage2 / "ff_arch.json").read_text())
    for f in a2["fifos"]:
        pi, pp = f["from"].split("."); ci, cp = f["to"].split(".")
        fifo_by[asg[ci]].append(f"f_{pi}_{pp}__{ci}_{cp}")
    t = TCL_HEAD
    for s in range(N_SLR):
        t += (f"# SLR{s}: pressure {fill[s]:.3f}; whole design LUT {whole[s][0]:.1%} DSP {whole[s][1]:.1%} "
              f"BRAM {whole[s][2]:.1%} of the SLR, wire {wire[s]:.3f} of WIRE_ENVELOPE (kernel LUT {use[s][0]:,.0f} + platform {plat[s][0]:,})\n")
        if by[s]:
            t += f"_fp_put {s} {{{' '.join(by[s])}}}\n"
        if fifo_by[s]:
            t += f"_fp_put {s} {{{' '.join(fifo_by[s])}}}\n"
    (a.deploy / "floorplan.tcl").write_text(t)
    for s in range(N_SLR):
        print(f"  SLR{s}: pressure {fill[s]:.3f}, whole LUT {whole[s][0]:.1%} DSP {whole[s][1]:.1%} BRAM {whole[s][2]:.1%} wire {wire[s]:.3f} "
              f"(kernel {use[s][0]:,.0f} / {use[s][1]:,.0f} / {use[s][2]:,.0f} + platform {plat[s]}): {' '.join(by[s])}")
    print(f"  SLL per boundary (0|1, 1|2): {bnd} = {[f'{b / SLL_PER_BOUNDARY:.1%}' for b in bnd]}"
          f"  feasible at fill<={a.fill} x {ENVELOPE} sll<={a.sll:.3f}: {rec['feasible']}")


if __name__ == "__main__":
    main()
