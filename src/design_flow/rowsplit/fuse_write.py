#!/usr/bin/env python3
"""fuse_write.py IN.v OUT.v: move the nd grp's block-beat FIFO writes into the state that computes the beat.

WHY (grp1, 2026-12-20). The nd grp (gen_grp.py --u2 --vread --ctrl nd) runs a block of W positions in W/2
two-state pair iterations and then one more state, the write site: Bambu 2024.10 never schedules a FIFO
write in a block's branch state, so the pair whose branch decides "this pair ends the beat" (P) packs the
beat into registers D (one per output FIFO, written only there) and goes to a state X that does nothing
but start the FIFO writes (and wait, in X's wait state, while a FIFO is full). A block therefore costs
W + 1 cycles (measured: grp1/mt, 1 cycle a block, every config). No C form avoids it (grp1/exp w1, w2:
the write site as a copy of the next pair costs more states and muxes).

WHAT. For every such write state X, it proves on Bambu's own controller and datapath that

  (1) X's only predecessor is one state P, and every path of P into X writes every writer's data register
      D (each writer's data input is a register's output), and no other transition writes a D;
  (2) X does nothing but start its writers, write registers, enable its join and branch on the join
      (to its wait state when a FIFO is full, else on); no signal X assigns is assigned by P;
  (3) the wait state starts no writer and writes no register (so nothing read below changes while it waits);

and then makes P's path into X do X's work itself (X's statements in place of "_next_state = X"): the
writers start in P, P goes straight on when every FIFO took its beat and to X's wait state when one is
full. Each writer then reads, in P, the value D is about to capture (D's input), and in the wait state the
value D captured (D's output): a 2:1 mux on D's write enable, built only for the bits that can change
between the two -- a bit of D's input whose combinational cone (through converters, shifts, ors, selects;
anything else is taken whole) reads only registers that P's path, X and the wait state never write is the
same in both, so the writer reads D's input there directly. The beat values, their order and every
FIFO's contents are unchanged; each block is one cycle shorter (X is skipped). X stays in the FSM,
unreachable. Groups that fail a check are left as Bambu wrote them, and the report names the reason.
Run it on a module's own Bambu output after coalesce_regs.py (post_hls.sh does both, in that order).
"""
import re, sys
from collections import defaultdict

sys.path.insert(0, __import__("os").path.dirname(__import__("os").path.abspath(__file__)))
import coalesce_regs as C  # noqa: E402

WRITER = re.compile(r"\w+_bambu_artificial_ParmMgr_Write_fifo_modgen$")


def param(inst, name):
    m = re.search(r"\.%s\(([^()]*)\)" % name, inst["params"])
    return m.group(1) if m else None


def const_value(inst):
    v = param(inst, "value")
    m = re.fullmatch(r"\d+'b([01]+)", v or "")
    return int(m.group(1), 2) if m else None


class Cone:
    """per-bit leaves of a datapath net: a list (bit 0 first) of frozensets of leaf names"""
    def __init__(self, insts, assigns, gates):
        self.insts, self.assigns, self.gates = insts, assigns, gates
        self.drv = {n: k for k, it in insts.items() for p, n in it["ports"].items()
                    if p.startswith("out") or p == "return_port"}
        self.memo = {}

    def whole(self, net, w):
        bits = self.bits(net)
        u = frozenset().union(*bits) if bits else frozenset()
        return [u] * w

    def bits(self, net):
        if net in self.memo: return self.memo[net]
        self.memo[net] = None                              # a combinational loop: refuse below
        r = self._bits(net)
        self.memo[net] = r
        return r

    def _bits(self, net):
        net = net.strip()
        if net not in self.drv:
            if net in self.assigns:
                names = re.findall(r"[A-Za-z_]\w*", self.assigns[net])
                u = frozenset().union(*[frozenset().union(*(self.bits(x) or [frozenset([x])])) for x in names]) \
                    if names else frozenset()
                return [u] * 64
            return [frozenset([net])] * 1024                # an input or a gate output: a leaf, any width
        n = self.drv[net]; it = self.insts[n]; typ = it["typ"]; P = it["ports"]
        wo = int(param(it, "BITSIZE_out1") or 1)
        win = lambda p: int(param(it, "BITSIZE_" + p) or wo)
        def get(p, w=None):
            b = self.bits(P[p])
            if b is None: raise ValueError(f"combinational loop through {P[p]}")
            w = w or win(p)
            b = list(b[:w]) + [frozenset()] * max(0, w - len(b))
            return b
        if typ == "constant_value":
            return [frozenset()] * wo
        if typ.startswith("register") or typ.startswith("__float_"):
            return [frozenset([n])] * wo
        if typ in ("UUdata_converter_FU", "IUdata_converter_FU", "UIdata_converter_FU", "IIdata_converter_FU"):
            b = get("in1")
            signed = typ[0] == "I"
            return [b[i] if i < len(b) else (b[-1] if signed and b else frozenset()) for i in range(wo)]
        if typ in ("ui_lshift_expr_FU", "ui_rshift_expr_FU"):
            k = self.const_of(P["in2"])
            b = get("in1")
            if k is None: return self.whole(P["in1"], wo)
            if typ == "ui_lshift_expr_FU":
                return [b[i - k] if 0 <= i - k < len(b) else frozenset() for i in range(wo)]
            return [b[i + k] if i + k < len(b) else frozenset() for i in range(wo)]
        if typ in ("ui_bit_ior_expr_FU", "ui_bit_and_expr_FU", "ui_bit_xor_expr_FU"):
            a, c = get("in1"), get("in2")
            return [(a[i] if i < len(a) else frozenset()) | (c[i] if i < len(c) else frozenset()) for i in range(wo)]
        if typ == "ui_cond_expr_FU":
            s = frozenset().union(*get("in1"))
            a, c = get("in2"), get("in3")
            return [s | (a[i] if i < len(a) else frozenset()) | (c[i] if i < len(c) else frozenset()) for i in range(wo)]
        if typ == "MUX_GATE":
            s = frozenset([P["sel"]])
            a, c = get("in1"), get("in2")
            return [s | (a[i] if i < len(a) else frozenset()) | (c[i] if i < len(c) else frozenset()) for i in range(wo)]
        # anything else: every output bit reads every input bit (and a unit with a start is a leaf itself)
        u = frozenset([n])
        for p, x in P.items():
            if p.startswith("out") or p in ("clock", "reset") or p == "return_port": continue
            b = self.bits(x)
            if b is None: raise ValueError(f"combinational loop through {x}")
            u = u | frozenset().union(*b)
        return [u] * wo

    def const_of(self, net):
        n = self.drv.get(net.strip())
        if n and self.insts[n]["typ"] == "constant_value": return const_value(self.insts[n])
        return None


def item_span(ctl, state):
    """(start, end) of a state's case item body text 'begin ... end' in the controller"""
    i = ctl.index("case (_present_state)")
    m = re.search(r"\n(\s+)%s\s*:\s*\n" % state, ctl[i:])
    j = i + m.end()
    toks = list(re.finditer(r"\b(begin|end|case|casez|casex|endcase)\b", ctl[j:]))
    depth = 0
    for t in toks:
        w = t.group(1)
        if w in ("begin", "case", "casez", "casex"): depth += 1
        else: depth -= 1
        if depth == 0: return j, j + t.end()
    raise ValueError(state)


def assigned(st, out=None):
    out = set() if out is None else out
    k = st[0]
    if k == "seq":
        for s in st[1]: assigned(s, out)
    elif k == "asg": out.add(st[1])
    elif k == "if": assigned(st[4], out); st[5] is not None and assigned(st[5], out)
    elif k == "ifu": assigned(st[2], out); st[3] is not None and assigned(st[3], out)
    elif k == "case":
        for _, s in st[2]: assigned(s, out)
    return out


def main(src, dst):
    t = open(src).read()
    a, b = C.block(t, "module datapath_top_level(")
    dp = t[a:b]
    c0, c1 = C.block(t, "module controller_top_level(")
    ctl = t[c0:c1]
    insts, gates, assigns = C.parse_dp(dp)
    init, defaults, states = C.parse_ctl(ctl)
    val = lambda env, s: env.get(s, defaults.get(s, 0))
    writers = {}
    for n, it in insts.items():
        if WRITER.match(it["typ"]):
            sel = it["ports"]["start_port"].strip("{} ")
            writers[n] = sel
    if not writers:
        print("fuse_write: no FIFO writer"); open(dst, "w").write(t); return 0
    drv = {n: k for k, it in insts.items() for p, n in it["ports"].items() if p.startswith("out") or p == "return_port"}
    # the write states: a state some path of which starts a writer
    xs = defaultdict(set)
    for s, ps in states.items():
        for env, _ in ps:
            for w, sel in writers.items():
                if val(env, sel) == 1: xs[s].add(w)
    report, plan = [], []
    for X, ws in sorted(xs.items()):
        why = None
        preds = {(s, i) for s, ps in states.items() for i, (env, _) in enumerate(ps) if env.get("_next_state") == X}
        pstates = {s for s, _ in preds}
        if len(pstates) != 1 or X in pstates or X == init:
            why = f"{X}: predecessors {sorted(pstates)} (one state other than itself, not the reset state)"
        Dregs = {}
        for w in ws:
            r = drv.get(insts[w]["ports"]["in2"])
            if not why and (r is None or not insts[r]["typ"].startswith("register")):
                why = f"{X}: writer {w}'s data is not a register's output"
            Dregs[w] = r
        if not why:
            Pst = next(iter(pstates))
            for w, r in Dregs.items():
                we = f"wrenable_{r}"
                for s, ps in states.items():
                    for i, (env, _) in enumerate(ps):
                        into = (s == Pst and env.get("_next_state") == X)
                        v = val(env, we)
                        if into and v != 1: why = f"{X}: {Pst} goes to {X} without writing {r}"
                        if not into and v != 0: why = f"{X}: {r} also written in {s}"
                        if why: break
                    if why: break
                if why: break
        if not why:
            # (2) X: starts writers, writes registers, enables joins, branches to WAIT / Y on a join
            nxt = {env.get("_next_state") for env, _ in states[X]}
            waits = [s for s in nxt if s != X and any(env.get("_next_state") == s for env, _ in states[X])]
            sigs = set()
            for env, _ in states[X]:
                for k, v in env.items():
                    if k == "_next_state": continue
                    sigs.add(k)
                    if not (k.startswith("selector_IN_UNBOUNDED_") or k.startswith("wrenable_reg_")
                            or k.startswith("muenable_")):
                        why = f"{X} assigns {k}"
                    if k.startswith("selector_IN_UNBOUNDED_") and k not in writers.values():
                        why = f"{X} starts a unit other than its writers ({k})"
            if not why and len(nxt) != 2:
                why = f"{X} goes to {sorted(nxt)} (a wait state and one next state)"
        if not why:
            # the wait state: the successor that loops on itself
            W_ = [s for s in nxt if any(env.get("_next_state") == s for env, _ in states.get(s, []))]
            if len(W_) != 1: why = f"{X}: no single wait state among {sorted(nxt)}"
        if not why:
            WAIT = W_[0]
            for env, _ in states[WAIT]:
                for k, v in env.items():
                    if k.startswith("wrenable_reg_") and v != 0: why = f"wait state {WAIT} writes {k}"
                    if k.startswith("selector_IN_UNBOUNDED_") and v != 0: why = f"wait state {WAIT} starts {k}"
                if not {env.get("_next_state")} <= nxt: why = f"wait state {WAIT} leaves to {env.get('_next_state')}"
            # P must assign none of X's signals
            ps0, ps1 = item_span(ctl, Pst)
            ptxt = ctl[ps0:ps1]
            for k in sigs:
                if re.search(r"\b%s\s*=" % re.escape(k), ptxt): why = f"{Pst} assigns {k}, which {X} assigns"
            if ptxt.count(f"_next_state = {X};") != 1:
                why = f"{Pst} names {X} {ptxt.count(f'_next_state = {X};')} times"
        if why:
            report.append("skip " + why); continue
        # registers that may change between P and the wait state: written on P's paths into X, in X or in the wait state
        changing = set()
        for s, ps in states.items():
            for env, _ in ps:
                if (s == Pst and env.get("_next_state") == X) or s in (X, WAIT):
                    changing |= {k[len("wrenable_"):] for k, v in env.items() if k.startswith("wrenable_reg_") and v != 0}
        plan.append((X, Pst, WAIT, sorted(ws), Dregs, changing))

    # ---- rewrite
    cone = Cone(insts, assigns, gates)
    dp_edits, extra, nmux, nstable = [], [], 0, 0
    ctl_new = ctl
    for X, Pst, WAIT, ws, Dregs, changing in plan:
        for w in ws:
            r = Dregs[w]
            wd = int(param(insts[r], "BITSIZE_in1"))
            inD, outD = insts[r]["ports"]["in1"], insts[r]["ports"]["out1"]
            bits = cone.bits(inD)[:wd]
            stable = [all(l in insts and insts[l]["typ"].startswith("register") and l not in changing for l in bb)
                      for bb in bits]
            # one concatenation, most significant bit first, runs of equal kind merged
            parts, i = [], 0
            while i < wd:
                j = i
                while j + 1 < wd and stable[j + 1] == stable[i]: j += 1
                rng = f"[{j}:{i}]"
                parts.append(f"{inD}{rng}" if stable[i] else f"(wrenable_{r} ? {inD}{rng} : {outD}{rng})")
                i = j + 1
            nmux += sum(not s for s in stable); nstable += sum(stable)
            net = f"fuse_in2_{w}"
            extra.append((f"  wire [{wd-1}:0] {net};", f"  assign {net} = {{{', '.join(reversed(parts))}}};"))
            s0, s1 = insts[w]["span"]
            dp_edits.append((s0, s1, dp[s0:s1].replace(f".in2({insts[w]['ports']['in2']})", f".in2({net})", 1)))
        # controller: X's statements in place of P's "_next_state = X;"
        x0, x1 = item_span(ctl_new, X)
        body = ctl_new[x0:x1]
        inner = body[body.index("begin") + len("begin"):body.rindex("end")]
        p0, p1 = item_span(ctl_new, Pst)
        ptxt = ctl_new[p0:p1]
        k = ptxt.index(f"_next_state = {X};")
        ind = ptxt[ptxt.rfind("\n", 0, k) + 1:k]
        lines = [l for l in inner.splitlines() if l.strip()]
        base = min(len(l) - len(l.lstrip()) for l in lines)
        rep = "// fuse_write.py: the beat write of " + X + "\n" + "\n".join(ind + l[base:] for l in lines)
        ptxt = ptxt[:k] + rep + ptxt[k + len(f"_next_state = {X};"):]
        ctl_new = ctl_new[:p0] + ptxt + ctl_new[p1:]
    dp_edits.sort()
    out, pos = [], 0
    for s0, s1, txt in dp_edits:
        out.append(dp[pos:s0]); out.append(txt); pos = s1
    out.append(dp[pos:])
    ndp = "".join(out)
    if extra:
        m = re.search(r"^  wire ", ndp, re.M)
        ndp = (ndp[:m.start()] + "  // fuse_write.py: the writers' data in the fused state\n" +
               "\n".join(d for d, _ in extra) + "\n" + ndp[m.start():])
        ndp = ndp.rstrip() + "\n  // fuse_write.py: D's input in the fused state, D in the wait state (changing bits only)\n" + \
            "\n".join(a_ for _, a_ in extra) + "\n"
    res = t[:a] + ndp + t[b:c0] + ctl_new + t[c1:]
    open(dst, "w").write(res)
    C.parse_ctl(ctl_new)                                   # the rewritten controller still parses
    print(f"fuse_write: {len(xs)} write states; fused {len(plan)} ({', '.join(f'{X} into {P}, wait {Wt}' for X, P, Wt, *_ in plan)}); "
          f"{nmux} data bits muxed, {nstable} read from D's input directly")
    for r in report: print("  " + r)
    return 0 if len(plan) == len(xs) else 3


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2]))
