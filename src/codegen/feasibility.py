"""Gate a FactorFlow mapping against what the device can actually hold.

WHY THIS EXISTS
  FactorFlow optimises inside an architecture description, and nothing checked
  that the description is physically realisable. `arch_alveo_u55c_conv` declares
  SACols mesh=64 and SARows mesh=64 -- 4,096 spatial lanes. At the DSP cost per
  FP32 MAC we measured on ROUTED designs that needs ~18,000-20,900 DSPs against
  the 9,024 the U55C has. So every ex12_u55c cycle count FF has produced assumes
  hardware that cannot be built, which makes "ex12_u55c beats ex12"
  unfalsifiable rather than wrong (BOTTLENECK_LOG #55).

  Days of build time went into a mapping that was infeasible from the start.
  This check is pure arithmetic and runs in milliseconds.

CALIBRATION PROVENANCE
  Every number below comes from a design that actually routed on the U55C, not
  from a datasheet or an estimate. Kernel-only figures: the in-shell reports
  list the platform's own usage in a separate "fixed" column (107,889 LUTs),
  which is subtracted.
"""
from __future__ import annotations
from dataclasses import dataclass, field

# ── Device (Vivado platform report for xcu55c-fsvh2892-2L-e) ────────────────
DEVICE = {"lut": 1_303_680, "ff": 2_607_360, "dsp": 9_024, "bram": 2_016, "uram": 960}

# The Vitis shell occupies this before our kernel gets anything.
PLATFORM_LUT = 107_889        # "fixed" column of the in-shell routed reports
PLATFORM_FF  = 136_116        # same column, CLB Registers

# CAPACITY IS NOT ROUTABILITY. Measured on this device with this design style:
#    4x4   total 161,241 LUT = 12.4%  -> routed in ~2 h
#    8x8   total 220,022 LUT = 16.9%  -> routed in ~2.5 h
#   16x16  total ~455,000   = 34.9%  -> FAILED after 32 h (v6), and 89 node
#                                        overlaps on an earlier attempt (v3)
#   broadcast design        = 41.6%  -> "not routable", 86.85% vertical wires
# Everything at or above ~35% total LUT has failed; everything at or below ~17%
# has succeeded. 30% is the conservative line between those observations.
ROUTABLE_LUT_FRACTION = 0.30

# ── Cost of ONE processing element, by arithmetic precision ─────────────────
# A PE is NOT a DSP. Measured by synthesising a single PE out of context on
# xcu55c-fsvh2892-2L-e:
#     fp_mac IP alone : 749 LUT, 1,118 FF,  4 DSP
#     full PE          : 950 LUT, 1,333 FF, 4 DSP   (plumbing is only 21% of LUTs)
# So the ARITHMETIC dominates, and precision is the dominant lever on how many
# PEs fit -- not the systolic structure. This is why FactorFlow's 64x64 = 4,096
# lanes is infeasible in fp32 (16,384 DSP and 3.9M LUT needed) yet would be
# unremarkable in int8.
PE_COST = {
    # precision: (lut_per_pe, dsp_per_pe, measured?)
    "fp32": (950, 4, True),
    # UNMEASURED. A DSP48E2 is a 27x18 integer multiplier, so an 8x8 product
    # fits in one and AMD documents packing two int8 MACs per DSP. The numbers
    # below are inference from that width, NOT synthesis results, so the gate
    # refuses to use them unless explicitly allowed.
    "int8": (120, 1, False),
    "fp16": (300, 1, False),
}


def in_mesh_pe_cost(precision: str = "fp32", allow_unmeasured: bool = False,
                    width_bits: dict = None):
    """LUT and DSP per PE *as built in a mesh*, which is what sizing needs.

    This used to add a positive "plumbing" term to the lone-PE figure, because
    the old fit's marginal cost (1,224.6) was ABOVE the 950 LUT a single PE
    synthesises to out of context. After refitting on the two designs that
    actually routed the marginal cost is 833.9 -- BELOW the lone-PE figure --
    and that is physical: OOC synthesis gives one PE its own I/O registers and
    no sharing with neighbours, while inside a mesh the tools share and
    optimise across the array. So there is no plumbing term to add; the
    marginal in-mesh cost is simply what the routed designs measured.

    For a precision other than fp32 the marginal cost is scaled by the ratio of
    lone-PE costs, since no mesh has been built at any other precision. That is
    an inference on top of an inference, which is why `allow_unmeasured` has to
    be passed to get it at all.
    """
    lut_lone, dsp = pe_cost(precision, allow_unmeasured)
    if precision == "fp32":
        return CALIB["lut_per_pe"], dsp
    return CALIB["lut_per_pe"] * (lut_lone / PE_COST["fp32"][0]), dsp


def pe_cost(precision: str = "fp32", allow_unmeasured: bool = False):
    """LUT and DSP per PE for a precision, refusing unmeasured ones by default.

    Silently substituting an inferred cost is how a gate starts producing
    confident numbers it has no basis for -- the failure this module exists to
    prevent.
    """
    if precision not in PE_COST:
        raise ValueError(f"unknown precision {precision!r}; known: {sorted(PE_COST)}")
    lut, dsp, measured = PE_COST[precision]
    if not measured and not allow_unmeasured:
        raise ValueError(
            f"{precision} per-PE cost is inferred from the DSP48E2 width, not measured. "
            f"Synthesise one PE at this precision, or pass allow_unmeasured=True and "
            f"treat the verdict as provisional.")
    return lut, dsp


# ── Measured points (routed, in-shell unless noted) ─────────────────────────
#   4x4 structural @200MHz : 161,241 LUT total - 107,889 platform =  53,352 kernel
#   8x8 structural @200MHz : 220,022 LUT total - 107,889 platform = 112,133 kernel
#   8x8 DSP 326 / 64 PEs = 5.09 ; 16x16 OOC 1,129 / 256 PEs = 4.41
# ── Designs that ACTUALLY ROUTED, by generator generation ───────────────────
# CALIB above is a fit; this is the ground truth it should reproduce. Kernel-only
# figures from the in-shell synthesis reports (the platform's 107,889 LUT is in a
# separate "fixed" column and is excluded).
#
# WHY THIS EXISTS: CALIB["lut_per_pe"] = 1,224 is fitted from 16->64 PE designs of
# the OLD generation (Bambu drain, unmapped feeder). The current generation
# measures 182,813 LUT at 96 PEs, which that fit under-predicts by 17%. With the
# mesh now DERIVED rather than hand-picked, an optimistic calibration silently
# authorises a build that cannot route -- which is how seven builds were lost.
MEASURED_ROUTED = {
    96: {"lut": 182_813, "dsp": 433, "bram": 0, "uram": 0, "ff": None,
         "design": "12x8 systolic_nb_fix", "generation": "structural-drain+mapped-feeder",
         "note": "bit-exact on hardware 2026-10-02, 690.6 ms @ 104.6 MHz"},
    # Added 2026-10-10 (BOTTLENECK_LOG #128). Kernel-only figures: the in-shell
    # routed report's "fixed" column (107,889 LUT / 136,116 FF) is subtracted.
    # BRAM is 323 RAMB36E2 + 6 RAMB18E2 and there are no FIFO primitives, so
    # every tile is the drain's 32 accumulator arrays -- see ACC_BRAM below.
    192: {"lut": 262_870, "dsp": 840, "bram": 326, "uram": 0, "ff": 321_160,
          "design": "12x16 systolic_m16db", "generation": "dual-gather+double-buffered drain",
          "note": "bit-exact 2026-10-10, 762,557 cc @ 111.1 MHz = 6.864 ms = 100.6x; "
                  "94.8% of the routable LUT ceiling and it closed timing"},
}
LARGEST_ROUTED_PES = max(MEASURED_ROUTED)


def extrapolation_note(pes: int) -> str:
    """Say plainly when a mesh is beyond anything that has been shown to route.

    Capacity is not routability (ROUTABLE_LUT_FRACTION exists for that), and a fit
    is not a measurement. Past the largest routed design the budget is an
    extrapolation, and the honest thing is to say so rather than return a number
    that looks like a guarantee.
    """
    if pes <= LARGEST_ROUTED_PES:
        return ""
    m = MEASURED_ROUTED[LARGEST_ROUTED_PES]
    pred = CALIB["lut_fixed"] + LARGEST_ROUTED_PES * CALIB["lut_per_pe"]
    err = (m["lut"] - pred) / m["lut"]
    return (f"EXTRAPOLATION: {pes} PEs is {pes / LARGEST_ROUTED_PES:.1f}x the largest "
            f"design ever routed ({LARGEST_ROUTED_PES} PEs, {m['design']}). The "
            f"calibration under-predicts that design's LUT by {100 * err:.0f}%, so "
            f"the budget here is a fit extrapolated past its evidence. Refit CALIB "
            f"from this generator generation before trusting it.")


# REFITTED 2026-10-10 on the two designs of the CURRENT generation that routed
# (#128). The previous fit came from 16->64-PE designs of the OLD generation
# (Bambu drain, unmapped feeder) and under-predicted the 96-PE design by 17%,
# which is why `extrapolation_note` existed to apologise for it.
#
#     96 PEs -> 182,813 kernel LUT,  433 DSP        (systolic_nb_fix)
#    192 PEs -> 262,870 kernel LUT,  840 DSP        (systolic_m16db)
#
# Two points, so this is a line through the evidence and not a trend: the 96-PE
# design also has less fixed logic (no dual gather, no double buffer), so the
# intercept absorbs a generation difference as well as the feeder/drain/glue.
# Say so rather than let the slope look like a law.
_L96, _L192 = 182_813, 262_870
_D96, _D192 = 433, 840
CALIB = {
    "lut_per_pe": (_L192 - _L96) / (192 - 96),         # 833.9 LUT per FP32 PE in-mesh
    "lut_fixed":  _L96 - 96 * (_L192 - _L96) / (192 - 96),   # 102,758 feeder+drain+glue
    "dsp_per_pe": (_D192 - _D96) / (192 - 96),         # 4.24 DSP per PE
    "dsp_fixed":  _D96 - 96 * (_D192 - _D96) / (192 - 96),
    # Registers, gated for the first time. 321,160 kernel FF at 192 PEs is
    # 1,672/PE -- FactorFlow's resource_model said 486, 3.4x low. One point
    # only, so no slope: charged as a flat per-PE rate.
    "ff_per_pe":  321_160 / 192,
    "ff_fixed":   0.0,
}


@dataclass
class Verdict:
    feasible: bool
    pes: int
    need: dict = field(default_factory=dict)
    have: dict = field(default_factory=dict)
    worst: str = ""
    factor: float = 0.0
    notes: list = field(default_factory=list)

    def __str__(self) -> str:
        head = "FEASIBLE" if self.feasible else "INFEASIBLE"
        lines = [f"{head}: {self.pes} PEs"]
        for r in ("dsp", "lut", "ff", "bram"):
            if r in self.need:
                n, h = self.need[r], self.have[r]
                mark = "ok " if n <= h else "OVER"
                lines.append(f"  {mark} {r:5s} {n:>10,.0f} / {h:>10,.0f}  ({n/h*100:5.1f}%)")
        if not self.feasible:
            lines.append(f"  binding constraint: {self.worst}, {self.factor:.2f}x over")
        lines += [f"  note: {n}" for n in self.notes]
        return "\n".join(lines)


# ── On-chip memory, modelled from the ARRAYS THE GENERATOR EMITS ───────────
# The old model was `219.5 + 2.88*(cols-4)`: no dependence on the output tile
# or on whether the drain is double-buffered, so it happened to land near the
# 12x16 design (254 vs 326) and would have been badly wrong for any other
# workload. The arrays are known exactly -- `sdrain.v` declares
# `cols * (2 if double-buffered else 1)` accumulators of `n_pos` words, with
# `(* ram_style = "block" *)` -- so model those instead of fitting a line.
#
# A RAMB36 holds 36 Kb as 1024x36, so a 32-bit array of depth d needs
# ceil(d/1024) tiles PER COPY. Vivado then replicates for ports: the
# accumulator is written by the mesh, read to accumulate, and read again
# through BOTH gather ports (#111), i.e. more than the two ports a RAMB36 has.
# Measured on systolic_m16db: 323 RAMB36 + 6 RAMB18 for 16x2 arrays of 3,136
# words = 323 / (16*2*ceil(3136/1024)) = 2.52 copies.
ACC_PORT_REPLICATION = 323 / (16 * 2 * 4)   # 2.52, measured on systolic_m16db
WORDS_PER_RAMB36_ROW = 1024                 # 1024x36 mode; 32 of 36 bits used

def drain_bram_tiles(cols: int, n_pos: int, double_buffered: bool = True,
                     block_ram: bool = True) -> float:
    """BRAM tiles for the drain's partial-sum accumulators.

    `block_ram=False` is the pre-#101 drain, whose accumulators were LUTRAM --
    that is why the 96-PE routed design measures 0 BRAM and a per-PE BRAM fit
    cannot describe both generations.
    """
    if not block_ram:
        return 0.0
    import math
    copies = cols * (2 if double_buffered else 1)
    return copies * math.ceil(n_pos / WORDS_PER_RAMB36_ROW) * ACC_PORT_REPLICATION


def estimate(pes: int, cols: int, n_pos: int = 3136,
             double_buffered: bool = True, block_ram_acc: bool = True) -> dict:
    """Resource estimate for a `pes`-lane FP32 mesh with `cols` drain columns.

    `n_pos` (= P*Q of the output tile) is a WORKLOAD property and the drain's
    BRAM scales with it, so resource feasibility is mapping-dependent -- which
    is precisely why the gate has to be reachable from inside the search.
    """
    return {
        "lut":  CALIB["lut_fixed"] + CALIB["lut_per_pe"] * pes,
        "ff":   CALIB["ff_fixed"] + CALIB["ff_per_pe"] * pes,
        "dsp":  CALIB["dsp_fixed"] + CALIB["dsp_per_pe"] * pes,
        "bram": drain_bram_tiles(cols, n_pos, double_buffered, block_ram_acc),
    }


def check(rows: int, cols: int, device: dict = None, routability: bool = True,
          precision: str = "fp32", allow_unmeasured: bool = False,
          n_pos: int = 3136, double_buffered: bool = True,
          block_ram_acc: bool = True, _suggest: bool = True) -> Verdict:
    """Can a rows x cols FP32 systolic mesh be built AND routed on this device?

    `routability=True` applies the measured LUT ceiling rather than raw
    capacity. Without it the gate calls 32x32 feasible at 98.8% LUT, which no
    router would close -- the same mistake that cost 32 hours on v6 at 34.9%.

    The ceiling is applied to LUT ONLY, because that is where it was measured
    (designs at or above ~35% device LUT failed on WIRES). Registers, DSP and
    BRAM are checked against raw capacity less the platform's share: no design
    has ever failed on those here, so inventing a ceiling for them would be a
    guess dressed as a measurement.
    """
    device = device or DEVICE
    pes = rows * cols
    need = estimate(pes, cols, n_pos, double_buffered, block_ram_acc)
    if precision != "fp32":
        lut_pe, dsp_pe = in_mesh_pe_cost(precision, allow_unmeasured)
        need = dict(need)
        need["lut"] = CALIB["lut_fixed"] + lut_pe * pes
        need["dsp"] = CALIB["dsp_fixed"] + dsp_pe * pes
        # Registers are not measured per precision. Scale the fp32 rate by the
        # datapath width rather than pretend otherwise.
        need["ff"] = CALIB["ff_per_pe"] * pes * (
            {"fp32": 1.0, "fp16": 0.5, "int8": 0.25}.get(precision, 1.0))
    if routability:
        need = dict(need)
        need["lut"] += PLATFORM_LUT          # the kernel does not get the whole device
        need["ff"] = need.get("ff", 0.0) + PLATFORM_FF
        device = dict(device)
        device["lut"] = DEVICE["lut"] * ROUTABLE_LUT_FRACTION
    over = {r: need[r] / device[r] for r in need if r in device}
    worst = max(over, key=over.get)
    v = Verdict(feasible=over[worst] <= 1.0, pes=pes, need=need,
                have={r: device[r] for r in need}, worst=worst, factor=over[worst])
    if not v.feasible and _suggest:
        # Report the answer the gate itself would give, not a back-of-envelope
        # division: the old version forgot the platform's LUT share and the
        # fixed logic, and printed 18x18 where the gate says 14x14.
        # `_suggest=False` inside the search breaks the check->search->check
        # recursion this introduced the first time.
        side = max_square_mesh(precision=precision, allow_unmeasured=allow_unmeasured,
                               n_pos=n_pos, double_buffered=double_buffered,
                               block_ram_acc=block_ram_acc)
        v.notes.append(f"largest square mesh this gate accepts: {side}x{side} = {side*side} PEs")
    return v


def max_square_mesh(device: dict = None, precision: str = "fp32",
                    allow_unmeasured: bool = False, **kw) -> int:
    """Largest NxN mesh the device can hold, by binary search on the gate."""
    device = device or DEVICE
    lo, hi = 1, 256
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if check(mid, mid, device, precision=precision,
                 allow_unmeasured=allow_unmeasured, _suggest=False, **kw).feasible:
            lo = mid
        else:
            hi = mid - 1
    return lo


def check_mapping(mapping, device: dict = None, routability: bool = True) -> Verdict:
    """Gate an FF Mapping directly, so the thing judged is the thing FF chose.

    Taking rows/cols as loose integers is how arch_alveo_u55c_conv's 4,096-lane
    mapping went unchallenged for months: nobody compared it to the device.
    """
    v = check(mapping.rows, mapping.cols, device, routability)
    problems = mapping.validate()
    if problems:
        v.feasible = False
        v.notes += [f"mapping invalid: {p}" for p in problems]
    v.notes.append(f"FF predicts {mapping.temporal_iterations():,} cycles "
                   f"(= temporal iterations, i.e. 100% PE utilisation assumed)")
    return v


# ── On-chip memory: size and bandwidth must describe the SAME memory ────────
# A RAMB36 is 36 Kb with two ports. For fp32 that is 1,152 words of capacity and
# about 2 words/cycle of access. A level's declared bandwidth is therefore
# capped by its declared size -- they are not independent knobs.
WORDS_PER_RAMB36 = 36 * 1024 // 32        # 1,152 fp32 words
WORDS_PER_CYCLE_PER_TILE = 2              # two ports, one fp32 each


def bram_bandwidth_limit(size_words: float) -> float:
    """Max sustainable words/cycle for an on-chip level of this size."""
    tiles = size_words / WORDS_PER_RAMB36
    return tiles * WORDS_PER_CYCLE_PER_TILE


def check_level_consistency(size_words: float, bandwidth: float, name: str = "BRAM") -> list:
    """Problems with a memory level's own parameters; empty means consistent.

    FactorFlow's shipped U55C arch declares BRAM as 54,432 words (~47 tiles,
    good for ~94 words/cycle) with read_bandwidth = 1512 -- 16x more than its
    own size can deliver. Every mapping optimised against it assumed a buffer
    that cannot exist, and a feasibility gate based on AREA cannot see this
    because 213 KB fits the device comfortably (BOTTLENECK_LOG #68).
    """
    bad = []
    lim = bram_bandwidth_limit(size_words)
    if bandwidth > lim * 1.01:
        need = bandwidth / WORDS_PER_CYCLE_PER_TILE * WORDS_PER_RAMB36
        bad.append(
            f"{name}: {size_words:,.0f} words is ~{size_words/WORDS_PER_RAMB36:.0f} RAMB36 tiles, "
            f"good for ~{lim:.0f} words/cycle, but bandwidth={bandwidth:,.0f} is declared "
            f"({bandwidth/lim:.0f}x over); that bandwidth needs ~{need:,.0f} words of storage")
    tiles = size_words / WORDS_PER_RAMB36
    if tiles > DEVICE["bram"]:
        bad.append(f"{name}: {tiles:.0f} tiles exceeds the device's {DEVICE['bram']}")
    return bad
