"""Target boards, looked up by name.

A configuration names a board (for example ``"alveo-u55c"``); every fact about
that device and its platform lives here, each with the measurement it comes
from. Users never pass these numbers themselves.

THE RESOURCE BUDGET is the WHOLE DEVICE times a utilisation target
(``Board.budget()``; our rule, 2026-11-13): a design is refused only when
it needs more than the device can hold, never because it is larger than the
largest design built so far. Whether a design that large routes, and at which
clock, is EVIDENCE, recorded with the design (the targets in ``targets/`` tag
it), not a limit. ``routed_lut_limit`` / ``routed_bram_limit`` stay as that
evidence (the largest design this flow has routed) and as the budget of the
older stage 1 (``stage1.py``), which still refuses above them.

FactorFlow reads ``device``, ``utilisation_target`` and ``fixed_limits``
(FactorFlow/targets.py, ``budget_from_board``); ``budget()`` computes the same
numbers for code that does not go through FactorFlow.

THE EFFICIENCY OBJECTIVE (decided 2026-11-14): FactorFlow's
``--objective efficiency`` ranks designs by E = (MACs / time) / A with
A = max over ``efficiency_resources`` (LUT, DSP, BRAM) of
(design - ``shell``) / ``device``: the shell is the fixed overhead every design
on this platform pays, so it is not charged to the accelerator.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Board:
    name: str
    part: str
    # Raw capacity of the FPGA.
    device: dict
    # Resources the vendor shell occupies before the accelerator gets anything.
    shell: dict
    # The largest design that has ROUTED with this design flow, whole device
    # (shell included): evidence about routability, and the budget of stage1.py.
    routed_lut_limit: int
    routed_bram_limit: int
    # HBM banks a Bambu-generated kernel can address (32-bit address registers).
    hbm_banks: int
    # Widest AXI beat any design has been built with on this platform.
    max_beat_bits: int
    # Kernel clock cycles one blocking AXI read takes on the card, end to end.
    txn_latency: float
    provenance: dict = field(default_factory=dict)
    # Fraction of the whole device a design may use (LUT, DSP, BRAM, ...): the
    # resource budget is device x utilisation_target.
    utilisation_target: float = 0.95
    # Limits that are not a fraction of the device: AXI bundles (one HBM
    # pseudo-channel each).
    fixed_limits: dict = field(default_factory=dict)
    # The resources FactorFlow's efficiency objective takes the binding fraction over:
    # A = max over these of (design - shell) / device (FactorFlow/targets.py).
    efficiency_resources: tuple = ("lut", "dsp", "bram")

    def budget(self) -> dict:
        """The resource budget: the whole device times the utilisation target, plus
        the fixed limits (the same rule as FactorFlow's ``budget_from_board``)."""
        out = {k: int(v * self.utilisation_target) for k, v in self.device.items()}
        out.update(self.fixed_limits)
        return out


ALVEO_U55C = Board(
    name="alveo-u55c",
    part="xcu55c-fsvh2892-2L-e",
    device={"lut": 1_303_680, "ff": 2_607_360, "dsp": 9_024, "bram": 2_016,
            "uram": 960},
    shell={"lut": 107_889, "ff": 136_116, "dsp": 4, "bram": 198},
    routed_lut_limit=671_350,
    routed_bram_limit=1_382,
    hbm_banks=8,
    max_beat_bits=512,
    txn_latency=43.7,
    provenance={
        "device": "AMD XCU55C data sheet; same figures as Vivado's utilization reports",
        "shell.lut/ff": "'Fixed' column of every routed utilization report on the "
                        "xilinx_u55c_gen3x16_xdma_3_202210_1 shell",
        "shell.dsp": "design D: 2,052 DSP routed, 2,048 in the kernel",
        "shell.bram": "design D: 326 BRAM tiles routed, 128 in the kernel synthesis",
        "routed_lut_limit": "design A (fp32, 512 MACs, 16-beat feeder cache): 671,350 "
                            "CLB LUTs routed, 51.5% of the device, 0 overlaps "
                            "(/scratch/dguarnizo/dE6/a16, full_util_routed.rpt); the "
                            "largest design this flow has routed",
        "routed_bram_limit": "design A: 1,382 BRAM tiles routed, 68.6% of the device",
        "max_beat_bits": "every built design used 512-bit activation, weight and output "
                         "beats; nothing wider has been built",
        "hbm_banks": "the HACC generator gives Bambu kernels 32-bit address registers, "
                     "so only 8 HBM banks are reachable (engineering log, Rule 58)",
        "txn_latency": "design D on hacc-u55c-01: 28,224 single-beat reads per master "
                       "took 672 ns each at 65 MHz = 43.7 kernel cycles",
        "utilisation_target": "the whole-device rule (2026-11-13): the budget is the "
                              "whole device x 0.95 of LUT, DSP and BRAM (1,238,496 LUT, 8,572 "
                              "DSP, 1,915 BRAM); routability above the largest routed design "
                              "is evidence the targets tag, not a limit",
        "efficiency_resources": "our decision (2026-11-14): E = MAC/s / A, A = the "
                                "largest of (design - shell) / device over LUT, DSP and BRAM",
        "fixed_limits.bundles": "32 AXI bundles: the U55C's HBM has 32 pseudo-channels, one "
                                "bundle each; the most any built design used is 10 (rso, s2n1)",
    },
    utilisation_target=0.95,
    fixed_limits={"bundles": 32},
)

BOARDS = {b.name: b for b in (ALVEO_U55C,)}


def get_board(name: str) -> Board:
    """The board called ``name``; raises ``KeyError`` naming the known boards."""
    try:
        return BOARDS[name]
    except KeyError:
        raise KeyError(f"unknown board {name!r}; known boards: {sorted(BOARDS)}") from None
