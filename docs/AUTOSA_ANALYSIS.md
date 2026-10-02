# AutoSA — competitive analysis for MDP_Project

> **MDP-column correction (2026-10-02).** Every "MDP (measured)" figure below describes the
> **superseded Bambu monolithic-C design** (`Datapath_i`/`Controller_i`), not the structural
> systolic accelerator that now ships. Specifically:
>
> - "zero bitstreams yet" / "in PLACEMENT" is obsolete: a 12x8 = 96-PE structural design runs
>   the ex12 workload on the U55C **bit-exact (200,704/200,704)** at **690.6 ms / 72,234,552
>   cycles @ 104.6 MHz** (`BOTTLENECK_LOG` #81).
> - "broadcast from shared BRAM, no PE->PE forwarding" is wrong for the current design: it is a
>   weight-stationary systolic mesh with PE-to-PE forwarding, and it uses **0 BRAM and 0 URAM**
>   (measured in the synthesis report).
> - the 2,100 RAMB36 / 664 BRAM_18K figures belong to the Bambu design.
> - the "4096-PE (measured)" column was a cosimulation that never synthesised, so "measured"
>   overstates it.
> - the ex12 vs ex12_u55c cycle comparison uses two **Bambu cosimulation** numbers; neither is
>   comparable to a board measurement, and that criterion has been retired (#81).
> - section 6's suggestion to move accumulators into a BRAM array points the opposite way from
>   #69, which removed the fictional BRAM level because the accelerator has no such memory.
>
> The AutoSA side of the comparison is unaffected.


**Date:** 2026-09-24
**Paper:** the AutoSA paper (Wang, Guo, Cong — *AutoSA: A Polyhedral Compiler for High-Performance
Systolic Arrays on FPGA*, FPGA'21, UCLA)
**Repo analysed:** `/home/dguarnizo/workspace/AutoSA` (git `b61a1b4`, upstream
<https://github.com/UCLA-VAST/AutoSA>, built and run for this report — see §4)

This document is self-contained. It is written so that one can act on it without
re-reading the paper or re-building AutoSA.

---

## 0. Verdict up front

AutoSA is a mature, well-engineered, *hardware-aware* systolic-array compiler. For dense
FP32/int GEMM and CONV on Xilinx FPGAs it achieves **94–99 % DSP efficiency**, i.e. it is
essentially at the arithmetic roofline. **We are not going to beat it on GOPS for dense conv by
tuning our current pipeline.** The gap is not a tuning gap, it is a structural one.

All MDP and AutoSA numbers compared in this document are **FP32**. AutoSA's headline
3.41 TOPS / 6.95 TOPS are int16 / int8 and are *not* comparable to our FP32 cycle counts — see
the precision warning in §5.

| | AutoSA | MDP_Project (measured) |
|---|---|---|
| generated architecture | ~200 small HLS functions connected **only** by `hls::stream` FIFOs, one `#pragma HLS DATAFLOW` region | **one** monolithic C function; every lane indexes shared on-chip arrays |
| PE→PE forwarding | yes (each PE writes its operands to the next PE's FIFO) | **none** — broadcast from shared BRAM |
| accumulators | **BRAM**, ~400 slots per PE, *time*-multiplexed through one pipelined adder at II=1 | **registers**, 256–4096 slots, *space*-multiplexed across 256–4096 parallel adders |
| interconnect cost | local, nearest-neighbour by construction | 1,493,843 mux signals; Bambu reports `total_area_muxes=inf` |
| sustained MACs/cycle on our conv | **896** by design (140 PEs × SIMD 8, II=1 — II=1 verified in a control, §4.5); **28** in the untuned config I actually synthesised (§4.4) | **9.02** |
| interconnect cost, measured per PE | **196 mux-LUTs** (Vitis HLS, §4.4) | 912 mux signals/lane at 256 PE; 365/lane at 4096 PE |
| bitstreams for the headline conv | published, on-board, 932.7 GFLOPS (their 64×-larger CNN) | **zero yet** — 256-PE design is in Vivado *placement* as of this writing (§8) |

The three things that make AutoSA work — FIFO dataflow instead of shared-memory broadcast,
time-multiplexed BRAM accumulators instead of parallel register accumulators, and a
*calibrated* resource/latency model driving the search — are exactly the three things our flow
does not have. §6 ranks the changes.

---

## 1. What AutoSA is

A polyhedral compiler built on **PPCG** (which is built on **isl** + **pet**), ~30 K lines of
C/C++ (`src/autosa_*.cpp` is 55,953 lines including the three backends), plus a Python
auto-tuner. It takes **plain C** annotated with `#pragma scop` / `#pragma endscop` and emits
**Xilinx HLS C++** (also Intel OpenCL, Catapult C, TAPA).

Scope and stated limitations (paper §4.1, §5.1, §9):

* Input must be a **SCoP** (static control part) — affine loop bounds/subscripts.
* **All dependences must already be uniform** (constant distance). AutoSA has *no*
  uniformization pass; the paper defers it to future work and cites [35].
* Generates **1D and 2D arrays only** (paper §5.1: "At present, AutoSA generates 1D and 2D
  systolic arrays").
* Space loops are drawn **only from the outermost permutable loop band**, and only loops whose
  flow/read dependence distance is ≤ 1 qualify (paper Algorithm 1).
* The auto-tuner is **exhaustive** over a pruned space; it needs **16 HLS synthesis runs** per
  benchmark to calibrate its resource model.
* Their own docs admit the large CNN design **fails to route** under plain Vitis and needs the
  separate **AutoBridge** floorplanner to reach 265 MHz
  (`docs/examples/cnn_large.rst:88-93`).

Where it beats prior work (paper Table 1): it is the only framework in its comparison set that
is fully automatic *and* covers array partitioning, latency hiding, SIMD vectorisation, double
buffering and data packing. MMAlpha/SuSy/T2S need a human to write the transformation; PolySA
only handles single-statement perfectly-nested loops.

---

## 2. How the flow actually works (with code references)

All paths relative to `/home/dguarnizo/workspace/AutoSA`.

```
kernel.c (#pragma scop)
   │
   ├─ pet  ──────────────► polyhedral model (iteration domain, access relations, schedule)
   │
   ├─ isl scheduler ─────► outermost permutable band              (--isl-schedule-whole-component)
   │
   ├─ LEGALITY CHECK: all deps uniform? space-loop distance ≤ 1?
   │
   ├─ COMPUTATION MANAGEMENT      src/autosa_trans.cpp:3100-3134
   │    1. space-time transform   src/autosa_trans.cpp:544  sa_space_time_transform()
   │                              (…:92 _at_dim_async, …:310 _at_dim_sync, …:527 _at_dim)
   │       → a *list* of candidate arrays, one per legal (l1,l2) space-loop pair
   │       → picked by hand (--sa-sizes space_time[N]) or src/autosa_trans.cpp:839
   │         sa_candidates_smart_pick()
   │    2. array partitioning     src/autosa_trans.cpp:1131 sa_array_partitioning_optimize()
   │    3. latency hiding         src/autosa_trans.cpp:2083 sa_latency_hiding_optimize()
   │    4. SIMD vectorisation     src/autosa_trans.cpp:2874 sa_simd_vectorization_optimize()
   │
   ├─ COMMUNICATION MANAGEMENT    src/autosa_comm.cpp
   │    I/O group construction    (read / flow / output deps → I/O direction + interior/exterior)
   │    interior-I/O elimination  src/autosa_comm.cpp:1244 autosa_interior_io_eliminate()
   │    daisy-chain clustering    src/autosa_comm.cpp:1298 io_cluster()
   │                              src/autosa_comm.cpp:4571 autosa_io_clustering()
   │    group schedule            src/autosa_comm.cpp:2014 compute_io_group_schedule()
   │    buffers / double-buffer   src/autosa_comm.cpp:2798 compute_io_group_buffer()
   │    data packing              src/autosa_comm.cpp:3186 compute_io_group_data_pack()
   │
   ├─ CODEGEN                     src/autosa_codegen.cpp (11,576 lines)
   │    Xilinx backend            src/autosa_xilinx_hls_c.cpp (4,775 lines)
   │      `#pragma HLS DATAFLOW`  src/autosa_xilinx_hls_c.cpp:4265-4267
   │      `#pragma HLS STREAM`    src/autosa_xilinx_hls_c.cpp:4468
   │      `m_axi` interfaces      src/autosa_xilinx_hls_c.cpp:4116,4141
   │      `hls::stream<>` type    src/autosa_print.cpp:892 print_fifo_type_xilinx()
   │      `#pragma HLS PIPELINE II=1`  src/autosa_print.cpp:2337, 3905
   │    module kinds              src/autosa_common.h:107-112
   │                              enum autosa_module_type { PE_MODULE, IO_MODULE, DRAIN_MODULE }
   │
   └─ POST-PROCESS (Python)       autosa_scripts/codegen.py  (needs sympy + numpy)
        compiles+runs the emitted `kernel_top_gen.cpp` to materialise the top-level module,
        producing the final `src/kernel_kernel.cpp`
```

Entry point: `src/autosa_trans.cpp:4317 generate_sa()`; build target
`src/Makefile.am:33 bin_PROGRAMS = autosa`. The user-facing driver is the Python wrapper
`autosa_scripts/autosa.py` (copied to `./autosa` by `install.sh`), which runs the C binary and
then `codegen.py`.

### 2.1 The architecture it produces

Three module families, all instantiated inside a single `#pragma HLS DATAFLOW` region in
`kernel0()`:

* **L3/L2/L1 I/O modules** — a *daisy chain*. An L3 module reads DRAM over `m_axi`, feeds L2
  modules, which feed L1 modules, which feed PEs. Each level forwards what is not its own
  downstream. Paper §6.2: this exists purely to keep memory fan-out at 1 and guarantee local
  interconnect, i.e. routability and Fmax.
* **PE modules** — each PE reads operands from its input FIFOs, does SIMD MACs, and **writes
  the same operands to its output FIFOs** for the next PE.
* **drain modules** — a mirror-image chain that collects results back out.

Optimisations layered on top (paper §6.3): L1-exterior I/O modules are *embedded into the PEs*;
I/O modules whose copy-out set equals the next tile's copy-in set are *pruned*; FIFOs are
*packed* (e.g. `ap_uint<512>` = 16 floats per beat); L2 buffers can be *double buffered*.

---

## 3. Reported results

### 3.1 From the paper

| Benchmark | Device | Array (row×col×SIMD) | dtype | MHz | Throughput | LUT | FF | BRAM | DSP | DSP eff. |
|---|---|---|---|---|---|---|---|---|---|---|
| MM design 4 (best) | Alveo U250 | 13×16×8 | FP32 | 300 | **934 GFLOPS** | 52 % | 42 % | 41 % | 68 % | 94 % |
| MM design 1 (1D) | Alveo U250 | 128×8 | FP32 | 346 | 555 GFLOPS | 38 % | 31 % | 10 % | 42 % | — |
| MM design 5 | Alveo U250 | 13×12×8 | FP32 | 300 | 660 GFLOPS | 46 % | 37 % | 10 % | 51 % | — |
| MM | Alveo U250 | — | int16 | 250 | **3.41 TOPS** | 38 % | — | — | 67 % | — |
| MM | Alveo U250 | — | int8 | 300 | **6.95 TOPS** | 45 % | — | — | 52 % | — |
| CNN (512,512,56,56,3,3) | Alveo U250 | 16×14×8 | FP32 | 272 | **950.2 GFLOPS** | 58 % | 46 % | 30 % | 73 % | 97 % |
| CNN — Wei et al. [52] baseline | Intel Arria 10 | 8×19×8 | FP32 | 253 | 602.8 GFLOPS | 59 % | 40 % | 47 % | 81 % | 97 % |
| MTTKRP | Alveo U250 | 16×8×8 | FP32 | 296 | 896.7 GFLOPS | 42 % | 32 % | 26 % | 67 % | 99 % |
| TTMc | Alveo U250 | 16×8×8 | FP32 | 290 | 886.2 GFLOPS | 42 % | 32 % | 21 % | 67 % | 99 % |
| LU (n=12..24) | — (RTL sim @ 250 MHz) | triangular | FP32 | 250 | 8.0× geomean vs LAPACK | — | — | — | — | — |

Ablation (paper Fig. 13): array-partitioning baseline → +latency hiding → +SIMD gives **16.1×**
on average; double buffering adds a further **1.5×**.

Tool time (paper §8.3): polyhedral compilation "a few seconds"; auto-tuner training + search
"one to two hours"; FPGA synthesis/implementation "within one day".

### 3.2 From the repo's own docs (numbers not in the paper)

| Example | Device | MHz | LUT | REG | BRAM | DSP | GFLOPS | source |
|---|---|---|---|---|---|---|---|---|
| `large/mm`, no AutoBridge | U250 | 146 | 52.69 % | 43.17 % | 40.80 % | 67.78 % | 397.5 | `docs/examples/mm_large.rst` |
| `large/mm`, with AutoBridge | U250 | **300** | 52.64 % | 42.05 % | 40.75 % | 67.78 % | **938.7** | same |
| `large/cnn`, no AutoBridge | U250 | — | — | — | — | — | **fails to route** | `docs/examples/cnn_large.rst:88-93` |
| `large/cnn`, with AutoBridge | U250 | 265 | 57.93 % | 46.05 % | 29.84 % | 72.99 % | **932.7** | same (kernel time 0.015865 s) |

Two caveats worth keeping: their headline FP32 numbers **depend on AutoBridge** (a separate
floorplanning/pipelining tool, refs [18,19]), and `large/mm` takes "approximately 40 hours to
finish the synthesis".

---

## 4. What I actually ran

### 4.1 Building AutoSA on this node (no root, no Docker) — SUCCEEDED

The upstream recipe is `docker pull whbldhwj/autosa` or `install.sh` on Ubuntu 18/20 with
clang-9. Neither applies here (no Docker, Ubuntu 22.04, gcc-11/clang-14). It was built anyway.
Everything below is reproducible; the env file is
`<scratchpad>/autosa_env.sh` (session scratchpad — **regenerate it**, do not rely on it
persisting).

| step | what was needed | why |
|---|---|---|
| submodules | `git submodule update` fetched **branch heads**, not the pinned SHAs | the pinned objects are not advertised; `git fetch --unshallow` then `git checkout <sha>` recovered **isl 0.22** (`828795c9`) and **pet** (`f21882c3`) |
| `src/barvinok` | pinned `e31fe31` unfetchable shallow; full fetch recovered it (**barvinok 0.41.3**) | barvinok 0.41.9 (branch head) would not match isl 0.22 |
| `src/barvinok/get_submodules.sh` | must be run — pulls **PolyLib** | otherwise `configure: error: Need PolyLib` |
| `src/cJSON` | worktree came back empty with staged deletions; `git reset --hard HEAD` (master, `6d9f244`) | pinned `7db005e` unfetchable |
| NTL 11.4.3 | built from source (`shoup.net`), `NTL_GMP_LIP=on SHARED=off` | barvinok dependency; not installed on the node |
| **LLVM/clang 9** | vendored from `archive.ubuntu.com` focal `.deb`s via `dpkg-deb -x` (`llvm-9-dev`, `libclang-9-dev`, `libclang-common-9-dev`, `libclang1-9`, `libllvm9`, `llvm-9`, `llvm-9-runtime`) into the scratchpad | `pet` (March 2020) does not compile against clang-14/16; the node's clang-14 has no dev headers anyway. Same `dpkg-deb -x` trick as the Bambu toolchain |
| `libffi.so.7` | reused from `/home/dguarnizo/workspace/toolchains/clang-16/usr/lib/x86_64-linux-gnu` | `llvm-config-9` needs it; jammy ships `.so.8` |
| gmp | shim dir of symlinks → `/usr/lib/x86_64-linux-gnu/libgmp.so.10.4.1` | `toolchains/sysroot/.../libgmp.so` is a **dangling symlink**, so `ld` silently fell back to the non-PIC `libgmp.a` and `libisl.la` failed to link |
| `--with-clang-prefix` | **must not** be passed on the command line | AutoSA's `src/configure.ac:35` forces `--with-clang=no` onto every sub-configure, which collides with the prefix in isl's `ax_submodule.m4`. Put `llvm-9/bin` on `PATH` instead |
| **source patch** | `src/autosa_common.cpp:1231`, `if (index < 0)` → `if (!index)` | inherited PPCG bug: ordered comparison of `isl_multi_pw_aff*` with 0. A warning on gcc-8, a hard **error** on gcc-11 |
| python | separate venv with `sympy`+`numpy` (MDP's `.venv` untouched) | `autosa_scripts/codegen.py` imports sympy |

Result: `src/autosa` builds and runs. (`--help` needs `LD_LIBRARY_PATH` to include the vendored
`libffi.so.7`, otherwise the libtool wrapper fails at load.)

### 4.2 Running the reference MM example — SUCCEEDED

```
./autosa ./autosa_tests/mm_getting_started/kernel.c \
  --config=./autosa_config/autosa_config.json --target=autosa_hls_c \
  --output-dir=./autosa.tmp/output \
  --sa-sizes="{kernel[]->space_time[3];kernel[]->array_part[16,16,16];kernel[]->latency[8,8];kernel[]->simd[2]}" \
  --simd-info=./autosa_tests/mm/simd_info.json --host-serialize
```

Output: `autosa.tmp/output/src/kernel_kernel.cpp`, **1,546 lines**, **75** `hls::stream`
declarations, **1** `#pragma HLS DATAFLOW`. Wall time: seconds.

The generated PE (`kernel_kernel.cpp:726`) is the whole story in 20 lines:

```c
void PE(int idx, int idy, hls::stream<A_t2> &fifo_A_in,  hls::stream<A_t2> &fifo_A_out,
                          hls::stream<B_t2> &fifo_B_in,  hls::stream<B_t2> &fifo_B_out,
                          hls::stream<float> &fifo_C_drain_out) {
  A_t1 local_A[1][2];  #pragma HLS ARRAY_PARTITION variable=local_A dim=0 complete
  B_t1 local_B[1][2];  #pragma HLS ARRAY_PARTITION variable=local_B dim=0 complete
  C_t1 local_C[8][8];  #pragma HLS RESOURCE variable=local_C core=RAM_2P_BRAM   // 64 accumulators
  ...
        for (c7 = 0; c7 <= 7; c7++) {
        #pragma HLS PIPELINE II=1
          fifo_data = fifo_A_in.read();  ... unpack into local_A ...
          fifo_data = fifo_B_in.read();  ... unpack into local_B ...
          for (c8 = 0; c8 <= 1; c8++) { #pragma HLS UNROLL            // SIMD = 2
            local_C[c7][c6] = local_C[c7][c6] + local_A[0][c8]*local_B[0][c8];
          }
          if (c2 == 3 && c5 == 7) fifo_C_drain_out.write(local_C[c7][c6]);
          fifo_B_out.write(...);   // forward operands to the neighbour PE
          fifo_A_out.write(...);
        }
```

Note `local_C[8][8]` deliberately in **BRAM**: 64 independent accumulators rotated by the
pipelined loop indices, so one pipelined FP adder sustains II=1 and there is **no mux**.
Compare our CONFIRMED finding #1 ("accumulator must be register-resident") — both are correct,
because AutoSA *time*-multiplexes one adder and we *space*-multiplex 256. See §5.2.

### 4.3 Running AutoSA on **our** headline conv — SUCCEEDED

I wrote our exact problem into AutoSA's CNN template
(`M=64 → O, C=64 → I, P=Q=56 → R,C, R=S=3 → K`, FP32) and compiled it with the same knobs the
authors use for their large CNN:

```
./autosa <scratchpad>/mdpconv/kernel.c --target=autosa_hls_c \
  --sa-sizes="{kernel[]->space_time[4];kernel[]->array_part[64,56,14,64];\
               kernel[]->latency[4,4,7];kernel[]->simd[1,1,8]}" \
  --simd-info=.../simd_info.json --host-serialize --no-reverse-order
```

Compile time: **a few seconds**. Output `kernel_kernel.cpp`: **6,795 lines**, **683**
`hls::stream` declarations. Instantiations inside the single DATAFLOW region:

| module | count |
|---|---|
| `PE_wrapper` | **140** (a 10 × 14 array) |
| `cout_drain_IO_L1_out_wrapper` (+boundary) | 126 (+14) |
| `cin_IO_L2_in` / `w_IO_L2_in` (+boundary) | 13+1 / 9+1 |
| `cout_drain_IO_L2_out` (+boundary) | 13 (+1) |
| `*_IO_L3_in` / `_serialize`, `cout_drain_IO_L3_out` / `_serialize` | 1 each |
| `cin_PE_dummy_in` / `w_PE_dummy_in` | 14 / 10 |

The PE body (`output_conv/src/kernel_kernel.cpp`, `void PE(...)`):

```c
  cin_t1 local_cin[1][1][8];       #pragma HLS ARRAY_PARTITION ... complete
  w_t1   local_w[1][1][1][8];      #pragma HLS ARRAY_PARTITION ... complete
  cout_t1 local_cout[4][14][7];    #pragma HLS RESOURCE variable=local_cout core=RAM_2P_BRAM
  ...
      #pragma HLS PIPELINE II=1
        local_cin[0][0][*] = unpack(fifo_cin_in.read());   // 256-bit beat = 8 floats
        local_w  [0][0][0][*] = unpack(fifo_w_in.read());
        for (c13 = 0; c13 <= 7; c13++) { #pragma HLS UNROLL            // SIMD = 8 over C
          local_cout[c11][c12+4*c6][c10] += local_cin[0][0][c13]*local_w[0][0][0][c13];
        }
        fifo_w_out.write(...);  fifo_cin_out.write(...);               // forward to neighbour
```

So: **392 BRAM-resident accumulators per PE**, **8 multipliers + an adder tree per PE**,
**II = 1**, operands forwarded PE→PE, operands arriving 8-at-a-time in 256-bit FIFO beats.

Arithmetic for our conv, 115,605,504 MACs:

* 140 PEs × SIMD 8 = **1,120 MACs/cycle**
* ideal steady-state cycles ≈ 115,605,504 / 1,120 = **~103,200** (+ fill/drain); the exact
  emitted trip counts give **129,024** for the busiest PE (§5), the difference being padding
  from tile factors that do not divide our dimensions
* DSPs: **measured 1,343 (14 % of the U55C's 9,024)** by Vitis HLS in §4.4 — far below the
  ~5 DSP/FP32-MAC textbook figure, because 2022.1 implements most of the FP adds in LUTs
  (hence 70 % LUT). Do not use a 5-DSP/MAC rule of thumb here.

**This 140-PE design is not AutoSA's best design for our conv** — I reused the knobs from
their 512×512 CNN without running their tuner (§7). §4.4 shows what that cost.

### 4.4 Vitis HLS synthesis of the conv design — SUCCEEDED, with a caveat that matters

Two source-level incompatibilities with modern Vitis HLS had to be fixed first (AutoSA targets
Vivado HLS 2019.2):

* `ERROR: [HLS 207-2359] conditional expression is ambiguous` ×60 — AutoSA emits
  `#define min(x,y) ((x < y) ? x : y)` and applies it to mixed `ap_uint<N>`/`int` loop bounds,
  which 2022.1's `ap_int` headers reject. Fixed by casting both operands to `int` in the two
  macros at the top of the generated file.
* `WARNING: [HLS 207-5525] 'Resource pragma' is deprecated` ×many — harmless.

Then `csynth_design` on **xcu55c-fsvh2892-2L-e** (our board), 3.33 ns target clock, completed
in **22 min** / 6.3 GB peak RSS:

| | value |
|---|---|
| Estimated Fmax | **240.04 MHz** (4.166 ns achieved vs 3.33 ns asked) |
| BRAM_18K | 664 of 4,032 = **16 %** |
| DSP | 1,343 of 9,024 = **14 %** |
| FF | 789,124 of 2,607,360 = **30 %** |
| LUT | **917,197** of 1,303,680 = **70 %** |
| per-PE cost | 4 DSP, 1 BRAM_18K, 1,874 FF, 2,435 LUT, **196 mux LUTs** |
| total kernel latency | reported as `?` — the variable `min()` loop bounds defeat Vitis' bound analysis |

Note "Utilization SLR (%) LUT = 211": the design does not fit in one SLR of the U55C, so it
must be spread across SLRs. This is exactly the situation AutoSA's papers solve with
**AutoBridge**, and it is the reason their unassisted large designs sit at 146 MHz or fail to
route.

**The caveat: the PE did NOT achieve II=1 in this configuration.**

```
PE_Pipeline_VITIS_LOOP_721_7_...  iteration latency 38, II achieved 32, II target 1
WARNING: [HLS 200-880] II Violation ... carried dependence (II = 1, distance = 2, offset = 1)
  between 'store' ... and 'load' ... on array 'local_cout'          (kernel_kernel.cpp:757)
WARNING: [HLS 200-880] II Violation ... carried dependence (II = 31, distance = 1, offset = 0)
  on local variable 'reuse_reg'                                     (kernel_kernel.cpp:757)
```

Diagnosis: the SIMD-8 body is a **serial chain of 8 FP adds into one `local_cout` slot** (Vitis
will not reassociate floating point), and my `latency[4,4,7]` tiling left an effective
accumulator-rotation distance of only **2** before the same slot is revisited. 2 < chain
latency ⇒ the scheduler backs off to II = 32.

### 4.5 Control experiment — the reference MM design DOES reach II=1

To separate "AutoSA is knob-sensitive" from "AutoSA's architecture doesn't work", I ran the
same csynth on the §4.2 reference MM design (I=J=K=64, `array_part[16,16,16]`,
`latency[8,8]`, `simd[2]` — tile factors that divide exactly, so all loop bounds are
constants):

| | MM reference (§4.2) | conv @ our dims (§4.3) |
|---|---|---|
| PE inner loop II achieved / target | **1 / 1** | **32 / 1** |
| PE iteration latency | 21 | 38 |
| accumulator slots / rotation distance | 64 (`local_C[8][8]`), constant bounds | 392 declared, **effective distance 2** |
| SIMD width | 2 | 8 |
| whole-kernel latency (dataflow) | **32,805 – 33,783 cycles** | `?` (unbounded bounds) |
| Estimated Fmax on xcu55c | **411.37 MHz** | 240.04 MHz |
| LUT / FF / DSP / BRAM_18K | 43,290 (3 %) / 34,557 (1 %) / 40 / 84 | 917,197 (70 %) / 789,124 (30 %) / 1,343 / 664 |

**Conclusion: AutoSA's PE architecture genuinely sustains II = 1** — 32,768 pipelined
iterations at II=1 in the MM control, at 411 MHz on our own board's part. The II=32 in §4.4 is
a property of *my untuned configuration*, not of AutoSA. I reused the knobs from their
512×512×56×56 CNN; their auto-tuner (which I did not run — §7) exists precisely to avoid this.
I tried three alternative `array_part`/`latency` settings (82, 142 and 282 PEs); all still
produced variable `min()` bounds in the PE, so I did not spend another csynth on them.

This control is also the sharpest possible statement of **recommendation 2** in §6: the
accumulator rotation depth must exceed the pipelined FP accumulate chain latency. AutoSA gets
16.1× from exactly this (its "latency hiding" + "SIMD vectorisation"), and gets it wrong —
by 32× — when the tile factors are chosen badly.

---

## 5. Head to head, on our own workload

Workload: conv `M=64 P=56 Q=56 C=64 R=3 S=3` = **115,605,504 MACs** = 231.2 MFLOP, **FP32 on
both sides**.

The AutoSA column is the design I generated in §4.3 — *their* compiler, *our* problem, their
default knobs, synthesised for *our* part in §4.4. It is **not** a number from their paper.
Two cycle figures are given because §4.4/§4.5 showed the configuration matters by 32×:

* **as generated (II = 32, measured):** the busiest PE runs 129,024 pipelined iterations
  (4 × [c4=0: 72·7·4·14] + [c4=9: 72·1·4·14], from the emitted trip counts) ⇒
  129,024 × 32 = **4,128,768 cycles**.
* **at the II = 1 the architecture is designed for** (demonstrated in the §4.5 control):
  **129,024 cycles**.

| metric | MDP 256-PE (measured) | MDP 4096-PE (measured) | AutoSA 10×14×8 as generated | AutoSA 10×14×8 at II=1 |
|---|---|---|---|---|
| cycles for this conv | **13,426,058** (cosim) | **12,817,370** (cosim) | **4,128,768** (csynth II=32) | **129,024** (design intent) |
| sustained MACs/cycle | 8.61 | 9.02 | 28 | 896 |
| arithmetic utilisation | 0.22 – 0.32 % of lanes | 0.22 % | ~3 % of PE-cycles | ~100 % |
| DSP | ~120 (1.3 % of 9,024) | ~120 | **1,343 (14 %)** | same |
| LUT | — (Vivado DRC'd before util report) | — | **917,197 (70 %)** | same |
| BRAM | **RAMB36 2,100 / 2,016 → DRC fail** | — | **664 BRAM_18K (16 %)** | same |
| clock | 8–12 ns targets used (83–125 MHz) | same | **240 MHz (HLS est.)** | same |
| generated C | 356 lines | 356 lines | 6,795 lines HLS C++ | same |
| generated Verilog | 566,229 lines | 3,255,058 lines / 184 MB | — (HLS; not compared) | — |
| mux signals in RTL | 233,670 | **1,493,843**, `total_area_muxes=inf` | 196 mux-LUTs **per PE** | same |
| status | **Vivado synth OK, now in PLACEMENT** | synthesis dies (205 GB RSS) | csynth OK; not placed/routed | — |

For orientation inside our own project: the eyeriss `ex12` baseline that `ex12_u55c` is
supposed to beat is **13,287,862 cycles** — i.e. our best u55c result (12,817,370) leads it by
**1.04×**, while the AutoSA design for the same conv is 3.1× (as generated) to 99×
(at II=1) ahead of *both*. The intra-project contest and the contest with AutoSA are being
fought on completely different scales.

**Honest reading of this table.** Against the AutoSA design *as I generated it*, we are
**3.1× behind in cycles** (12.82 M vs 4.13 M) and, because of the clock (125 MHz vs 240 MHz),
about **6× behind in wall-clock**. Against what that same design is *meant* to do at II=1, we
are **99× behind in cycles** and **~190× behind in time**. The second number is the one that
matters, because §4.5 proves II=1 is reachable for this architecture and their tuner is built
to find it.

For reference, their published FP32 CNN result is **950.2 GFLOPS on a U250** for a workload
**64× larger** than ours (512×512×56×56×3×3 = 7.40 G MACs vs our 115.6 M). Our 12.82 M cycles
at 125 MHz would be **2.3 GFLOPS**.

**Precision warning:** AutoSA's headline **3.41 TOPS (int16)** and **6.95 TOPS (int8)** are
**not comparable** to anything we have measured. Every MDP number in this document is FP32, and
every AutoSA number I compare against it is FP32. Do not put our FP32 cycles next to their int8
TOPS in a paper. (Their int8 result is also partly hand-optimised — see §7.)

### 5.1 Why — the one structural sentence

*AutoSA moves data; we address data.*

In AutoSA every operand a PE needs arrives on a FIFO from its neighbour, so the fan-out of any
on-chip memory is 1 and the interconnect is nearest-neighbour by construction — measured cost
**196 mux-LUTs per PE** (§4.4). In our generator every one of 256–4096 unrolled lanes
independently subscripts the *same* `bram_weight` / `bram_input` arrays in the *same* cycle
(`deploy/ex12_routable/rtl_noch/top_level_sa.c`: the 128-element weight preload and the
"256 independent products" comment). Bambu must therefore build a 128-way (weights) and 16-way
(inputs) concurrent read structure over two-port BRAMs: hence 1.49 M mux signals,
`total_area_muxes=inf`, 2,100 RAMB36 for 212 KB of real data, and a 205 GB Vivado synthesis.
Our own BOTTLENECK_LOG finding #5 already says this — AutoSA is the existence proof of the fix.

### 5.2 The accumulator: our finding #1 and AutoSA disagree, and both are right

Our CONFIRMED finding #1: "the accumulator must be register-resident, else all N_PE accumulates
serialise" (10.7× on ex1_u55c). AutoSA does the exact opposite: `local_cout[4][14][7]` with
`#pragma HLS RESOURCE ... core=RAM_2P_BRAM`.

* **Ours is space-multiplexed.** 256 adders fire in the *same* cycle, so 256 accumulators must
  be readable simultaneously → registers → an enormous crossbar. Measured: 233,670 muxes for
  256 lanes, 1,493,843 for 4,096.
* **AutoSA is time-multiplexed.** *One* SIMD MAC group per PE per cycle, cycling through
  independent accumulator slots so the FP adder chain never causes a RAW stall. Two BRAM ports
  suffice. Measured: 1 BRAM_18K and 196 mux-LUTs per PE.

And §4.4 adds the sharp edge: **the rotation must be deeper than the accumulate chain
latency**. With a distance of 2 and an 8-deep serial FP chain, AutoSA's own PE fell to II=32.
With a distance of 64 and a 2-deep chain (MM control) it hit II=1 at 411 MHz. Whichever
architecture we build, *that* inequality is the thing to design to.

### 5.3 Where AutoSA is genuinely weaker

Not flattery — these are real, and they are the only places a paper can be written.

1. **1D/2D arrays only**, space loops only from the outermost permutable band, dependence
   distance ≤ 1 (paper §5.1 / Alg. 1). FactorFlow's mapping language is strictly richer: a
   6-level hierarchy (`DRAM / BRAM / SACols / SARows / WReg / OutReg`) with independent tiling
   *and permutation* per level.
2. **No uniformization.** Input dependences must already be uniform (paper §4.1, deferred to
   future work). Anything needing affine→uniform rewriting is simply rejected.
3. **Routability is outsourced.** Their own docs say the large CNN *fails to route* without
   AutoBridge; `large/mm` needs 40 h of synthesis and drops to 146 MHz / 397 GFLOPS without it.
   My own §4.4 run reproduces the symptom independently: 211 % LUT utilisation of one SLR.
4. **Knob sensitivity.** §4.4/§4.5: the same compiler, same workload, different tile factors →
   **32× difference in II**. Their tuner needs 16 HLS synthesis runs to calibrate before it can
   find the good point.
5. **Tuner cost.** 16 HLS runs + 1–2 h exhaustive search per benchmark. FactorFlow's search is
   analytic and takes seconds.
6. **Source rot.** The 2021 code does not compile or synthesise unmodified on a 2022+
   toolchain (§4.1, §4.4). Reproducing their numbers is not free.
7. **No energy model.** The paper lists power as future work. Our lineage has one.

None of 1–7 is worth anything until our generated hardware stops being interconnect bound.
They are the *second* paper, not the first.

---
## 6. What we must change, ranked by impact

Ranked by *expected cycles-to-a-publishable-result per unit of effort*, with the evidence each
rests on.

### 1. Emit a FIFO dataflow network instead of one monolithic function — **blocking**

*Evidence:* 1,493,843 mux signals / `total_area_muxes=inf` / Vivado 205 GB death / RAMB36
104 % DRC, all traced to concurrent multi-way access to shared on-chip arrays (BOTTLENECK_LOG
finding #5, #18). AutoSA's design for the *same* conv has zero such structures and fits in 62 %
of the U55C's DSPs.

*Concretely:* `src/codegen/conv/emit_kernel.py` must stop emitting one `top_level()` with
`#pragma GCC unroll` over shared arrays, and start emitting **one function per PE plus an I/O
chain**, connected only by streams. Two routes:

* **Route A (recommended): add a Vitis HLS backend.** `hls::stream` + `#pragma HLS DATAFLOW` +
  `#pragma HLS PIPELINE II=1` is exactly the construct AutoSA relies on, Vitis HLS 2022.1–2024.2
  is already installed on this node (`/tools/Xilinx/Vitis_HLS/`), and the HACC/Vitis packaging
  path already exists. This makes the comparison apples-to-apples (same HLS engine as AutoSA)
  and removes Bambu from the critical path to a bitstream.
* **Route B: keep Bambu.** Requires a Bambu equivalent of DATAFLOW/streams. I searched
  `bambu --help` for `dataflow|fifo|stream|axis`: there is **no** DATAFLOW-equivalent, no
  multi-top-function composition (`--top-fname` takes one function). Bambu *does* support an
  **`axis` (AXI4-Stream) interface mode** on the top function via interface pragmas with
  `--generate-interface=INFER` (confirmed: `Read_axisModuleGenerator` /
  `Write_axisModuleGenerator` / `TestbenchAxisModuleGenerator` are compiled into our
  `panda-install-clang16` binary). So Route B is *possible* but means running Bambu once per
  module type and writing the structural netlist that wires ~200 modules together ourselves —
  a subproject, not a pragma. Route A gets the same architecture for free.

Keeping Bambu as the *only* backend is also a strategic problem: we would be arguing "our
mapper beats AutoSA" while the measurement is dominated by our HLS tool, not our mapper.

### 2. Time-multiplex the accumulators; unroll only the reduction (SIMD) dimension — **blocking**

*Evidence:* §5.2. AutoSA: 1 MAC group/PE/cycle, ~400 BRAM accumulator slots, II=1, no muxes.
Ours: 256 parallel adders, 256 register accumulators, 233,670 muxes, and 8.6 MACs/cycle
delivered.

*Concretely:* the generated inner loop should be
`#pragma HLS PIPELINE II=1` over a loop nest that walks `>= adder_latency × pack` independent
accumulator slots held in a BRAM array, with `#pragma HLS UNROLL` **only** on the contraction
(C) dimension. This is AutoSA's *latency hiding* (paper §5.3) plus *SIMD vectorisation*
(paper §5.4) — jointly 16.1× in their ablation. It also makes our CONFIRMED finding #1 obsolete
rather than wrong.

### 3. Give FactorFlow a resource + interconnect cost model, and make it a constraint

*Evidence:* finding #7 (`pe_to_pe` changes nothing; `grep multicast|interconnect|wire model.py`
→ no matches — FF has **no** interconnect term); finding #8/#15 (16× fewer PEs costs 4.8 % of
cycles, i.e. FF's chosen size is ~16× past the point where the memory system saturates).

*Concretely:* three terms, in order of value:
  * a hard **DSP / BRAM / LUT budget** per candidate mapping (AutoSA's is calibrated to ≤10 %
    error from 16 HLS samples — paper §7.2; ours could start with a much cruder linear model
    and still be infinitely better than *none*);
  * a **fan-out/mux** term that charges for the number of distinct lanes reading one on-chip
    array in one cycle. This is the term whose absence produced the 4,096-lane mapping;
  * a **bandwidth-feasibility** check: a mapping that needs 128 concurrent weight reads from a
    2-port BRAM is not a 1-cycle mapping.

Without this, FF will keep proposing mappings that cannot be built, and any "our mapper is
better" claim is unfalsifiable.

### 4. Fix the arithmetic: bind MACs to DSPs, and add int16/int8

*Evidence:* our 4,096-lane RTL instantiates **4,096 adders but only 60 multipliers (~120 DSPs,
1.3 %)** — the FP is going through Bambu's soft-float library into LUTs. Their *published*
U250 designs use 68–73 % of the DSPs; note, though, that when **I** synthesised their conv for
our U55C part, Vitis HLS 2022.1 used only **1,343 DSPs (14 %) and 70 % of the LUTs** (§4.4),
i.e. it too pushed most FP32 adds into logic. So "bind to DSPs" is not automatic even in their
flow — it has to be asked for. Datatype is the bigger lever: **934 GFLOPS (FP32) → 3.41 TOPS
(int16) → 6.95 TOPS (int8)**, ~7.5× with no architectural change (their numbers, their board,
and partly hand-optimised for int8 — §7).

A quantised (int8/int16) systolic conv is also the honest comparison point for a DNN
accelerator paper, and it is where the DSP packing tricks pay.

### 5. Data packing and burst-friendly off-chip access

*Evidence:* AutoSA's conv FIFOs are `ap_uint<256>`/`ap_uint<512>` (8/16 floats per beat) and it
has `--host-serialize` to linearise host buffers. Our kernel issues **32-bit** element reads
through 8 `m_axi` bundles with an HLS cache in front
(`deploy/ex12_routable/rtl_noch/top_level_sa.c` header), and our finding #2 already showed
weight re-reads are *not* the bottleneck — which means the packing win is about **beat count
and burst length**, not about reuse.

### 6. Double buffering on the on-chip tiles

*Evidence:* AutoSA ablation, paper §8.3: a further **1.5×** on average on top of everything
else, implemented as `compute_io_group_buffer()` (`src/autosa_comm.cpp:2798`). Cheap once the
dataflow structure of item 1 exists; meaningless before it.

### 7. Choose a comparison axis we can actually win — do this *before* the next build

We will not beat 94–99 % DSP efficiency on dense FP32 GEMM/CONV; that is the roofline. A
publishable claim has to be one of:

* **(a) Mapping expressiveness.** Show a workload/architecture where AutoSA's 1D/2D,
  outermost-band, distance-≤1 restriction forces a bad array and FactorFlow's 6-level mapping
  does better. This is the strongest fit for our existing IP. It needs item 1–3 first, and it
  needs a workload where AutoSA measurably loses — which must be *demonstrated*, not asserted.
* **(b) A workload class AutoSA rejects** (non-uniform dependences — it has no uniformization
  pass). Generality-over-performance is a real FPGA'-style contribution.
* **(c) Energy / reuse**, our lineage's native objective, which AutoSA explicitly does not
  model.
* **(d) HBM.** AutoSA's HBM support is a thin "split I/O groups across banks"
  (`docs/examples/mm_hbm.rst`), demonstrated on a *small* MM on U280 with **no published
  throughput number**. The U55C is HBM. This is the least-defended ground in their paper.

Item (d) plus item 1 is, in my judgement, the most realistic route to a result that beats a
published AutoSA number rather than beating an AutoSA design we generated ourselves.

### 8. Reproduce an AutoSA baseline on *our* board before claiming anything

They publish U250 numbers. We have a U55C. A claim of the form "we beat AutoSA" needs AutoSA
compiled, routed and run **on the U55C**, not a comparison against their U250 table. The
generated code in §4.3 is the starting point; expect to need AutoBridge or TAPA to reach their
frequency, exactly as they did.

---

## 7. What I could not verify

Split into *measurements I did not make* and *inferences I took from the paper rather than
measuring*. Nothing in §5's tables is an inference except where the table says so.

### 7.1 Not measured

* **No bitstream, no board run, on either side.** Nothing here was placed, routed or executed
  on an Alveo. Our cycle counts are Bambu cosim (from `BOTTLENECK_LOG.md`); the AutoSA cycle
  figures are Vitis HLS *estimates* plus trip-count arithmetic.
* **No place & route of the AutoSA conv design.** Its 240 MHz is `csynth`'s estimate. Its
  LUT utilisation is 211 % *of one SLR*, so real Fmax depends on SLR crossing and almost
  certainly needs AutoBridge/TAPA. Treat 240 MHz as an upper bound.
* **The whole-kernel latency of the AutoSA conv design was reported as `?`** by Vitis (the
  variable `min()` bounds defeat its analysis). The 4,128,768 and 129,024 cycle figures in §5
  are **my arithmetic** over the emitted trip counts (72 · c10trip · 4 · c12trip, summed over
  c2/c4/c6 for the busiest PE) times the measured II (32) or the design-intent II (1). I
  cross-checked the trip-count model against total work: it accounts for 117,411,840 MACs
  against the true 115,605,504, i.e. 1.6 % padding — consistent, but not a simulation.
* **I did not run C or RTL simulation of the AutoSA conv design**, so its functional
  correctness at our dimensions is unconfirmed. The reference MM design was not simulated
  either. AutoSA's own flow does `csim_design` for both.
* **I did not run AutoSA's auto-tuner** (`autosa_scripts/optimizer.py`, `tuner/`, `odyssey/`).
  It needs `xgboost`/`sklearn` plus 16 calibration HLS runs. Consequence: the §4.3 conv design
  is **not** AutoSA's best design for our conv, in either direction — §4.4/§4.5 show the knobs
  are worth 32× in II, so a tuned design should be **much better** than the one I measured.
  Every "as generated" number in §5 is therefore a *lower bound on AutoSA*.
* **No int8/int16 AutoSA run.** Their 3.41 / 6.95 TOPS are unreproduced here. Note their int8
  example ships a hand-edited `kernel_kernel_opt.cpp` plus an `unroll.py`
  (`autosa_tests/large/mm_int8/`), i.e. that headline number is **not** pure compiler output.
* **Our own side has no post-place-and-route numbers either.** LUT/FF utilisation for the
  256-PE MDP design is absent from §5 because Vivado DRC'd out before the utilisation report.

### 7.2 Inferred from the paper / repo docs, not measured by me

* Every row of §3.1 and §3.2 (U250 frequencies, GFLOPS, LUT/FF/BRAM/DSP percentages, DSP
  efficiency 94–99 %, the 16.1× and 1.5× ablation factors, the "16 samples / ≤10 % resource
  error / ≤5 % latency error" tuner claims, the 40 h synthesis time, "fails to route without
  AutoBridge"). These are AutoSA's own published claims.
* The architectural restrictions in §1 (1D/2D only, outermost permutable band, dependence
  distance ≤ 1, no uniformization) are read from the paper's §4.1/§5.1 and Algorithm 1. I
  confirmed the *shape* of the generated arrays matches (2D, 10×14) but did not audit
  `sa_space_time_transform()` to prove the restriction is exactly as stated.
* "FP32 MAC ≈ 5 DSPs" — I used this early and it is **wrong for this toolchain**; the measured
  figure is 1,343 DSPs for 1,120 MACs because Vitis put most FP adds in LUTs. Corrected in
  §4.3/§4.4. Do not reuse the 5-DSP rule.

### 7.3 Build-fidelity deviations from upstream AutoSA

* `src/cJSON` is at branch head `6d9f244`, not the recorded `7db005e` (not fetchable).
* `src/autosa_common.cpp:1231` patched (`index < 0` → `!index`) to compile under gcc-11.
* The *generated* code was patched (`min`/`max` macros) to pass Vitis HLS 2022.1.
* AutoSA targets Vivado HLS **2019.2**; I used Vitis HLS **2022.1**. The II=32 result in §4.4
  may be partly a tool-version effect (FP reassociation policy changed between those releases).
  I did **not** test 2019.2 — it is not installed on this node (2022.1–2024.2 are).
  The §4.5 control shows 2022.1 is *capable* of II=1 on AutoSA output, which argues against a
  pure tool-version explanation, but does not eliminate it.
* I have no way to confirm these deviations are semantically inert beyond "it compiles and
  produces the expected module structure and an II=1 control".

---

## 8. Does any of this change if our 256-PE design gets a bitstream?

As of this writing the 256-PE MDP design has **cleared Vivado synthesis (155/155 jobs) and is
in placement** — further than any large design in this project has ever reached. If it routes:

* **It does not change recommendations 1–3.** A bitstream at 13,426,058 cycles and 8.6
  MACs/cycle is a *working* accelerator that is still ~100× off AutoSA's design intent for the
  same conv on the same board. Getting a bitstream proves the flow closes; it does not close
  the performance gap.
* **It does make the comparison publishable-shaped for the first time**, because we would
  finally have a measured board number to put next to AutoSA's. Get the clock and the true
  LUT/FF/BRAM utilisation out of that run and add them to §5 — those are the four cells
  currently marked "—".
* **It raises the priority of §6 item 8** (build an AutoSA baseline on the *same* U55C).
  Comparing our routed U55C design against AutoSA's published U250 design would be rejected by
  any reviewer. The §4.3/§4.4 artefacts are the starting point for that baseline and they
  already target `xcu55c-fsvh2892-2L-e`.
* **One new caution.** Our 256-PE design reached synthesis only after `--channels-number=8`
  was removed, which costs ~11 % of cycles (BOTTLENECK_LOG). That trade — ports for
  routability — is precisely the trade AutoSA avoids by never needing many ports on one array
  in the first place. It is evidence *for* recommendation 1, not against it.

---

## 9. Reproduction quick-reference

```bash
# 1. environment (rebuild if the scratchpad is gone)
export L9=<prefix>/llvm9/usr/lib/llvm-9         # vendored llvm/clang 9 (focal debs, dpkg-deb -x)
export PATH=$L9/bin:<venv>/bin:$PATH            # venv needs sympy + numpy
export LD_LIBRARY_PATH=$L9/lib:<prefix>/llvm9/usr/lib/x86_64-linux-gnu:\
/home/dguarnizo/workspace/toolchains/clang-16/usr/lib/x86_64-linux-gnu:<gmpshim>:$LD_LIBRARY_PATH

# 2. sources
cd /home/dguarnizo/workspace/AutoSA
git submodule update --init                     # then: fetch --unshallow + checkout pinned SHAs
(cd src/isl      && git checkout 828795c9)      # isl 0.22
(cd src/pet      && git checkout f21882c3)
(cd src/barvinok && git checkout e31fe31c && ./get_submodules.sh)   # 0.41.3 + PolyLib
(cd src/cJSON    && git reset --hard HEAD)
(cd autosa_scripts/ppcg_changes/isl && ./isl_patch.sh)

# 3. build  (src/autosa_common.cpp:1231 must read `if (!index)`)
cd src && libtoolize --force --copy && autoreconf -i
./configure --with-ntl-prefix=<ntl> \
  CPPFLAGS="-I<sysroot>/include -I<sysroot>/include/x86_64-linux-gnu" \
  LDFLAGS="-L<gmpshim> -L<prefix>/llvm9/usr/lib/x86_64-linux-gnu -L<ffi> -Wl,-rpath,..."
make -j8                                        # do NOT pass --with-clang-prefix

# 4. run
cd .. && cp autosa_scripts/autosa.py ./autosa
mkdir -p autosa.tmp/output/{src,latency_est,resource_est,tuning}
./autosa <kernel.c> --config=./autosa_config/autosa_config.json --target=autosa_hls_c \
   --output-dir=./autosa.tmp/output --sa-sizes="{...}" --simd-info=<simd_info.json> --host-serialize
```

NTL 11.4.3 (`shoup.net`, `NTL_GMP_LIP=on SHARED=off`) and the focal LLVM-9 `.deb`s
(`archive.ubuntu.com/ubuntu/pool/{main,universe}/l/llvm-toolchain-9/`) are both fetchable from
this node.
