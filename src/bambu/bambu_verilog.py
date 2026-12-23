"""Reading Bambu's Verilog: the datapath's instances and nets, and the controller's states with every path through
them. The rewrites of a module (coalesce_registers, fuse_write, zero_reset, hold_enable) prove on these that they
change no value and no cycle."""
import re

CONV = ("UUdata_converter_FU", "IUdata_converter_FU", "UIdata_converter_FU", "IIdata_converter_FU")
TOK = re.compile(r"\d+'[bdhBDH][0-9a-fA-FxXzZ?_]+|[A-Za-z_]\w*|==|!=|<=|\S")


def block(t, head):
    """(start, end) of the module whose text begins with head, its `endmodule` excluded"""
    i = t.index(head)
    return i, t.index("endmodule", i)


def drivers(insts):
    """{net: the instance that drives it}"""
    return {net: n for n, it in insts.items() for p, net in it["ports"].items() if p.startswith("out") or p == "return_port"}


def declare(dp, wires, assigns, what):
    """The datapath text dp with new wires, declared before the first wire (a net used before its declaration is an
    implicit 1-bit wire), and their assigns at its end, after every net they read."""
    if not wires:
        return dp
    k = re.search(r"^  wire ", dp, re.M).start()
    dp = dp[:k] + f"  // {what}\n" + "\n".join(wires) + "\n" + dp[k:]
    return dp.rstrip() + f"\n  // {what}\n" + "\n".join(assigns) + "\n"


def splice(text, edits):
    """text with every (start, end, new) applied"""
    out, pos = [], 0
    for s, e, new in sorted(edits):
        out += [text[pos:s], new]
        pos = e
    return "".join(out + [text[pos:]])


def parse_datapath(dp):
    """-> (instances {name: typ, params, ports, span}, or-gates {out: inputs}, assigns {net: expression})"""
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


class Parser:
    """The statements of a controller's always block."""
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


def parse_controller(ctl):
    """-> (reset state, default values, {state: every path through it as (assignments, conditions)})"""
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
    st = p.stmt()
    assert st[0] == "case" and st[1] == "_present_state", st[:2]
    states = {}
    for pats, s in st[2]:
        for pat in pats:
            if pat == "default": continue
            states[pat] = paths(s, {}, {})
    return init, defaults, states
