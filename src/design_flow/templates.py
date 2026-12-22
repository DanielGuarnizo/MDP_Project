"""Hardware templates: the generators the design flow builds, described for FactorFlow.

A TEMPLATE is one hardware generator seen from FactorFlow's side. For a
workload, a precision and a board it answers three questions:

    legal_configs()   which array configurations the generator can emit,
                      and why every other one is excluded
    resources()       what one configuration costs on the board
    build_arch()      the FactorFlow architecture that models it

Stage 1 hands every legal configuration to FactorFlow as an architecture space
(`candidate()`), together with the board's budget; FactorFlow drops what does
not fit, maps the rest and keeps the fastest.

Only `build_arch` needs FactorFlow's classes, and it runs inside FactorFlow's
own process (the architecture-space file imports this module), so the stage-1
code that enumerates and prices configurations never imports FactorFlow.

Every constant below is a measurement on the Alveo U55C and names the design it
came from. A configuration priced outside what was measured is flagged in the
result (`Config.extrapolations`), never silently trusted.

The one template today is `DataflowBambu`: the generated-C dataflow design that
Bambu turns into Verilog (the generator scripts gen_full.py / gen_stage.py, and
gen_full_int8.py for int8). Its structure, which is what the FactorFlow
architecture has to describe:

    afeed   `masters` AXI masters stream the host-expanded activations, one
            position per beat (fp32) or several packed per beat (int8), and
            broadcast every beat to all compute stages
    wfeed   one AXI master streams each pass's weights, one beat per column
    kern    rows x cols multiply-accumulate units; a column reduces its `rows`
            products with an adder tree, so a pass computes, for every output
            position, one partial sum per column
    drain   one per column: accumulates the partial sums of all passes of an
            output-channel group in BRAM (acc[n_pos]), then writes them out
    writer  one AXI master writes the finished outputs

So a mapping is: output-channel groups outermost and reduction chunks inside
them (DRAM), every output position of the layer inside a pass (the drain's
BRAM), output channels across the columns and the flattened (C,R,S) reduction
across the rows.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from design_flow.boards import Board

# The conv dimensions as FactorFlow names them; N is the batch.
CONV_DIMS = ("M", "C", "P", "Q", "R", "S")


def _pow2_divisors(n: int, limit: int) -> list:
    """Powers of two that divide n, up to limit."""
    out, d = [], 1
    while d <= limit and n % d == 0:
        out.append(d)
        d *= 2
    return out


def _divisors(n: int) -> list:
    return [d for d in range(1, n + 1) if n % d == 0]


def _is_axi_width(bits: int) -> bool:
    """AXI4 data widths are powers of two from 8 to 1024 bits."""
    return 8 <= bits <= 1024 and bits & (bits - 1) == 0


@dataclass(frozen=True)
class Variant:
    """The generator for one precision, and its measured costs."""
    precision: str
    generator: str
    operand_bits: int
    # Width of the drain's partial sums (int8 accumulates in int32).
    acc_bits: int
    # True: the activation beat packs several output positions, so it is always
    # a full bus beat. False: one position per beat, `rows` operands wide.
    packs_positions: bool
    lut_per_mac: float
    dsp_per_mac: float
    # Compute stage, cosim: a pass costs cycles_per_pass + cycles_per_position * n_pos.
    cycles_per_position: float
    cycles_per_pass: float
    # Activation feeder, cosim, 8 masters: cycles per beat, by cache line (1 = no cache).
    feeder_cycles_per_beat: dict
    # LUT the caches add above the uncached design, by line, at 512-bit beats.
    cache_lut: dict
    # BRAM the caches add: per (activation master x line beat), and the fixed
    # cost of the weight and writer caches.
    cache_bram_per_slot: float
    cache_bram_fixed: float
    # Weight feeder, cosim: cycles per weight beat (one column's `rows` weights),
    # uncached / cached; and the cache line it was built with when cached.
    wfeed_cycles_per_beat: dict
    weight_cache_line: int
    # Writer, cosim: cycles per output beat, uncached / cached. F159 measured the
    # cost per BEAT to be the same at 128 and 512 bits, so words per cycle scale
    # with the words packed per beat.
    writer_cycles_per_beat: dict
    # Configurations the costs above were measured at.
    measured_at: dict
    provisional: bool
    provenance: dict


FP32 = Variant(
    precision="fp32",
    generator="gen_full.py + gen_stage.py (generated C, one position per activation beat)",
    operand_bits=32,
    acc_bits=32,
    packs_positions=False,
    lut_per_mac=533_677 / 512,
    dsp_per_mac=4.0,
    cycles_per_position=1.4375,
    cycles_per_pass=650 / 72,
    feeder_cycles_per_beat={1: 1.5, 8: 349_274 / 225_792, 16: 343_982 / 225_792},
    cache_lut={1: 0, 8: 10_544, 16: 29_784},
    cache_bram_per_slot=8.0,
    cache_bram_fixed=32.0,
    wfeed_cycles_per_beat={False: 7_058 / 2_304, True: 7_166 / 2_304},
    weight_cache_line=4,
    writer_cycles_per_beat={False: 38_418 / 12_544, True: 25_878 / 12_544},
    measured_at={"rows": 16, "cols": 32, "masters": 8, "wpack": 16, "owpack": 16,
                 "lines": (1, 8, 16), "column_beat_bits": (128, 512)},
    provisional=False,
    provenance={
        "lut_per_mac": "design D (uncached, 16x32 = 512 MACs): 641,566 placed CLB LUTs "
                       "minus the 107,889 of the shell, over 512 MACs; lumps the "
                       "feeders, drains and writer into the per-MAC figure",
        "dsp_per_mac": "designs D, B, A: 2,052 DSPs, 4 of them the shell's, for 512 MACs",
        "cycles_per_position": "compute stage cosim (8 columns x 16 rows, 72 passes, "
                               "--clock-period 8.0): 7,274 cycles at 64 positions and "
                               "13,898 at 128, both PASS; slope 6,624 / (64 x 72)",
        "cycles_per_pass": "the same two runs: intercept 650 cycles over 72 passes",
        "feeder_cycles_per_beat": "afeed cosim, 8 masters, 225,792 beats: uncached "
                                  "1 + 4/masters (F90, exact at 4 masters), line 8 "
                                  "349,274 cycles, line 16 343,982 cycles",
        "cache_lut": "placed/routed LUT above design D: B (line 8) 652,110, A (line 16) "
                     "671,350",
        "cache_bram": "B: 870 BRAM = 198 shell + 128 drains + 8 x 8 x 8.0 + 32; "
                      "A: 1,382 = 198 + 128 + 8 x 16 x 8.0 + 32 (the line-16 feeder "
                      "alone synthesised to 1,024 tiles out of context)",
        "wfeed_cycles_per_beat": "weight feeder cosim, 2,304 beats: 7,058 cycles uncached, "
                                 "7,166 with a 64-beat cache (designs B and A use a "
                                 "4-beat one, not cosimulated alone)",
        "writer_cycles_per_beat": "tree writer cosim, 12,544 beats of 512 bits: 38,418 "
                                  "cycles uncached, 25,878 with a write-through 4-beat "
                                  "cache; 128-bit beats cost the same per beat (F159)",
    },
)

INT8 = Variant(
    precision="int8",
    generator="gen_full_int8.py + gen_stage_int8.py (generated C, positions packed "
              "into 512-bit activation beats)",
    operand_bits=8,
    acc_bits=32,
    packs_positions=True,
    lut_per_mac=(386_500 - 107_889) / 512,
    dsp_per_mac=0.0,
    cycles_per_position=314_658 / 225_792,
    cycles_per_pass=0.0,
    feeder_cycles_per_beat={1: 1.5},
    cache_lut={1: 0},
    cache_bram_per_slot=0.0,
    cache_bram_fixed=0.0,
    wfeed_cycles_per_beat={False: 6_986 / 2_304},
    weight_cache_line=1,
    writer_cycles_per_beat={False: 38_418 / 12_544},
    measured_at={"rows": 16, "cols": 32, "masters": 8, "wpack": 4, "owpack": 16,
                 "lines": (1,), "column_beat_bits": (128, 512)},
    provisional=True,
    provenance={
        "lut_per_mac": "design i8c32ww8 (16x32 = 512 MACs, uncached, 8 masters): "
                       "386,500 placed CLB LUTs minus the shell's 107,889",
        "dsp_per_mac": "i8c32ww8: 4 DSPs placed, all of them the shell's",
        "cycles_per_position": "i8c32ww8 whole-design cosim with zero-latency memory: "
                               "314,658 cycles over 225,792 position-passes; the "
                               "per-pass cost is not separated from it",
        "feeder_cycles_per_beat": "the same 8-master feeder structure as fp32 (F90)",
        "wfeed_cycles_per_beat": "int8 weight feeder cosim: 6,986 cycles for 2,304 beats",
        "writer_cycles_per_beat": "512-bit output beats, uncached: 38,418 cycles for "
                                  "12,544 beats",
        "why_provisional": "one int8 configuration has been built (i8c32ww8, 5.344 ms, "
                           "byte-exact); no cached int8 feeder exists, and the compute "
                           "cost was measured on the whole design, not on the stage",
    },
)


@dataclass
class Config:
    """One buildable configuration of the template for one workload."""
    rows: int
    cols: int
    line: int                # activation cache line in beats; 1 = no cache
    masters: int             # activation AXI masters
    stages: int              # compute stages; each holds cols / stages columns
    wpack: int               # output positions per kern -> drain column beat
    owpack: int              # output positions per drain -> writer beat
    positions_per_beat: int  # output positions per activation beat
    precision: str
    extrapolations: list = field(default_factory=list)

    @property
    def macs(self) -> int:
        return self.rows * self.cols

    @property
    def beat_bits(self) -> int:
        return self.rows * self.positions_per_beat * _VARIANTS[self.precision].operand_bits

    @property
    def weight_cache_line(self) -> int:
        return _VARIANTS[self.precision].weight_cache_line if self.line > 1 else 1

    @property
    def weight_fifo_depth(self) -> int:
        """Weight FIFO depth per stage: at least one pass of its columns, so the
        weight feeder can fetch the next pass while this one computes (built: 8)."""
        return max(8, self.cols // self.stages)

    @property
    def key(self) -> str:
        return f"{self.rows}x{self.cols}/line{self.line}"

    def as_dict(self) -> dict:
        return {"rows": self.rows, "cols": self.cols, "macs": self.macs,
                "line": self.line, "masters": self.masters, "stages": self.stages,
                "wpack": self.wpack, "owpack": self.owpack,
                "positions_per_beat": self.positions_per_beat,
                "beat_bits": self.beat_bits,
                "weight_cache_line": self.weight_cache_line,
                "weight_fifo_depth": self.weight_fifo_depth,
                "precision": self.precision,
                "extrapolations": list(self.extrapolations)}


_VARIANTS = {v.precision: v for v in (FP32, INT8)}


class DataflowBambu:
    """The generated-C dataflow template that Bambu turns into Verilog."""

    name = "dataflow-bambu"
    variants = _VARIANTS
    config_class = Config
    config_fields = ("rows", "cols", "line", "masters", "stages", "wpack", "owpack",
                     "positions_per_beat", "precision")
    # Kernel clock each built variant ran at on the card (XRT 5 MHz steps): D (uncached)
    # byte-exact at 65, 70 and 75 MHz; B (line 8) at 60; A (line 16, routed 16.50 ns)
    # at 60; i8c32ww8 (int8, uncached) at 100.
    CLOCK_MHZ = {("fp32", 1): 75.0, ("fp32", 8): 60.0, ("fp32", 16): 60.0, ("int8", 1): 100.0}

    def clock_mhz(self, c) -> float:
        return self.CLOCK_MHZ[(c.precision, c.line)]

    def make_config(self, **kw):
        return Config(**kw)

    def fixed_cycles(self, c, workload: dict, board: Board) -> float:
        """Nothing: the template's latency was calibrated against wall time x clock as is."""
        return 0.0

    def check_structure(self, f: dict, c, workload: dict) -> list:
        """What the generator needs from a mapping; returns the violations."""
        crs = workload["C"] * workload["R"] * workload["S"]

        def prod(factors, dims):                 # factors of 1 are not listed
            out = 1
            for d in dims:
                out *= factors.get(d, 1)
            return out
        bad = []
        cols = f.get("SACols", {})
        if cols.get("M", 1) != c.cols or set(cols) - {"M"}:
            bad.append(f"columns must carry M = {c.cols}, got {cols}")
        rows = f.get("SARows", {})
        if prod(rows, "CRS") != c.rows or set(rows) - set("CRS"):
            bad.append(f"rows must carry {c.rows} of (C,R,S), got {rows}")
        if f.get("BRAM", {}) != {k: workload[k] for k in ("P", "Q") if workload[k] > 1}:
            bad.append(f"the drains must hold every position, got BRAM {f.get('BRAM')}")
        dram = f.get("DRAM", {})
        if dram.get("M", 1) != workload["M"] // c.cols or prod(dram, "CRS") != crs // c.rows \
                or set(dram) - set("MCRS"):
            bad.append(f"DRAM must iterate M/cols and the reduction chunks only, got {dram}")
        for name in ("InRegister", "WRegister", "OutRegister"):
            if f.get(name):
                bad.append(f"{name} must hold one value, got {f[name]}")
        return bad

    def describe(self, c, workload: dict) -> dict:
        """What stage 2 needs to generate the C."""
        crs = workload["C"] * workload["R"] * workload["S"]
        n_pos = workload["P"] * workload["Q"]
        n_mb, n_chunk = workload["M"] // c.cols, crs // c.rows
        return {"rows": c.rows, "cols": c.cols, "pes": c.macs, "n_pos": n_pos,
                "n_mb": n_mb, "n_chunk": n_chunk, "n_pass": n_mb * n_chunk,
                "interface": {"masters": c.masters, "cache_line_beats": c.line,
                              "weight_cache_line_beats": c.weight_cache_line,
                              "weight_fifo_depth": c.weight_fifo_depth,
                              "stages": c.stages, "wpack": c.wpack, "owpack": c.owpack,
                              "positions_per_beat": c.positions_per_beat,
                              "beat_bits": c.beat_bits}}

    def stream_cycles(self, c, workload: dict) -> float:
        v = self.variants[c.precision]
        d = self.describe(c, workload)
        return d["n_pass"] * (v.cycles_per_pass + v.cycles_per_position * d["n_pos"])
    # The drain holds acc[n_pos] per column; Vivado packs 32-bit words 1,024 per
    # RAMB36 (design D: 4 tiles per column at n_pos = 3,136, 128 for 32 columns).
    DRAIN_WORDS_PER_BRAM = 1024
    # Drain throughput (F59): one column beat of positions per 1.066 cycles per
    # position, read-modify-write, every column in parallel.
    DRAIN_CYCLES_PER_POSITION = 1.066
    # A blocking AXI round in cosim already costs this much of the board's
    # round trip, so the board adds `board.txn_latency - COSIM_TXN_LATENCY` per
    # round. The value reproduces design D at 65/70/75 MHz and design B on the
    # card (see tests/stage1/design_flow/test_calibration.py for the errors).
    COSIM_TXN_LATENCY = 10.7

    # ------------------------------------------------------------ legality
    def legal_configs(self, workload: dict, precision: str, board: Board):
        """Every configuration the generator can emit, and every exclusion.

        Returns (configs, excluded): `excluded` maps a reason to the shapes it
        removed, so a refusal can say exactly why nothing was left.
        """
        v = self.variants[precision]
        m, crs = workload["M"], workload["C"] * workload["R"] * workload["S"]
        n_pos = workload["P"] * workload["Q"]
        excluded = {}

        def drop(reason, what):
            excluded.setdefault(reason, []).append(what)

        # Positions per kern -> drain column beat (and per output beat): the
        # widest packed beat that divides n_pos and fits the bus. The beat must
        # be a PACKED _BitInt: a scalar `float` port failed in cosim (F93, 9/64
        # exact) while packed beats of 128 and 512 bits passed (F105, F59). F105
        # traced the failure to the scalar port, not the width, so other packed
        # widths are allowed and flagged as untested (`_extrapolations`).
        wpack = max(_pow2_divisors(n_pos, board.max_beat_bits // v.acc_bits))
        owpack = wpack

        configs = []
        for rows in _divisors(crs):
            for cols in _divisors(m):
                shape = f"{rows}x{cols}"
                if v.packs_positions:
                    if (board.max_beat_bits // v.operand_bits) % rows:
                        drop("a packed activation beat must hold a whole number of "
                             "positions", shape)
                        continue
                    ppb = board.max_beat_bits // (v.operand_bits * rows)
                    if n_pos % ppb:
                        drop("P*Q must be a multiple of the positions packed per "
                             "activation beat", shape)
                        continue
                else:
                    ppb = 1
                beat = rows * ppb * v.operand_bits
                if not _is_axi_width(beat) or beat > board.max_beat_bits:
                    drop(f"the activation beat (rows x {v.operand_bits} bits) must be a "
                         f"power-of-two AXI width of at most {board.max_beat_bits} bits",
                         shape)
                    continue
                if not _is_axi_width(rows * v.operand_bits):    # one column's weights
                    drop("the weight beat (rows x operand bits) must be a power-of-two "
                         "AXI width", shape)
                    continue
                stages = next(g for g in (4, 2, 1) if cols % g == 0)
                n_pass = (m // cols) * (crs // rows)
                beats = n_pass * n_pos // ppb
                masters = next((k for k in (board.hbm_banks, 4, 2, 1)
                                if k <= board.hbm_banks and beats % k == 0), 1)
                for line in sorted(v.feeder_cycles_per_beat):
                    if line > 1 and masters != board.hbm_banks:
                        drop(f"a cached feeder was only measured with {board.hbm_banks} "
                             f"masters", f"{shape}/line{line}")
                        continue
                    if line > 1 and beats % (masters * line):
                        drop("the activation stream must be a whole number of cache "
                             "lines per master", f"{shape}/line{line}")
                        continue
                    c = Config(rows, cols, line, masters, stages, wpack, owpack, ppb,
                               precision)
                    c.extrapolations = self._extrapolations(c, v)
                    configs.append(c)
        return configs, excluded

    @staticmethod
    def _extrapolations(c: Config, v: Variant) -> list:
        at, out = v.measured_at, []
        if (c.rows, c.cols) != (at["rows"], at["cols"]):
            out.append(f"shape {c.rows}x{c.cols}: costs measured at "
                       f"{at['rows']}x{at['cols']} only")
        if c.masters != at["masters"]:
            out.append(f"{c.masters} activation masters: measured at {at['masters']}")
        bits = c.wpack * v.acc_bits
        if bits not in at["column_beat_bits"]:
            out.append(f"{bits}-bit packed column and output beats ({c.wpack} positions): "
                       f"cosim-verified at {' and '.join(map(str, at['column_beat_bits']))} "
                       f"bits only")
        elif c.wpack != at["wpack"]:
            out.append(f"column beat of {c.wpack} positions: costs measured at "
                       f"{at['wpack']}")
        if c.cols // c.stages != at["cols"] // 4:
            out.append(f"{c.cols // c.stages} columns per compute stage: built with "
                       f"{at['cols'] // 4}")
        if v.provisional:
            out.append(f"{v.precision} costs are provisional: "
                       f"{v.provenance['why_provisional']}")
        return out

    # ------------------------------------------------------------ resources
    def resources(self, c: Config, workload: dict, board: Board) -> dict:
        """LUT, DSP and BRAM of a configuration on the whole device (shell included)."""
        v = self.variants[c.precision]
        n_pos = workload["P"] * workload["Q"]
        width = c.beat_bits / 512.0           # caches were measured at 512-bit beats
        cached = c.line > 1
        lut = board.shell["lut"] + v.lut_per_mac * c.macs + v.cache_lut[c.line] * width
        dsp = board.shell["dsp"] + v.dsp_per_mac * c.macs
        drain_bram = c.cols * math.ceil(n_pos * (v.acc_bits / 32) / self.DRAIN_WORDS_PER_BRAM)
        cache_bram = ((c.masters * c.line * v.cache_bram_per_slot * width
                       + v.cache_bram_fixed) if cached else 0.0)
        bram = board.shell["bram"] + drain_bram + cache_bram
        need = {"lut": round(lut), "dsp": round(dsp), "bram": round(bram)}
        limit = {"lut": board.routed_lut_limit, "dsp": board.device["dsp"],
                 "bram": board.routed_bram_limit}
        over = {k: f"{need[k]:,} > {limit[k]:,}" for k in need if need[k] > limit[k]}
        return {"need": need, "limit": limit, "fits": not over, "over": over,
                "drain_bram": drain_bram, "cache_bram": round(cache_bram)}

    # ------------------------------------------------------------ FactorFlow
    def budget(self, board: Board) -> dict:
        """What a configuration may use: the largest design that has routed."""
        return {"lut": board.routed_lut_limit, "dsp": board.device["dsp"],
                "bram": board.routed_bram_limit}

    @staticmethod
    def name_of(c: Config) -> str:
        """The candidate's name in FactorFlow's report: unique within a space."""
        return f"{c.precision} {c.key}"

    def candidate(self, c: Config, workload: dict, board: Board):
        """One member of the architecture space: the architecture, named, with the
        resources it needs (FactorFlow compares them with the space's budget)."""
        arch = self.build_arch(c, workload, board)
        arch.name = self.name_of(c)
        arch.resources = self.resources(c, workload, board)["need"]
        return arch

    def build_arch(self, c: Config, workload: dict, board: Board):
        """The FactorFlow architecture of one configuration.

        Levels, outermost first:
          DRAM       HBM through the feeders and the writer. Positions are never
                     tiled here: the generator streams every position in every
                     pass, which the BRAM level's P and Q pins enforce.
          BRAM       the drains' partial-sum memories, cols x n_pos words; holds
                     outputs only, and every output position of the layer.
          SACols     output channels across the columns.
          SARows     the flattened (C,R,S) reduction across the rows.
          registers  one activation, one weight and one partial sum per unit.
          Compute    one multiply-accumulate per unit per position per pass.
        """
        # FactorFlow's classes: this runs inside FactorFlow's process.
        from arch import Arch
        from computations import conv_coupling_with_stride_and_batches
        from levels import ComputeLevel, FanoutLevel, MemLevel

        v = self.variants[c.precision]
        n_pos = workload["P"] * workload["Q"]
        words_per_beat = c.rows * c.positions_per_beat
        cached = c.line > 1
        feeder_cpb = (v.feeder_cycles_per_beat[c.line] if cached
                      else 1 + 4 / c.masters)                       # F90
        drain_bw = c.cols / self.DRAIN_CYCLES_PER_POSITION
        one = {d: 1 for d in ("N",) + CONV_DIMS}

        wfeed_line = v.weight_cache_line if cached else 1
        extra = board.txn_latency - self.COSIM_TXN_LATENCY
        dram = MemLevel(
            name="DRAM",
            size=2**64 - 1,
            value_access_energy=1.0,
            # Every read goes through a channel below; this is their sum.
            read_bandwidth=words_per_beat / feeder_cpb + c.rows / v.wfeed_cycles_per_beat[cached],
            write_bandwidth=c.owpack / v.writer_cycles_per_beat[cached],
            # Output-channel groups outermost, then the reduction in the order
            # the host expands it: C, then R, then S.
            dataflow_constraints=["M", "C", "R", "S"],
            bypasses=[],
        )
        # Activations and weights arrive over separate AXI masters. Each master
        # keeps one transaction in flight, so every round also waits out the
        # board's memory latency. The compute stage waits on every activation
        # round (measured additive on designs D, B and i8c32ww8), while the
        # weight feeder fills a FIFO one pass ahead, so it binds only when
        # fetching a pass's weights takes longer than computing the pass.
        dram.read_channels = [
            {"name": "activations", "operands": ["in"],
             "bandwidth": words_per_beat / feeder_cpb,
             "words_per_txn": words_per_beat * c.line, "ports": c.masters,
             "extra_latency": extra, "stalls_consumer": True},
            {"name": "weights", "operands": ["w"],
             "bandwidth": c.rows / v.wfeed_cycles_per_beat[cached],
             "words_per_txn": c.rows * wfeed_line, "ports": 1,
             "extra_latency": extra, "stalls_consumer": False},
        ]
        levels = [
            dram,
            MemLevel(
                name="BRAM",
                size=c.cols * n_pos,
                value_access_energy=1.0,
                read_bandwidth=drain_bw,
                write_bandwidth=drain_bw,
                dataflow_constraints=["P", "Q"],
                # Every position of the layer, and nothing else. FactorFlow
                # starts with all factors at DRAM and pulls pinned ones down, so
                # pinning P and Q HERE is what keeps them out of DRAM.
                factors_constraints={"N": 1, "M": 1, "C": 1, "R": 1, "S": 1,
                                     "P": workload["P"], "Q": workload["Q"]},
                bypasses=["in", "w"],
                multiple_buffering=1,
            ),
            FanoutLevel(
                name="SACols",
                mesh=c.cols,
                dims=["M"],
                factors_constraints={"M": c.cols},
            ),
            FanoutLevel(
                name="SARows",
                mesh=c.rows,
                dims=["C", "R", "S"],
            ),
            # A unit's operands are wires into its multiplier and its product goes
            # straight into the column's adder tree, so these registers must never
            # be the binding level: per MAC each is written once and read once,
            # and two words per cycle covers that at any compute rate >= 1 cycle.
            MemLevel(name="InRegister", size=1, value_access_energy=1.0,
                     read_bandwidth=2.0, write_bandwidth=2.0,
                     factors_constraints=dict(one), bypasses=["w", "out"]),
            MemLevel(name="WRegister", size=1, value_access_energy=1.0,
                     read_bandwidth=2.0, write_bandwidth=2.0,
                     factors_constraints=dict(one), bypasses=["in", "out"]),
            MemLevel(name="OutRegister", size=1, value_access_energy=1.0,
                     read_bandwidth=2.0, write_bandwidth=2.0,
                     factors_constraints=dict(one), bypasses=["in", "w"]),
            ComputeLevel(
                name="Compute",
                mesh=1,
                compute_energy=1.0,
                # The per-pass cost spread over the pass's positions: exact,
                # because every pass of this generator covers all n_pos positions.
                cycles=v.cycles_per_position + v.cycles_per_pass / n_pos,
            ),
        ]
        # Energies are not modelled for this template (stage 1 ranks on latency).
        return Arch(levels, coupling=conv_coupling_with_stride_and_batches,
                    name=self.name_of(c))


from design_flow.template_rowsplit import RowSplitPipe  # noqa: E402

TEMPLATES = {t.name: t for t in (DataflowBambu(), RowSplitPipe())}
