#!/usr/bin/env python3
"""afeed for ONE row group: the group's 16-channel chunks (one 512-bit beat at a pixel), on-chip.

Generalised for the design flow (stage 2). --pairs is THE CONTRACT's group_pairs[g]: the
(chunk, r, s) pairs this group computes, one per pass, in pass order. The afeed holds every
chunk the list names (buffer slots in order of first appearance) and streams, for every pass,
the input window of that pair's tap:   word(p, q) = buf[slot * H*WD + (p + r) * WD + q + s].

The C depends only on the group's LOCAL table (slot, r, s): two groups whose lists differ only
in which chunks fill the slots generate the same module (stage 2 runs Bambu once for them).
Two emissions of the same stream:
  * the list is "every tap of every chunk, chunk-major, r then s" (each group one chunk with
    all its taps temporal, or --nchunk chunks): the loop nest (mb, [ch,] rk, s, p, q) of the
    shipped afeed, byte-identical to /scratch/dguarnizo/gen_afeed_wide.py (rsp80 / rsl / rsn)
    with one chunk and to the design flow's --nchunk afeed with several;
  * any other list (taps split across groups, chunks shared, any order): a loop over the
    pairs with each pair's window offset from a constant table, BASE[j] = slot*H*WD + r*WD + s.

WHY. Row-split geometry: each row group owns DIFFERENT (chunk, tap) pairs, so each group gets
its own afeed and the afeed writes exactly ONE fifo. That makes `volatile` on the fifo pointer
cost nothing extra: it serialises the K writes per iteration in program order, which a single
fifo port does anyway -- and it is what keeps them in order (Bambu reorders same-port fifo
writes whose data come from bounded BRAM reads: emission [1,2,3,4,5,0,6,7], 2026-11-05).

POSITION FLOW (--flow, 2026-12-21, with gen_grp.py --ctrl flow; --linear NC, --pack 2). The K-position iteration above
needs K/2 pushes from K registers: a K/2-way mux of 1,024 bits in front of the fifo, and a state of enables per word
(OOC, K 14: 8,195 LUT, 12,810 FF; 55.44 cycles a pass of 50 positions). Here an iteration is two pairs: it pushes the
pairs read by the iteration before (4 registers, a 2-way mux) and reads the next two, the even position of a pair
from one copy of the buffer and the odd from the other: 4 states an iteration (a BRAM read takes two states more than
its address; one pair an iteration needs 3 states, 1.5 cycles a position), 1.0 cycle a position with no pass head. Four
(address, column) counters walk the row-major positions four at a time and step over a pass's end into the next pair's
window (BASE, read ahead). ONE loop sends everything: a dummy pass (the flow grp's first; its data are never used), the
stream, and the tail (the walk runs on into the first pair's window; the grp multiplies it by zero weights): a
second push site, or zero words, would put a wide mux in front of the fifo.

LAYOUT. One 512-bit word per pixel: buf[slot*H*WD + h*WD + w] = x[16c..16c+15][h][w] for the
chunk c in that slot. The host's raw beat b is exactly that word, so the loader is a plain
copy (no unpacking). Masters: raw beat b lives on master b % M at index b / M; the raw array
is zero-padded to a multiple of M beats (the pad is loaded, never streamed).
"""
import argparse, json, pathlib, re, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from bambu_target import FLAGS, run_sh

ap = argparse.ArgumentParser()
ap.add_argument("--P", type=int, default=56); ap.add_argument("--Q", type=int, default=56)
ap.add_argument("--R", type=int, default=3); ap.add_argument("--S", type=int, default=3)
ap.add_argument("--nmb", type=int, default=8)         # M-groups the stream is replayed for
ap.add_argument("--masters", type=int, default=2)
ap.add_argument("--k", type=int, default=28)          # positions per streaming iteration
ap.add_argument("--line", type=int, default=0)        # loader cache line (0 = none)
ap.add_argument("--novol", action="store_true")       # control: no volatile
ap.add_argument("--pack", type=int, default=1)        # positions per fifo word (1 or 2)
ap.add_argument("--cidx", action="store_true")       # write o[0] every time (volatile fifo: index ignored)
ap.add_argument("--tail", type=int, default=0)        # dummy zero positions appended (SWP grp extra block)
ap.add_argument("--nchunk", type=int, default=0)      # chunks this afeed holds, all taps of each (0 = 1)
ap.add_argument("--pairs", default="")               # JSON [[chunk, r, s], ...] in pass order (THE CONTRACT)
ap.add_argument("--linear", type=int, default=0)     # LINEAR positions (polar_512/padw): stream NC = --linear
                                                     # positions a pass in row-major order n = p*Q + q, pairs
                                                     # (2i, 2i+1) packed across output-row boundaries; position
                                                     # n >= P*Q reads the zero rows the host appends (input rows
                                                     # ceil(NC/Q) + R - 1). 0 = the 2-D grid P x Q (Q even)
ap.add_argument("--flow", action="store_true")       # one position PAIR an iteration, the position flow's afeed (docstring)
ap.add_argument("--out", required=True)
a = ap.parse_args()
NC = a.linear
if NC:
    assert NC % 2 == 0 and NC >= a.P * a.Q, f"--linear {NC}: even, and covers the P*Q = {a.P * a.Q} positions"
    PI = -(-NC // a.Q)                    # output rows the stream touches (the last may be partial / padding)
else:
    PI = a.P
H, WD = PI + a.R - 1, a.Q + a.S - 1
NRAW = H * WD; M, K = a.masters, a.k

# ---- the group's pairs -> buffer slots and the pass table
if a.pairs:
    if a.nchunk:
        sys.exit("--pairs and --nchunk are exclusive: the pairs name the chunks")
    pairs = [tuple(int(v) for v in p) for p in json.loads(a.pairs)]
    if not pairs or any(len(p) != 3 for p in pairs):
        sys.exit(f"--pairs must be a non-empty list of [chunk, r, s]: {a.pairs[:80]}")
    if len(set(pairs)) != len(pairs):
        sys.exit("--pairs names a (chunk, r, s) pair twice")
    for c, r, s in pairs:
        if c < 0 or not 0 <= r < a.R or not 0 <= s < a.S:
            sys.exit(f"pair ({c}, {r}, {s}) is outside chunk >= 0, r < {a.R}, s < {a.S}")
    CHUNKS = list(dict.fromkeys(c for c, _, _ in pairs))      # slot order = first appearance
    SLOT = {c: i for i, c in enumerate(CHUNKS)}
    LOCAL = [(SLOT[c], r, s) for c, r, s in pairs]
else:
    CHUNKS = list(range(a.nchunk or 1))
    LOCAL = [(sl, r, s) for sl in range(len(CHUNKS)) for r in range(a.R) for s in range(a.S)]
NCH = len(CHUNKS); NPG = len(LOCAL)
REGULAR = LOCAL == [(sl, r, s) for sl in range(NCH) for r in range(a.R) for s in range(a.S)]
PK = a.pack; assert PK in (1, 2) and K % PK == 0
OW = 512 * PK
if NC:
    # a SEGMENT is the run of positions whose word offsets are fixed: one output row (Q even) or
    # two (Q odd: positions of row p+1 follow row p's, offset WD - Q further); NSEG whole segments
    # (stride SR rows) then a REMAINDER of RM positions (one peeled iteration).
    SL = a.Q if a.Q % 2 == 0 else 2 * a.Q
    SR = SL // a.Q
    NSEG, RM = NC // SL, NC % SL
    assert SL % K == 0 and (a.Q % 2 == 0 or K == SL), (f"--linear: K = {K} must divide the segment of {SL} positions "
                                                       f"(odd Q: K = 2Q, i.e. Q <= 7 with K <= 14)")
    assert RM % 2 == 0
    def OFF(j):                            # word offset of position j of a segment from its first
        return (j // a.Q) * WD + j % a.Q
else:
    assert a.Q % K == 0, f"Q = {a.Q} is not a multiple of K = {K}"
NTOT = -(-(NCH * NRAW) // M) * M          # raw beats loaded: whole rounds of M masters
NPASS = a.nmb * NPG; NBEAT = NPASS * (NC or a.P * a.Q)
vol = "" if a.novol else "volatile "
d = pathlib.Path(a.out); d.mkdir(parents=True, exist_ok=True)
if REGULAR:
    L = ([f"/* afeed_wide: one channel group, {H}x{WD} pixels in one 512-bit BRAM array.",
          f"   Prologue {NTOT} raw beats over {M} masters; stream {NPASS} passes x {a.P}x{a.Q}",
          f"   = {NBEAT} beats, {K} per iteration, to ONE {vol.strip() or 'non-volatile'} fifo. */",
          f"#define NRAW {NTOT}"] if NCH == 1 else
         [f"/* afeed_wide: {NCH} channel groups, {NCH} x {H}x{WD} pixels in one 512-bit BRAM array.",
          f"   Prologue {NTOT} raw beats over {M} masters; stream {NPASS} passes x {a.P}x{a.Q}",
          f"   = {NBEAT} beats, {K} per iteration, to ONE {vol.strip() or 'non-volatile'} fifo. */",
          f"#define NRAW {NTOT}"]) + ["typedef unsigned _BitInt(512) beat_t;", f"typedef unsigned _BitInt({OW}) obeat_t;"]
else:
    L = [f"/* afeed_wide: {NCH} channel chunk slot{'s' if NCH > 1 else ''}, {NCH} x {H}x{WD} pixels in one 512-bit BRAM array.",
         f"   Prologue {NTOT} raw beats over {M} masters; stream {NPASS} passes ({a.nmb} M-groups x {NPG} (chunk, tap)",
         f"   pairs) x {a.P}x{a.Q} = {NBEAT} beats, {K} per iteration, to ONE {vol.strip() or 'non-volatile'} fifo. */",
         f"#define NRAW {NTOT}", f"#define NPG {NPG}",
         "typedef unsigned _BitInt(512) beat_t;", f"typedef unsigned _BitInt({OW}) obeat_t;"]
for m in range(M):
    L.append(f"#pragma HLS interface port = d{m} mode = m_axi offset = direct bundle = gmem{m}")
    if a.line:
        L.append(f"#pragma HLS cache bundle = gmem{m} line_count=4 line_size={a.line} bus_size = 512 ways = 1")
L.append("#pragma HLS interface port = o mode = fifo depth = 32")
if not REGULAR:
    L += ["/* pass j of an M-group computes pair j = (slot, r, s): its window starts at buf[BASE[j]],",
          "   BASE[j] = slot * " + f"{NRAW} + r * {WD} + s. Pairs (slot, r, s): " +
          " ".join(f"({sl},{r},{s})" for sl, r, s in LOCAL) + " */",
          "static const int BASE[NPG] = {" + ", ".join(str(sl * NRAW + r * WD + s) for sl, r, s in LOCAL) + "};"]
L += ["void top_level(" + ", ".join([f"beat_t *d{m}" for m in range(M)] + [f"{vol}obeat_t *o"]) + ")", "{",
      "    static beat_t buf[NRAW];",
      "    #pragma GCC nounroll",
      f"    for (int k = 0; k < NRAW / {M}; k++) {{"]
L += [f"        beat_t r{m} = d{m}[k];" for m in range(M)]
L += [f"        buf[k * {M} + {m}] = r{m};" for m in range(M)]
L += ["    }",
      "    #pragma GCC nounroll",
      f"    for (int mb = 0; mb < {a.nmb}; mb++) {{"]
if NC:
    assert PK == 2 and not a.cidx, "--linear packs two positions a word (--pack 2)"
    if REGULAR:
        if NCH > 1:
            L += ["    #pragma GCC nounroll", f"    for (int ch = 0; ch < {NCH}; ch++) {{"]
        L += ["     #pragma GCC nounroll", f"     for (int rk = 0; rk < {a.R}; rk++) {{",
              "      #pragma GCC nounroll", f"      for (int s = 0; s < {a.S}; s++) {{"]
        B0 = "(rk) * " + str(WD) + " + s" if NCH == 1 else f"ch * {NRAW} + rk * {WD} + s"
        PX = "((mb * " + str(a.R) + " + rk) * " + str(a.S) + " + s)" if NCH == 1 else \
             f"(((mb * {NCH} + ch) * {a.R} + rk) * {a.S} + s)"
        CLOSE = ["      }", "     }"] + (["    }"] if NCH > 1 else []) + ["    }"]
    else:
        L += ["     #pragma GCC nounroll", "     for (int j = 0; j < NPG; j++) {", "      int base = BASE[j];"]
        B0, PX = "base", "(mb * NPG + j)"
        CLOSE = ["     }", "    }"]
    def emit(n, ad, ix):
        out = [f"          int ad = {ad};", f"          int ix = {ix};"]
        out += [f"          beat_t b{j} = buf[ad + {OFF(j)}];" for j in range(n)]
        out += [f"          o[ix / 2 + {j//2}] = (obeat_t)b{j} | ((obeat_t)b{j+1} << 512);" for j in range(0, n, 2)]
        return out
    L += [f"       /* {NC} linear positions: {NSEG} segments of {SL} (rows of {SR} x {a.Q}, word offsets fixed)"
          + (f" + {RM} more" if RM else "") + " */"]
    if NSEG:
        L += ["       #pragma GCC nounroll", f"       for (int sg = 0; sg < {NSEG}; sg++) {{"]
        if K == SL:
            L += ["        {"] + emit(K, f"{B0} + sg * {SR * WD}", f"{PX} * {NC} + sg * {SL}") + ["        }"]
        else:
            L += ["        #pragma GCC unroll 1", f"        for (int q = 0; q < {SL}; q += {K}) {{"] \
                 + emit(K, f"{B0} + sg * {SR * WD} + q", f"{PX} * {NC} + sg * {SL} + q") + ["        }"]
        L += ["       }"]
    if RM:
        L += ["       {   /* the remainder: the last positions, one iteration */"] \
             + emit(RM, f"{B0} + {NSEG * SR * WD}", f"{PX} * {NC} + {NSEG * SL}") + ["       }"]
    L += CLOSE
else:
    if REGULAR:
        if NCH > 1:
            L += ["    #pragma GCC nounroll",
                  f"    for (int ch = 0; ch < {NCH}; ch++) {{"]
        L += ["     #pragma GCC nounroll",
              f"     for (int rk = 0; rk < {a.R}; rk++) {{",
              "      #pragma GCC nounroll",
              f"      for (int s = 0; s < {a.S}; s++) {{",
              "       #pragma GCC nounroll",
              f"       for (int p = 0; p < {a.P}; p++) {{",
              "        #pragma GCC unroll 1",
              f"        for (int q = 0; q < {a.Q}; q += {K}) {{",
              (f"          int ad = (p + rk) * {WD} + s + q;" if NCH == 1 else
               f"          int ad = ch * {NRAW} + (p + rk) * {WD} + s + q;"),
              (f"          int ix = (((mb * {a.R} + rk) * {a.S} + s) * {a.P} + p) * {a.Q} + q;" if NCH == 1 else
               f"          int ix = ((((mb * {NCH} + ch) * {a.R} + rk) * {a.S} + s) * {a.P} + p) * {a.Q} + q;")]
    else:
        L += ["     #pragma GCC nounroll",
              "     for (int j = 0; j < NPG; j++) {",
              "      int base = BASE[j];",
              "       #pragma GCC nounroll",
              f"       for (int p = 0; p < {a.P}; p++) {{",
              "        #pragma GCC unroll 1",
              f"        for (int q = 0; q < {a.Q}; q += {K}) {{",
              f"          int ad = base + p * {WD} + q;",
              f"          int ix = ((mb * NPG + j) * {a.P} + p) * {a.Q} + q;"]
    L += [f"          beat_t b{j} = buf[ad + {j}];" for j in range(K)]
    if PK == 1 and a.cidx:
        assert not a.novol
        L += [f"          o[0] = b{j};" for j in range(K)]
    elif PK == 1:
        L += [f"          o[ix + {j}] = b{j};" for j in range(K)]
    else:
        L += [f"          o[ix / 2 + {j//2}] = (obeat_t)b{j} | ((obeat_t)b{j+1} << 512);" for j in range(0, K, 2)]
    if REGULAR:
        L += ["        }", "       }", "      }", "     }", "    }"] + (["    }"] if NCH > 1 else [])
    else:
        L += ["        }", "       }", "     }", "    }"]
if a.flow:      # replaces the stream above: the lead, the load, one loop over the pairs, the tail
    assert NC and PK == 2 and a.tail % 2 == 0 and a.Q >= 2, "--flow: linear positions, --pack 2"
    NP = NC // 2
    BASES = [sl * NRAW + r * WD + s for sl, r, s in LOCAL]
    i = next(k for k, x in enumerate(L) if x.startswith("void top_level("))
    j = next(k for k, x in enumerate(L) if x.startswith(f"    for (int mb = 0;")) - 1        # its "nounroll" pragma
    load = [re.sub(r"buf\[(.*?)\] = (r\d+);", r"buf[\1] = \2; buf2[\1] = \2;", x) for x in L[i + 3:j]]   # both copies
    L = [f"/* afeed_flow: {NCH} channel chunk slot{'s' if NCH > 1 else ''}, {NCH} x {H}x{WD} pixels in one 512-bit BRAM array.",
         f"   {NTOT} raw beats over {M} masters, then 1 dummy pass, {NPASS} passes ({a.nmb} M-groups x {NPG} (chunk, tap) pairs)",
         f"   of {NC} linear positions and {a.tail // 2} words more, two pairs an iteration. */"] + \
        [x for x in L[:i] if x.startswith(("#", "typedef"))]
    if not any(x.startswith("#define NPG") for x in L):
        L.insert(4, f"#define NPG {NPG}")
    L += ["/* pass j of an M-group: the window of pair j = (slot, r, s) starts at buf[BASE[j]] */",
          "static const int BASE[NPG] = {" + ", ".join(map(str, BASES)) + "};",
          "void top_level(" + ", ".join([f"beat_t *d{m}" for m in range(M)] + ["obeat_t *restrict o"]) + ")", "{",
          "    static beat_t buf[NRAW], buf2[NRAW];   /* two copies: the even and the odd position of a pair */",
          ]
    L += load
    U, TP = 2, (NPASS + 1) * NP + a.tail // 2    # pairs an iteration; pairs in all: a dummy pass, the stream, the tail
    assert 2 * U <= a.Q and TP % U == 0 and NP > U, "--flow: Q >= 4 and an even count of words (rowsplit/flow.py's tail)"
    def walk(k):
        """position k of an iteration's 2U walks on by 2U positions: into the next row (column + 2U - Q), or past
        the pass end into the next pair's window"""
        return (f"        w = n >= {NC - 2 * U - k}; c = q{k} >= {a.Q - 2 * U}; "
                f"x{k} = w ? nx + (n - {NC - 2 * U - k}) : x{k} + (c ? {2 * U + WD - a.Q} : {2 * U}); "
                f"q{k} = w ? n - {NC - 2 * U - k} : c ? q{k} - {a.Q - 2 * U} : q{k} + {2 * U};")
    P0 = [divmod(2 * U + k, a.Q) for k in range(2 * U)]       # the dummy pass from its third word: the first two are junk
    L += ["    beat_t r0, r1, r2, r3;",
          "    " + " ".join(f"int x{k} = {BASES[0] + p * WD + q}, q{k} = {q};" for k, (p, q) in enumerate(P0)),
          f"    int n = {2 * U}, j = 0, nx = {BASES[0]}, w, c;   /* n: position of the iteration's first in its pass */",
          "    #pragma GCC nounroll",
          f"    for (int t = 0; t < {TP // U}; t++) {{   /* push the {U} pairs read before, read the next {U} */"]
    L += [f"        o[t * {U} + {k}] = (obeat_t)r{2 * k} | ((obeat_t)r{2 * k + 1} << 512);" for k in range(U)]
    L += ["        r0 = buf[x0]; r1 = buf2[x1]; r2 = buf[x2]; r3 = buf2[x3];"]
    L += [walk(k) for k in range(2 * U)]
    L += [f"        w = n >= {NC - 2 * U}; n = w ? n - {NC - 2 * U} : n + {2 * U};",
          "        nx = BASE[j]; j = !w ? j : j == NPG - 1 ? 0 : j + 1;", "    }"]
elif a.tail:
    assert a.tail % PK == 0
    L += [f"    o[{NBEAT // PK} + {t}] = 0;   /* dummy: consumed by the grp's extra (pipeline-drain) block */"
          for t in range(a.tail // PK)]
L += ["}"]
(d / "conv.c").write_text("\n".join(L) + "\n")

# ---- module test (Bambu's own testbench, run by run.sh): the stream, word by word
LEAD = NC // 2 if a.flow else 0
T = ["#include <stdio.h>", "#include <stdlib.h>", "typedef unsigned _BitInt(512) beat_t;", f"typedef unsigned _BitInt({OW}) obeat_t;",
     f"#define H {H}", f"#define WD {WD}", f"#define NRAW {NTOT}", f"#define NBEAT {NBEAT}", f"#define M {M}",
     f"static const int SL[{NPG}] = {{" + ", ".join(str(sl) for sl, _, _ in LOCAL) + "};",
     f"static const int RR[{NPG}] = {{" + ", ".join(str(r) for _, r, _ in LOCAL) + "};",
     f"static const int SS[{NPG}] = {{" + ", ".join(str(s) for _, _, s in LOCAL) + "};",
     "void top_level(" + ", ".join([f"beat_t *d{m}" for m in range(M)] + ["obeat_t *restrict o" if a.flow else f"{vol}obeat_t *o"]) + ");",
     "int main(void){",
     "  static beat_t raw[NRAW], " + ", ".join(f"d{m}[NRAW/M]" for m in range(M)) + ";",
     f"  static obeat_t o[NBEAT/{PK} + {(a.tail // PK if a.tail else 0) + LEAD}];", "  srand(11);",
     "  for(int b=0;b<NRAW;b++){ beat_t v=0; for(int i=0;i<16;i++) v|=((beat_t)(unsigned)rand())<<(32*i); raw[b]=v; }",
     "  for(int b=0;b<NRAW;b++){ switch(b%M){"]
T += [f"    case {m}: d{m}[b/M]=raw[b]; break;" for m in range(M)]
T += ["  } }",
      "  top_level(" + ", ".join([f"d{m}" for m in range(M)] + ["o"]) + ");",
      "  long bad=0, n=0, first=-1;",
      f"  for(int mb=0;mb<{a.nmb};mb++) for(int j=0;j<{NPG};j++)",
      (f"   for(int p=0;p<{a.P};p++) for(int q=0;q<{a.Q};q++){{" if not NC else
       f"   for(int nn=0;nn<{NC};nn++){{ int p=nn/{a.Q}, q=nn%{a.Q};"),
      f"    beat_t got = (beat_t)(o[n/{PK}{f' + {LEAD}' if LEAD else ''}] >> (512*(n%{PK})));",
      f"    if(got!=raw[SL[j]*{NRAW}+(p+RR[j])*WD+q+SS[j]]){{ bad++; if(first<0) first=n; }}",
      "    n++; }",
      '  printf("%s  %ld/%ld beats exact (first bad %ld)\\n", bad?"FAIL":"PASS", n-bad, n, first);',
      "  return bad!=0; }"]
(d / "tb.c").write_text("\n".join(T) + "\n")
sz = " ".join([f"--tb-param-size=d{m}:{NTOT // M * 64}" for m in range(M)] + [f"--tb-param-size=o:{(NBEAT + a.tail + LEAD * PK) * 64}"])
(d / "run.sh").write_text(run_sh(d, f"timeout 14400 nice -n 10 {FLAGS} \\\n"
                                    f"  --generate-tb=tb.c {sz} --simulate --simulator=VERILATOR > df.log 2>&1\n"))
print(f"{d}: NRAW={NTOT} NBEAT={NBEAT} K={K} masters={M} volatile={not a.novol} "
      f"chunks={CHUNKS} pairs={NPG} {'position flow' if a.flow else 'loop nest' if REGULAR else 'pair table'}")
