# What was measured, and where FactorFlow's numbers come from

`builds.py` holds every design that was built, simulated or run, with what came out of it. FactorFlow never reads it: it decides
from the layer, the precision and the board. `tests/factorflow/test_results.py` compares its predictions with these results and
prints the errors:

```bash
python -m pytest tests/factorflow/test_results.py -s
```

After a build or a run on the card, add a row. If a prediction is wrong, find the physical cause and put that in FactorFlow's
models, for every design; never put the result itself there.

## How each number was obtained

Module simulation: Bambu's Verilog of one module in Verilator, its FIFOs always ready. Kernel simulation: a small layer, every
output compared, memory latency 21 cycles. OOC: Vivado's synthesis of one module alone, floating-point cores apart. In-kernel:
the synthesis of a whole kernel, module by module. All with Bambu 2024.10 and Vivado 2024.2.

**Cycles** (`FactorFlow/targets/rowsplit/cost.py`)

| number | from |
|---|---|
| `ROUND_LATENCY_NS` | two card runs of one session, whose feeders load the input with requests of 1 and 2 beats |
| `LOADER_ROUND` | the feeder alone, at memory latencies of 2, 20 and 40 |
| `XRT_OVERHEAD_US` | the host's time minus the kernel's own cycle counters |
| `WFEED_*` | the weight feeder alone: 1 to 64 beats a request, 8 to 32 beats a pass, latency 21 to 100: every run to the cycle |
| `AFEED_RATE` | 8: three kernel simulations that the feeder paces; 14 and 28: module simulations. In between: linear in 1/k |
| `AFEED_RATE_TWO_ROWS`, `AFEED_RATE_FLOW` | module simulations of passes of 50 positions |
| `BLOCK_CYCLES`, `PASS_CYCLES`, `LINK_WORD_CYCLES`, `CHAIN_*` | module simulations at 2 to 8 columns and blocks of 8 to 50; the chain's hops from the FIFOs of three kernel simulations |
| `DRAIN_ADDER_EFFICIENCY`, `DRAIN1_*`, `NARROW_*`, `LEAN_*`, `FLOW_*_CYCLES` | module simulations; the period of a narrow word with 8 inputs from two kernel simulations |
| `WRITE_CYCLES` | the output tail of two card runs that write after the last pass (12,544 beats). The builds that write during it agree |

**Resources** (`cost.py`)

| number | from |
|---|---|
| `OPERATORS`, `LUT_ADDER_LUT` | OOC of one unit |
| `GRP_*` | in-kernel at 16 positions a block and 8 columns; the slope with the block, and what each rewrite saves, from OOC pairs (the zero reset's also in-kernel) |
| `CHAIN_COL_*`, `DRAIN1_LUT` | OOC of two chained kernels' modules |
| `FLOW_*`, `PACER_*`, `DRAIN_FLOW_*` | OOC at 8 and 14 columns, 4 and 8 inputs, passes of 25 pairs. What a longer pass adds: the drain at 392 and 1,568 pairs. The pacer: OOC synthesis at 13 columns and 1,568 pairs (712 LUT, 1,211 registers) and at 14 and 25 (722, 1,228) |
| `DRAIN_STREAM_LUT`, `DRAIN_DUMP_LUT`, `DRAIN_LEAN_LUT` | in-kernel at three designs' shapes, OOC at the others; the lean one from OOC at five shapes |
| `AFEED_*`, `*_BRAM` | in-kernel, with two memory ports and with one (three kernels of 2026-12-24); that a port of a request of one beat takes the rest of the same LUTs is an inference |
| `WFEED_*` | OOC at 1 to 8 outputs and 1 to 32 beats a request, times in-kernel / OOC of five feeders (0.84). 64 beats: the same line, not synthesised |
| `FIFO_*`, `MERGE_*`, `WRITER_*`, `TOP_*` | in-kernel |
| `PLATFORM_LUT*`, `PLATFORM_FF*` | the routed device minus the kernel's synthesis: a line in the memory ports over nine builds of 10 to 19 ports, within 10 K LUT |

**Clock and routing** (`cost.py`, `floorplan.py`, `boards/alveo_u55c.py`)

| number | from |
|---|---|
| `ADDER_LOOP_NS`, `MUX_NS` | single groups and drains placed alone and asked for more than they reach: 7.51 and 7.54 ns with no level of multiplexer, 8.33 and 9.26 with one and two in the group, 8.26 and 8.30 with two in the drain. Bambu's own units: one group, 11.47 ns with two levels |
| `WHOLE_KERNEL_NS` | whole kernels that missed the clock they were asked for, against their modules alone |
| `CLOCK_ERROR_NS` | the largest error of the law on 10 measured periods, each left out in turn (mean 0.25 ns; a constant instead of the law: 2.18 and 3.76). A build that met its clock is only a bound: the tools stop there. **Not explained: g8c4free, and the two g8c8m2l2** (1.6 to 4.3 ns slower) |
| `REGION_WIRE` | counted in Vivado on the empty chip |
| `WIRE_PER_LUT`, `WIRE_PER_LINK_BIT`, `PLATFORM_WIRE*` | the bounding boxes of every net of nine placed or routed designs. Each left out in turn: mean error 0.03 of a region's wires, 0.14 at most. Too low where a region's LUTs are over 75% used |
| `SITES`, `SLL_PER_BOUNDARY`, `PLATFORM*` | the chip's data and the shell's own reports |
| `XSIM_MAC_CYCLES_PER_S` (`target.py`) | the speed of our simulations |
