"""AutoSA's accelerators, measured: what a finished design is compared with. No other step may read this.

Each was built with AutoSA's own flow for the same card and run on it; the resources are the routed design's, the
platform's part included. A layer without an entry has no measured baseline."""

DESIGNS = {
    (64, 64, 56, 56, 3, 3): {
        "array": "16 x 7 PEs of SIMD 8", "clock_mhz": 105, "time_ms": 5.8742, "session": "2026-11-06, hacc-u55c-03",
        "lut": 528_024, "ff": 939_379, "bram": 822.5, "dsp": 4_486},
    (128, 128, 28, 28, 3, 3): {
        "array": "16 x 7 PEs of SIMD 8", "clock_mhz": 100, "time_ms": 3.1750, "session": "2026-11-06, hacc-u55c-03",
        "lut": 526_922, "ff": 937_056, "bram": 840, "dsp": 4_484},
    (512, 512, 7, 7, 3, 3): {
        "array": "16 x 7 PEs of SIMD 8", "clock_mhz": 100, "time_ms": 1.7267, "session": "2026-11-06, hacc-u55c-03",
        "lut": 643_630, "ff": 743_415, "bram": 840, "dsp": 2_692},
}


def design_for(layer):
    """AutoSA's design for this layer {M, C, P, Q, R, S}, or None."""
    return DESIGNS.get(tuple(layer[d] for d in ("M", "C", "P", "Q", "R", "S")))
