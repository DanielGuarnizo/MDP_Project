"""The row-split pipe template: the generator family of rsp80, rsn and rsl, described for FactorFlow.

This is the design that holds the board record for the 64-channel ResNet-18 layer
(rsp80 4.402 ms, rsn 4.412 ms, both byte-identical on the U55C, 2026-11-05/06).
Its structure, which the FactorFlow architecture below has to describe:

    afeed   one per compute stage; loads the stage's channel groups of the raw
            input ONCE into an on-chip buffer (one 512-bit word = 16 channels of a
            pixel), over 2 AXI masters, then streams two positions per 1024-bit
            FIFO word for every pass
    wfeed   one AXI master; per pass, `rows` weights of every column of every stage
    grp     one per stage: `cols` x 16 multiply-accumulate units; two positions per
            inner iteration, the adder tree pipelined ACROSS iterations, output in
            blocks of W positions -> (W + 3) / W cycles per position per pass
    drain   one per column: adds the stages' partial sums and accumulates every
            (channel chunk, tap) of an output-channel group in BRAM, then dumps it
    merge, writer   cols -> 1 FIFO -> one AXI master

So a mapping is: output-channel groups outermost (DRAM); for each, every channel
chunk and every filter tap (the input buffer); for each of those, every output
position (the drains' accumulators); output channels across the columns and input
channels across stages x rows.

Every constant names its measurement. A configuration priced outside what was
measured carries the reason in `RSConfig.extrapolations`.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from design_flow.boards import Board

CONV_DIMS = ("M", "C", "P", "Q", "R", "S")


def _ceil_pow2(n: int) -> int:
    return 1 << max(0, (n - 1).bit_length())


@dataclass
class RSConfig:
    """One buildable configuration of the row-split pipe template."""
    cols: int            # output channels per pass: columns of every stage, one drain each
    stages: int          # compute stages: 16-channel groups processed side by side
    block: int           # W, output positions per block of a compute stage
    line: int            # input loader cache line, beats (1 = none)
    wline: int           # weight feeder cache line, beats (1 = none)
    precision: str
    extrapolations: list = field(default_factory=list)

    ROWS = 16            # channels per stage: one 512-bit activation word of fp32

    @property
    def rows(self) -> int:
        return self.ROWS

    @property
    def macs(self) -> int:
        return self.cols * self.stages * self.ROWS

    @property
    def key(self) -> str:
        return f"{self.cols}c{self.stages}s/W{self.block}/line{self.line}/wline{self.wline}"

    def as_dict(self) -> dict:
        return {"cols": self.cols, "stages": self.stages, "rows": self.ROWS,
                "macs": self.macs, "block": self.block, "line": self.line,
                "wline": self.wline, "precision": self.precision,
                "extrapolations": list(self.extrapolations)}


class RowSplitPipe:
    """rsp80 / rsn / rsl, parameterised by the workload."""

    name = "row-split-pipe"
    config_class = RSConfig
    variants = {"fp32": "gen_afeed_wide.py + gen_stage_pipe.py + gen_drain4.py "
                        "(+ wfeed.c, merge.c, writer.c), generated C through Bambu"}
    config_fields = ("cols", "stages", "block", "line", "wline", "precision")

    # ---------------------------------------------------------------- measurements
    # Kernel clock the card runs this family at: rsp80 routed 12.169 ns (82.2 MHz), rsn
    # 12.235 ns (81.7 MHz); XRT sets clocks in 5 MHz steps, so both run at 80 MHz.
    # Every one of rsn's 100 worst routed paths is grp FSM state -> operand select
    # (fanout 1,071) -> latency-0 fp32 multiply -> register, so the clock belongs to
    # the compute stage, not to the configuration's size.
    CLOCK_MHZ = 80.0
    # ...but rsl (the same family + line-2 caches) routed at 13.468 ns: 70 MHz on the card.
    # One extra BRAM-heavy cache moved a drain's adder path from ~12.2 to 13.5 ns.
    CLOCK_MHZ_SEEN = (70.0, 80.0)
    # Host-measured kernel time includes XRT's launch and completion: ~101 us
    # (BOTTLENECK_LOG #148).
    XRT_OVERHEAD_US = 101.0
    # Compute stage, cosim: (W + 3) / W cycles per position per pass, W = 8 -> 1.375 and
    # W = 16 -> 1.1875 (engineering log F228/F229; gen_stage_pipe --u2).
    MEASURED_BLOCKS = (8, 16)
    # Per pass the stage reads its weights (cols beats per stage); estimated at 2 states
    # a beat. Folded together with TAIL_CYCLES into the one constant fitted on rsp80.
    PER_PASS_CYCLES = 16.0
    # Input loader, cosim (afeed_wide p2k14 / l2, full raw size, --mem-delay-read L =
    # 2, 20, 40, all exact): per round of one beat per master, L + 2 cycles uncached;
    # per 2-beat burst, L + 9.01 with the line-2 cache (fits exact on both).
    # On the card L = txn_latency - 2: the 2 cycles cosim's memory model charges are
    # part of the 43.7 the card was measured at.
    # Line 4 (2026-11-06, same cosims, L = 2 and 40, exact): 421 bursts x (L + 17.0).
    LOADER_ROUND_OVER_L = {1: 2.0, 2: 9.01, 4: 17.0}
    # The card's memory round, FITTED on two board points (2026-11-06, same session):
    # rsp80 352,112 cycles at 80 MHz (1,682 single-beat rounds) and rsl 335,370 at 70 MHz
    # (841 two-beat rounds). With the latency fixed in ns: 263.5 ns per round (21.1 cycles
    # at 80 MHz) and TAIL_CYCLES_PER_OUTPUT_BEAT below; with it fixed in cycles: 23.7 and
    # 2.51. The old single-point assumption (L = txn_latency - 2 = 41.7, tail 1,297) put the
    # whole overhead on the loader and predicted rsl 4.7% too fast (F241).
    ROUND_LATENCY_NS = 263.5
    # Weight feeder: a round of `wline` beats = one round trip + 2.00 (wline 1) / 3.61 (wline
    # 4) cycles a beat, from this wfeed's composed fixture relative to the loader's rounds
    # (Bambu 2026.11, R1 4g8c, /scratch/dguarnizo/polar_c/wl/r1lw{1,4}; targets/rowsplit.py
    # has the derivation). Was 3.06 / 3.11 (the dataflow template's wfeed cosim, B/A).
    WFEED_BEAT_CYCLES = {1: 2.00, 4: 3.61}
    # The fitted fixed overhead: 35,929 cycles on the stage1 layer, modelled as a cost per
    # output beat (the drains' dump through merge and writer, 12,544 beats). HYPOTHESIS:
    # both fit points are the same layer, so "per output beat" and "constant" are not yet
    # separated; s2rs (6,272 output beats) is the run that separates them.
    TAIL_CYCLES_PER_OUTPUT_BEAT = 35_929 / 12_544
    # Drain: one 8-position accumulator word read and written per 8 positions per
    # column; it keeps up with the stage (rsp80's cycles are explained without it).
    DRAIN_WORDS_PER_CYCLE_PER_COL = 2.0

    # Resources, per module, in-kernel synthesis of rsp80 (rsp80_anal/hier_rsp80.rpt)
    # and rsn (kernel 366,399): LUT, DSP, BRAM.
    GRP_LUT_PER_COL = 65_430 / 8          # grp0..3: 65,430-65,579 LUT for 8 columns, W = 16
    # The grp grows with W (delay line and output slots): OOC 57,733 at W = 16 and 73,072 at
    # W = 56 (s2gen stage2 layer, 2026-11-06) -> +0.664% per position of W, linear.
    GRP_LUT_W_SLOPE = (73_072 / 57_733 - 1) / 40
    GRP_DSP_PER_COL = 496 / 8
    DRAIN_DSP, DRAIN_BRAM = 16, 16
    # Drain LUT grows with the block W (its input beat is 32 x W bits): OOC synthesis of the
    # generated drain, W = 16: 6,995 (in-kernel 6,826-7,047); W = 56: 18,684
    # (s2gen/stage2_8c4s_W56_line2_wline4/v_drain, 2026-11-06). Linear between the two.
    DRAIN_LUT_W = {16: 6_995, 56: 18_684}
    # line 2: OOC of the full-size cached afeed (stage1 layer 8,039; stage2 layer 8,107);
    # line 4: OOC on the stage2 layer 8,638 = +531 over its line 2 (2026-11-06)
    AFEED_LUT = {1: 6_378, 2: 8_039, 4: 8_039 + 531}
    AFEED_CACHE_BRAM = {1: 0, 2: 32, 4: 64}   # 8 RAMB36 per (cache x word slot), 2 caches (F218a)
    MERGE_LUT, WFEED_LUT, WRITER_LUT = 1_945, 1_821, 890
    WFEED_CACHE_LUT, WFEED_CACHE_BRAM = 1_675 // 2, 8   # assumed: half an afeed's 2-master cache
    FIFO_LUT_512, FIFO_LUT_1024 = 316, 608               # dataflow_fifo after fifo_nozero.py
    FIFO_LUTRAM_PER_BIT = 296 / 512                       # 32-deep LUTRAM, any width
    TOP_LUT = 356
    # Routed whole device minus kernel synthesis minus the shell: rsp80 35,675, rsn
    # 37,339 (the platform's own ULP logic plus implementation replication).
    INFRA_LUT = 37_339
    MAX_STAGES = 4        # 2 masters per afeed + wfeed + writer <= the 10 bundles built

    provenance = {
        "clock": "rsp80 12.169 ns, rsn 12.235 ns routed; both run at 80 MHz (5 MHz steps)",
        "cycles_per_position": "(W+3)/W: cosim W=8 1.375, W=16 1.1875 (F228, F229)",
        "loader": "afeed_wide cosims at mem delay 2/20/40 (F235): 1,682 x (L+2) uncached, "
                  "841 x L + 7,578 with line 2",
        "tail_fit": "rsp80 352,112 cycles at 80 MHz and rsl 335,370 at 70 MHz, same session "
                    "(cert_rs_1106_1810): round latency 263.5 ns, tail 2.864 cycles/output beat",
        "resources": "rsp80/rsn in-kernel synthesis per module; afeed line 2 OOC; "
                     "routed rsn 511,627 = kernel 366,399 + shell 107,889 + 37,339",
        "held_out": "rsl was predicted at 4.016 ms (80 MHz) before its run; it ran at 70 MHz "
                    "(routed 13.468 ns) in 4.791 ms, the old model's 4.576 ms there: +4.7%. "
                    "It is now a fit point; the next held-out run is s2rs (stage2 layer)",
    }

    def clock_mhz(self, c=None) -> float:
        return self.CLOCK_MHZ

    def make_config(self, **kw) -> RSConfig:
        return RSConfig(**kw)

    # ------------------------------------------------------------ legality
    def legal_configs(self, workload: dict, precision: str, board: Board):
        excluded = {}

        def drop(reason, what):
            excluded.setdefault(reason, []).append(what)

        if precision not in self.variants:
            return [], {f"precision {precision} has no row-split generator": ["all"]}
        m, ch = workload["M"], workload["C"]
        n_pos = workload["P"] * workload["Q"]
        blocks = [w for w in range(8, 65, 8) if n_pos % w == 0]
        if not blocks:
            drop(f"P*Q = {n_pos} has no output block the compute stage builds (a multiple "
                 f"of 8 positions, 8..64, dividing P*Q)", "all")
            return [], excluded
        configs = []
        for cols in (4, 8, 16):
            if m % cols:
                drop("cols must divide M", f"{cols} cols")
                continue
            for stages in (1, 2, 4):
                if ch % (stages * RSConfig.ROWS):
                    drop("stages x 16 must divide C", f"{cols}c{stages}s")
                    continue
                if stages > self.MAX_STAGES:
                    continue
                for w in blocks:
                    for line in (1, 2, 4):
                        for wline in (1, 4):
                            c = RSConfig(cols, stages, w, line, wline, precision)
                            c.extrapolations = self._extrapolations(c)
                            configs.append(c)
        return configs, excluded

    def _extrapolations(self, c: RSConfig) -> list:
        out = []
        if c.cols != 8:
            out.append(f"{c.cols} columns per stage: built with 8 (LUT/DSP scaled linearly)")
        if c.stages != 4:
            out.append(f"{c.stages} stages: built with 4")
        if c.block not in self.MEASURED_BLOCKS:
            out.append(f"block W={c.block}: cycles (W+3)/W and area measured at W=8, 16 only")
        if c.line == 2:
            out.append("line-2 loader: cosim-measured; its board run (rsl) is the held-out check")
        if c.line == 4:
            out.append("line-4 loader: cosim and OOC measured (L+17.0 a burst, +531 LUT); never built")
        if c.wline > 1:
            out.append(f"weight cache line {c.wline}: built only in the dataflow designs B and A")
        return out

    # ------------------------------------------------------------ resources
    def _afeed_buffer_bram(self, c: RSConfig, workload: dict) -> int:
        h, w = workload["P"] + workload["R"] - 1, workload["Q"] + workload["S"] - 1
        words = (workload["C"] // (c.stages * RSConfig.ROWS)) * h * w   # 512-bit words
        return 8 * max(1, _ceil_pow2(words) // 512)     # rsp80: 3,364 -> 4,096 deep -> 64

    def drain_lut(self, block: int) -> float:
        (w0, l0), (w1, l1) = sorted(self.DRAIN_LUT_W.items())
        return l0 + (l1 - l0) * (block - w0) / (w1 - w0)

    def resources(self, c: RSConfig, workload: dict, board: Board) -> dict:
        n_fifo512 = c.stages + c.cols + 1          # wfeed->grp, drain->merge, merge->writer
        # grp -> drain FIFOs carry one W-position block: 32 x W bits (512 at W = 16)
        fifo_grp_drain = (self.FIFO_LUT_512 - 296) + self.FIFO_LUTRAM_PER_BIT * 32 * c.block
        lut = (board.shell["lut"] + self.INFRA_LUT + self.TOP_LUT
               + c.stages * (self.GRP_LUT_PER_COL * c.cols
                             * (1 + self.GRP_LUT_W_SLOPE * (c.block - 16))
                             + self.AFEED_LUT[c.line])
               + c.cols * self.drain_lut(c.block) + self.MERGE_LUT + self.WRITER_LUT
               + self.WFEED_LUT + (self.WFEED_CACHE_LUT if c.wline > 1 else 0)
               + c.stages * self.FIFO_LUT_1024 + n_fifo512 * self.FIFO_LUT_512
               + c.stages * c.cols * fifo_grp_drain)
        dsp = board.shell["dsp"] + c.stages * c.cols * self.GRP_DSP_PER_COL + c.cols * self.DRAIN_DSP
        afeed_bram = c.stages * (self._afeed_buffer_bram(c, workload) + self.AFEED_CACHE_BRAM[c.line])
        bram = (board.shell["bram"] + afeed_bram + c.cols * self.DRAIN_BRAM
                + (self.WFEED_CACHE_BRAM * c.wline if c.wline > 1 else 0))
        need = {"lut": round(lut), "dsp": round(dsp), "bram": round(bram)}
        limit = self.budget(board)
        over = {k: f"{need[k]:,} > {limit[k]:,}" for k in need if need[k] > limit[k]}
        return {"need": need, "limit": limit, "fits": not over, "over": over}

    def budget(self, board: Board) -> dict:
        return {"lut": board.routed_lut_limit, "dsp": board.device["dsp"],
                "bram": board.routed_bram_limit}

    # ------------------------------------------------------------ cycles outside FactorFlow
    def fixed_cycles(self, c: RSConfig, workload: dict, board: Board) -> float:
        """Cycles the card adds that no level of the architecture carries: the drain /
        merge / writer tail after the last pass, and XRT's launch and completion."""
        out_beats = workload["M"] * workload["P"] * workload["Q"] / 16
        return (self.TAIL_CYCLES_PER_OUTPUT_BEAT * out_beats
                + self.XRT_OVERHEAD_US * self.clock_mhz(c))

    # ------------------------------------------------------------ FactorFlow
    @staticmethod
    def name_of(c: RSConfig) -> str:
        return f"{c.precision} rowsplit {c.key}"

    def candidate(self, c: RSConfig, workload: dict, board: Board):
        arch = self.build_arch(c, workload, board)
        arch.name = self.name_of(c)
        arch.resources = self.resources(c, workload, board)["need"]
        return arch

    def build_arch(self, c: RSConfig, workload: dict, board: Board):
        """The FactorFlow architecture of one configuration.

        Levels, outermost first:
          DRAM     HBM. Output-channel groups (M / cols) are its only loop. Two read
                   channels: the input loaders (once, before the stream: every round
                   ADDS, stalls_consumer) and the weight feeder (prefetches a pass ahead).
          ABuf     the afeeds' on-chip input buffers: the whole input, read from DRAM
                   once. Loops: channel chunks C / (stages x 16), then the R x S taps.
          Acc      the drains' accumulators: cols x P x Q partial sums; loops P, Q
                   (every position of the layer is streamed inside a pass).
          SACols   output channels across the columns (M: cols).
          SARows   input channels across stages x 16 rows (C).
          regs     one activation, one weight, one partial sum per unit.
          Compute  (W + 3) / W cycles per position per pass, plus the per-pass weight
                   load spread over the pass's positions.
        """
        from arch import Arch
        from computations import conv_coupling_with_stride_and_batches
        from levels import ComputeLevel, FanoutLevel, MemLevel

        n_pos = workload["P"] * workload["Q"]
        lanes = c.stages * RSConfig.ROWS
        h, w = workload["P"] + workload["R"] - 1, workload["Q"] + workload["S"] - 1
        one = {d: 1 for d in ("N",) + CONV_DIMS}
        mem_l = self.ROUND_LATENCY_NS * 1e-3 * self.clock_mhz(c)
        loader_round = mem_l + self.LOADER_ROUND_OVER_L[c.line]
        wbeat = self.WFEED_BEAT_CYCLES[c.wline]
        w_round = mem_l + wbeat * c.wline          # one blocking round of `wline` beats

        dram = MemLevel(
            name="DRAM", size=2**64 - 1, value_access_energy=1.0,
            read_bandwidth=1e9, write_bandwidth=1e9,
            dataflow_constraints=["M"],
            factors_constraints={"C": 1, "R": 1, "S": 1, "P": 1, "Q": 1},
            bypasses=[],
        )
        dram.read_channels = [
            # The whole input is loaded before the first pass: its transfer is the
            # rounds themselves, so the bandwidth term is left at nothing and every
            # round's cost is `extra_latency`.
            {"name": "activations", "operands": ["in"], "bandwidth": 1e9,
             "words_per_txn": RSConfig.ROWS * c.line, "ports": 2 * c.stages,
             "extra_latency": loader_round, "stalls_consumer": True},
            {"name": "weights", "operands": ["w"],
             "bandwidth": RSConfig.ROWS / wbeat,
             "words_per_txn": RSConfig.ROWS * c.wline, "ports": 1,
             "extra_latency": w_round - wbeat * c.wline, "stalls_consumer": False},
        ]
        levels = [
            dram,
            MemLevel(
                name="ABuf", size=workload["C"] * h * w, value_access_energy=1.0,
                read_bandwidth=1e9, write_bandwidth=1e9,
                dataflow_constraints=["C", "R", "S"],
                factors_constraints={"N": 1, "M": 1, "P": 1, "Q": 1,
                                     "C": workload["C"] // lanes,
                                     "R": workload["R"], "S": workload["S"]},
                bypasses=["w", "out"], multiple_buffering=1,
            ),
            MemLevel(
                name="Acc", size=c.cols * n_pos, value_access_energy=1.0,
                read_bandwidth=c.cols * self.DRAIN_WORDS_PER_CYCLE_PER_COL,
                write_bandwidth=c.cols * self.DRAIN_WORDS_PER_CYCLE_PER_COL,
                dataflow_constraints=["P", "Q"],
                factors_constraints={"N": 1, "M": 1, "C": 1, "R": 1, "S": 1,
                                     "P": workload["P"], "Q": workload["Q"]},
                bypasses=["in", "w"], multiple_buffering=1,
            ),
            FanoutLevel(name="SACols", mesh=c.cols, dims=["M"],
                        factors_constraints={"M": c.cols}),
            FanoutLevel(name="SARows", mesh=lanes, dims=["C"],
                        factors_constraints={"C": lanes}),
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
                name="Compute", mesh=1, compute_energy=1.0,
                cycles=(c.block + 3) / c.block + self.PER_PASS_CYCLES / n_pos,
            ),
        ]
        return Arch(levels, coupling=conv_coupling_with_stride_and_batches,
                    name=self.name_of(c))

    # ------------------------------------------------------------ FactorFlow's output
    def check_structure(self, f: dict, c: RSConfig, workload: dict) -> list:
        lanes = c.stages * RSConfig.ROWS
        bad = []
        if f.get("SACols", {}) != {"M": c.cols}:
            bad.append(f"columns must carry M = {c.cols}, got {f.get('SACols')}")
        if f.get("SARows", {}) != {"C": lanes}:
            bad.append(f"stages x rows must carry C = {lanes}, got {f.get('SARows')}")
        want_dram = {"M": workload["M"] // c.cols} if workload["M"] > c.cols else {}
        if f.get("DRAM", {}) != want_dram:
            bad.append(f"DRAM must iterate the output-channel groups only, got {f.get('DRAM')}")
        want_buf = {k: v for k, v in (("C", workload["C"] // lanes), ("R", workload["R"]),
                                      ("S", workload["S"])) if v > 1}
        if f.get("ABuf", {}) != want_buf:
            bad.append(f"the input buffer must iterate channel chunks and taps, got {f.get('ABuf')}")
        want_acc = {k: workload[k] for k in ("P", "Q") if workload[k] > 1}
        if f.get("Acc", {}) != want_acc:
            bad.append(f"the drains must hold every position, got {f.get('Acc')}")
        for name in ("InRegister", "WRegister", "OutRegister"):
            if f.get(name):
                bad.append(f"{name} must hold one value, got {f[name]}")
        return bad

    def describe(self, c: RSConfig, workload: dict) -> dict:
        """What stage 2 needs to generate the C of every module."""
        lanes = c.stages * RSConfig.ROWS
        n_pos = workload["P"] * workload["Q"]
        n_mb, n_cchunk, taps = workload["M"] // c.cols, workload["C"] // lanes, \
            workload["R"] * workload["S"]
        return {
            "rows": RSConfig.ROWS, "cols": c.cols, "pes": c.macs, "n_pos": n_pos,
            "n_mb": n_mb, "n_chunk": n_cchunk * taps, "n_pass": n_mb * n_cchunk * taps,
            "interface": {"stages": c.stages, "channel_chunks": n_cchunk, "block": c.block,
                          "positions_per_word": 2, "loader_cache_line_beats": c.line,
                          "loader_masters_per_stage": 2,
                          "weight_cache_line_beats": c.wline,
                          "output_beats": workload["M"] * n_pos // 16},
        }

    def stream_cycles(self, c: RSConfig, workload: dict) -> float:
        n_pos = workload["P"] * workload["Q"]
        d = self.describe(c, workload)
        return d["n_pass"] * (n_pos * (c.block + 3) / c.block + self.PER_PASS_CYCLES)
