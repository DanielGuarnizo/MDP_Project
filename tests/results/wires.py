"""The vertical wires of placed kernels, by kind of module: what the wiring laws of FactorFlow/targets/rowsplit/floorplan.py come from.

FactorFlow can't read this table and must not. Each kernel was placed by Vivado 2024.2 in the regions FactorFlow had chosen. The
wires of a net are the rows its bounding box spans, in tiles, times the factor for its number of pins that a routed tree needs more
than its box (Cheng, 1994). They are estimates of the placer, not routed wires: the same kernel placed twice differs by 15%."""
from __future__ import annotations

from dataclasses import dataclass

from tests.results.builds import L64, L128, L512

_FLOW = dict(precision="fp32", pe="vendor", block_W=2, wline=1, masters_per_afeed=1, stream_last=True, grp_ctrl="flow", linear=True,
             drain_body="flow", grp_coalesce=True, grp_zero_reset=True, write_outstanding=32, port_loaders=True, link_registers=True)
_FUSED = dict(_FLOW, line=1, port_streams=True, fused_sum=True, narrow_links=True, shared_ports=True, drains_per_word=8)


@dataclass(frozen=True)
class Placed:
    name: str
    layer: tuple                   # M, C, P, Q, R, S
    point: dict                    # FactorFlow's parameters; what is not named is at hardware.py's KNOB_DEFAULTS
    links: int                     # the wires of everything between the modules: FIFOs, registers on the way, ports
    bits: tuple                    # those of the links whose ends sit in the same region, in two neighbours, and in the two outer ones
    modules: dict                  # {kind: (how many, the wires inside one, its registers and LUTs)}, on average
    note: str
    shared: int = 0                # the bits that arrive at groups over wires they share with others; `bits` has such wires once


PLACED = [
    Placed("L64small", L64, dict(_FLOW, groups=4, cols=6, line=16, afeed_memory="parity", p_w=1, p_out=2, unit_cycles=3, col_positions=2, drains_per_word=4),
           2_209_542, (12_966, 8_794, 2_570), {"afeed": (4, 69_017, 13_098), "aload": (4, 122_030, 21_649), "drain": (12, 31_091, 6_738), "grp": (4, 855_744, 125_889),
                       "merge": (2, 7_817, 2_210), "wfeed": (1, 24_116, 5_109), "wpace": (4, 4_598, 1_895), "writer": (2, 34_904, 4_721)},
           "the build of that name, with the shell"),
    Placed("L128group32", L128, dict(_FUSED, groups=4, cols=16, afeed_memory="copies", p_w=1, col_positions=2, drain_blocks=True),
           2_132_309, (12_135, 9_455, 804), {"afeed": (4, 142_038, 3_334), "aload": (3, 316, 217), "drain": (32, 9_828, 3_268), "grp": (4, 1_666_512, 131_564),
                       "merge": (1, 12_312, 7_627), "wfeed": (1, 4_100, 2_784), "wpace": (4, 3_350, 2_107), "writer": (1, 423, 454)},
           "placed without the shell for 3.5 ns, 2026-12-30"),
    Placed("L128group32again", L128, dict(_FUSED, groups=4, cols=16, afeed_memory="copies", p_w=1, col_positions=2, drain_blocks=True),
           2_064_453, (12_135, 9_455, 804), {"afeed": (4, 131_500, 3_375), "aload": (3, 229, 217), "drain": (32, 8_376, 3_301), "grp": (4, 1_420_882, 130_708),
                       "merge": (1, 12_018, 7_574), "wfeed": (1, 4_088, 2_785), "wpace": (4, 2_553, 2_117), "writer": (1, 303, 454)},
           "the same kernel, its groups' enables computed a cycle earlier (a rewriting of Bambu's output that was dropped)"),
    Placed("twosets", (16, 64, 7, 7, 3, 3), dict(_FUSED, groups=2, cols=4, afeed_memory="copies", p_w=2, m_groups=2),
           724_824, (8_504, 0, 1_564), {"afeed": (2, 38_129, 4_940), "drain": (8, 5_806, 2_460), "grp": (4, 144_888, 22_074), "merge": (1, 1_689, 2_250),
                     "wfeed": (2, 1_539, 2_025), "wpace": (4, 2_710, 1_924), "writer": (1, 14, 89)},
           "a small layer's kernel (tests/generator/specs/fused_streams_for_two_sets.json) without the shell, for 3.0 ns"),
    Placed("L512foursets", L512, dict(_FUSED, groups=4, cols=8, afeed_memory="copies", p_w=4, m_groups=4, drain_blocks=True),
           3_676_423, (19_689, 18_567, 1_880), {"afeed": (4, 34_889, 6_033), "drain": (32, 10_717, 3_264), "grp": (16, 295_405, 39_467), "merge": (1, 12_023, 7_633),
                       "wfeed": (4, 2_138, 2_294), "wpace": (16, 2_415, 1_969), "writer": (1, 345, 454)},
           "placed without the shell for 2.8 ns, 2026-12-30"),
    Placed("L64foursets", L64, dict(_FUSED, groups=4, cols=8, afeed_memory="copies", p_w=1, p_out=4, m_groups=4, drain_blocks=True),
           3_491_912, (22_312, 15_662, 1_276), {"afeed": (4, 174_637, 6_081), "aload": (3, 272, 217), "drain": (32, 10_948, 3_258), "grp": (16, 282_665, 39_590),
                       "merge": (4, 3_793, 2_247), "wfeed": (1, 61_225, 11_878), "wpace": (16, 2_926, 1_946), "writer": (4, 358, 454)},
           "placed without the shell for 2.8 ns, 2026-12-30"),
    Placed("L64onestate", L64, dict(_FUSED, groups=4, cols=8, afeed_memory="copies", p_w=1, p_out=4, m_groups=4, weights_on_demand=True, one_state=True),
           2_166_538, (7_880, 4_410, 2_264), {"afeed": (4, 159_448, 4_951), "aload": (3, 281, 217), "drain": (32, 7_567, 2_119), "grp": (16, 209_139, 38_180),
                       "merge": (4, 1_395, 2_237), "wfeed": (1, 47_810, 11_890), "writer": (4, 398, 454)},
           "groups and drains of one state, with the registers and memories beside them that keep their words; without the shell for 3.2 ns, 2026-12-30", 8_224),
]
