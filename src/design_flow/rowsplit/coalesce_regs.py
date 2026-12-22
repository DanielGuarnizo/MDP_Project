#!/usr/bin/env python3
"""coalesce_regs.py IN.v OUT.v: merge Bambu 2024.10's phi / intra-iteration register PAIRS in front of fp units.

WHY (grp1, 2026-12-20). The nd grp (gen_grp.py --u2 --vread --ctrl nd) runs two positions per 2-state
iteration on one set of fp units: step a in the pop state, step b in the branch state. Bambu keeps every
loop-carried value (a phi, written in the branch state) and the step-a value the branch state reads (an
intra-iteration value, written in the pop state) in TWO registers, and puts a 2:1 MUX_GATE in front of
the unit input that reads one in each state. MEASURED on nd 2 cols W8 (polar_lean/grp1/exp/nd_c2w8): all 92
fp-input muxes are such register pairs (60 adder inputs; 32 multiplier activation inputs = 16 per-lane
pairs, each muxed once PER COLUMN). No C shape avoids them on Bambu 2024.10: a loop whose only state pops
a FIFO cannot also exit (a FIFO op never shares a state with its block's branch; SDC scheduling gives
the same 2 states), so one position per state needs two copies of the step, and no --register-allocation
/ --module-binding / --shared-input-registers option merges the pair (grp1/exp/ra_*, mb_*, sir).

WHAT. For each group of MUX_GATEs feeding fp-unit inputs whose two inputs are, through pure converters,
the outputs of the SAME two registers K and D (and nothing else reads K or D), it proves on Bambu's own
controller (every state, every branch path, the write enables and mux selects it assigns) that

  (1) no transition writes both K and D;
  (2) in every state where the unit is started and the mux selects D, the last of {K, D} written on EVERY
      path into that state is D; where it selects K, the last written is K (or neither since reset);

and then drops D: K is written whenever K or D was (K.in = we_D ? in_D : in_K), and the unit reads K
directly. (2) makes the merged register hold, in every state that reads it, exactly the value the mux
selected -- the same values reach every unit in every cycle, so the kernel's outputs and cycles are
unchanged (the composed fixtures check both). Groups that fail any check are left as Bambu wrote them,
and the report names the reason. Only the datapath module changes; the controller is untouched, so
onehot_case.py, the vendor splice and the assembly apply as before. Run it on a module's own Bambu
output (v_grp/top_level.v) before assemble_rowsplit.sh.
"""
import re, sys
from collections import defaultdict

CONV = ("UUdata_converter_FU", "IUdata_converter_FU", "UIdata_converter_FU", "IIdata_converter_FU")
TOK = re.compile(r"\d+'[bdhBDH][0-9a-fA-FxXzZ?_]+|[A-Za-z_]\w*|==|!=|<=|\S")


def block(t, head):
    i = t.index(head); return i, t.index("endmodule", i)


# ---------------------------------------------------------------- datapath
def parse_dp(dp):
    insts = {}
    for m in re.finditer(r"^\s*(\w+)\s*(#\((?:[^;]*?)\))?\s+(\w+)\s*\((\s*\..*?)\);", dp, re.M | re.S):
        typ, params, name, body = m.group(1), m.group(2) or "", m.group(3), m.group(4)
        insts[name] = dict(typ=typ, params=params, ports={p: n.strip() for p, n in re.findall(r"\.(\w+)\(([^()]*)\)", body)},
                           span=(m.start(), m.end()))
    gates = {}      # primitive or gates: out net -> input nets
    for m in re.finditer(r"^\s*or\s+(\w+)\s*\(\s*(\w+)\s*,([^;]*)\);", dp, re.M):
        gates[m.group(2)] = [x.strip() for x in m.group(3).split(",")]
    assigns = {}
    for m in re.finditer(r"^\s*assign\s+(\w+)\s*=\s*([^;]*);", dp, re.M):
        assigns[m.group(1)] = m.group(2).strip()
    return insts, gates, assigns


def is_conv(name, inst):
    return inst["typ"] in CONV or name.startswith("conv_out_")


def width(inst, port="in1"):
    m = re.search(r"BITSIZE_%s\((\d+)\)" % port, inst["params"])
    return int(m.group(1)) if m else None


# ---------------------------------------------------------------- controller
class Parser:
    def __init__(self, toks): self.t, self.i = toks, 0
    def peek(self, k=0): return self.t[self.i + k] if self.i + k < len(self.t) else None
    def eat(self, x=None):
        v = self.t[self.i]
        if x is not None and v != x: raise SyntaxError(f"expected {x!r} got {v!r} at {self.i}: {' '.join(self.t[self.i-8:self.i+8])}")
        self.i += 1; return v
    def stmt(self):
        """-> a statement tree: ('seq', [..]) ('asg', lhs, rhs) ('if', sig, op, const, then, else) ('case', sig, [(pats, st)])"""
        v = self.peek()
        if v == "begin":
            self.eat(); out = []
            while self.peek() != "end": out.append(self.stmt())
            self.eat("end"); return ("seq", out)
        if v == "if":
            self.eat(); self.eat("(")
            cond = []
            depth = 1
            while True:
                x = self.eat()
                if x == "(": depth += 1
                elif x == ")":
                    depth -= 1
                    if depth == 0: break
                cond.append(x)
            th = self.stmt(); el = None
            if self.peek() == "else": self.eat(); el = self.stmt()
            if len(cond) == 3 and cond[1] in ("==", "!="):
                return ("if", cond[0], cond[1], cond[2], th, el)
            return ("ifu", " ".join(cond), th, el)
        if v in ("case", "casez", "casex"):
            self.eat(); self.eat("("); sig = self.eat(); self.eat(")")
            items = []
            while self.peek() != "endcase":
                pats = []
                while self.peek() != ":":
                    x = self.eat()
                    if x != ",": pats.append(x)
                self.eat(":"); items.append((pats, self.stmt()))
            self.eat("endcase"); return ("case", sig, items)
        lhs = self.eat(); op = self.eat()
        if op not in ("=", "<="): raise SyntaxError(f"bad statement at {lhs} {op}")
        rhs = []
        while self.peek() != ";": rhs.append(self.eat())
        self.eat(";"); return ("asg", lhs, " ".join(rhs))


def cval(c):
    m = re.fullmatch(r"\d+'[bB]([01]+)", c)
    return int(m.group(1), 2) if m else None


def paths(st, env, cons):
    """every branch path through a statement: list of (env, cons); env maps a signal to 0, 1 or 'U' / a state name"""
    k = st[0]
    if k == "seq":
        ps = [(env, cons)]
        for s in st[1]:
            ps = [q for e, c in ps for q in paths(s, e, c)]
        return ps
    if k == "asg":
        lhs, rhs = st[1], st[2]
        v = cval(rhs)
        if v is None:
            v = rhs if re.fullmatch(r"S_\d+", rhs) else cons.get(rhs, "U")
        e = dict(env); e[lhs] = v; return [(e, cons)]
    if k == "if":
        sig, op, const, th, el = st[1:]
        cv = cval(const)
        want = cv if op == "==" else (1 - cv if cv in (0, 1) else None)
        out = []
        known = cons.get(sig)
        for branch, val in ((th, want), (el, None if want is None else 1 - want)):
            if want is not None and known is not None and known != "U" and known != val: continue
            c = dict(cons)
            if val is not None: c[sig] = val
            out += paths(branch, env, c) if branch is not None else [(env, c)]
        return out
    if k == "ifu":
        return paths(st[2], env, cons) + (paths(st[3], env, cons) if st[3] is not None else [(env, cons)])
    if k == "case":
        out = []
        for pats, s in st[2]:
            c = dict(cons); c[f"{st[1]}#case"] = ",".join(pats)
            out += paths(s, env, c)
        return out
    raise ValueError(k)


def parse_ctl(ctl):
    m = re.search(r"if \(reset == 1'b0\) _present_state <= (S_\d+);", ctl)
    init = m.group(1)
    i = ctl.index("always @(*)")
    body = ctl[i:]
    ci = body.index("case (_present_state)")
    pre = body[:ci]
    defaults = {}
    for lhs, rhs in re.findall(r"^\s*(\w+)\s*=\s*([^;]+);", pre, re.M):
        v = cval(rhs.strip()); defaults[lhs] = v if v is not None else rhs.strip()
    toks = TOK.findall(re.sub(r"//[^\n]*", "", body[ci:]))
    p = Parser(toks)
    st = p.stmt()                      # the case on _present_state
    assert st[0] == "case" and st[1] == "_present_state", st[:2]
    states = {}
    for pats, s in st[2]:
        for pat in pats:
            if pat == "default": continue
            states[pat] = paths(s, {}, {})
    return init, defaults, states


# ---------------------------------------------------------------- the pass
def main(src, dst):
    t = open(src).read()
    a, b = block(t, "module datapath_top_level(")
    dp = t[a:b]
    c0, c1 = block(t, "module controller_top_level(")
    ctl = t[c0:c1]
    insts, gates, assigns = parse_dp(dp)
    drv = {}
    for n, it in insts.items():
        for p, net in it["ports"].items():
            if p.startswith("out") or p == "return_port": drv[net] = n
    readers = defaultdict(list)          # net -> [(inst, port)]
    for n, it in insts.items():
        for p, net in it["ports"].items():
            if not (p.startswith("out") or p == "return_port"): readers[net].append((n, p))

    def to_reg(net):
        """the register whose output reaches this net through pure converters, else None"""
        while net in drv:
            n = drv[net]; it = insts[n]
            if it["typ"].startswith("register"): return n
            if not is_conv(n, it): return None
            net = it["ports"]["in1"]
        return None

    def terminal_readers(reg):
        """(inst, port) of every non-converter reader of a register's output (through converters)"""
        out, todo, seen = [], [insts[reg]["ports"]["out1"]], set()
        while todo:
            net = todo.pop()
            if net in seen: continue
            seen.add(net)
            for x, v in assigns.items():
                if re.search(r"\b%s\b" % re.escape(net), v): out.append(("assign:" + x, None))
            for g, ins in gates.items():
                if net in ins: out.append(("gate:" + g, None))
            for n, p in readers.get(net, []):
                if is_conv(n, insts[n]): todo.append(insts[n]["ports"]["out1"])
                else: out.append((n, p))
        return out

    # unit start: op selectors (selector_IN_UNBOUNDED_*) per fp unit
    def start_sels(unit):
        net = insts[unit]["ports"].get("start_port")
        if net is None: return None
        if net in gates: return gates[net]
        if net in assigns and re.fullmatch(r"\w+", assigns[net]): return [assigns[net]]
        return [net]
    units = [n for n, it in insts.items() if it["typ"].startswith("__float_")]
    cands = []         # (mux, unit, port, reg_sel1, reg_sel0)
    for u in units:
        for p in ("a", "b"):
            net = insts[u]["ports"].get(p)
            m = drv.get(net)
            if m is None or insts[m]["typ"] != "MUX_GATE": continue
            r1, r0 = to_reg(insts[m]["ports"]["in1"]), to_reg(insts[m]["ports"]["in2"])
            if r1 and r0 and r1 != r0 and len(readers[net]) == 1:
                cands.append((m, u, p, r1, r0))
    groups = defaultdict(list)
    for cnd in cands:
        groups[frozenset((cnd[3], cnd[4]))].append(cnd)

    init, defaults, states = parse_ctl(ctl)
    def val(env, sig):
        v = env.get(sig, defaults.get(sig, 0))
        return v if v in (0, 1) else "U"

    report, accepted = [], []
    for pair, cs in groups.items():
        muxes = {c[0] for c in cs}
        rs = sorted(pair)
        why = None
        for r in rs:
            for n, p in terminal_readers(r):
                if n not in muxes: why = f"{r} also read by {n}"; break
            if why: break
        if not why and width(insts[rs[0]]) != width(insts[rs[1]]):
            why = "register widths differ"
        sels = {c[1]: start_sels(c[1]) for c in cs}
        if not why and any(v is None for v in sels.values()):
            why = "no start port"
        if why:
            report.append(f"skip {rs}: {why}"); continue
        ok = None
        for K, D in ((cs[0][4], cs[0][3]), (cs[0][3], cs[0][4])):
            weK, weD = f"wrenable_reg_{K[4:]}", f"wrenable_reg_{D[4:]}"
            # (1) + the reachable 'last written' sets at each state's entry
            L = defaultdict(set); L[init] = {"N"}
            bad = None; changed = True
            while changed and not bad:
                changed = False
                for s, ps in states.items():
                    if not L[s]: continue
                    for env, cons in ps:
                        k, d = val(env, weK), val(env, weD)
                        if k != 0 and d != 0: bad = f"{s} may write both"; break
                        nxt = env.get("_next_state", defaults.get("_next_state"))
                        if nxt is None: bad = f"{s}: no next state on a path"; break
                        out = {"K"} if k == 1 else {"D"} if d == 1 else set(L[s])
                        if k == "U": out |= {"K"}
                        if d == "U": out |= {"D"}
                        if not out <= L[nxt]: L[nxt] |= out; changed = True
                    if bad: break
            # (2) every read in a state that starts the unit
            for m, u, p, r1, r0 in cs:
                if bad: break
                selm = insts[m]["ports"]["sel"]
                for s, ps in states.items():
                    if not L[s]: continue
                    for env, cons in ps:
                        st_ = [val(env, x) for x in sels[u]]
                        if all(v == 0 for v in st_): continue
                        sv = val(env, selm)
                        if sv == "U": bad = f"{m} select unknown in {s}"; break
                        r = r1 if sv == 1 else r0
                        need = {"D"} if r == D else {"K", "N"}
                        if not L[s] <= need:
                            bad = f"{m} in {s} reads {r} but last written {sorted(L[s])}"; break
                    if bad: break
            if not bad: ok = (K, D); break
            report.append(f"try K={K} D={D}: {bad}")
        if ok:
            accepted.append((ok, cs))
        else:
            report.append(f"skip {rs}")

    # rewrite the datapath text
    edits = []          # (start, end, new text)
    extra = []
    nb = 0
    for (K, D), cs in accepted:
        ik, idd = insts[K], insts[D]
        w = width(ik)
        inK, inD = ik["ports"]["in1"], idd["ports"]["in1"]
        weK, weD = f"wrenable_reg_{K[4:]}", f"wrenable_reg_{D[4:]}"
        extra += [f"  wire [{w-1}:0] coal_in_{K};", f"  wire coal_we_{K};",
                  f"  assign coal_in_{K} = {weD} ? {inD} : {inK};",
                  f"  assign coal_we_{K} = {weK} | {weD};"]
        s0, s1 = ik["span"]; txt = dp[s0:s1]
        txt = re.sub(r"\.in1\(%s\)" % re.escape(inK), f".in1(coal_in_{K})", txt, count=1)
        txt = re.sub(r"\.wenable\(%s\)" % re.escape(weK), f".wenable(coal_we_{K})", txt, count=1)
        edits.append((s0, s1, txt))
        for m, u, p, r1, r0 in cs:
            src_net = insts[m]["ports"]["in1"] if r1 == K else insts[m]["ports"]["in2"]
            nb += width(insts[m]) or 0
            s0, s1 = insts[u]["span"]
            edits.append((s0, s1, ("U", u, p, insts[u]["ports"][p], src_net)))
    # unit edits may stack on one instance (ports a and b): apply per instance
    per_inst = defaultdict(list); other = []
    for e in edits:
        (per_inst[e[:2]].append(e[2]) if isinstance(e[2], tuple) else other.append(e))
    for (s0, s1), es in per_inst.items():
        txt = dp[s0:s1]
        for _, u, p, old, new in es:
            txt = txt.replace(f".{p}({old})", f".{p}({new})", 1)
        other.append((s0, s1, txt))
    other.sort()
    out, pos = [], 0
    for s0, s1, txt in other:
        out.append(dp[pos:s0]); out.append(txt); pos = s1
    out.append(dp[pos:])
    ndp = "".join(out)
    if extra:
        # declared BEFORE their first use (a net used before its declaration is an implicit 1-bit wire: xsim and
        # Vivado refuse the later declaration): right before the datapath's first wire declaration
        # and the assigns at the end of the module, after every net they read is declared
        decl = [x for x in extra if x.lstrip().startswith("wire ")]
        asg = [x for x in extra if x.lstrip().startswith("assign ")]
        m = re.search(r"^  wire ", ndp, re.M)
        k = m.start()
        ndp = ndp[:k] + "  // coalesce_regs.py: merged phi / intra register pairs\n" + "\n".join(decl) + "\n" + ndp[k:]
        ndp = ndp.rstrip() + "\n  // coalesce_regs.py: the merged registers' input and write enable\n" + "\n".join(asg) + "\n"
    open(dst, "w").write(t[:a] + ndp + t[b:])
    nm = sum(len(cs) for _, cs in accepted)
    print(f"coalesce_regs: {len(cands)} reg-pair fp-input muxes in {len(groups)} pairs; merged {len(accepted)} pairs, "
          f"removed {nm} muxes ({nb} mux input bits), {len(accepted)} registers")
    for r in report: print("  " + r)
    return 0 if len(accepted) == len(groups) else 3


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2]))
