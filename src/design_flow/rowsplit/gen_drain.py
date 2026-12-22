#!/usr/bin/env python3
"""drain for the ROW-SPLIT geometry: one output column, NIN row groups (any number >= 1).

Each row group emits, per pass, one W-position partial-sum beat for this column. The drain
pops one beat from each of its NIN fifos (one pop per fifo per iteration -> no same-port
reordering hazard), sums them as a balanced pairwise tree IN GROUP ORDER, and accumulates
over the NCHUNK passes of an M-group (pass order, the first pass initialises) in a local BRAM
array; after the last pass it emits NPOS/16 output beats. That is THE CONTRACT's accumulation
order, which host_data.reference() computes for the golden.
Tree (contract): pair neighbours level by level; an odd element at the end of a level is
carried up unchanged, e.g. 3 -> ((x0 + x1) + x2), 6 -> (((x0 + x1) + (x2 + x3)) + (x4 + x5)).
For 1, 2, 4, 8 inputs it is the shipped balanced tree, character for character.
Same shape as the shipped 1-input drain.c (F59), widened to NIN inputs:
literal shifts only (F72/F92), affine fifo indices (F37), (ps==0)? v : acc+v (no zeroing).

NARROW grp->drain LINK (2026-12-15, user decision; gen_grp.py --link has the write side). A
grp block of W positions leaves as NWB = 32W/L words of L bits, word q = positions q*L/32 ..
(q+1)*L/32 - 1 in order. The drain consumes it with THIS generator at --w L/32 (one word = one
input beat of L/32 positions), --accw gcd(L/32, 8), --skip NWB (the leading zero block is NWB
words): positions arrive in the same order and each one's tree and pass accumulation are the
same expressions, so the summation order -- and host_data's golden -- are unchanged; no new C.
MEASURED (Bambu 2024.10 module tests, polar_narrow/exp, every run 128/128 exact; Vivado 2024.2
OOC; 9 passes x 2 M-groups x 64 positions, 8 adders):
                                   cycles        LUT / FF / RAMB36 (8 inputs)
  8 inputs, W 16, 512-bit beats     1,345        13,893 / 18,702 / 16
  8 inputs, 128-bit words, W' 4     2,063         5,481 /  3,229 /  8   <- this form
  8 inputs, a word loop into local arrays then a 512-bit beat (gen_drain --link, tried first)
                                    2,075        24,728 / 24,963 / 16   (one array per input;
                                                 26,202 with one per pop site): Bambu makes
                                                 every local word array a small memory.
  4 inputs, W 16 / W' 4             769 / 1,487
The W' 4 drain's total is the same whatever the grp's W (only --skip differs), so against the
4-input 512-bit drains at W 8 / 16 / 32 (913 / 769 / 697) the narrow link costs 3.99 / 9.97 /
21.94 cycles a grp block = -2.00 + 2.99 x NWB (exact at all three; targets/rowsplit.py prices it).
"""
import argparse, pathlib, random, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from bambu_target import FLAGS, run_sh
from flow import MAX_PAIRS, tree_depth, words_after
ap = argparse.ArgumentParser()
ap.add_argument("--npos", type=int, default=3136)
ap.add_argument("--nchunk", type=int, default=9)
ap.add_argument("--nmb", type=int, default=8)
ap.add_argument("--nin", type=int, default=4)
ap.add_argument("--w", type=int, default=16)        # positions per input beat (grp wpack)
ap.add_argument("--adders", type=int, default=4)
ap.add_argument("--conv", default="union", choices=["union", "helper"])
ap.add_argument("--unswitch", action="store_true")
ap.add_argument("--wideacc", action="store_true")   # acc as W-wide words: 1 BRAM read + 1 write per beat
ap.add_argument("--skip", type=int, default=0)      # leading beats per input to discard (SWP grp beat 0)
ap.add_argument("--accw", type=int, default=0)      # positions per accumulator word (wide acc); 0 = W
ap.add_argument("--stream_last", action="store_true")  # the M-group's LAST chunk writes its outputs as it
                                   # computes them (no dump loop after it), so the output path overlaps
                                   # the compute; needs --unswitch --wideacc and W = 16 (one beat in, one out)
ap.add_argument("--partial", action="store_true")   # LINEAR positions (polar_512/padw): NPOS need not be a
                                   # multiple of 16; the last output beat of a column carries NPOS % 16
                                   # positions and zeros (accumulator words past NPOS are never written).
                                   # --stream_last then needs one block a pass (W = NPOS): its beat leaves
                                   # as NBO output beats, each the OR of its accumulator words
ap.add_argument("--body", default="shipped", choices=["shipped", "lean", "flow"])  # see lean_conv(), flow_conv()
ap.add_argument("--pp", type=int, default=4)        # --body lean: positions per iteration (divides W and 16)
ap.add_argument("--accmem", default="bram", choices=["bram", "distram"])  # --body lean: the accumulator's
                                   # memory. distram (LUT RAM, asynchronous read; Bambu --distram-threshold)
                                   # (MEASURED 2026-12-20: 3 states an iteration, Bambu orders the read and
                                   # the store of one memory into separate states -- dropped; kept for the record)
ap.add_argument("--slice", default="shift", choices=["shift", "select"])  # --body lean: how an iteration
                                   # takes its PP positions of the held beat (lean_conv's docstring)
ap.add_argument("--late_store", action="store_true")  # --body lean: store the accumulated word one iteration
                                   # later (from registers), so no add has to finish before the store in
                                   # the iteration it is computed: with fewer adders than adds (2 a unit)
                                   # the adds can fill both states of the iteration
ap.add_argument("--out", required=True)
a = ap.parse_args()
NPOS, NCH, NMB, NIN, W = a.npos, a.nchunk, a.nmb, a.nin, a.w
assert NPOS % W == 0 and (NPOS % 16 == 0 or a.partial) and NIN >= 1
FLOW = a.body == "flow"
assert not FLOW or (W == 2 and a.stream_last), "--body flow: gen_grp.py --flow's two-position words, --stream_last"


NB, NBO = NPOS // W, -(-NPOS // 16)
IB = 32 * W
AW = a.accw or W
assert W % AW == 0 and 16 % AW == 0
NPW = W // AW                      # accumulator words per input beat
AWB = 32 * AW
NACC = max(NB * NPW, NBO * 16 // AW)   # --partial: the last output beat reads words past NPOS (zeros)
d = pathlib.Path(a.out); d.mkdir(parents=True, exist_ok=True)

def tree(xs):
    """THE CONTRACT's balanced pairwise tree: neighbours paired, an odd last element carried up."""
    while len(xs) > 1:
        xs = [f"({xs[i]} + {xs[i+1]})" for i in range(0, len(xs) - 1, 2)] + ([xs[-1]] if len(xs) % 2 else [])
    return xs[0]

L = [f"/* drain{NIN}: one column, {NIN} row-group inputs, {W} positions per input beat,",
     f"   {NCH} chunks x {NMB} M-groups, {NPOS} positions. */",
     f"#define NPOS {NPOS}", f"#define NCHUNK {NCH}", f"#define NMB {NMB}", f"#define W {W}",
     f"#define NB {NB}", f"#define NBO {NBO}",
     f"typedef unsigned _BitInt({IB}) ib_t;", "typedef unsigned _BitInt(512) obeat_t;"]
if a.conv == "helper":
    L += ["static inline float u2f(unsigned u) { union { unsigned u; float f; } c; c.u = u; return c.f; }",
          "static inline unsigned f2u(float f) { union { unsigned u; float f; } c; c.f = f; return c.u; }"]
L += [f"#pragma HLS interface port = s{i} mode = fifo depth = 32" for i in range(NIN)]
SVOL = "volatile " if a.partial and a.stream_last else ""   # NBO output writes in one iteration: keep their order
L += ["#pragma HLS interface port = sout mode = fifo depth = 32",
      "void top_level(" + ", ".join([f"ib_t *s{i}" for i in range(NIN)] + [f"{SVOL}obeat_t *sout"]) + ")", "{",
      ((f"    static unsigned _BitInt({AWB}) acc_w[{NACC}];" if a.partial else
        f"    static unsigned _BitInt({AWB}) acc_w[NB * {NPW}];") if a.wideacc else "    static float acc[NPOS];")]
for sk in range(a.skip):
    # pop and discard: the SWP grp's beat 0 is a zero block. An unused read could be deleted
    # by the compiler (and then the drain would accumulate it), so the popped values feed a
    # test that is never true (they are 0 by construction) -- the pops stay in the RTL.
    L += [f"    ib_t dump{i}_{sk} = s{i}[{sk}];" for i in range(NIN)]
    acc0 = "acc_w[0] = 0;" if a.wideacc else "acc[0] = 0;"
    if a.stream_last and NCH == 1:
        # nothing ever READS the accumulator (the only pass is the last, which writes its
        # outputs as it computes them), so `acc_w[0] = 0` is a dead store: the compiler drops
        # it, the test and the pops with it, and the zero block is then consumed as data
        # (every output wrong, MEASURED 2026-11-14: /scratch/dguarnizo/polar_c/drain_unit/c1).
        # A FIFO push is observable: one more (never taken) beat on sout.
        acc0 = "sout[NMB * NBO] = 0;"
    L += ["    if ((" + " | ".join(f"(unsigned)dump{i}_{sk}" for i in range(NIN)) + f") == 1u) {acc0}"]
L += [
      "    for (int mb = 0; mb < NMB; mb++) {",
      "        for (int ps = 0; ps < NCHUNK; ps++) {",
      "            #pragma GCC unroll 1",
      "            for (int k = 0; k < NB; k++) {",
      f"                int ix = (mb * NCHUNK + ps) * NB + k + {a.skip};"]
L += [f"                ib_t b{i} = s{i}[ix];" for i in range(NIN)]
L += ["                union { float f; unsigned u; } c;"]
def body(first):
    out = []
    if a.wideacc:
        for h in range(NPW):
            if not first:
                out.append(f"                unsigned _BitInt({AWB}) old{h} = acc_w[k * {NPW} + {h}];")
            out.append(f"                unsigned _BitInt({AWB}) nw{h} = 0;")
    for j in range(W):
        sh = "" if j == 0 else f" >> {32*j}"
        names = []
        for i in range(NIN):
            out.append(f"                c.u = (unsigned)(b{i}{sh}); float x{i}_{j} = c.f;")
            names.append(f"x{i}_{j}")
        out.append(f"                float v{j} = {tree(names)};")
        if a.wideacc:
            h, jj = j // AW, j % AW
            sh2 = "" if jj == 0 else f" >> {32*jj}"
            sh3 = "" if jj == 0 else f" << {32*jj}"
            if first:
                out.append(f"                c.f = v{j}; nw{h} |= ((unsigned _BitInt({AWB}))c.u){sh3};")
            else:
                out.append(f"                c.u = (unsigned)(old{h}{sh2}); float o{j} = c.f;")
                out.append(f"                c.f = o{j} + v{j}; nw{h} |= ((unsigned _BitInt({AWB}))c.u){sh3};")
        else:
            out.append(f"                acc[k * W + {j}] = v{j};" if first else
                       f"                acc[k * W + {j}] = acc[k * W + {j}] + v{j};")
    if a.wideacc:
        for h in range(NPW):
            out.append(f"                acc_w[k * {NPW} + {h}] = nw{h};")
    return out
def slices(ind):
    """--partial --stream_last, one block a pass: the beat's NBO output beats, beat t the OR of its
    accumulator words nw[t*16/AW ..] (those past the beat's NPW words are zero), in order."""
    per, out = 16 // AW, []
    for t in range(NBO):
        hs = [h for h in range(t * per, (t + 1) * per) if h < NPW]
        out.append(f"{ind}sout[mb * NBO + {t}] = (obeat_t)nw{hs[0]}" + "".join(
            f" | ((obeat_t)nw{h} << {AWB * (h - hs[0])})" for h in hs[1:]) + ";")
    return out
if a.stream_last and a.body == "shipped":
    assert a.unswitch and a.wideacc and ((W == 16 and NPW * AW == 16) or (a.partial and NB == 1)), \
        "--stream_last needs --unswitch --wideacc, W = 16 (or --partial with one block a pass)"
if a.unswitch:
    # hoist the first-chunk test out of the position loop: two loops, no select inside
    del L[L.index("        for (int ps = 0; ps < NCHUNK; ps++) {"):]   # drop the generic loop header
    # stream_last with TWO passes: the peeled form below would leave the first-pass loop and
    # the last-pass loop as adjacent siblings with equal trip counts, and Bambu FUSES them into
    # one loop -- the two passes' FIFO pops then interleave (A0 B0 A1 B1 ...) and every output
    # is wrong (MEASURED 2026-11-14, --pretty-print of /scratch/dguarnizo/polar_c/drain_unit/c2:
    # one loop holding both passes' reads). So the last pass stays INSIDE the ps loop, as the
    # else branch, and the ps loop is not unrolled: the two k loops are never siblings.
    INNER_LAST = a.stream_last and NCH == 2
    L += (["        #pragma GCC nounroll"] if INNER_LAST else [])
    L += [("        for (int ps = 0; ps < NCHUNK - 1; ps++) {" if a.stream_last and not INNER_LAST else
           "        for (int ps = 0; ps < NCHUNK; ps++) {"),
          "            if (ps == 0) {",
          "            #pragma GCC unroll 1",
          "            for (int k = 0; k < NB; k++) {",
          f"                int ix = (mb * NCHUNK + ps) * NB + k + {a.skip};"]
    L += [f"                ib_t b{i} = s{i}[ix];" for i in range(NIN)]
    L += ["                union { float f; unsigned u; } c;"]
    L += body(True)
    L += ["            }", "            } else {",
          "            #pragma GCC unroll 1",
          "            for (int k = 0; k < NB; k++) {",
          f"                int ix = (mb * NCHUNK + ps) * NB + k + {a.skip};"]
    L += [f"                ib_t b{i} = s{i}[ix];" for i in range(NIN)]
    L += ["                union { float f; unsigned u; } c;"]
    if INNER_LAST:      # ps == 1 == NCHUNK - 1: the last pass, acc + v leaves at once
        L += [l for l in body(False) if not l.strip().startswith("acc_w[k *")]
        L += (slices("                ") if a.partial else
              ["                obeat_t ob = (obeat_t)nw0" + "".join(
                  f" | ((obeat_t)nw{h} << {AWB*h})" for h in range(1, NPW)) + ";",
               "                sout[mb * NBO + k] = ob;"])
    else:
        L += body(False)
    L += ["            }", "            }", "        }"]
    if a.stream_last and not INNER_LAST:
        # last chunk: acc + v (v alone when the M-group has a single chunk) leaves at once, one
        # output beat per input beat, in the same order the dump loop wrote them
        L += ["        #pragma GCC unroll 1",
              "        for (int k = 0; k < NB; k++) {",
              f"            int ix = (mb * NCHUNK + NCHUNK - 1) * NB + k + {a.skip};"]
        L += [f"            ib_t b{i} = s{i}[ix];" for i in range(NIN)]
        L += ["            union { float f; unsigned u; } c;"]
        L += [l[4:] for l in body(NCH == 1) if not l.strip().startswith("acc_w[k *")]
        L += (slices("            ") + ["        }"] if a.partial else
              ["            obeat_t ob = (obeat_t)nw0" + "".join(
                  f" | ((obeat_t)nw{h} << {AWB*h})" for h in range(1, NPW)) + ";",
               "            sout[mb * NBO + k] = ob;", "        }"])
for j in (range(W) if not a.unswitch else []):
    sh = "" if j == 0 else f" >> {32*j}"
    names = []
    for i in range(NIN):
        if a.conv == "helper":
            L.append(f"                float x{i}_{j} = u2f((unsigned)(b{i}{sh}));")
        else:
            L.append(f"                c.u = (unsigned)(b{i}{sh}); float x{i}_{j} = c.f;")
        names.append(f"x{i}_{j}")
    L.append(f"                float v{j} = {tree(names)};")
    L.append(f"                acc[k * W + {j}] = (ps == 0) ? v{j} : acc[k * W + {j}] + v{j};")
if not a.unswitch:
    L += ["            }", "        }"]
DUMP = ["        #pragma GCC nounroll",
      "        for (int k = 0; k < NBO; k++) {",
      "            obeat_t ob = 0;",
      "            union { float f; unsigned u; } c;"]
L0 = len(L)
if a.wideacc:
    L += DUMP
    per = 16 // AW
    L += [f"            ob |= ((obeat_t)acc_w[k * {per} + {i}]){'' if i == 0 else f' << {AWB*i}'};" for i in range(per)]
elif a.conv == "helper":
    L += DUMP
    L += [f"            ob |= ((obeat_t)f2u(acc[k * 16 + {j}])){'' if j == 0 else f' << {32*j}'};" for j in range(16)]
else:
    L += DUMP
    L += [f"            c.f = acc[k * 16 + {j}]; ob |= ((obeat_t)c.u){'' if j == 0 else f' << {32*j}'};" for j in range(16)]
L += ["            sout[mb * NBO + k] = ob;", "        }"]
if a.stream_last:
    del L[L0:]          # the outputs already left during the last chunk: no dump loop
L += ["    }", "}"]


def tree_levels(n):
    """THE CONTRACT's tree (tree() above) as levels: each a list of (i, j) pairs or (i,) carried up,
    over the previous level's nodes (level 0 = the n inputs)."""
    lv, m = [], n
    while m > 1:
        lv.append([(i, i + 1) for i in range(0, m - 1, 2)] + ([(m - 1,)] if m % 2 else []))
        m = len(lv[-1])
    return lv


def lean_conv():
    """--body lean: the drain with its adder tree pipelined ACROSS iterations (gen_grp.py's method).
    An iteration takes PP positions of the current beats (slice j of NSUB = W/PP) and does, for
    each of the PP lanes, level 1 of the tree on the new positions, level l on the registers level
    l-1 left in the previous iteration, and the accumulate of the positions whose tree finished
    in the previous iteration: PP x (G-1) + PP adds that never depend on each other, so Bambu can
    give each its own unit and the operator inputs need no mux. The accumulator is one word of
    PP positions per iteration (one read, one write): the word of the entry one stage from the
    accumulate is read ahead into a register, the accumulated word is stored (--late_store: one
    iteration later, from registers). The first pass adds its sum to -0.0 (the IEEE identity:
    -0 + v == v bit for bit for every non-NaN v), so the order of additions is THE CONTRACT's and
    no accumulator is ever cleared. The beats are popped at ONE site (top:), reached from the
    iteration that used a beat's last slice, from the write site and at an M-group's start; the
    slice is the beat's low PB bits with the beat shifted down PB bits an iteration (--slice
    shift) or a j-select of the held beat (--slice select). stream_last: the last pass's sums
    shift through M16 = 16/PP word registers (no mux) and leave through the write site (wc:) every
    16/PP entries (any W); dump mode empties the accumulator after each M-group once its last
    entries left the pipeline (LV bubble entries, addressed to a word the dump never reads)."""
    P = a.pp
    assert W % P == 0 and 16 % P == 0, "--pp must divide W and 16"
    NSUB, PB, M16 = W // P, 32 * P, 16 // P
    lv = tree_levels(NIN) or [[(0,)]]       # one input: a carried stage, so the read has a stage ahead
    LV = len(lv)
    NW = NPOS // P                          # accumulator words (entries) a pass
    assert NW >= 2, "the read-ahead needs two entries a pass"
    NE = NCH * NW                           # entries an M-group
    NWO = NBO * M16                         # words the dump reads (--partial: past NW they stay 0)
    DUMMY = NWO                             # the bubbles' word: never read by the dump
    ST = a.stream_last
    assert not (ST and NPOS % 16), "--body lean --stream_last needs NPOS % 16 == 0"
    LS = a.late_store or a.accmem == "distram"   # the store one iteration late: U, K{LV+1}
    LK = LV + 1 if LS else LV               # the stage whose key the store uses
    if LS:
        assert NW >= 3, "the late store (--late_store, --accmem distram) needs three entries a pass"
    # the M-group's last iteration (stream: one more bubble, so a write and the M-group end never
    # meet; late store: one more, for the store of the last entry)
    NEND = NE + LV if ST or LS else NE + LV - 1
    SEL = a.slice == "select"
    global DISTRAM_BITS
    DISTRAM_BITS = (NWO + 1) * PB if a.accmem == "distram" else 0   # Bambu --distram-threshold: the acc's bits
    K = [f"/* drain{NIN} (lean): one column, {NIN} row-group inputs, {W} positions per input beat,",
         f"   {P} positions an iteration, tree of {LV} stages pipelined across iterations,",
         f"   {NCH} chunks x {NMB} M-groups, {NPOS} positions. */",
         f"#define NPOS {NPOS}", f"#define NCHUNK {NCH}", f"#define NMB {NMB}", f"#define W {W}",
         f"#define NB {NB}", f"#define NBO {NBO}", f"#define PP {P}",
         f"typedef unsigned _BitInt({IB}) ib_t;", "typedef unsigned _BitInt(512) obeat_t;",
         f"typedef unsigned _BitInt({PB}) pw_t;"]
    K += [f"#pragma HLS interface port = s{i} mode = fifo depth = 32" for i in range(NIN)]
    K += ["#pragma HLS interface port = sout mode = fifo depth = 32",
          "void top_level(" + ", ".join([f"ib_t *s{i}" for i in range(NIN)] + ["obeat_t *sout"]) + ")", "{",
          f"    static pw_t acc[{NWO + 1}];",
          "    union { float f; unsigned u; } c;"]
    for sk in range(a.skip):                # the leading zero block(s): popped, kept by a never-true test
        K += [f"    ib_t dump{i}_{sk} = s{i}[{sk}];" for i in range(NIN)]
        keep = "sout[NMB * NBO] = 0;" if ST and NCH == 1 else "acc[0] = 0;"   # (shipped: why acc alone can be dead)
        K += ["    if ((" + " | ".join(f"(unsigned)dump{i}_{sk}" for i in range(NIN)) + f") == 1u) {keep}"]
    for l, lvl in enumerate(lv, 1):
        K.append("    " + " ".join(f"float R{l}_{t}_{i} = 0;" for t in range(P) for i in range(len(lvl))))
    K.append("    " + " ".join(f"float O{t} = 0;" for t in range(P)))
    if LS:
        K.append("    " + " ".join(f"unsigned U{t} = 0;" for t in range(P)))
    K.append("    " + " ".join(f"int K{o} = {DUMMY};" for o in range(1, LK + 1)) + " "
             + " ".join(f"int F{o} = 1;" for o in range(1, LV)) + " "
             + (" ".join(f"int Z{o} = 0;" for o in range(1, LV + 1)) if ST else ""))
    if ST:      # the output beat in words of PP positions, a shift register of M16 words (no logic)
        K.append("    " + " ".join(f"pw_t S{m} = 0;" for m in range(M16)))
    K.append("    " + " ".join(f"ib_t b{i};" for i in range(NIN)))
    K.append(f"    int n = 0, j = 0, k = 0, ps = 0, mb = 0, ix = {a.skip}, ob = 0, pe = 0, me = 0, wr = 0, wa = 0;")
    I = "    "
    K += ["  top:   /* the one pop site */",
          I + " ".join(f"b{i} = s{i}[ix];" for i in range(NIN)) + " ix++;",
          "  loop:  /* one iteration: PP positions enter, every stage advances */",
          "    {",
          f"{I}int vin = n < {NE};",
          f"{I}int kin = vin ? k : {DUMMY}, fin = ps == 0;"]
    if ST:
        K.append(f"{I}int zin = vin & (ps == NCHUNK - 1);")
    for i in range(NIN):
        if SEL:     # the slice j of the held beat: (unsigned) extractions only (a (pw_t)(b >> s) with
                    # s >= 256 is MISCOMPILED by Bambu 2024.10 at PB = 128, reads 0: l416s_p4)
            for t in range(P):
                alts = [f"(unsigned)(b{i}{'' if PB * q + 32 * t == 0 else f' >> {PB * q + 32 * t}'})"
                        for q in range(NSUB)]
                e = alts[-1]
                for q in range(NSUB - 2, -1, -1):
                    e = f"(j == {q}) ? {alts[q]} : {e}"
                K.append(f"{I}c.u = {e}; float y{i}_{t} = c.f;")
        else:       # the slice is the beat's LOW PB bits: the beat shifts down PB bits an iteration
            K.append(f"{I}pw_t x{i} = (pw_t)b{i};")
            for t in range(P):
                K.append(f"{I}c.u = (unsigned)(x{i}{'' if t == 0 else f' >> {32 * t}'}); float y{i}_{t} = c.f;")
    for l, lvl in enumerate(lv, 1):         # level l of the entry at offset l-1
        for t in range(P):
            src = (lambda q: f"y{q}_{t}") if l == 1 else (lambda q, l=l: f"R{l - 1}_{t}_{q}")
            for i, nd in enumerate(lvl):
                K.append(f"{I}float N{l}_{t}_{i} = " + (f"{src(nd[0])} + {src(nd[1])};" if len(nd) == 2
                                                        else f"{src(nd[0])};"))
    for t in range(P):                      # the accumulate of the entry at offset LV
        K.append(f"{I}c.f = O{t} + R{LV}_{t}_0; unsigned u{t} = c.u;")
    ka = "kin" if LV == 1 else f"K{LV - 1}"
    fs = "fin" if LV == 1 else f"F{LV - 1}"
    sv = "U" if LS else "u"
    word = lambda v: " | ".join(f"((pw_t){v}{t} << {32 * t})" if t else f"(pw_t){v}0" for t in range(P))
    K.append(f"{I}pw_t rd = acc[{ka}];   /* read ahead: the entry one stage from its accumulate */")
    K.append(f"{I}acc[K{LK}] = {word(sv)};")
    if ST:      # the last pass's sums shift into the output beat; it leaves after every 16/PP entries
        # (a 512-bit (S >> PB) | (x << 512 - PB) is a funnel shift to clang, which Bambu 2024.10 has
        # no unit for: "fshl_expr ... Vertices not completely allocated", n416s 2026-12-20)
        K.append(I + " ".join(f"S{m} = S{m + 1};" for m in range(M16 - 1)) + f" S{M16 - 1} = {word('u')};")
        K.append(f"{I}wr = Z{LV} & ((K{LV} & {M16 - 1}) == {M16 - 1});" if M16 > 1 else f"{I}wr = Z{LV};")
        # the write's index taken and advanced HERE: with `sout[ob]; ob++` at the write site clang put
        # ob + 1 and the address in a block of its own at loop:, a state on every pop (n48sh, 2026-12-20)
        K.append(f"{I}wa = ob; ob = ob + wr;")
    for t in range(P):
        K.append(f"{I}c.u = {fs} ? 0x80000000u : (unsigned)(rd{'' if t == 0 else f' >> {32 * t}'}); O{t} = c.f;")
    for l, lvl in enumerate(lv, 1):
        K.append(I + " ".join(f"R{l}_{t}_{i} = N{l}_{t}_{i};" for t in range(P) for i in range(len(lvl))))
    if LS:
        K.append(I + " ".join(f"U{t} = u{t};" for t in range(P)))
    if NSUB > 1 and not SEL:                # the next slice down (a pop overwrites the beat after its last)
        K.append(I + " ".join(f"b{i} = b{i} >> {PB};" for i in range(NIN)))
    K.append(I + " ".join(f"K{o} = K{o - 1};" for o in range(LK, 1, -1)) + " K1 = kin;"
             + "".join(f" F{o} = F{o - 1};" for o in range(LV - 1, 1, -1)) + (" F1 = fin;" if LV > 1 else "")
             + ("".join(f" Z{o} = Z{o - 1};" for o in range(LV, 1, -1)) + " Z1 = zin;" if ST else ""))
    K += [f"{I}pe = vin & (j == {NSUB - 1}) & (n < {NE - 1}); me = n == {NEND};",
          f"{I}int kw = k == {NW - 1};",
          f"{I}n = n + 1; j = (j == {NSUB - 1}) ? 0 : j + 1; k = kw ? 0 : k + 1; ps = ps + kw;",
          "    }"]
    if ST:
        K += [f"{I}if (wr) goto wc;"]
    K += [f"{I}if (pe) goto top;", f"{I}if (me) goto mend;", f"{I}goto loop;"]
    if ST:
        K += ["  wc:    /* the write site: one output beat of the last pass */",
              f"{I}sout[wa] = " + " | ".join(f"((obeat_t)S{m} << {PB * m})" if m else "(obeat_t)S0"
                                            for m in range(M16)) + ";",
              f"{I}if (pe) goto top;", f"{I}goto loop;"]
    K += ["  mend:  /* the M-group's last entry left the pipeline */"]
    if not ST:
        K += ["    #pragma GCC nounroll",
              "    for (int q = 0; q < NBO; q++) {",
              "        sout[ob] = " + " | ".join(f"((obeat_t)acc[q * {M16} + {h}] << {PB * h})" if h else
                                                f"(obeat_t)acc[q * {M16}]" for h in range(M16)) + ";",
              "        ob++;", "    }"]
    K += ["    mb++;", "    if (mb == NMB) return;",
          "    n = 0; j = 0; k = 0; ps = 0;", "    goto top;", "}"]
    return K


def flow_conv():
    """--body flow: the lean drain fed two positions at a time (gen_grp.py --flow): EVERY iteration pops one
    64-bit word from each of the NIN inputs, so there is no held beat, no slice and no pop site: 2 states an
    iteration = 1 cycle a position, exactly the grp's pace. The stream is LEAD leading words of the grp's empty
    pipeline (--skip), the NMB x NCHUNK x NPOS/2 entries, and words_after() more that flush this pipeline: the
    counters run one 'group' of --skip entries before the M-groups and one of words_after() after them, whose
    sums are never written out. The last pass's sums shift through 8 words and leave every 8 entries; with
    --partial the last beat of an M-group leaves when its first word reaches the bottom, 8 - (entries mod 8)
    entries into the next group: its slots past NPOS carry sums of those entries (the host drops them)."""
    PB, M16 = 64, 8
    lv = tree_levels(NIN) or [[(0,)]]
    LV = len(lv)
    assert LV == tree_depth(NIN)
    NW = NPOS // 2                          # entries a pass
    NE = NCH * NW                           # entries an M-group
    X = words_after(NPOS, NIN)
    PART = NW % M16                         # entries in an M-group's last, partial output beat
    LK = LV
    # the accumulator: the entries pass by in the same order every pass, so a sum is needed exactly NW - 1
    # iterations after it is made: a delay line of NW - 1 words (Vivado: SRL32s), no address. A BRAM costs a third
    # state an iteration (MEASURED 2026-12-21: Bambu keeps its read and write out of the states the pops wait in)
    assert 2 <= NW <= MAX_PAIRS and NCH >= 2, f"--body flow: 4..{2 * MAX_PAIRS} positions (its accumulator is a delay line)"
    K = [f"/* drain{NIN} (flow): one column, {NIN} row-group inputs, 2 positions a word and an iteration,",
         f"   tree of {LV} stages pipelined across iterations, {NCH} chunks x {NMB} M-groups, {NPOS} positions. */",
         f"#define NPOS {NPOS}", f"#define NCHUNK {NCH}", f"#define NMB {NMB}", f"#define NBO {NBO}",
         f"typedef unsigned _BitInt({IB}) ib_t;", "typedef unsigned _BitInt(512) obeat_t;"]
    K += [f"#pragma HLS interface port = s{i} mode = fifo depth = 32" for i in range(NIN)]
    K += ["#pragma HLS interface port = sout mode = fifo depth = 32",
          "void top_level(" + ", ".join([f"ib_t *restrict s{i}" for i in range(NIN)] + ["obeat_t *restrict sout"]) + ")", "{",
          "    union { float f; unsigned u; } c;"]
    for l, lvl in enumerate(lv, 1):
        K.append("    " + " ".join(f"float R{l}_{t}_{i} = 0;" for t in range(2) for i in range(len(lvl))))
    K.append("    float O0 = 0, O1 = 0;")
    K.append("    " + " ".join(f"ib_t A{m};" for m in range(NW - 1)) + "   /* no reset: SRLs; the first pass ignores them */")
    K.append("    " + " ".join(f"int K{o} = 0;" for o in range(1, LK + 1)) + " "
             + " ".join(f"int F{o} = 1;" for o in range(1, LV)) + " "
             + " ".join(f"int Z{o} = 0;" for o in range(1, LV + 1))
             + (" " + " ".join(f"int Y{o} = 0;" for o in range(1, LV + 1)) if PART else ""))
    K.append("    " + " ".join(f"ib_t S{m};" for m in range(M16)))
    K.append("    " + " ".join(f"ib_t n{i} = s{i}[0];" for i in range(NIN)))
    K.append(f"    int n = 0, k = 0, ps = 0, mb = -1, lim = {a.skip - 1}, ix = 1, ob = 0, me = 0, wr = 0, wa = 0;")
    I = "    "
    K += ["  loop:  /* one iteration: 2 positions enter, every stage advances */", "    {"]
    K.append(I + " ".join(f"ib_t x{i} = n{i}; n{i} = s{i}[ix];" for i in range(NIN)) + " ix++;")
    K.append(f"{I}int fin = ps == 0, zin = (ps == NCHUNK - 1);" + (" int yin = fin & (mb > 0);" if PART else ""))
    for i in range(NIN):
        for t in range(2):
            K.append(f"{I}c.u = (unsigned)(x{i}{'' if t == 0 else ' >> 32'}); float y{i}_{t} = c.f;")
    for l, lvl in enumerate(lv, 1):
        for t in range(2):
            src = (lambda q: f"y{q}_{t}") if l == 1 else (lambda q, l=l: f"R{l - 1}_{t}_{q}")
            for i, nd in enumerate(lvl):
                K.append(f"{I}float N{l}_{t}_{i} = " + (f"{src(nd[0])} + {src(nd[1])};" if len(nd) == 2
                                                        else f"{src(nd[0])};"))
    for t in range(2):
        K.append(f"{I}c.f = O{t} + R{LV}_{t}_0; unsigned u{t} = c.u;")
    word = lambda v: f"(ib_t){v}0 | ((ib_t){v}1 << 32)"
    K.append(f"{I}ib_t rd = A0;   /* the previous pass's sum of the entry one stage from its accumulate */")
    K.append(I + " ".join(f"A{m} = A{m + 1};" for m in range(NW - 2)) + f" A{NW - 2} = {word('u')};")
    K.append(I + " ".join(f"S{m} = S{m + 1};" for m in range(M16 - 1)) + f" S{M16 - 1} = {word('u')};")
    K.append(f"{I}wr = (Z{LV} & ((K{LV} & {M16 - 1}) == {M16 - 1}))"
             + (f" | (Y{LV} & (K{LV} == {M16 - PART - 1}))" if PART else "") + ";")
    K.append(f"{I}wa = ob; ob = ob + wr;")
    fs = "fin" if LV == 1 else f"F{LV - 1}"
    for t in range(2):
        K.append(f"{I}c.u = {fs} ? 0x80000000u : (unsigned)(rd{'' if t == 0 else ' >> 32'}); O{t} = c.f;")
    for l, lvl in enumerate(lv, 1):
        K.append(I + " ".join(f"R{l}_{t}_{i} = N{l}_{t}_{i};" for t in range(2) for i in range(len(lvl))))
    pipe = lambda c0, v, top: "".join(f" {c0}{o} = {c0}{o - 1};" for o in range(top, 1, -1)) + (f" {c0}1 = {v};" if top else "")
    K.append(I.rstrip() + "   " + pipe("K", "k", LK) + pipe("F", "fin", LV - 1) + pipe("Z", "zin", LV)
             + (pipe("Y", "yin", LV) if PART else ""))
    K += [f"{I}me = n == lim;", f"{I}int kw = k == {NW - 1};",
          f"{I}n = n + 1; k = kw ? 0 : k + 1; ps = ps + kw;", "    }",
          # ONE branch at the iteration's end (a second test is a block of its own: 3 states an iteration)
          f"{I}if (wr | me) goto ev;", f"{I}goto loop;",
          "  ev:    /* one output beat of the last pass, or a group's end */",
          f"{I}if (wr) sout[wa] = " + " | ".join(f"((obeat_t)S{m} << {PB * m})" if m else "(obeat_t)S0" for m in range(M16)) + ";",
          f"{I}if (!me) goto loop;",
          "         /* a group's last entry entered: the leading words, an M-group, the flush */",
          f"{I}mb++;", f"{I}if (mb > NMB) return;", f"{I}n = 0; k = 0; ps = 0; lim = (mb == NMB) ? {X - 1} : {NE - 1};",
          f"{I}goto loop;", "}"]
    return K


DISTRAM_BITS = 0
if a.body == "lean":
    L = lean_conv()
if FLOW:
    L = flow_conv()
(d / "conv.c").write_text("\n".join(L) + "\n")

# testbench: random floats on a coarse grid (exact in fp32 regardless of order? no --
# compute the expected value with the SAME expression order in C, so equality is exact)
T = ["#include <stdio.h>", "#include <stdlib.h>",
     f"typedef unsigned _BitInt({IB}) ib_t;", "typedef unsigned _BitInt(512) obeat_t;",
     f"#define NPOS {NPOS}", f"#define NCHUNK {NCH}", f"#define NMB {NMB}", f"#define W {W}",
     f"#define NB {NB}", f"#define NBO {NBO}", f"#define NIN {NIN}",
     "void top_level(" + ", ".join([f"ib_t *s{i}" for i in range(NIN)] + [f"{SVOL}obeat_t *sout"]) + ");",
     "static float rnd(void){ return (float)((rand() % 2001) - 1000) / 64.0f; }",
     "int main(void){"]
XW = words_after(NPOS, NIN) + 1 if FLOW else 0      # flow: the words after the last entry (one more: read ahead)
if FLOW:
    T = [t.replace("ib_t *s", "ib_t *restrict s").replace("*sout", "*restrict sout") if t.startswith("void top") else t for t in T]
T += [f"  static ib_t s{i}[NMB*NCHUNK*NB + {a.skip + XW}];" for i in range(NIN)]
T += ["  static float x[NIN][NMB][NCHUNK][NPOS];", "  static obeat_t sout[NMB*NBO];", "  srand(5);",
      "  for(int i=0;i<NIN;i++) for(int mb=0;mb<NMB;mb++) for(int ps=0;ps<NCHUNK;ps++) for(int p=0;p<NPOS;p++) x[i][mb][ps][p]=rnd();",
      "  union { float f; unsigned u; } c;",
      "  for(int mb=0;mb<NMB;mb++) for(int ps=0;ps<NCHUNK;ps++) for(int k=0;k<NB;k++){"]
for i in range(NIN):
    T += [f"    {{ ib_t b=0; for(int j=0;j<W;j++){{ c.f=x[{i}][mb][ps][k*W+j]; b|=((ib_t)c.u)<<(32*j); }}",
          f"      s{i}[(mb*NCHUNK+ps)*NB+k+{a.skip}]=b; }}"]
T += ["  }",
      "  top_level(" + ", ".join([f"s{i}" for i in range(NIN)] + ["sout"]) + ");",
      "  long bad=0, n=0;",
      "  for(int mb=0;mb<NMB;mb++) for(int p=0;p<NPOS;p++){",
      "    float acc=0;",
      "    for(int ps=0;ps<NCHUNK;ps++){"]
xs = [f"x[{i}][mb][ps][p]" for i in range(NIN)]
T += [f"      float v = {tree(xs)};",
      "      acc = (ps==0) ? v : acc + v; }",
      "    c.u = (unsigned)(sout[mb*NBO + p/16] >> (32*(p%16)));",
      "    if (c.f != acc) bad++; n++; }",
      *([f"  for(int mb=0;mb<NMB;mb++) for(int p=NPOS;p<NBO*16;p++){{ if((unsigned)(sout[mb*NBO + p/16] >> (32*(p%16)))) bad++; n++; }}"]
        if NBO * 16 > NPOS and not FLOW else []),
      '  printf("%s  %ld/%ld outputs exact\\n", bad?"FAIL":"PASS", n-bad, n);',
      "  return bad!=0; }"]
(d / "tb.c").write_text("\n".join(T) + "\n")
nin_sz = (NMB * NCH * NB + a.skip + XW) * IB // 8
sz = " ".join([f"--tb-param-size=s{i}:{nin_sz}" for i in range(NIN)] + [f"--tb-param-size=sout:{NMB*NBO*64}"])
(d / "run.sh").write_text(run_sh(d, f"timeout 14400 nice -n 10 {FLAGS} \\\n"
                                    f"  --pipelining=__float -C=__float_adde8m23b_127nih={a.adders} \\\n"
                                    + (f"  --distram-threshold={DISTRAM_BITS} \\\n" if DISTRAM_BITS else "")
                                    + f"  --generate-tb=tb.c {sz} --simulate --simulator=VERILATOR > df.log 2>&1\n"))
print(f"{d}: drain{NIN} W={W} NPOS={NPOS} NCHUNK={NCH} NMB={NMB} adders={a.adders}")
