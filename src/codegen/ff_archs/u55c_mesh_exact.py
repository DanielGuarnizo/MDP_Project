"""Architecture describing what our systolic mesh ACTUALLY is.

  SACols dims=['M']        a row broadcasts its activation east, so columns can
                           differ only by weight
  SARows dims=['S','C','R'] rows reduce; a row index is a tap over the flattened
                           (C,R,S) reduction. The shipped arch omitted R here,
                           which would force R onto a temporal level the mesh
                           does not need.
  W/Out/InRegister all 1   one weight per PE per pass, no local accumulator

Every mapping FF returns here is implementable by gen_mesh/gen_feeder_struct, so
the generated hardware IS the mapping rather than merely computing the same
convolution (BOTTLENECK_LOG #56).

Only the two spatial mesh sizes differ (16 -> 14). Every bandwidth, energy and
constraint term is copied verbatim, so a mapping difference against the
routable arch is attributable to spatial width alone.

14x14 = 196 PEs is the largest square FP32 mesh src/codegen/feasibility.py
accepts on the U55C; the shipped arch_alveo_u55c_conv asks for 64x64 = 4,096,
which is 3.87x over the LUT budget (BOTTLENECK_LOG #55).
"""
# These live in OUR repo, not the FactorFlow submodule, so they are versioned
# with the feasibility gate that justifies them. FF is invoked with its own
# directory on sys.path, which this restores for a file kept outside it.
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                '..', '..', '..', 'FactorFlow'))
from computations import gemm_coupling, conv_coupling, conv_coupling_with_stride, conv_coupling_with_stride_and_batches
from levels import *
from arch import *

arch = Arch([
    MemLevel(
        name = "DRAM",
        dataflow_constraints = [],
        size = 2**64-1,
        value_access_energy = 128.0,      # HBM2e estimate (pJ)
        # UNITS: operands/clock-cycle (FactorFlow/levels.py:135-136), NOT ports.
        # The previous value of 32 was set as "32 HBM channels" -- a category
        # error: it conflated a port count with a throughput.
        #
        # Derived from the AXI interface this accelerator actually instantiates
        # (src/codegen/conv/port_spec.py: axi_bundles = 8, 512-bit cache line):
        #     read : 8 bundles x 16 floats/line / 8.5 cc per line = 15.06 op/cc
        #     write: 8 bundles x 16 floats/line /  28 cc per line =  4.57 op/cc
        # The per-line cycle costs are the real kernel's own hardware counters
        # (src/bambu_calibration.json:52-61), not the microbenchmark's 55.87 --
        # that one ran with no cache, a 32-bit master and ONE outstanding
        # transaction, so it measured a regime this kernel never enters.
        #
        # WHY THIS SLOT AND NOT rd_latency_per_float: model.py:118 computes
        # `accesses / bandwidth`, so 1/bandwidth IS cycles-per-operand -- exactly
        # what rd_busy/rd_txn measures. Putting the same measurement in
        # rd_latency_per_float as well (model.py:123-128 adds it ON TOP) would
        # charge it twice. Hence the latency terms stay 0.0 below.
        #
        # KEEP IN SYNC with port_spec.py's axi_bundles: this is a property of
        # the interface we build, so changing the bundle count changes this.
        # PROVISIONAL: the 8.5/28 figures predate the 512-bit cache; re-measure
        # with --hw-profile once a u55c kernel runs on the board.
        read_bandwidth = 15.06,
        write_bandwidth = 4.57,
        factors_constraints = {},
        bypasses = [],
        # DELIBERATELY 0.0 -- the memory cost is modelled in read/write_bandwidth
        # above, and putting it here as well would charge it TWICE.
        #
        # model.py:123-128 adds `getRead()/active_instances * rd_latency_per_float`
        # ON TOP of the already-computed bandwidth-bound latency, with no overlap
        # term. For DRAM active_instances is 1, so any nonzero value charges a
        # full round-trip serially for every single word. With the old 56.0 that
        # was 660,480 x 56 = 36,986,880 cc of the 37,024,512 cc FF reported for
        # ex12_u55c -- the latency term WAS the whole prediction.
        #
        # The measurement itself is real but belongs in bandwidth: rd_busy/rd_txn
        # counts cycles the channel is OCCUPIED, i.e. inverse throughput, which is
        # exactly 1/bandwidth. It is one quantity, not two costs.
        #
        # Corrections to what this comment used to claim: the kernel drives
        # 8 AXI bundles, not 16 (port_spec.py: axi_bundles = 8); and Bambu does
        # NOT pipeline them -- each bundle's cache read channel is a strictly
        # 1-outstanding FSM with arlen=0 (PandA-bambu NC_CACHE_IPs.xml:411-418).
        # The amortisation comes from 16 floats per cache line x 8 bundles.
        #
        # Restore a nonzero value ONLY if the access pattern becomes dependent
        # (pointer-chasing), where latency genuinely cannot overlap with itself.
        rd_latency_per_float = 0.0,
        wr_latency_per_float = 0.0
    ),
    # ---- On-chip buffer. Named BRAM after the actual U55C component. --------
    # This level was MISSING, and its absence was the root cause of the board
    # routing failures. The code generator staged whole tensors on-chip
    # (gb_weight 147 KB + gb_input 861 KB for ex12_u55c) because no level told
    # it a tile size. Post-place congestion analysis found RAMB at 100% inside
    # the kernel's own windows while the device sat 84% empty.
    #
    # Declaring it lets FactorFlow TILE into it, and therefore BOUND it.
    #
    # size (FF units: number-of-operands, levels.py:117) = 54,432 operands
    #     = 218 KB = ~18 BRAM tiles of the 2016 the device has (2%).
    #
    # NOT the device maximum, deliberately. Characterised by sweeping the
    # declared size and measuring what FF does with it (ex12_u55c, M64 P56 Q56
    # C64 R3 S3). "acc span" is the partial-sum storage FF's loop order forces,
    # i.e. the outputs live across the outermost reduction loop:
    #
    #   declared   %dev   acc span   on-chip   tiles   DRAM In_R   FF latency
    #   2,322,432  100%    200,704   214,528     186     215,296    4.392e+04
    #     435,456   19%    200,704   214,528     186     215,296    4.392e+04
    #     217,728    9%     50,176    62,848      55     215,296    4.392e+04
    #     108,864    5%     28,672    42,496      37     215,296    4.392e+04
    #      54,432    2%      7,168    20,992      18     237,568    4.392e+04  <- chosen
    #      27,216    1%      2,048     9,728       8     519,680    4.392e+04
    #      13,608    1%    200,704   213,184     185     623,616    1.318e+05  <- CLIFF
    #       3,402    0%    200,704   202,880     176   3,612,672    3.953e+05
    #
    # Two facts drive the choice. Storage falls 186 -> 8 tiles with ZERO change
    # in FF's predicted latency, so the whole upper range is capacity FF spends
    # without benefit. And below 27,216 there is a CLIFF: FF abandons buffering,
    # the accumulator blows back to 200,704, output traffic triples and latency
    # jumps 3x. 54,432 is the largest reduction that costs nothing in latency,
    # pays only 10% extra input traffic, and sits 4x above the cliff -- margin
    # matters because the mapping flips discontinuously there.
    #
    # Raise this only with evidence that the board can hold more: the design
    # that congested used 445 BRAM tiles (22%) with RAMB at 100% inside the
    # kernel's own windows.
    # bandwidth: BRAM is dual-ported; 1512 usable tiles x 2 ports = 3024 op/cc
    #     when fully banked. That is the DEVICE capability. Our Bambu flow
    #     currently gets far less (--channels-number ports, default 2) -- that
    #     gap is a toolchain limitation and is tracked outside this model.
    # bypasses: none. Unlike Eyeriss (which bypasses 'w' here), we have ~9 MB
    #     and stage all three operands.
    # value_access_energy: PLACEHOLDER, carried over from the Eyeriss 65nm SRAM
    #     figure. No Accelergy model exists for U55C BRAM, so ENERGY AND EDP
    #     FROM THIS ARCHITECTURE ARE NOT TRUSTWORTHY -- rank on latency only
    #     until this is characterised.
    MemLevel(
        name = "BRAM",
        dataflow_constraints = [],
        size = 54432,
        value_access_energy = 2.02,
        read_bandwidth = 1512,
        write_bandwidth = 1512,
        factors_constraints = {},
        bypasses = []
    ),
    # ---- PE mesh, bounded by the DSP budget --------------------------------
    # 64 x 64 = 4096 PEs. The previous 96 x 94 = 9024 took the raw DSP48E2
    # count as the PE count, but a float32 multiply consumes TWO DSP48E2 --
    # measured 2.00 exactly, 7/7 across two workloads and five channel settings
    # (kernel-scoped ulp_panda_*_utilization_synth.rpt vs RTL instance counts).
    # So the true ceiling is 9024/2 = 4512 multipliers, and the old value was
    # 2x optimistic on its own terms.
    #
    # 4096 is the largest power-of-two product under 4512. Chosen over an exact
    # 96 x 47 because FF enforces factors.fullProduct() <= mesh per level
    # (levels.py:940), and a prime mesh of 47 would reject perfectly good shapes
    # for purely arithmetic reasons (e.g. SARows S:3 x C:16 = 48 > 47).
    #
    # This is a DEVICE property. What our current Bambu + Vivado flow can
    # actually route is much smaller (96 PEs routed, 168 failed), but that is a
    # toolchain limitation and must NOT be encoded here -- FactorFlow's job is
    # to describe the hardware truthfully.
    FanoutLevel(
        name = "SACols",
        mesh = 14,
        dims = ['M'],
        # pe_to_pe: operands are forwarded PE->PE (systolic), not multicast in
        # one shot. This is what a real systolic array does, and it is the model
        # that matches a structurally-generated mesh. FF charges a pipeline
        # warmup of (mesh - 1) cycles per tile for it (model.py:133-135).
        #
        # Left False previously (the FanoutLevel default, levels.py:832), which
        # models free broadcast to all 4096 lanes. That is what the current
        # flat-unrolled codegen actually builds -- and it is why every lane must
        # be fed from a central memory, costing 640 on-chip loads per temporal
        # iteration through Bambu's 2 default ports (measured: 313 cyc/iter
        # against a 320-cycle fetch floor).
        pe_to_pe = True,
        factors_constraints = {}
    ),
    FanoutLevel(
        name = "SARows",
        mesh = 14,
        dims = ['S', 'C', 'R'],
        # pe_to_pe: operands are forwarded PE->PE (systolic), not multicast in
        # one shot. This is what a real systolic array does, and it is the model
        # that matches a structurally-generated mesh. FF charges a pipeline
        # warmup of (mesh - 1) cycles per tile for it (model.py:133-135).
        #
        # Left False previously (the FanoutLevel default, levels.py:832), which
        # models free broadcast to all 4096 lanes. That is what the current
        # flat-unrolled codegen actually builds -- and it is why every lane must
        # be fed from a central memory, costing 640 on-chip loads per temporal
        # iteration through Bambu's 2 default ports (measured: 313 cyc/iter
        # against a 320-cycle fetch floor).
        pe_to_pe = True,
        factors_constraints = {}
    ),
    MemLevel(
        name = "InRegister",
        dataflow_constraints = ['S', 'R', 'Q', 'P', 'C', 'M'],
        size = 12*2,
        value_access_energy = 0.69,
        bandwidth = 4,
        factors_constraints = {'M': 1, 'C': 1, 'P': 1, 'Q': 1, 'R': 1, 'S': 1},
        bypasses = ['w', 'out']
    ),
    MemLevel(
        name = "WRegister",
        dataflow_constraints = ['R', 'C', 'S', 'Q', 'P', 'M'],
        size = 192*2,
        value_access_energy = 1.97,
        bandwidth = 4,
        factors_constraints = {'M': 1, 'C': 1, 'P': 1, 'Q': 1, 'R': 1, 'S': 1},
        bypasses = ['in', 'out']
    ),
    MemLevel(
        name = "OutRegister",
        dataflow_constraints = ['M', 'S', 'R', 'Q', 'P', 'C'],
        size = 16*2,
        value_access_energy = 1.34,
        bandwidth = 4,
        factors_constraints = {'M': 1, 'C': 1, 'P': 1, 'Q': 1, 'R': 1, 'S': 1},
        bypasses = ['in', 'w']
    ),
    ComputeLevel(
        name = "Compute",
        mesh = 1,
        compute_energy = 0.21,
        cycles = 1,
    )], coupling=conv_coupling_with_stride_and_batches, name="Alveo U55C (conv)")


# >>> SIMBA <<<

# C -> K
# M -> M
# P -> N
# REMEMBER: number of entries, aka size, is (width*depth)/(cluster_size*datawidth)
