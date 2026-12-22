"""Measured baselines stage 1 reports its prediction against.

AutoSA's accelerator for the same layer, run on the same card in the same session as
the design flow's bitstreams (polar/cert_rs.sh, hacc-u55c-03, card c4:00.1,
2026-11-06 10:10, 5 interleaved runs each, every output exact). The paper's three
layers are named by the ResNet-18 residual stage they come from.

A baseline is looked up by the workload tuple (M, C, P, Q, R, S); a layer with no
measured baseline reports none rather than an estimate.
"""
from __future__ import annotations

AUTOSA = {
    (64, 64, 56, 56, 3, 3): {
        "name": "AutoSA-stage1", "array": "16 x 7 PEs x SIMD 8",
        "time_ms": 5.8742, "clock_mhz": 105,
        "lut": 528_024, "dsp": 4_486, "bram": 822.5,
        "source": "/scratch/dguarnizo/autosa_C_half64 (built 2026-10-17); "
                  "cert_rs_1106_1010/asa_c64_*.txt; routed full_util_routed.rpt",
    },
    (128, 128, 28, 28, 3, 3): {
        "name": "AutoSA-stage2", "array": "16 x 7 PEs x SIMD 8",
        "time_ms": 3.1750, "clock_mhz": 100,
        "lut": 526_922, "dsp": 4_484, "bram": 840,
        "source": "/scratch/dguarnizo/autosa_D_c128 (built 2026-11-06); "
                  "cert_rs_1106_1010/asa_c128_*.txt; routed full_util_routed.rpt",
    },
    (512, 512, 7, 7, 3, 3): {
        "name": "AutoSA-stage4", "array": "16 x 7 PEs x SIMD 8",
        "time_ms": 1.7267, "clock_mhz": 100,
        "lut": 643_630, "dsp": 2_692, "bram": 840,
        "source": "/scratch/dguarnizo/autosa_E_c512 (built 2026-11-06); "
                  "cert_rs_1106_1010/asa_c512_*.txt; routed full_util_routed.rpt",
    },
}

# The paper's layers by ResNet-18 residual stage (all 115,605,504 MACs).
LAYERS = {
    "stage1": {"M": 64, "C": 64, "P": 56, "Q": 56, "R": 3, "S": 3},
    "stage2": {"M": 128, "C": 128, "P": 28, "Q": 28, "R": 3, "S": 3},
    "stage4": {"M": 512, "C": 512, "P": 7, "Q": 7, "R": 3, "S": 3},
}


def autosa_for(workload: dict):
    """AutoSA's measured result for this layer, or None."""
    key = tuple(workload[d] for d in ("M", "C", "P", "Q", "R", "S"))
    return AUTOSA.get(key)
