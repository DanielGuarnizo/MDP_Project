"""AutoSA's accelerators: what a finished design is compared with. No other step may read this.

Each was built with AutoSA's own flow for the same card. The resources are the routed design's, the platform's part
included; bundles are its memory channels (the bitstream's connectivity); wires is the share of its wires that the
boundary between two regions crossed most has in use (the routed report of the regions). Its host program and bitstream
are in machine.json's "autosa" folder, in the design's own folder. A layer without an entry has no baseline."""

DESIGNS = {
    (64, 64, 56, 56, 3, 3): {"folder": "L64", "array": "16 x 7 PEs of SIMD 8", "clock_mhz": 105,
                             "lut": 528_024, "ff": 939_379, "bram": 822.5, "dsp": 4_486, "bundles": 3,
                             "wires": {"boundary wires": 0.3717}},
    (128, 128, 28, 28, 3, 3): {"folder": "L128", "array": "16 x 7 PEs of SIMD 8", "clock_mhz": 100,
                               "lut": 526_922, "ff": 937_056, "bram": 840, "dsp": 4_484, "bundles": 3,
                               "wires": {"boundary wires": 0.4013}},
    (512, 512, 7, 7, 3, 3): {"folder": "L512", "array": "16 x 7 PEs of SIMD 8", "clock_mhz": 100,
                             "lut": 643_630, "ff": 743_415, "bram": 840, "dsp": 2_692, "bundles": 3,
                             "wires": {"boundary wires": 0.3862}},
}


def design_for(layer):
    """AutoSA's design for this layer {M, C, P, Q, R, S}, or None."""
    return DESIGNS.get(tuple(layer[d] for d in ("M", "C", "P", "Q", "R", "S")))
