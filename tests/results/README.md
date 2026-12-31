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
| `LOADER_SINGLE`, `LOADER_START`, `LOADER_BEAT`, `LOADER_STEP` | the flow's feeder alone, with aligned memories: 1 and 2 ports, requests of 1 to 32 beats, latencies of 29 and 100: every load within 60 cycles |
| `XRT_OVERHEAD_US` | five flow kernels of 2026-12-25: the time of the first start after loading, as the host sees it, minus the kernel's own time, from its control registers: 218 to 250 us |
| `WFEED_*` | the weight feeder alone: 1 to 64 beats a request, 8 to 32 beats a pass, latency 21 to 100: every run to the cycle |
| `AFEED_RATE` | 8: three kernel simulations that the feeder paces; 14 and 28: module simulations. In between: linear in 1/k |
| `AFEED_RATE_TWO_ROWS`, `AFEED_RATE_FLOW` | module simulations of passes of 50 positions |
| `BLOCK_CYCLES`, `PASS_CYCLES`, `LINK_WORD_CYCLES`, `CHAIN_*` | module simulations at 2 to 8 columns and blocks of 8 to 50; the chain's hops from the FIFOs of three kernel simulations |
| `DRAIN_ADDER_EFFICIENCY`, `DRAIN1_*`, `NARROW_*`, `LEAN_*`, `FLOW_*_CYCLES` | module simulations; the period of a narrow word with 8 inputs from two kernel simulations |
| `WRITE_BEAT`, `WRITE_ITERATION`, `WRITE_STATES` | the writer alone: 1 to 8 beats an iteration, 16 to 64 writes left unconfirmed, a memory that confirms them after 0 to 100 cycles (within 3%); two whole flow kernels at latencies of 0 to 100 (within 2.6%) |
| `WRITE_LATENCY_NS` | the kernel's own time of L64flow, whose outputs are written after the last pass with 16 writes unconfirmed. The other four flow kernels don't depend on it. With 32 it no longer matters |

**Resources** (`cost.py`)

| number | from |
|---|---|
| `OPERATORS`, `LUT_ADDER_LUT` | OOC of one unit |
| `GRP_*` | in-kernel at 16 positions a block and 8 columns; the slope with the block, and what each rewrite saves, from OOC pairs (the zero reset's also in-kernel) |
| `CHAIN_COL_*`, `DRAIN1_LUT` | OOC of two chained kernels' modules |
| `FLOW_*`, `PACER_*`, `DRAIN_FLOW_*` | OOC at 8 and 14 columns, 4 and 8 inputs, passes of 25 pairs. What a longer pass adds: the drain at 392 and 1,568 pairs. The pacer: OOC synthesis at 13 columns and 1,568 pairs (712 LUT, 1,211 registers) and at 14 and 25 (722, 1,228) |
| `DRAIN_STREAM_LUT`, `DRAIN_DUMP_LUT`, `DRAIN_LEAN_LUT` | in-kernel at three designs' shapes, OOC at the others; the lean one from OOC at five shapes |
| `AFEED_*`, `*_BRAM` | in-kernel, with two memory ports and with one (three kernels of 2026-12-24); that a port of a request of one beat takes the rest of the same LUTs is an inference |
| `FEEDER_*`, `PARITY_*`, `word_bram` | OOC of the flow's feeder with aligned memories: both forms, 1 and 2 ports, requests of 1 to 32 beats, 648 to 3,364 pixels. Block RAM exact, registers within 5%, LUTs within 9% (parity with requests of 1 or 2 beats: up to 1,050 too many) |
| `FEEDER_OUTPUT_*` | the feeder of L512's design with 1, 2 and 4 outputs (one for each set of groups), each routed alone: +10 LUTs and +5 registers an output |
| `PARITY_FANOUT_LUT` | the same for the feeders of L64's and L128's designs (parity): 4 outputs take 1,047 and 1,046 LUTs more than 1, 2 outputs 10. 3 outputs, not synthesised: as 4 |
| `flow.slow_levels()` | ten drains of 2 to 36 inputs compiled by Bambu, the adders that `pipeline_units.py` gives registers inside; a kernel of 6 groups simulated |
| `WORD_BITS`, `HELD_PAIRS_FF` | counted in the C of a feeder whose words are N pairs (what is repeated bit by bit), then OOC of four at one port and requests of 32 beats, both forms, N = 2 and 4: LUTs within 1.8%, registers within 0.7%, block RAM exact |
| `TURN_LUT` | multiplexers of a bit: a choice of 2 takes half a LUT, of 4 one, of 8 one and a half. Of 3: L64's feeder with four pairs a word, routed alone, with a gap after each row 10,864 LUTs against 17,067 without: 0.75 of a LUT a bit |
| `FLOW_CHANNEL_*`, `FLOW_PAIR_FF` | one group of 16 columns with 5-cycle units as 16 x 1, 8 x 2 and 4 x 4 (channels x pairs of positions), synthesised and routed alone. Registers: counted in Bambu's Verilog, and the measured differences to 10 registers, the multipliers' operands apart. LUTs: 200 a channel is measured; the weights' registers choose by enable and reset |
| `SLOW_UNIT` | the LUTs of each Xilinx core after its synthesis, against the core of one cycle. Whole kernels of 3-cycle (4 groups x 10 columns) and 5-cycle units (2 x 32) after synthesis: -0.4% and -1.1% |
| `WFEED_*` | OOC at 1 to 8 outputs and 1 to 32 beats a request, times in-kernel / OOC of five feeders (0.84). 64 beats: the same line, not synthesised |
| `FIFO_*`, `MERGE_*`, `WRITER_*`, `TOP_*` | in-kernel |
| `MERGE_LUT`, `MERGE_FF`, the drain's word with `drains_per_word` | the merge of 21 drains routed alone with 1, 2, 4 and 8 drains a memory word: 6,304, 3,464, 1,698 and 810 LUTs, 10,884, 10,863, 5,471 and 2,777 registers. A drain of the 512-channel design with 1 and 2: 948 and 964 LUTs, 2,003 and 1,491 registers; of the 64-channel one 2,429 and 2,441, 3,018 and 2,503. With 4 and 8 the drain's law is not checked yet |
| `PLATFORM_LUT*` | the routed device's LUT primitives and memories minus those of the kernel's synthesis: a line in the memory ports over ten builds of 6 to 18 ports, within 2.5 K LUT |
| `PAIRED_LUT` | groups of 16 x 1, 8 x 2 and 4 x 4 alone, routed against synthesised: 12.4, 13.0 and 13.2%. In twelve whole builds 10.3 to 14.1%; the same netlist asked for 125 and for 135 MHz: 13.6 and 11.1% |
| `PLATFORM_FF*` | the routed device minus the kernel's synthesis: a line in the memory ports over nine builds of 10 to 19 ports |

**Clock and routing** (`cost.py`, `floorplan.py`, `boards/alveo_u55c.py`)

| number | from |
|---|---|
| `ADDER_LOOP_NS`, `MUX_NS` | single groups and drains placed alone and asked for more than they reach: 7.51 and 7.54 ns with no level of multiplexer, 8.33 and 9.26 with one and two in the group, 8.26 and 8.30 with two in the drain. Bambu's own units: one group, 11.47 ns with two levels |
| `WHOLE_KERNEL_NS` | four of the six whole kernels that routed and missed the clock they were asked for, against their modules alone: 0.37, 0.40, 0.46 and 0.85 ns. The first is a flow kernel asked for 135 MHz (2026-12-25). Left out: g8c4free, not explained, and L512flow, a fault of our synthesis |
| `CONTROL_NS` | one placed kernel at 250 MHz (the 512-channel one of 2026-12-27, not routed): 4.26 ns from a group's state to the registers it steps, less `WHOLE_KERNEL_NS`. The same path in that group alone: 3.14 ns. One kernel only, and a crowded one |
| `USABLE` (`boards/alveo_u55c.py`) | not ours: AMD's guidelines, 70% of a region's LUTs, 50% of its registers, 80% of its DSPs and block RAM: the defaults in the code of Vivado 2024.2's `report_failfast`, and the guide of Vitis ([UG1393, "Timing Closure Considerations"](https://docs.amd.com/r/2022.2-English/ug1393-vitis-application-acceleration/Timing-Closure-Considerations)). AMD doesn't call them hard limits; FactorFlow doesn't go above them because no law says yet what the clock loses there. None of our 23 builds that routed is above them, by the present floorplan's prediction, and 4 of the 11 that failed are: they don't contradict our builds, and they don't explain most failures |
| `CLOCK_ERROR_NS` | the largest error of `WHOLE_KERNEL_NS` on those four, each left out in turn. A build that met its clock is only a bound, because the tools stop there: the law is above one of the eleven bounds, by 0.04 ns. **Not explained: g8c4free, and the two g8c8m2l2** (1.8 to 4.5 ns slower), and placement estimates of four kernels that did not route, whose synthesis had moved cells out of their modules (0.62 to 1.24 ns) |
| `REGION_WIRE` | counted in Vivado on the empty chip |
| `WIRE_PER_CELL`, `WIRE_ACROSS` | the bounding boxes of every net inside every module of seven placed kernels, against the size FactorFlow's models give the module: 4 to 7 tile-lengths a register or LUT for groups of 70 to 105 K of them, 9 to 18 for the two groups of 440 K. Each kernel left out in turn, the wire of all its modules: mean error 32%, 57% at most; the law it replaces, 20 for each register, 37% and 130% (the 512-channel kernel of 2026-12-27, whose units have many registers). `WIRE_ACROSS` rests on one kernel of that kind; a kernel of another family, with groups of 199 K, needs 9.5. Three groups of 93 to 209 K routed or placed alone need 3 to 4.5, so 1.6 times as much inside a kernel. **Not explained:** the same group took twice the wire in one region that it took in another, fuller one; the kernels that didn't route need up to 55% more than the law says |
| `WIRE_PEAK` | the densest 64 x 64 tiles against the average of their region, in the 18 regions of those designs that need over 30% of their wires: 1.39 on average, 1.16 to 1.88. The law takes the largest, because the densest spot is what stops the router. It is an average all the same: it doesn't see one module where many links meet. The 512-channel kernel of 2026-12-27 asked for 103% of the wires in 32 x 32 tiles at its merge, where its region needed 25% |
| `WIRE_PER_LINK_BIT`, `PLATFORM_WIRE*` | the same bounding boxes, of the links and of the shell |
| `LINK_NS` | that same kernel after placement: 6.7 and 7.1 ns from a FIFO in another region to its writer's control and back, 6.7 ns for the start and 5.8 for the reset, less `WHOLE_KERNEL_NS`. It was crowded, so this is an estimate |
| `LINK_REGISTERS`, `LINK_REGISTER_LUT` | counted: a register in every region a link passes, for any two of three regions; the count and the comparison in the FIFO |
| `floorplan_sets.py`: a feeder's data to several groups is one net | the feeder of L512's design in SLR1 and its FIFOs in SLR0, routed: 1,031 wires over the boundary with 1 output, 1,039 with 2, 1,102 with 4 |
| `SITES`, `SLL_PER_BOUNDARY`, `PLATFORM*` | the chip's data and the shell's own reports |
| `XSIM_MAC_CYCLES_PER_S` (`target.py`) | the speed of our simulations |
