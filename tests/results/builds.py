"""Every build of the row-split pipe family that went to Vitis: what was built, what was asked of it, what came out.

FactorFlow can't read this table and must not. It measures the error of FactorFlow's models (tests/factorflow/test_results.py),
and it is what we study when a prediction is wrong. A new build is a new row, the failures included.

Every number is from the build's own reports, in the folder `where` of the build disk:
  lut, ff, bram, dsp  the whole device, the shell included: impl_1_full_util_routed.rpt, or _placed.rpt when it did not route
  kernel              (LUT, FF, RAMB36, DSP) of the kernel alone: ulp_panda_1_0's synthesis report
  regions             {resource: share of the sites of SLR0, SLR1, SLR2}; sll: wires over SLR0|1 and SLR1|2: impl_1_slr_util_placed.rpt
  asked_ns            the period the kernel's paths were timed against (pre_impl_relax.tcl's `set MC`, times 3.333 ns, checked
                      in the implementation log's RELAX line). It is what a failure speaks about, not the clock the
                      specification named: four 512-channel deploys were asked for 6.666 ns (150 MHz) where FactorFlow had
                      asked for 100 MHz (found 2026-12-22)
  placed_ns           the kernel's worst path after placement: asked_ns - WNS of impl_1_timing_placed.rpt (estimated wires)
  routed_mhz          1000 / (asked_ns - WNS) of the final timing report (routed_clock.py); None: it did not route
  cut_bits            the most FIFO bits that enter one drain from other regions: from floorplan.json, or for a build without
                      one from the DSPs of each region when they tell the groups and the drains apart
  card                (MHz it ran at, median ms, how many runs, the day); every run was correct
  kernel_us           the kernel alone on the card, from its control registers, without the host's start: 31 runs within 2 us
  direct              (MHz, mean ms, how many runs, the day): the same as card, but started through the kernel's own registers, as
                      the flow does since 2026-12-30, and measured in turns with AutoSA's design for the same layer
  card_amps           ((MHz, A), ...): the current of the core supply by the card's own sensor, the median of 30 s without a pause (2026-12-31)
  card_watts          (W, ...): the power of the whole card in the same seconds, by its sensors of the supplies, the median
  core_amps           an estimate, not a measurement: the current of the chip's core supply in Vivado's power report of the routed design
                      (0V85_VCCINT, Total), with its own guess that a register changes in one cycle of eight
"""
from __future__ import annotations

from dataclasses import dataclass

L64, L128, L512 = (64, 64, 56, 56, 3, 3), (128, 128, 28, 28, 3, 3), (512, 512, 7, 7, 3, 3)     # M, C, P, Q, R, S
_ALL = dict(precision="fp32", release="2024.10", pe="vendor", line=1, wline=1, masters_per_afeed=2, p_w=1, link_bits=0)
_4X8 = dict(_ALL, groups=4, cols=8, block_W=16)
_8X8 = dict(_ALL, groups=8, cols=8, block_W=16, line=2)
_LEAN = dict(grp_ctrl="nd", wline=4, wline_count=1)
_FLOW = dict(_ALL, groups=8, block_W=2, wline=8, p_w=8, stream_last=True, grp_ctrl="flow", linear=True, wline_count=1,
             drain_body="flow", grp_coalesce=True, grp_zero_reset=True)


def weight_copies_lut(point) -> float:
    """The LUTs of one flow group from before 2026-12-29 that today's hasn't: Bambu copied every weight for the second position of
    an iteration, and each multiplier chose between the two (src/generator/compute_group.py)."""
    N = point.get("col_positions", 1)
    return point["cols"] * (561 * N - 200 * (N - 1)) if point.get("grp_ctrl") == "flow" else 0


MC3, MC2 = 9.999, 6.666            # ns: 3 or 2 periods of the platform's 3.333 ns kernel clock


@dataclass(frozen=True)
class Build:
    name: str
    layer: tuple
    point: dict                    # FactorFlow's parameters; what is not named is at hardware.py's KNOB_DEFAULTS
    where: str
    outcome: str                   # "routed", "not routed", "not placed", "not synthesized"
    asked_ns: float
    routed_mhz: float = None
    placed_ns: float = None
    lut: int = None
    ff: int = None
    bram: int = None
    dsp: int = None
    kernel: tuple = None
    regions: dict = None
    sll: tuple = None
    cut_bits: int = None
    card: tuple = None
    one_hot: bool = True           # Bambu's controllers rewritten one-hot, as every design since November 2026
    note: str = ""
    kernel_us: float = None
    core_amps: float = None
    direct: tuple = None
    card_amps: tuple = ()
    card_watts: tuple = ()
    weight_copies: bool = True     # a flow group from before 2026-12-29: see weight_copies_lut()
    whole_first_pass: bool = True  # a flow kernel from before 2026-12-30: see whole_first_pass() of tests/factorflow/common.py

    @property
    def asked_mhz(self) -> float:
        return round(1000 / self.asked_ns, 1)

    @property
    def routed(self) -> bool:
        return self.outcome == "routed"


def _r(lut, bram, dsp):
    return {"lut": lut, "bram": bram, "dsp": dsp}


BUILDS = (
    # ---- before the one-hot controllers: their clock and LUT are not today's; their routing, BRAM and DSP are
    Build("rsp80", L64, dict(_4X8, stream_last=False), "REF_rsp80", "routed", MC3, 82.2, None, 533_517, 490_732, 582, 2_116,
          None, _r((.3192, .6521, .2580), (.1815, .4911, .1935), (.1722, .3561, .1712)), (10_576, 9_055), None,
          (80, 4.4014, 5, "2026-11-06"), False),
    Build("rsn", L64, dict(_4X8, stream_last=False), "dRP2/rsn", "routed", MC3, 81.7, 12.31, 511_627, 490_147, 582, 2_116,
          (366_399, 281_776, 384, 2_112), _r((.3090, .6603, .2095), (.1815, .6101, .0744), (.1722, .3646, .1628)),
          (10_624, 7_230), 1_024, (80, 4.4132, 5, "2026-11-06"), False),
    Build("rsl", L64, dict(_4X8, line=2, stream_last=False), "dRP2/rsl", "routed", MC3, 74.2, None, 514_550, 489_247, 710,
          2_116, None, _r((.3378, .6551, .1922), (.4673, .5149, .0744), (.1722, .3646, .1628)), (10_642, 6_681), 1_024,
          (70, 4.7910, 5, "2026-11-06"), False),
    Build("s2rs", L128, dict(_4X8, line=4, wline=4, stream_last=False), "dRP2/s2rs", "not routed", MC3, None, 12.89, 520_255, 489_270,
          742, 2_116, None, _r((.3244, .6185, .2556), (.2411, .7887, .0744), (.1722, .2878, .2396)), (10_701, 7_366), None,
          None, False, "17,396 node overlaps, in the memories of the loaders' line-4 caches (F242d)"),
    Build("s2n2", L128, dict(_4X8, line=2, stream_last=True), "dRP2/s2n2", "not synthesized", MC3,
          note="the kernel synthesis hung for 8.5 h: loader line 2 with 2 chunks an afeed (2026-11-07)"),
    # ---- Bambu 2024.10, the flow's release
    Build("rso", L64, dict(_4X8, stream_last=True), "dRP2/rso", "routed", MC3, 100.58, 9.91, 487_202, 513_949, 582, 2_116,
          (355_461, 305_183, 384, 2_112), _r((.5532, .3887, .1760), (.4673, .3244, .0744), (.5167, .0417, .1628)),
          (9_016, 7_234), 2_048, (100, 3.3640, 5, "2026-11-09")),
    Build("s2n1", L128, dict(_4X8, stream_last=True), "dRP2/s2n1", "routed", MC3, 100.47, 9.59, 482_418, 514_079, 454, 2_116,
          (355_139, 305_277, 256, 2_112), _r((.5308, .4051, .1713), (.2292, .3720, .0744), (.5167, .0417, .1628)),
          (9_004, 7_171), 2_048, (100, 3.1802, 5, "2026-11-09")),
    Build("g8c8m2l2", L128, dict(_8X8, wline=4, stream_last=True), "dRP4/g8c8m2l2", "not routed", MC3, None, 14.26, 854_289,
          872_377, 872, 4_116, (703_633, 626_926, 672, 4_112),
          _r((.5321, .8536, .5824), (.4702, .5625, .2649), (.3444, .3698, .6471)), (13_754, 12_550), 3_072,
          note="680,435 node overlaps (2026-11-19)"),
    Build("g8c8m2l2_fp", L128, dict(_8X8, wline=4, stream_last=True), "dRP4/g8c8m2l2_fp", "not routed", MC3, None, 12.23,
          849_702, 872_451, 872, 4_116, (703_633, 626_926, 672, 4_112),
          _r((.6481, .8029, .5044), (.5179, .5387, .2411), (.5135, .2542, .6042)), (13_062, 11_443),
          note="the same kernel with SSI_BalanceSLRs: 523,583 node overlaps (2026-11-22)"),
    Build("g64ff", L64, dict(_4X8, line=2, stream_last=True), "dRP5/g64_ffpick", "routed", MC3, 100.04, 9.84, 491_953, 512_896,
          710, 2_116, (361_864, 305_367, 512, 2_112), _r((.5426, .4012, .1853), (.5625, .4196, .0744), (.5167, .0417, .1628)),
          (9_020, 7_230), 2_048, (100, 3.2778, 5, "2026-12-15"), note="FactorFlow's free choice for the 64-channel layer"),
    Build("g8c4free", L128, dict(_ALL, groups=8, cols=4, block_W=16, stream_last=True), "dRP6/g8c4free", "routed", MC3, 86.7,
          12.42, 540_383, 615_430, 520, 2_060, (380_509, 367_903, 320, 2_056),
          _r((.3120, .6695, .2639), (.3750, .2054, .1935), (.0, .5020, .1686)), (14_956, 15_162), 3_072,
          (85, 3.6310, 5, "2026-12-18"),
          note="FactorFlow's free choice of 2026-12-17; missed the 100 MHz it was asked for (polar_chain/TIMING.md)"),
    Build("g8c8n128", L128, dict(_8X8, p_w=2, stream_last=False, link_bits=128), "dRP6/g8c8n128", "routed", MC3, 100.08, 9.81,
          741_582, 698_367, 776, 4_196, (594_890, 449_249, 576, 4_192),
          _r((.6775, .5410, .4861), (.4702, .4196, .2649), (.5167, .3958, .4857)), (15_600, 12_708), 768,
          (100, 2.3670, 5, "2026-12-18"), note="its drains were built with 14 adders; FactorFlow asks for 9 today"),
    Build("g4c8w8free", L128, {**_4X8, **_LEAN, "block_W": 8, "stream_last": False}, "dRP7/g4c8w8free", "routed", MC3, 101.26,
          9.50, 421_057, 430_875, 454, 2_116, (300_436, 222_982, 256, 2_112), _r((.3173, .4709, .1807), (.2768, .3006, .0982), (.1722, .3594, .1680)),
          (12_143, 9_756), 768, (100, 3.0850, 5, "2026-12-21"), note="FactorFlow's free choice of 2026-12-20"),
    Build("g4c8w16lean", L128, {**_4X8, **_LEAN, "stream_last": True, "drain_body": "lean", "grp_coalesce": True,
                                "grp_zero_reset": True}, "dRP8/g4c8w16lean", "routed", MC3, 101.90, 9.58, 391_328, 438_607, 390,
          2_116, (268_687, 230_968, 192, 2_112), _r((.1789, .5584, .1654), (.1458, .3482, .0863), (.0056, .5156, .1680)),
          (13_478, 12_313), 2_048, (100, 3.010, 5, "2026-12-23"), note="FactorFlow's free choice of 2026-12-21"),
    Build("L64", L64, dict(_4X8, line=2, stream_last=True, grp_ctrl="nd", drain_body="lean", grp_coalesce=True, grp_zero_reset=True),
          "vitis_builds/L64_20261223_125408", "routed", 10.0, 102.06, 9.64, 399_405, 433_569, 646, 2_116,
          (274_977, 226_870, 448, 2_112), _r((.3107, .4556, .1526), (.5149, .3720, .0744), (.1722, .3646, .1628)),
          (14_263, 10_767), 1_024, (100, 3.0508, 5, "2026-12-23"),
          note="the first build of this repository's own commands; 3.0606 ms, the mean of 5 more runs without a rival beside it"),
    Build("L64flow", L64, dict(_ALL, groups=4, cols=13, block_W=2, line=4, stream_last=True, grp_ctrl="flow", linear=True,
                               drain_body="flow", grp_coalesce=True, grp_zero_reset=True, grp_lut_adders=6),
          "vitis_builds/L64_20261224_013609", "routed", 9.092, 111.25, None, 556_069, 542_642, 966, 2_812,
          (441_302, 335_305, 768, 2_808), card=(110, 1.8826, 5, "2026-12-24"), kernel_us=1_652.4,
          note="FactorFlow's free choice of 2026-12-23; synthesis put the delay line of one drain of 13 in 98,000 flip-flops"),
    Build("L128flow", L128, dict(_ALL, groups=4, cols=10, block_W=2, line=4, wline=4, masters_per_afeed=1, stream_last=True,
                                 grp_ctrl="flow", linear=True, wline_count=1, drain_body="flow", grp_coalesce=True,
                                 grp_zero_reset=True, grp_lut_adders=3), "vitis_builds/L128_20261224_010015", "routed", 9.092,
          110.13, 9.089, 418_876, 370_058, 582, 2_404, (305_876, 180_918, 384, 2_400),
          _r((.2573, .3715, .3363), (.2292, .2768, .3601), (.1944, .2344, .3659)), (9_358, 8_660),
          card=(110, 2.0992, 5, "2026-12-24"), kernel_us=1_889.5,
          note="FactorFlow's free choice of 2026-12-23, without history; the first flow kernel to route"),
    Build("L512flow", L512, dict(_ALL, groups=4, cols=10, block_W=2, line=4, wline=32, masters_per_afeed=1, p_w=4, stream_last=True,
                                 grp_ctrl="flow", linear=True, wline_count=1, drain_body="flow", grp_coalesce=True,
                                 grp_zero_reset=True, grp_lut_adders=3), "vitis_builds/L512_20261224_013115", "routed", 9.092,
          92.3, 11.399, 442_744, 511_397, 582, 2_404, (319_533, 308_831, 384, 2_400),
          _r((.3006, .3547, .3643), (.2292, .2768, .3601), (.1944, .2344, .3659)), (10_142, 9_366),
          note="every net routed, 1.74 ns too slow: synthesis had moved 2,700 cells out of their modules, where the floorplan "
               "doesn't hold them, and a carry chain of a weight feeder crossed to another SLR and back (2026-12-24)"),
    Build("L128clk125", L128, dict(_ALL, groups=4, cols=10, block_W=2, line=4, wline=4, masters_per_afeed=1, stream_last=True,
                                   grp_ctrl="flow", linear=True, wline_count=1, drain_body="flow", grp_coalesce=True,
                                   grp_zero_reset=True, grp_lut_adders=3), "vitis_builds/L128clk125_20261224_101752", "routed", 8.001,
          125.05, None, 414_058, 370_090, 582, 2_404, (307_741, 181_174, 384, 2_400),
          _r((.2553, .3670, .3316), (.2292, .2768, .3601), (.1944, .2344, .3659)), (9_385, 8_617),
          note="a diagnostic, never a result: L128flow's kernel asked for 125 MHz, synthesised module by module"),
    Build("L128clk135", L128, dict(_ALL, groups=4, cols=10, block_W=2, line=4, wline=4, masters_per_afeed=1, stream_last=True,
                                   grp_ctrl="flow", linear=True, wline_count=1, drain_body="flow", grp_coalesce=True,
                                   grp_zero_reset=True, grp_lut_adders=3), "vitis_builds/L128clk135_20261224_201202", "routed", 7.408,
          126.7, None, 426_437, 370_142, 582, 2_404, (307_741, 181_174, 384, 2_400),
          _r((.2608, .3777, .3440), (.2292, .2768, .3601), (.1944, .2344, .3659)), (9_351, 8_620),
          note="a diagnostic, never a result: L128flow's kernel asked for 135 MHz, synthesised module by module"),
    Build("L128registered", L128, dict(_ALL, groups=2, cols=32, block_W=2, line=32, afeed_memory="parity", wline=64, masters_per_afeed=2,
                                       stream_last=True, grp_ctrl="flow", linear=True, drain_body="flow", grp_coalesce=True,
                                       grp_zero_reset=True, grp_lut_adders=3, p_out=2, write_outstanding=32, unit_cycles=5),
          "vitis_builds/L128_20261226_151141", "not routed", 4.0,
          None, 7.329, 586_512, 917_405, 824, 3_844, (492_453, 730_186, 626, 3_840),
          _r((.1330, .5876, .6347), (.0863, .3036, .8363), (.0000, .5833, .6680)), (9_255, 10_498),
          note="FactorFlow's free choice of 2026-12-26 at 250 MHz, with units of five cycles and AMD's register slices on the memory "
               "ports. The router gave up at congestion level 7: a group, all the drains and the weight feeder were in one region, "
               "which needed 93% of its vertical wires (2026-12-27). Its slowest paths were links between regions, the start and the reset"),
    Build("L512loaders", L512, dict(_ALL, groups=2, cols=7, m_groups=3, block_W=2, line=8, afeed_memory="parity", wline=16, masters_per_afeed=1,
                                    p_w=6, stream_last=True, grp_ctrl="flow", linear=True, wline_count=1, drain_body="flow", grp_coalesce=True,
                                    grp_zero_reset=True, grp_lut_adders=9, write_outstanding=32, unit_cycles=5, port_loaders=True,
                                    link_registers=True), "vitis_builds/full_20261227_034757", "not routed", 4.0,
          None, 4.713, 471_494, 747_181, 256, 2_020, (349_338, 548_463, 58, 2_016),
          _r((.2104, .4439, .4334), (.0863, .2202, .0744), (.0000, .3008, .3568)), (10_299, 11_710),
          note="FactorFlow's free choice of 2026-12-27 at 250 MHz, the first with loaders and with registers on the links. Its regions need 25 to "
               "30% of their wires, but 21 links of 512 bits meet at one merge: the 32 x 32 tiles around it need 103% (2026-12-27). Since then "
               "several drains can share a memory word, and FactorFlow counts a module's size in its wires (2026-12-27)"),
    Build("L512shared", L512, dict(_ALL, groups=1, cols=10, m_groups=4, block_W=2, line=32, afeed_memory="parity", wline=32, masters_per_afeed=1,
                                   p_w=4, stream_last=True, grp_ctrl="flow", linear=True, wline_count=1, drain_body="flow", grp_coalesce=True,
                                   grp_zero_reset=True, write_outstanding=32, unit_cycles=5, port_loaders=True, link_registers=True,
                                   drains_per_word=4), "vitis_builds/full_20261227_190212", "routed", 4.762,
          212.82, None, 387_261, 720_467, 255, 2_644, (289_519, 533_702, 57, 2_640),
          _r((.1908, .3573, .3450), (.0863, .2188, .0744), (.0000, .4036, .4570)), (8_429, 10_106),
          core_amps=21.7, note="FactorFlow's free choice of 2026-12-27 at 210 MHz, the first with several drains to a memory word (2026-12-28)"),
    Build("L128shared", L128, dict(_ALL, groups=4, cols=8, col_positions=2, block_W=2, line=8, afeed_memory="copies", wline=32, masters_per_afeed=1,
                                   stream_last=True, grp_ctrl="flow", linear=True, drain_body="flow", grp_coalesce=True, grp_zero_reset=True,
                                   grp_lut_adders=3, write_outstanding=32, unit_cycles=3, port_loaders=True, link_registers=True,
                                   drains_per_word=4), "vitis_builds/full_20261227_172827", "routed", 5.0,
          202.02, None, 519_397, 604_722, 910, 3_844, (432_718, 419_654, 712, 3_840),
          _r((.3337, .4268, .4359), (.4673, .4732, .4137), (.3111, .3750, .5846)), (12_772, 9_282),
          core_amps=25.7, note="FactorFlow's free choice of 2026-12-27 at 200 MHz (2026-12-28)"),
    Build("L512fixed", L512, dict(_ALL, groups=1, cols=10, block_W=2, line=32, afeed_memory="parity", wline=32, masters_per_afeed=1,
                                  p_w=4, stream_last=True, grp_ctrl="flow", linear=True, wline_count=1, drain_body="flow",
                                  grp_coalesce=True, grp_zero_reset=True, write_outstanding=32, unit_cycles=5, port_loaders=True,
                                  m_groups=4, link_registers=True, drains_per_word=4),
          "vitis_builds/full_20261228_123247", "routed", 4.763, 211.96, None,
          388_853, 720_030, 255, 2_644, (289_363, 533_294, 57, 2_640),
          _r((.1915, .3571, .3481), (.0863, .2188, .0744), (.0000, .4036, .4570)), (8_427, 10_109),
          card=(210, 1.2230, 5, "2026-12-28"),
          core_amps=22.8, note="FactorFlow's free choice of 2026-12-27: L512shared with its drains' words corrected, the first to reach the aim for 512 channels"),
    Build("L128fixed", L128, dict(_ALL, groups=4, cols=8, block_W=2, line=8, afeed_memory="copies", wline=32, masters_per_afeed=1,
                                  stream_last=True, grp_ctrl="flow", linear=True, drain_body="flow", grp_coalesce=True,
                                  grp_zero_reset=True, grp_lut_adders=3, write_outstanding=32, unit_cycles=3, port_loaders=True,
                                  col_positions=2, link_registers=True, drains_per_word=4),
          "vitis_builds/full_20261228_123318", "routed", 5.001, 202.76, None,
          519_513, 604_743, 910, 3_844, (432_939, 419_654, 712, 3_840),
          _r((.3439, .4171, .4355), (.4673, .4732, .4137), (.3111, .3750, .5846)), (12_755, 9_283),
          card=(200, 0.8204, 5, "2026-12-28"),
          core_amps=25.7, note="FactorFlow's free choice of 2026-12-27: L128shared with its drains' words corrected"),
    Build("L64fixed", L64, dict(_ALL, groups=4, cols=8, block_W=2, line=16, afeed_memory="parity", wline=4, masters_per_afeed=1,
                                stream_last=True, grp_ctrl="flow", linear=True, drain_body="flow", grp_coalesce=True,
                                grp_zero_reset=True, grp_lut_adders=3, p_out=2, write_outstanding=32, unit_cycles=3,
                                port_loaders=True, col_positions=2, link_registers=True, drains_per_word=2),
          "vitis_builds/full_20261228_124859", "routed", 5.001, 200.36, None,
          565_354, 686_139, 462, 3_844, (474_756, 497_021, 264, 3_840),
          _r((.3610, .4872, .4541), (.1339, .3065, .2470), (.3111, .3750, .5846)), (13_064, 9_295),
          card=(200, 0.8962, 5, "2026-12-29"), kernel_us=705.9,
          core_amps=27.1, note="FactorFlow's free choice of 2026-12-27"),
    Build("L128wires", L128, dict(_ALL, groups=4, cols=8, block_W=2, line=16, afeed_memory="copies", wline=8, masters_per_afeed=1,
                                  stream_last=True, grp_ctrl="flow", linear=True, drain_body="flow", grp_coalesce=True,
                                  grp_zero_reset=True, grp_lut_adders=3, p_out=2, write_outstanding=32, unit_cycles=3,
                                  port_loaders=True, m_groups=2, link_registers=True, drains_per_word=4),
          "vitis_builds/full_20261229_013552", "routed", 5.001, 201.13, None,
          518_751, 725_829, 490, 3_844, (423_207, 536_958, 292, 3_840),
          _r((.2798, .3799, .5361), (.1815, .4732, .0744), (.1556, .3333, .7721)), (13_564, 14_400),
          card=(200, 0.7970, 5, "2026-12-29"), kernel_us=641.5, weight_copies=False,
          core_amps=28.4, note="FactorFlow's free choice of 2026-12-28, the first with the floorplan of the fewest wires and groups without weight copies"),
    Build("L64wires", L64, dict(_ALL, groups=4, cols=8, block_W=2, line=16, afeed_memory="copies", masters_per_afeed=1, stream_last=True,
                                grp_ctrl="flow", linear=True, drain_body="flow", grp_coalesce=True, grp_zero_reset=True, p_out=2,
                                write_outstanding=32, unit_cycles=3, port_loaders=True, m_groups=2, link_registers=True, drains_per_word=4),
          "vitis_builds/full_20261229_015136", "routed", 5.001, 201.05, None,
          523_843, 760_009, 654, 4_228, (434_477, 570_973, 456, 4_224),
          _r((.2723, .3786, .5568), (.4256, .4732, .0744), (.1722, .4844, .7305)), (14_588, 14_969),
          card=(200, 0.9194, 5, "2026-12-29"), weight_copies=False,
          core_amps=28.2, note="FactorFlow's free choice of 2026-12-28, by the same version as L128wires"),
    Build("L64small", L64, dict(_ALL, groups=4, cols=6, block_W=2, line=16, afeed_memory="parity", masters_per_afeed=1, stream_last=True,
                                grp_ctrl="flow", linear=True, drain_body="flow", grp_coalesce=True, grp_zero_reset=True, p_out=2,
                                write_outstanding=32, unit_cycles=3, port_loaders=True, col_positions=2, link_registers=True, drains_per_word=4),
          "vitis_builds/full_20261229_135126", "routed", 5.001, 203.25, None,
          429_274, 606_742, 430, 3_172, (329_829, 416_763, 232, 3_168),
          _r((.1956, .3455, .4491), (.1726, .2202, .2470), (.0000, .2943, .7383)), (12_291, 12_118),
          card=(200, 1.1640, 5, "2026-12-30"), kernel_us=946.6, weight_copies=False,
          core_amps=28.1, card_amps=((200, 31.7),), card_watts=(43.9,), note="FactorFlow's free choice of 2026-12-29 with time over the free part of the board as its objective: the smallest kernel for 64 channels. "
               "With L512small and L128small the first version whose three designs reach the aim"),
    Build("L512small", L512, dict(_ALL, groups=1, cols=10, block_W=2, line=16, afeed_memory="parity", wline=32, masters_per_afeed=1, p_w=4,
                                  stream_last=True, grp_ctrl="flow", linear=True, wline_count=1, drain_body="flow", grp_coalesce=True,
                                  grp_zero_reset=True, write_outstanding=32, unit_cycles=5, port_loaders=True, m_groups=4, link_registers=True,
                                  drains_per_word=4),
          "vitis_builds/full_20261229_140517", "routed", 4.763, 212.54, None,
          364_514, 701_128, 255, 2_644, (266_295, 514_592, 57, 2_640),
          _r((.1946, .3113, .3345), (.0863, .2188, .0744), (.0000, .2526, .6081)), (8_410, 11_793),
          card=(210, 1.2456, 5, "2026-12-30"), kernel_us=1_008.5, weight_copies=False,
          core_amps=22.0, card_amps=((210, 27.1),), card_watts=(39.7,), note="the same version's free choice for 512 channels"),
    Build("L128small", L128, dict(_ALL, groups=4, cols=8, block_W=2, line=16, afeed_memory="copies", wline=8, masters_per_afeed=1, stream_last=True,
                                  grp_ctrl="flow", linear=True, drain_body="flow", grp_coalesce=True, grp_zero_reset=True, grp_lut_adders=3,
                                  write_outstanding=32, unit_cycles=3, port_loaders=True, m_groups=2, link_registers=True, drains_per_word=8),
          "vitis_builds/full_20261229_172421", "routed", 5.001, 201.05, None,
          513_129, 714_287, 490, 3_844, (420_716, 529_188, 292, 3_840),
          _r((.2761, .3824, .5245), (.2664, .3884, .0744), (.1611, .3385, .7617)), (13_046, 15_072),
          card=(200, 0.8374, 5, "2026-12-30"), kernel_us=681.7, weight_copies=False,
          core_amps=27.6, card_amps=((200, 37.5),), card_watts=(51.6,), note="the same version's free choice for 128 channels"),
    Build("L64fused", L64, dict(_ALL, groups=4, cols=8, block_W=2, line=1, afeed_memory="copies", masters_per_afeed=1, stream_last=True,
                                grp_ctrl="flow", linear=True, drain_body="flow", grp_coalesce=True, grp_zero_reset=True, p_out=4,
                                write_outstanding=32, port_loaders=True, port_streams=True, m_groups=4, link_registers=True, drains_per_word=8,
                                fused_sum=True, drain_blocks=True, narrow_links=True, narrow_pixels=True, shared_ports=True, weights_on_demand=True),
          "dataflow/r15/L64/4_bitstream", "routed", 3.705, 272.13, None,
          519_957, 656_259, 782, 3_076, (370_644, 460_455, 584, 3_072),
          _r((.2435, .4029, .5529), (.5952, .4583, .1101), (.0667, .2500, .6888)), (10_104, 10_908), weight_copies=False, whole_first_pass=False,
          core_amps=44.2, card_amps=((270, 54.8),), card_watts=(66.8,), note="FactorFlow's free choice of 2026-12-30: the first build whose PEs add the exact products in one operation, with a position every cycle"),
    Build("L64one", L64, dict(_ALL, groups=4, cols=8, block_W=2, line=1, masters_per_afeed=1, p_w=2, stream_last=True, grp_ctrl="flow", linear=True,
                              drain_body="flow", grp_coalesce=True, grp_zero_reset=True, p_out=4, write_outstanding=32, port_loaders=True,
                              port_streams=True, m_groups=4, link_registers=True, drains_per_word=8, fused_sum=True, narrow_links=True,
                              shared_ports=True, weights_on_demand=True, one_state=True, one_state_ports=True),
          "dataflow/r17/final/L64/4_bitstream", "routed", 3.391, 296.75, None,
          475_909, 548_882, 554, 3_076, (None, 355_031, 356, 3_072),
          _r((.2044, .3251, .5684), (.0863, .5208, .2173), (.0667, .2500, .6888)), (9_859, 9_197), weight_copies=False, whole_first_pass=False,
          core_amps=59.4, card_amps=((295, 48.6), (235, 41.0)), card_watts=(62.7, 54.2), direct=(295, 0.2016, 5, "2026-12-31"), note="FactorFlow's free choice of 2026-12-30, with loops of one state: the first build that meets the highest clock FactorFlow asks for"),
    Build("L512one", L512, dict(_ALL, groups=8, cols=10, block_W=2, line=1, masters_per_afeed=1, p_w=8, stream_last=True, grp_ctrl="flow", linear=True,
                                drain_body="flow", grp_coalesce=True, grp_zero_reset=True, write_outstanding=32, port_loaders=True,
                                port_streams=True, m_groups=2, link_registers=True, drains_per_word=8, fused_sum=True, narrow_links=True,
                                shared_ports=True, weights_on_demand=True, one_state=True, one_state_ports=True),
          "dataflow/r17/final/L512/4_bitstream", "routed", 3.391, 289.37, None,
          537_823, 625_545, 268, 3_844, (None, 424_141, 70, 3_840),
          _r((.2113, .4028, .6271), (.1198, .1897, .0893), (.0833, .3906, .7826)), (12_754, 12_244), weight_copies=False, whole_first_pass=False,
          core_amps=68.4, card_amps=((285, 58.7),), card_watts=(75.2,), direct=(285, 0.1680, 5, "2026-12-31"), note="FactorFlow's free choice of 2026-12-30. It asked for 295 MHz and the card gets 285. The slowest paths are in all 16 groups (61 to 83% "
                               "wire) and between the two registers of links from region to region (97% wire)"),
    Build("L128one", L128, dict(_ALL, groups=6, cols=13, block_W=2, line=1, masters_per_afeed=1, p_w=2, stream_last=True, grp_ctrl="flow", linear=True,
                                drain_body="flow", grp_coalesce=True, grp_zero_reset=True, p_out=2, write_outstanding=32, port_loaders=True,
                                port_streams=True, m_groups=2, link_registers=True, drains_per_word=2, fused_sum=True, narrow_links=True,
                                shared_ports=True, weights_on_demand=True, one_state=True, one_state_ports=True),
          "dataflow/r20/final/L128/4_bitstream", "routed", 3.391, 293.53, None,
          516_969, 599_535, 566, 3_844, None,
          _r((.2673, .3926, .5320), (.0863, .4077, .3482), (.2222, .3125, .7305)), (11_731, 10_786), weight_copies=False, whole_first_pass=False,
          core_amps=63.3, card_amps=((290, 53.3),), card_watts=(67.8,), direct=(290, 0.1685, 5, "2026-12-31"), note="FactorFlow's free choice of 2026-12-31. It asked for 295 MHz and the card gets 290"),
    Build("K7", (48, 48, 32, 32, 7, 7), dict(_ALL, groups=3, cols=12, block_W=2, line=1, masters_per_afeed=1, p_w=1, stream_last=True, grp_ctrl="flow", linear=True,
                                             drain_body="flow", grp_coalesce=True, grp_zero_reset=True, p_out=2, write_outstanding=32, port_loaders=True,
                                             port_streams=True, m_groups=4, link_registers=True, drains_per_word=8, fused_sum=True, narrow_links=True,
                                             weights_on_demand=True, one_state=True, one_state_ports=True),
          "dataflow/r24/final/K7/4_bitstream", "routed", 3.449, 291.61, None,
          481_569, 575_076, 331.5, 3_460, None,
          _r((.2474, .3599, .5031), (.0863, .2969, .1101), (.2000, .2813, .6576)), (9_626, 8_261), weight_copies=False, whole_first_pass=False,
          core_amps=55.1, note="FactorFlow's free choice of 2026-12-31 for a layer with a filter of 7 x 7. It asked for 290 MHz and gets it"),
    Build("L64wide", L64, dict(_ALL, groups=4, cols=16, block_W=2, line=32, afeed_memory="parity", masters_per_afeed=1, stream_last=True,
                               grp_ctrl="flow", linear=True, drain_body="flow", grp_coalesce=True, grp_zero_reset=True, p_out=4,
                               write_outstanding=32), "vitis_builds/L64_20261226_011853", "routed", 8.697,
          115.64, None, 592_091, 623_118, 426, 4_228, (508_672, 422_758, 228, 4_224),
          _r((.5510, .5526, .2572), (.1711, .3036, .1592), (.4333, .6458, .3242)), (11_445, 7_245),
          card=(115, 1.3880, 5, "2026-12-26"),
          note="FactorFlow's free choice of 2026-12-26, the first with the whole time and the whole board in its objective. 92% of the "
               "CLBs of two regions are taken, and more LUTs than usual hold two functions (2026-12-26)"),
    Build("L128wide", L128, dict(_ALL, groups=8, cols=10, block_W=2, line=8, afeed_memory="copies", wline=4, masters_per_afeed=1, p_w=2,
                                 stream_last=True, grp_ctrl="flow", linear=True, wline_count=1, drain_body="flow", grp_coalesce=True,
                                 grp_zero_reset=True, grp_lut_adders=3, p_out=2, write_outstanding=32),
          "vitis_builds/L128_20261226_023429", "routed", 8.697,
          115.0, None, 676_825, 603_453, 430, 4_804, (581_850, 388_232, 232, 4_800),
          _r((.5674, .5248, .4644), (.2158, .2202, .2039), (.5833, .4688, .5482)), (12_548, 9_898),
          note="FactorFlow's free choice of 2026-12-26 with the whole time and the whole board in its objective. The router left 37 "
               "paths up to 0.041 ns too slow; the optimisation after routing closed them"),
    Build("L64parity", L64, dict(_ALL, groups=4, cols=8, block_W=2, line=32, afeed_memory="parity", masters_per_afeed=1, stream_last=True,
                                 grp_ctrl="flow", linear=True, drain_body="flow", grp_coalesce=True, grp_zero_reset=True, grp_lut_adders=3,
                                 p_out=2, write_outstanding=32), "vitis_builds/L64_20261225_065127", "routed", 8.697,
          115.49, None, 404_910, 489_764, 426, 1_924, (288_886, 296_736, 228, 1_920),
          _r((.3801, .3700, .1804), (.2560, .2188, .1592), (.3111, .1875, .1471)), (9_764, 6_716),
          card=(115, 2.4032, 5, "2026-12-25"), kernel_us=2_157.5,
          note="FactorFlow's free choice of 2026-12-25; the first with two output ports, and with feeders of two banks"),
    Build("L128copies", L128, dict(_ALL, groups=4, cols=10, block_W=2, line=8, afeed_memory="copies", wline=4, masters_per_afeed=1,
                                stream_last=True, grp_ctrl="flow", linear=True, wline_count=1, drain_body="flow", grp_coalesce=True,
                                grp_zero_reset=True, grp_lut_adders=6, write_outstanding=32), "vitis_builds/L128_20261225_075134",
          "routed", 8.697, 115.71, None, 433_972, 394_682, 426, 2_164, (313_796, 205_802, 228, 2_160),
          _r((.2651, .3830, .3517), (.1711, .2188, .2440), (.1736, .2148, .3268)), (9_334, 8_611),
          card=(115, 1.9770, 5, "2026-12-25"), kernel_us=1_746.4,
          note="FactorFlow's free choice of 2026-12-25; the first whole kernel whose feeders have aligned memories"),
    Build("L512", L512, dict(_ALL, groups=4, cols=11, block_W=2, line=2, wline=32, masters_per_afeed=1, p_w=4, stream_last=True,
                             grp_ctrl="flow", linear=True, wline_count=1, drain_body="flow", grp_coalesce=True,
                             grp_zero_reset=True, grp_lut_adders=6), "vitis_builds/L512_20261224_115732", "routed", 9.092,
          111.77, None, 488_283, 524_746, 518, 2_380, (361_910, 322_457, 320, 2_376),
          _r((.3644, .3730, .3864), (.2054, .2530, .3125), (.1910, .2363, .3594)), (9_998, 8_737),
          card=(110, 1.9240, 5, "2026-12-25"), kernel_us=1_673.8,
          note="FactorFlow's free choice of 2026-12-24"),
    Build("L128", L128, {**_8X8, **_LEAN, "cols": 6, "stream_last": True, "drain_body": "lean", "grp_coalesce": True,
                         "grp_zero_reset": True}, "vitis_builds/L128_20261223_125408", "not routed", 10.0, None, 9.74, 558_998,
          599_133, 760, 3_172, (423_732, 355_710, 560, 3_168),
          _r((.3681, .6460, .2733), (.4702, .5863, .0744), (.1292, .5469, .3646)), (17_639, 18_998), 2_048,
          note="no node overlap, 1 unroutable pin, congestion level 7 in the second region (2026-12-23)"),
    # ---- the position flow. The first three were asked for 150 MHz by mistake
    Build("p8g7c", L512, dict(_FLOW, cols=7, grp_lut_adders=9), "dRP9/p8g7c", "not routed", MC2, None, 8.14, 664_282, 602_645,
          712, 2_692, (473_808, 324_724, 512, 2_688), _r((.7233, .6170, .1845), (.8512, .1339, .0744), (.3208, .4531, .1224)),
          (14_960, 8_966), 448, note="global congestion level 7 (2026-12-22)"),
    Build("p8g6c", L512, dict(_FLOW, cols=6, grp_lut_adders=6), "dRP9/p8g6c", "not routed", MC2, None, 8.23, 591_210, 577_784,
          712, 2_596, (399_516, 299_816, 512, 2_592), _r((.6925, .6049, .0588), (.4702, .5149, .0744), (.4167, .4531, .0013)),
          (14_220, 5_105), 256, note="1,722 node overlaps (2026-12-22)"),
    Build("p8g7c_fp2", L512, dict(_FLOW, cols=7, grp_lut_adders=9), "dRP9/p8g7c_fp2", "not routed", MC2, None, 8.76, 663_567,
          602_448, 712, 2_692, (473_808, 324_724, 512, 2_688),
          _r((.6844, .6747, .1647), (.5655, .4196, .0744), (.3208, .4740, .1016)), (15_370, 7_127), 256,
          note="the same kernel, other floorplan: global congestion level 7 (2026-12-22)"),
    Build("p8g7c_mc3", L512, dict(_FLOW, cols=7, grp_lut_adders=9), "dRP11/p8g7c_mc3", "not routed", MC3, None, 10.58, 646_274,
          602_050, 712, 2_692, (473_808, 324_724, 512, 2_688),
          _r((.6764, .6468, .1607), (.5655, .4196, .0744), (.3208, .4740, .1016)), (15_359, 7_126), 256,
          note="the same kernel asked for 100 MHz: 154 node overlaps, 199 nets"),
    # ---- Bambu 2026.11, which the flow does not use: FactorFlow does not model it
    Build("s2n1_b2611", L128, dict(_4X8, release="2026.11", stream_last=True), "dRP3/s2n1_b2611", "routed", MC3, 100.95, None,
          620_335, 850_605, 568, 2_116, (504_363, None, 370, 2_112),
          _r((.4699, .6638, .2939), (.1711, .5997, .0744), (.3444, .0417, .3242)), (10_048, 10_100), None,
          (100, 8.6280, 5, "2026-11-18"), note="its position loop is not pipelined (2026-11-18)"),
    Build("s2n1_b2611fix", L128, dict(_4X8, release="2026.11", stream_last=True), "dRP3/s2n1_b2611fix", "routed", MC3, 100.18,
          None, 634_519, 752_891, 568, 2_180, None,
          _r((.4909, .6585, .3107), (.1711, .3616, .3125), (.3556, .3490, .0273)), (10_157, 10_068), None,
          (100, 3.2424, 5, "2026-12-15"), note="a two-lane group loop that FactorFlow does not offer: same time as 2024.10's, "
                                               "+31.5% LUT"),
    Build("g8c8_b2611", L128, dict(_ALL, release="2026.11", groups=8, cols=8, block_W=16, masters_per_afeed=1, stream_last=True),
          "dRP3/g8c8_b2611", "not placed", MC3, kernel=(976_016, None, 372, 4_112),
          note="unplaced instances after 4.8 h; the kernel asked for 1,039,189 of the 1,146,240 LUT of the dynamic region (2026-11-15)"),
)


# ============================================================================ what was simulated
# The combinations of the parameters that pick a branch of a generator which ran in a composed fixture (the whole kernel,
# Bambu 2024.10, Verilator or xsim, every output compared) and gave every output right. Each parameter may have been
# simulated and a combination not: on 2026-12-22 one group with linear positions and 32-position blocks lost the first
# pass of every drain, each value proven elsewhere (the generator is fixed: p119 below).
# (groups, cols, block_W, grp_ctrl, linear, stream_last, drain_body, reduce, link_bits): where
COMBINATION_KEYS = ("groups", "cols", "block_W", "grp_ctrl", "linear", "stream_last", "drain_body", "reduce", "link_bits")
_N, _S, _D = "nested", "shipped", "drain"
SIMULATED = {
    (4, 8, 16, _N, False, False, _S, _D, 0): "R1 and R1 with wline 4, p_w 2, p_w 4",
    (6, 8, 16, _N, False, False, _S, _D, 0): "R2",
    (3, 16, 16, _N, False, True, _S, _D, 0): "R3",
    (4, 2, 16, _N, False, True, _S, _D, 0): "k1g4, p1, p1pw2",
    (2, 2, 16, _N, False, True, _S, _D, 0): "k1top",
    (4, 8, 8, _N, False, False, _S, _D, 0): "p2",
    (16, 2, 16, _N, False, True, _S, _D, 0): "pick512c2",
    (4, 8, 16, _N, False, True, _S, _D, 0): "s2n1, rso, g64ff (built)",
    (8, 8, 16, _N, False, True, _S, _D, 0): "g8c8m2l2 (built)",
    (8, 4, 16, _N, False, True, _S, _D, 0): "g8c4free (built)",
    (4, 8, 16, _N, False, False, _S, _D, 128): "polar_narrow/fx/r1s, c16n",
    (6, 8, 16, _N, False, False, _S, _D, 128): "polar_narrow/fx/r2n",
    (8, 8, 16, _N, False, False, _S, _D, 128): "polar_narrow/fx/g8s; g8c8n128 (built)",
    (8, 8, 16, _N, False, False, _S, _D, 0): "polar_narrow/fx/g8d",
    (8, 8, 16, "nd", False, False, _S, _D, 128): "polar_integ/fx/g8",
    (8, 8, 10, "nd", True, False, _S, _D, 160): "polar_integ/fx/l7n",
    **{(2, c, w, "nd", False, False, _S, _D, 0): "polar_512/blk/pts" for c in (4, 8) for w in (8, 16)},
    (4, 8, 16, "nd", False, False, _S, _D, 0): "polar_integ/fx/r1nd",
    (4, 8, 16, "nd", False, True, _S, _D, 0): "polar_integ/fx/g64s",
    (4, 8, 10, "nd", True, False, _S, _D, 0): "polar_integ/fx/l7w",
    (4, 8, 8, "nd", False, False, _S, _D, 0): "g4c8w8free (built)",
    (2, 2, 50, _N, True, True, _S, _D, 0): "polar_512/padw/fx l50",
    (2, 8, 50, _N, True, False, _S, _D, 0): "polar_512/padw/fx l50c8",
    (2, 2, 52, _N, True, True, _S, _D, 0): "polar_512/padw/fx l52",
    (4, 8, 16, "nd", False, False, _S, "chain", 0): "polar_chain r1c",
    (4, 2, 8, "nd", False, False, _S, "chain", 0): "polar_chain m4",
    (8, 8, 16, "nd", False, False, _S, "chain", 0): "polar_chain g8c",
    (8, 8, 10, "nd", True, False, _S, "chain", 0): "polar_chain l7nc",
    (4, 8, 8, "nd", False, False, "lean", _D, 0): "polar_lean/drain/fx f28ld, c128fl",
    (4, 8, 8, "nd", False, True, "lean", _D, 0): "polar_lean/drain/fx f28lsf",
    (4, 8, 16, "nd", False, True, "lean", _D, 0): "g4c8w16lean (built)",
    (4, 8, 16, _N, False, True, "lean", _D, 0): "polar_lean/drain/fx s28ls",
    (8, 4, 16, "nd", False, True, "lean", _D, 0): "polar_lean/drain/fx g8l",
    (4, 8, 10, "nd", True, False, "lean", _D, 0): "polar_lean/drain/fx l512l, l7lp2",
    (1, 16, 32, "nd", True, True, _S, _D, 0): "polar_r2/designs/p119",
    (4, 8, 2, "flow", True, True, "flow", _D, 0): "polar_512b/fx a, e",
    (2, 3, 2, "flow", True, True, "flow", _D, 0): "polar_512b/fx h, i",
    (8, 7, 2, "flow", True, True, "flow", _D, 0): "p8g7c, p8g7c_fp2 (built)",
    (8, 6, 2, "flow", True, True, "flow", _D, 0): "p8g6c (built)",
}
