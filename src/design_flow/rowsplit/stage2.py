#!/usr/bin/env python3
"""Stage 2 of the design flow for the row-split pipe family: FactorFlow's choice -> generated C.

    python src/design_flow/rowsplit/stage2.py --arch ff_arch.json --out D     # the full spec
    python src/design_flow/rowsplit/stage2.py --choice ff_choice.json --out D
    python src/design_flow/rowsplit/stage2.py --stage1 S1 --out D      # S1/ff_arch.json, else
                                                    # S1/ff_choice.json, else a legacy mapping.json

With --arch (FactorFlow's full specification, schema "ff-arch/1") stage 2 is a TRANSLATOR
(translate.py): every module, link, bundle, generator argument and loop bound is read from the
file, the emitted C is read back and checked against it, and only a spec no template builds is
refused (by name, exit 2). The rest of this docstring is the ff_choice.json form, which builds
the same kernel for the same point.

Reads THE CONTRACT that FactorFlow writes (ff_choice.json, schema "ff-choice/1"): the layer,
the array (cols output channels on the columns; `groups` row groups of 16 lanes, group g
computing the (16-channel chunk, filter tap) pairs group_pairs[g], one per pass) and every
number the generators need. Nothing is chosen here and no hand flag is needed: every
generator argument below is a function of the file. Writes, in --out:

    v_afeed[k]/  the input feeder of each row group; groups whose pair tables differ only in
                 which chunks fill the buffer slots share one module (k = 0.. when several)
    v_grp/       the compute group (cols x 16 MACs; identical for every group)    gen_grp.py
    v_drain/     the per-column drain (sums the G group partials, accumulates)    gen_drain.py
                 (params.link_bits: 0 = one 32 x W-bit beat a block on every grp->drain link,
                 else that many bits a word, 32W/link_bits words a block: gen_grp --link, and
                 gen_drain at --w link_bits/32 -- see gen_drain.py's docstring)
                 (params.grp_ctrl "nd": gen_grp --ctrl nd, W+1 cycles a block instead of W+3;
                 params.linear: positions in row-major order two a word across rows, no grid
                 padding -- gen_afeed --linear, gen_drain --partial, host_data --linear;
                 params.wline_count 1: the weight line cache in registers, gen_small --wline-count;
                 params.reduce "chain": groups 1..G-1 are v_grpc (gen_grp --chain), each adding the
                 running sum of groups 0..g-1 it receives from group g-1; only the last group's links
                 reach the drains, which take one input: gen_drain --nin 1; host_data --reduce chain)
    v_wfeed/ v_merge/ v_writer/                                                   gen_small.py
    input_data/  host buffers + bit-exact golden in THE CONTRACT's order (seed 1) host_data.py
    stage2.json  every generator argument, the Bambu flags of every module (stage 3 runs them),
                 the assembled topology (instances and FIFO links; assemble_rowsplit.sh and
                 fixture.py read it), the generators' md5 and the choice this came from

THE CONTRACT's accumulation order, which the hardware implements and the golden reproduces:
for every output the drain sums the G group partials of a pass with a balanced pairwise tree
in group order (an odd element carried up), then accumulates the passes in pass order (the
first initialises); a group partial is the compute group's balanced 16-lane tree. With params.reduce
"chain" the pass value is instead the chain's left fold in group order, ((p0 + p1) + p2) + ... .

With the 64-channel 8x8 layer's choice (4 groups of one chunk, all taps temporal, cols 8,
W16, line 1, wline 1) the C of every module is byte-identical to the regression built on
Bambu 2024.10 (/scratch/dguarnizo/ffsim64/r17s/s2, 57,934 Verilator cycles; also bit-exact on
2026.11; tests/stage2/rowsplit). Exit 2 on a
choice this generator cannot build, naming the reason.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import bambu_target  # noqa: E402
import translate  # noqa: E402
from host_data import ROWS, check_pairs, hw_channels, hw_layer, legacy_pairs, lin_nbo, lin_npos, slots  # noqa: E402
import flow  # noqa: E402

FAMILY = "row-split-pipe"
SCHEMA = "ff-choice/1"
# The compute group's fp operators are pipelined units (II=1); with pe = "vendor" their
# leaves are replaced after HLS by latency-0 Xilinx cores (splice_vendor.py), with pe =
# "bambu" Bambu's own units are shipped. The C and the Bambu flags are the same either way.
GRP_FLAGS = "--pipelining=__float -C=__float_mule8m23b_127nih={nmul},__float_adde8m23b_127nih={nadd}"
DRAIN_FLAGS = "--pipelining=__float -C=__float_adde8m23b_127nih={adders}"
# Drain shape as built (rsp80/rsl/rso): unswitched, wide accumulator of 8-position words,
# the compute group's leading zero block discarded.
DRAIN_ARGS = ["--unswitch", "--wideacc", "--accw", "8"]
SPLICE_VENDOR = {"grp": 2, "drain": 1}     # fp leaf modules replaced: grp mul + add, drain add
PE_KINDS = ("bambu", "vendor")
EXIT_OK, EXIT_REFUSED = 0, 2


def feeder_k(q: int) -> int:
    """Positions per streaming iteration of the afeed: the largest even divisor of Q up to
    14 (rsp80: Q = 56 -> 14)."""
    ks = [k for k in range(2, 15, 2) if q % k == 0]
    if not ks:
        raise ValueError(f"Q = {q} has no even divisor <= 14: the afeed streams 2 positions a word")
    return max(ks)


def linear_k(q: int) -> int:
    """LINEAR positions (params.linear, polar_512/padw): positions per afeed iteration. Q even:
    feeder_k(Q) (a segment is one row); Q odd: the segment is two rows, 2Q positions with fixed
    word offsets, streamed in ONE iteration (2Q <= 14: Q <= 7)."""
    if q % 2 == 0:
        return feeder_k(q)
    if 2 * q > 14:
        raise ValueError(f"linear: Q = {q} is odd and 2Q > 14: the afeed streams two rows an iteration")
    return 2 * q


GRP_CTRLS = ("nested", "nd", "flow")       # gen_grp --ctrl (nested: every build before 2026-12-17)
REDUCES = ("drain", "chain")       # params.reduce: the drains' tree, or gen_grp --chain (2026-12-18)
WLINE_COUNTS = (4, 1)              # gen_small --wline-count (4: every build before 2026-12-17)


def drain_adders_needed(w: int, groups: int) -> int:
    """The fewest fp32 adder units a drain keeps up with. Per input beat it adds W*(G-1) tree
    nodes and W accumulations, and a new beat arrives every W + 3 cycles (the compute group's
    block time, cosim F228/F229: (W + 3)/W cycles per position): ceil(W*G / (W + 3)) II=1 units."""
    return math.ceil(w * groups / (w + 3))


def drain_adders(choice: dict) -> int:
    """fp32 adder units of a drain (Bambu's -C limit; the drain C does not depend on it).
    THE CONTRACT's extension derived.drain_adders is FactorFlow's choice, priced in its
    resources (max(8, G*pq_pad / (pass * 0.79)), src/design_flow/targets/rowsplit.py):
    stage 2 builds that number. A choice without it (a legacy mapping.json) gets twice the
    minimum, the margin of the shipped drain (8 where 4 suffice at G = 4, W = 16)."""
    a = (choice.get("derived") or {}).get("drain_adders")
    if a is None:
        p = choice["params"]
        return 2 * drain_adders_needed(p["block_W"], p["groups"])
    return int(a)


# ----------------------------------------------------------------------------- the contract
def from_mapping(m: dict, stream_last: bool = False) -> dict:
    """Today's stage-1 mapping.json (template row-split-pipe) as THE CONTRACT: each of the
    `stages` row groups holds C / (stages x 16) chunks, all taps temporal, pass order
    (mb, chunk, r, s); 2 masters per afeed and the vendor-spliced PE, as every build was."""
    if m.get("template") != FAMILY:
        raise ValueError(f"mapping is for template {m.get('template')!r}, not {FAMILY!r}")
    wl, cfg = m["workload"], m["config"]
    C, R, S, stages = wl["C"], wl["R"], wl["S"], cfg["stages"]
    if C % (stages * ROWS):
        raise ValueError(f"mapping not buildable: C = {C} is not a multiple of {stages} x {ROWS}")
    sc = m.get("scales", {})
    choice = {
        "schema": SCHEMA,
        "workload": {**{k: wl[k] for k in ("M", "C", "P", "Q", "R", "S")}, "N": wl.get("N", 1),
                     **{k: sc.get(k, 1) for k in ("Pstride", "Qstride", "Rdilation", "Sdilation")}},
        "precision": cfg.get("precision", "fp32"),
        "board": m.get("inputs", {}).get("board", "alveo-u55c"),
        "family": FAMILY,
        "params": {"cols": cfg["cols"], "groups": stages,
                   "group_pairs": [[list(p) for p in g] for g in legacy_pairs(C, R, S, stages)],
                   "block_W": cfg["block"], "line": cfg["line"], "wline": cfg["wline"],
                   "masters_per_afeed": 2, "p_w": 1, "stream_last": bool(stream_last),
                   "pe": "vendor", "link_bits": 0},
        "mapping": {"levels": [{"name": n, "factors": m.get("levels", {}).get(n, {}),
                                "order": m.get("loop_order", {}).get(n, [])}
                               for n in m.get("level_order", [])]},
        "predicted": m.get("predicted"),
    }
    choice["derived"] = derive(choice)
    if choice["derived"]["n_pass"] != m.get("n_pass", choice["derived"]["n_pass"]):
        raise ValueError(f"mapping says n_pass = {m['n_pass']}, the layout gives "
                         f"{choice['derived']['n_pass']}")
    return choice


def derive(choice: dict) -> dict:
    """THE CONTRACT's derived numbers, from workload + params alone."""
    wl, p = choice["workload"], choice["params"]
    n_mb = -(-wl["M"] // p["cols"])         # whole M-groups (host_data.hw_channels)
    ppg = len(p["group_pairs"][0])
    Ph, Qh = hw_layer(wl["P"], wl["Q"])     # the padded grid the hardware computes
    d = {"n_pos": Ph * Qh, "n_mb": n_mb, "pairs_per_group": ppg,
         "n_pass": n_mb * ppg,
         "bundles": p["groups"] * p["masters_per_afeed"] + p["p_w"] + 1}
    if p.get("linear"):                     # linear positions: P*Q to even, then whole W blocks
        d["n_pos"] = lin_npos(wl["P"], wl["Q"], p["block_W"])
        d["out_pos"] = 16 * lin_nbo(d["n_pos"])
    return d


def evidence_notes(evidence) -> list:
    """Refuse a point whose evidence says 'failed'; note the unproven ones."""
    notes = []
    for k, v in (evidence or {}).items():
        if v == "failed":
            raise ValueError(f"evidence says {k!r} FAILED on the card: FactorFlow must not choose it")
        if v == "unproven":
            notes.append(f"unproven (never built): {k}")
    return notes


def validate(choice: dict) -> list:
    """Raise ValueError (exit 2) on a choice this generator cannot build; return notes."""
    notes = []
    if choice.get("schema") != SCHEMA:
        raise ValueError(f"schema {choice.get('schema')!r}, this stage reads {SCHEMA!r}")
    if choice.get("family") != FAMILY:
        raise ValueError(f"family {choice.get('family')!r}, this generator builds {FAMILY!r}")
    if choice.get("precision") != "fp32":
        raise ValueError(f"precision {choice.get('precision')!r}: the generators emit fp32 only")
    if choice.get("board") != "alveo-u55c":
        raise ValueError(f"board {choice.get('board')!r}: the modules target the U55C")
    wl, p = choice["workload"], choice["params"]
    for k in ("N", "Pstride", "Qstride", "Rdilation", "Sdilation"):
        if wl.get(k, 1) != 1:
            raise ValueError(f"{k} = {wl[k]}: the generators implement {k} = 1 only")
    M, C, P, Q, R, S = (wl[k] for k in ("M", "C", "P", "Q", "R", "S"))
    cols, G, W = p["cols"], p["groups"], p["block_W"]
    Ph, Qh = hw_layer(P, Q)                 # odd Q and P*Q % 16 are padded (host_data.hw_layer)
    n_pos = Ph * Qh
    LIN = bool(p.get("linear"))
    if LIN:
        n_pos = lin_npos(P, Q, W)
        notes.append(f"linear positions: {P * Q} -> {n_pos} computed a pass ({n_pos // W} blocks of {W}), "
                     f"{lin_nbo(n_pos)} output beats a column")
    elif (Ph, Qh) != (P, Q):
        notes.append(f"output padded: the hardware computes {Ph} x {Qh} positions, the host "
                     f"keeps {P} x {Q} (host_data.crop)")
    if C % ROWS:
        raise ValueError(f"C = {C} is not a multiple of {ROWS} (one 512-bit fp32 word per pixel)")
    if not 1 <= cols <= 16:
        raise ValueError(f"cols = {cols}: 1 to 16")
    if M % cols:
        notes.append(f"output channels padded: the hardware computes {hw_channels(M, cols)} "
                     f"(whole groups of {cols}), the host keeps {M} (host_data.crop)")
    FLOW = p.get("grp_ctrl", "nested") == "flow"
    if FLOW != (p.get("drain_body", "shipped") == "flow") or FLOW != (W == 2):
        raise ValueError("grp_ctrl flow, drain_body flow and block_W 2 go together (gen_grp --ctrl flow, "
                         "gen_drain --body flow)")
    if FLOW and (not LIN or not p["stream_last"] or p.get("reduce", "drain") != "drain" or p.get("link_bits", 0)
                 or cols >= n_pos // 2 or not 2 <= n_pos // 2 <= flow.MAX_PAIRS or len(p["group_pairs"][0]) < 2):
        raise ValueError(f"grp_ctrl flow needs linear positions (at most {2 * flow.MAX_PAIRS} a pass), stream_last, "
                         "reduce drain, no link_bits, fewer columns than position pairs and 2 passes an M-group")
    if G != len(p["group_pairs"]):
        raise ValueError(f"groups = {G} but group_pairs has {len(p['group_pairs'])} lists")
    check_pairs(p["group_pairs"], C, R, S)
    if LIN:
        if W % 2 or W < 6 and not FLOW:
            raise ValueError(f"block_W = {W}: linear positions need an even W >= 6 (two a word; gen_grp W >= 5)")
        linear_k(Q)
        if p["stream_last"] and not FLOW and not (W % 16 == 0 or W == n_pos):
            raise ValueError(f"stream_last with linear positions needs W % 16 == 0 or one block a pass (W = {n_pos})")
    else:
        if n_pos % W or W % 8:
            raise ValueError(f"block_W = {W}: needs P_hw*Q_hw % W == 0 and W % 8 == 0 (8-position "
                             f"accumulator words) -- P_hw*Q_hw = {n_pos}")
        assert n_pos % 16 == 0
        feeder_k(Qh)
    if p.get("grp_ctrl", "nested") not in GRP_CTRLS:
        raise ValueError(f"grp_ctrl = {p['grp_ctrl']!r}: one of {GRP_CTRLS} (gen_grp --ctrl)")
    if p.get("grp_coalesce", False) not in (False, True) or (p.get("grp_coalesce") and p.get("grp_ctrl") not in ("nd", "flow")):
        raise ValueError("grp_coalesce needs grp_ctrl nd (coalesce_regs.py is proven on the nd grp)")
    fw = p.get("grp_fuse_write", False)
    if fw not in (False, True) or (fw and (p.get("grp_ctrl") != "nd" or p.get("reduce", "drain") != "drain"
                                           or p.get("link_bits", 0) not in (0, 32 * W))):
        raise ValueError("grp_fuse_write needs grp_ctrl nd, reduce drain and one beat a block (fuse_write.py is "
                         "proven on that grp: the chain's and a narrow link's write sites do more than write)")
    if p.get("grp_zero_reset", False) not in (False, True) or (p.get("grp_zero_reset") and p.get("grp_ctrl") not in ("nd", "flow")):
        raise ValueError("grp_zero_reset needs grp_ctrl nd (zero_reset.py is measured on the nd grp)")
    if p.get("grp_ctrl", "nested") == "nd" and W < 6:
        raise ValueError(f"grp_ctrl nd needs W >= 6 (the beat leaves after pair 1 of a block)")
    red = p.get("reduce", "drain")
    if red not in REDUCES:
        raise ValueError(f"reduce = {red!r}: one of {REDUCES} (gen_grp --chain)")
    if red == "chain" and not (p.get("grp_ctrl", "nested") == "nd" and W >= 8 and G >= 2):
        raise ValueError("reduce chain needs grp_ctrl nd, block_W >= 8 and 2 or more groups (gen_grp --chain)")
    la = p.get("grp_lut_adders", 0)
    if not (isinstance(la, int) and 0 <= la <= 15) or (la and p["pe"] != "vendor"):
        raise ValueError(f"grp_lut_adders = {la!r}: 0..15 adders a column, pe vendor (add_mix.py)")
    if p.get("drain_body", "shipped") not in ("shipped", "flow"):
        raise ValueError(f"drain_body = {p['drain_body']!r}: the lean drain is built from an ff_arch.json "
                         "(translate.plan reads its modules[drain].params), not from a choice")
    if p.get("wline_count", 4) not in WLINE_COUNTS:
        raise ValueError(f"wline_count = {p['wline_count']!r}: one of {WLINE_COUNTS} (gen_small --wline-count)")
    if p["masters_per_afeed"] not in (1, 2):
        raise ValueError(f"masters_per_afeed = {p['masters_per_afeed']}: 1 or 2")
    pw = p["p_w"]
    if not (isinstance(pw, int) and not isinstance(pw, bool) and pw >= 1 and G % pw == 0):
        raise ValueError(f"p_w = {pw!r}: the weight feeders must divide the {G} row groups "
                         f"(feeder f feeds groups f*G/p_w .. (f+1)*G/p_w - 1)")
    if p["stream_last"] and W != 16 and not LIN:
        raise ValueError("stream_last needs block_W = 16 (one output beat per input beat)")
    lb = p.get("link_bits", 0)
    if not (isinstance(lb, int) and not isinstance(lb, bool)
            and (lb == 0 or (lb % 32 == 0 and 0 < lb < 32 * W and (32 * W) % lb == 0))):
        raise ValueError(f"link_bits = {lb!r}: 0 (one 32 x W = {32 * W}-bit beat a block) or a "
                         f"multiple of 32 dividing {32 * W} (gen_grp --link; the drain reads a word "
                         f"as a beat of link_bits / 32 positions)")
    if lb and p["stream_last"]:
        raise ValueError(f"link_bits = {lb} with stream_last: the drain then reads {lb // 32}-position "
                         "beats and stream_last needs 16 (one output beat per input beat)")
    if p["pe"] not in PE_KINDS:
        raise ValueError(f"pe = {p['pe']!r}: one of {PE_KINDS}")
    if p.get("release", bambu_target.RELEASE) not in bambu_target.RELEASES:
        raise ValueError(f"release = {p['release']!r}: the installed Bambu releases are "
                         f"{sorted(bambu_target.RELEASES)} (bambu_target.py)")
    if p["line"] < 1 or p["wline"] < 1:
        raise ValueError(f"line = {p['line']}, wline = {p['wline']}: request lengths are >= 1 beat")
    d = derive(choice)
    fd = choice.get("derived") or {}
    for k, v in fd.items():
        if k in d and d[k] != v:
            raise ValueError(f"derived.{k} = {v} in the file, the params give {d[k]}")
    if "chunks_per_group" in fd:            # FactorFlow's extension: the afeed's buffer slots
        nch = max(len(slots(g)) for g in p["group_pairs"])
        if fd["chunks_per_group"] != nch:
            raise ValueError(f"derived.chunks_per_group = {fd['chunks_per_group']} in the file, "
                             f"group_pairs give {nch}")
    if "drain_adders" in fd:                # FactorFlow's extension: built as given
        a, need = fd["drain_adders"], drain_adders_needed(W, G)
        if not (isinstance(a, int) and a >= 1):
            raise ValueError(f"derived.drain_adders = {a!r}: a positive integer")
        if a < need:
            notes.append(f"derived.drain_adders = {a} < {need} = ceil(W*G/(W+3)): the drain "
                         f"cannot keep up with the compute groups and will bind")
    notes += evidence_notes(choice.get("evidence"))
    levels = (choice.get("mapping") or {}).get("levels") or []
    if levels:
        prod = {k: 1 for k in ("M", "C", "P", "Q", "R", "S")}
        for lv in levels:
            for k, f in (lv.get("factors") or {}).items():
                if k in prod:
                    prod[k] *= int(f)
        bad = {k: v for k, v in prod.items() if v != wl[k]}
        if bad:
            notes.append(f"mapping.levels factors multiply to {bad}, not the workload "
                         f"(recorded, not used: stage 2 builds from params)")
    return notes


# ----------------------------------------------------------------------------- the plan
def wfeed_names(p_w: int) -> list:
    """The weight feeders' instance names: `wfeed` for the one feeder of every build before
    2026-11-21 (p_w = 1, unchanged), `wfeed0` .. `wfeed{p_w-1}` otherwise."""
    return ["wfeed"] if p_w == 1 else [f"wfeed{f}" for f in range(p_w)]


def wfeed_what(f: int, p_w: int, gf: int) -> str:
    """The topology's description of weight feeder f's bundle."""
    return ("weights, pass-major" if p_w == 1 else
            f"weights of groups {f * gf}..{(f + 1) * gf - 1}, pass-major")


def afeed_variants(group_pairs) -> tuple:
    """-> (variants, group -> variant). A variant is a LOCAL pair table (slot, r, s): the afeed
    C depends on nothing else, so groups that share one share the Bambu run."""
    tables, of = [], []
    for gp in group_pairs:
        sl = {c: i for i, c in enumerate(slots(gp))}
        t = [(sl[int(c)], int(r), int(s)) for c, r, s in gp]
        if t not in tables:
            tables.append(t)
        of.append(tables.index(t))
    return tables, of


def plan(choice: dict, nmul: int = 0) -> dict:
    """Every generator's arguments, the Bambu flags and the topology, from the choice alone."""
    wl, p = choice["workload"], choice["params"]
    M, C, P, Q, R, S = (wl[k] for k in ("M", "C", "P", "Q", "R", "S"))
    cols, G, W = p["cols"], p["groups"], p["block_W"]
    masters, line, wline = p["masters_per_afeed"], p["line"], p["wline"]
    p_w = p["p_w"]
    gf = G // p_w                           # row groups per weight feeder
    d = derive(choice)
    n_pos, n_mb, ppg, n_pass = d["n_pos"], d["n_mb"], d["pairs_per_group"], d["n_pass"]
    LIN = bool(p.get("linear"))
    out_pos = d.get("out_pos", n_pos)       # output slots a column writes per M-group
    nout = hw_channels(M, cols) * out_pos // 16
    FLOW = p.get("grp_ctrl", "nested") == "flow"
    Ph, Qh = hw_layer(P, Q)                 # every module computes the padded grid
    gp = [[[int(v) for v in pr] for pr in g] for g in p["group_pairs"]]
    tables, var_of = afeed_variants(gp)
    vdir = (lambda k: "afeed") if len(tables) == 1 else (lambda k: f"afeed{k}")
    afeeds = {}
    tail = 2 * flow.tail_words(n_pos, G, n_pass) if FLOW else W + 2
    for k in range(len(tables)):
        g0 = var_of.index(k)                     # the first group with this table generates it
        a = (["--P", P, "--Q", Q, "--R", R, "--S", S, "--nmb", n_mb, "--k", linear_k(Q),
              "--pack", 2, "--tail", tail, "--linear", n_pos] if LIN else
             ["--P", Ph, "--Q", Qh, "--R", R, "--S", S, "--nmb", n_mb, "--k", feeder_k(Qh),
              "--pack", 2, "--tail", W + 2])
        if FLOW:
            a += ["--flow"]
        if masters != 2:
            a += ["--masters", masters]
        if line > 1:
            a += ["--line", line]
        afeeds[vdir(k)] = a + ["--pairs", json.dumps(gp[g0], separators=(",", ":"))]
    adders = drain_adders(choice)
    link = p.get("link_bits", 0)            # 0: one 32W-bit beat a block on every grp->drain link
    grp = ["--cg", cols, "--npos", n_pos, "--npass", n_pass, "--wpack", W, "--vread", "--u2"]
    if nmul:
        grp += ["--nmul", nmul]
    # linear positions (padw): the drain's accumulator word is gcd(beat, 16) positions and its last
    # output beat partial (--partial); the grid keeps the shipped 8-position words
    CHAIN = p.get("reduce", "drain") == "chain"
    def accw(wd, base):                     # a chain's one-input drain: one accumulator word a beat when
        return wd if CHAIN and 16 % wd == 0 else math.gcd(wd, base)   # W' divides 16 (2 or 4 FAILED)
    dargs = (["--unswitch", "--wideacc", "--accw", str(accw(W, 16)), "--partial"] if LIN else
             DRAIN_ARGS if not CHAIN else ["--unswitch", "--wideacc", "--accw", str(accw(W, 8))])
    nin = 1 if CHAIN else G                 # a chain's drain: the last group's partial sums only
    drain = (["--npos", n_pos, "--nchunk", ppg, "--nmb", n_mb, "--nin", nin, "--w", W] + dargs
             + ["--adders", str(adders), "--skip", "1"] + (["--stream_last"] if p["stream_last"] else []))
    if link:        # the drain reads each link_bits word as one beat of link_bits/32 positions, and
        wd = link // 32                     # skips the leading zero block's 32W/link_bits words
        drain = (["--npos", n_pos, "--nchunk", ppg, "--nmb", n_mb, "--nin", nin, "--w", wd,
                  "--unswitch", "--wideacc", "--accw", str(accw(wd, 16 if LIN else 8))]
                 + (["--partial"] if LIN else [])
                 + ["--adders", str(adders), "--skip", str(32 * W // link)])
        grp += ["--link", link]
    if p.get("grp_ctrl", "nested") != "nested":
        grp += ["--ctrl", p["grp_ctrl"]]
    if FLOW:
        grp += ["--flush", flow.flush(n_pos, G, n_pass)]
        drain = ["--npos", n_pos, "--nchunk", ppg, "--nmb", n_mb, "--nin", G, "--w", 2, "--partial",
                 "--adders", str(adders), "--skip", str(flow.lead(n_pos)), "--stream_last", "--body", "flow"]
    small = ["--npass", n_pass, "--stages", gf, "--cols", cols, "--nmb", n_mb,
             "--npos", out_pos, "--nout", nout, "--wline", wline] + (["--feeders", p_w] if p_w > 1 else []) \
        + (["--wline-count", p["wline_count"]] if p.get("wline_count", 4) != 4 else []) \
        + (["--wpace", n_pos, "--wpace-tail", flow.tail_words(n_pos, G, n_pass)] if FLOW else [])
    host = ["--M", M, "--C", C, "--P", P, "--Q", Q, "--R", R, "--S", S, "--cols", cols,
            "--group-pairs", json.dumps(gp, separators=(",", ":")), "--masters", masters] \
        + (["--p_w", p_w] if p_w > 1 else []) + ["--seed", 1] + (["--linear", n_pos] if LIN else []) \
        + (["--reduce", "chain"] if CHAIN else []) + (["--flow"] if FLOW else [])
    # the choice's Bambu release (FactorFlow's point parameter), else the flow's (bambu_target)
    rel = p.get("release", bambu_target.RELEASE)
    F = bambu_target.flags(rel)
    bambu = {**{v: F for v in afeeds}, "wfeed": F, "merge": F, "writer": F,
             "grp": F + " " + GRP_FLAGS.format(nmul=nmul or cols * 16, nadd=cols * 16),
             "drain": F + " " + DRAIN_FLAGS.format(adders=adders), **({"wpace": F} if FLOW else {})}
    if CHAIN:                               # the chained grp (groups 1..G-1): 17 adder units a column
        bambu["grpc"] = F + " " + GRP_FLAGS.format(nmul=nmul or cols * 16, nadd=cols * translate.CHAIN_ADDERS_PER_COL)
    # ---- topology: instance order fixes the AXI numbering (afeeds, wfeeds, writer) and the
    # namespace of each module file (its first instance), exactly as the hand-written 4x8 script.
    # p_w weight feeders: one module file (G/p_w outputs), feeder f feeds groups f*gf + k.
    wname = wfeed_names(p_w)
    inst = [[f"afeed{g}", "v_" + vdir(var_of[g])] for g in range(G)]
    inst += [[n, "v_wfeed"] for n in wname] + [["writer", "v_writer"], ["merge", "v_merge"]]
    links = []
    for g in range(G):
        inst.append([f"grp{g}", "v_grpc" if CHAIN and g else "v_grp"])
        if FLOW:                            # the weights through the group's pacer (gen_small --wpace)
            inst.insert(-1, [f"wpace{g}", "v_wpace"])
            links += [[f"afeed{g}.o", f"grp{g}.a"], [f"{wname[g // gf]}.o{g % gf}", f"wpace{g}.w"],
                      [f"wpace{g}.o", f"grp{g}.w"]]
        else:
            links += [[f"afeed{g}.o", f"grp{g}.a"], [f"{wname[g // gf]}.o{g % gf}", f"grp{g}.w"]]
        if CHAIN and g:                     # the hop: group g-1's partial sums into group g
            links += [[f"grp{g - 1}.o{c}", f"grp{g}.ci{c}"] for c in range(cols)]
    for c in range(cols):
        inst.append([f"drain{c}", "v_drain"])
        links += ([[f"grp{G - 1}.o{c}", f"drain{c}.s0"]] if CHAIN else
                  [[f"grp{g}.o{c}", f"drain{c}.s{g}"] for g in range(G)])
        links.append([f"drain{c}.sout", f"merge.i{c}"])
    links.append(["merge.o", "writer.i0"])
    bundles = ([{"bundle": masters * g + i, "instance": f"afeed{g}", "role": "input",
                 "what": f"afeed {g} master {i}: chunks {slots(gp[g])}"}
                for g in range(G) for i in range(masters)]
               + [{"bundle": masters * G + f, "instance": wname[f], "role": "input",
                   "what": wfeed_what(f, p_w, gf)} for f in range(p_w)]
               + [{"bundle": masters * G + p_w, "instance": "writer", "role": "output",
                   "what": "outputs, the writer's order"}])
    return {
        "derived": {**d, "P_hw": Ph, "Q_hw": Qh, "groups": G, "cols": cols, "block": W,
                    "masters_per_afeed": masters, "weight_feeders": p_w,
                    "loader_line": line, "weight_line": wline, "nout_beats": nout,
                    "afeed_variants": len(tables), "afeed_variant_of_group": var_of,
                    "afeed_chunks_of_group": [slots(g) for g in gp],
                    "grp_multipliers": nmul or cols * 16, "drain_adders": adders,
                    "drain_stream_last": bool(p["stream_last"]), "pe": p["pe"],
                    "grp_drain_link_bits": link or 32 * W},
        "generators": {**{v: a for v, a in afeeds.items()}, "grp": grp,
                       **({"grpc": grp + ["--chain"]} if CHAIN else {}), "drain": drain,
                       "small": small, "host": host},
        "modules": sorted(bambu, key=lambda n: (not n.startswith("afeed"), n)),
        "bambu": bambu,
        "bambu_release": rel,
        "bambu_settings": bambu_target.settings(rel),
        "splice": (dict(SPLICE_VENDOR, **({"grpc": 2} if CHAIN else {})) if p["pe"] == "vendor" else {}),
        # adders a column of the grp spliced as the LUT-only core (add_mix.py); absent when none
        **({"lut_adders": {"grp": p["grp_lut_adders"] * cols}} if p.get("grp_lut_adders") else {}),
        "topology": {"instances": inst, "links": links, "bundles": bundles,
                     "output_bundle": masters * G + p_w, "fifo_depth": 32},
        # the post-HLS passes (post_hls.sh: coalesce_regs.py, fuse_write.py, zero_reset.py); absent unless the choice asks
        **({"post_hls": {**({m: ["zero_reset"] for m in ["drain", *afeeds]} if FLOW and p.get("grp_zero_reset") else {}),
                         **{m: [ps for k, ps in (("grp_coalesce", "coalesce_regs"), ("grp_fuse_write", "fuse_write"),
                                                 ("grp_zero_reset", "zero_reset")) if p.get(k)]
                            + (["hold_enable"] if FLOW and p.get("grp_zero_reset") else [])
                            for m in (["grp", "grpc"] if CHAIN else ["grp"])}}}
           if any(p.get(k) for k in ("grp_coalesce", "grp_fuse_write", "grp_zero_reset")) else {}),
    }


# ----------------------------------------------------------------------------- run
def _run(argv, log, release=None):
    # the generators' module tests (run.sh) use bambu_target's release: the plan's
    env = dict(os.environ, **({"BAMBU_RELEASE": release} if release else {}))
    r = subprocess.run([sys.executable, *map(str, argv)], capture_output=True, text=True, env=env)
    log.append({"argv": [os.path.basename(str(argv[0]))] + [str(a) for a in argv[1:]],
                "rc": r.returncode, "stdout": r.stdout.strip()[-400:]})
    if r.returncode:
        raise RuntimeError(f"{argv[0]} failed: {r.stderr[-800:]}")


def md5(path):
    with open(path, "rb") as f:
        return hashlib.md5(f.read()).hexdigest()


def load(choice_path: str = "", stage1_dir: str = "", stream_last: bool = False, arch_path: str = ""):
    """-> (the input, its source path, 'ff-arch' | 'ff-choice' | 'mapping'). A stage-1 bundle
    is read as its full spec (ff_arch.json) when it has one."""
    def has(n):
        return stage1_dir and os.path.exists(os.path.join(stage1_dir, n))
    if arch_path or (not choice_path and has("ff_arch.json")):
        src = arch_path or os.path.join(stage1_dir, "ff_arch.json")
        kind = "ff-arch"
    elif choice_path or has("ff_choice.json"):
        src = choice_path or os.path.join(stage1_dir, "ff_choice.json")
        kind = "ff-choice"
    else:
        src = os.path.join(stage1_dir, "mapping.json")
        with open(src) as f:
            return from_mapping(json.load(f), stream_last), src, "mapping"
    with open(src) as f:
        return json.load(f), src, kind


def run(out: str, choice_path: str = "", stage1_dir: str = "", nmul: int = 0,
        stream_last: bool = False, arch_path: str = "") -> int:
    kind = "input"
    try:
        doc, src, kind = load(choice_path, stage1_dir, stream_last, arch_path)
        if kind != "mapping" and (nmul or stream_last):
            raise ValueError(f"--nmul / --stream_last are for a legacy mapping.json; "
                             f"{'ff_arch.json' if kind == 'ff-arch' else 'ff_choice.json'} decides them")
        if kind == "ff-arch":
            p = translate.plan(doc)
            translate.check_spec(doc, p["params"])     # every field, before anything is written
            pred = doc.get("predicted") or {}
            notes = evidence_notes(pred.get("evidence"))
            contract = {"workload": doc["workload"], "params": p.pop("params"), "predicted": pred,
                        "resources": pred.get("resources"), "evidence": pred.get("evidence")}
        else:
            notes = validate(doc)
            p = plan(doc, nmul)
            contract = {k: doc.get(k) for k in ("workload", "params", "predicted", "resources", "evidence")}
    except KeyError as e:
        print(f"REFUSED: the {kind} file has no field {e}")
        return EXIT_REFUSED
    except ValueError as e:            # translate.Refused is a ValueError
        print(f"REFUSED: {e}")
        return EXIT_REFUSED
    os.makedirs(out, exist_ok=True)
    stale = os.path.join(out, "stage2.json")
    if os.path.exists(stale):          # a refusal below must not leave an old record behind
        os.remove(stale)
    log = []
    g = p["generators"]
    rel = p["bambu_release"]
    for v in [m for m in p["modules"] if m.startswith("afeed")]:
        _run([os.path.join(HERE, "gen_afeed.py"), *g[v], "--out", os.path.join(out, "v_" + v)], log, rel)
    _run([os.path.join(HERE, "gen_grp.py"), *g["grp"], "--out", os.path.join(out, "v_grp")], log, rel)
    if "grpc" in g:                    # reduce chain: the chained grp of groups 1..G-1
        _run([os.path.join(HERE, "gen_grp.py"), *g["grpc"], "--out", os.path.join(out, "v_grpc")], log, rel)
    _run([os.path.join(HERE, "gen_drain.py"), *g["drain"], "--out", os.path.join(out, "v_drain")], log, rel)
    _run([os.path.join(HERE, "gen_small.py"), *g["small"], "--out", out], log, rel)
    _run([os.path.join(HERE, "host_data.py"), os.path.join(out, "input_data"), *g["host"]], log, rel)
    if kind == "ff-arch":              # the C and the host buffers read back against the spec
        try:
            notes += translate.check_built(doc, out, p["topology"])
            notes.append(translate.check_host(doc, out))
        except translate.Refused as e:
            print(f"REFUSED (the template's output is not the spec): {e}")
            return EXIT_REFUSED
    with open(os.path.join(out, "ff_arch.json" if kind == "ff-arch" else "ff_choice.json"), "w") as f:
        json.dump(doc, f, indent=1)    # the input, kept with its output
    rec = {"stage": 2, "family": FAMILY, "source": os.path.abspath(src), "source_kind": kind,
           "source_md5": md5(src), **contract, "notes": notes, **p,
           "generator_md5": {n: md5(os.path.join(HERE, n)) for n in
                             ("gen_afeed.py", "gen_grp.py", "gen_drain.py", "gen_small.py", "flow.py",
                              "host_data.py", "stage2.py", "translate.py", "bambu_target.py")},
           "log": log}
    with open(os.path.join(out, "stage2.json"), "w") as f:
        json.dump(rec, f, indent=2)
    pr = contract["params"]
    print(f"stage2: {FAMILY} cols {pr['cols']} x {pr['groups']} groups, W{pr['block_W']} "
          f"line {pr['line']} wline {pr['wline']} p_w {pr.get('p_w', 1)} ({kind}: {src}) -> {out}")
    for k, v in p["derived"].items():
        print(f"  {k:24s} {v}")
    for n in notes:
        print(f"  NOTE {n}")
    return EXIT_OK


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--arch", help="ff_arch.json (FactorFlow's full specification, ff-arch/1)")
    src.add_argument("--choice", help="ff_choice.json (THE CONTRACT)")
    src.add_argument("--stage1", help="stage 1 bundle: ff_arch.json, else ff_choice.json, else a legacy mapping.json")
    ap.add_argument("--out", required=True)
    ap.add_argument("--nmul", type=int, default=0,
                    help="legacy mapping.json only: compute-group multiplier units (0 = cols x 16)")
    ap.add_argument("--stream_last", action="store_true",
                    help="legacy mapping.json only: drains write each M-group's outputs during its last pass")
    a = ap.parse_args(argv)
    return run(a.out, a.choice or "", a.stage1 or "", a.nmul, a.stream_last, a.arch or "")


if __name__ == "__main__":
    sys.exit(main())
