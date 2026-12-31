"""Merge the register pairs Bambu puts in front of floating-point units.

The compute group handles two positions in an iteration of two states, on one set of units. Bambu keeps a value
carried into the next iteration and a value computed in this one in two registers, K and D, and puts a 2:1
multiplexer in front of the unit's operand to read one in each state. For every such pair whose registers feed nothing
else, this proves on Bambu's own controller (every state, every path, every write enable and select) that

  (1) no transition writes both K and D;
  (2) wherever the unit starts and the multiplexer selects D, the last of the two written on every path to that state
      is D; and the same for K (or neither was written since the reset);

and then keeps only K, written whenever K or D was.

A second kind of pair: D takes K's own value, for the second position, because Bambu stores what an operation takes out of a
register. If on every path K is not written between that copy and the unit's read of D, the unit reads K itself, and nothing
is left that reads D.
 The unit reads the same value in every cycle. A pair that fails a
check stays as it is, and the report says why. Only the datapath changes.
"""
import re
from collections import defaultdict, namedtuple

from bambu.bambu_verilog import block, declare, drivers, is_conv, parse_controller, parse_datapath, splice, width

# a multiplexer in front of a unit's operand, and the registers it reads when its select is 1 and 0
Operand = namedtuple("Operand", "mux unit port reg1 reg0")


class Datapath:
    def __init__(self, text):
        self.insts, self.gates, self.assigns = parse_datapath(text)
        self.driver = drivers(self.insts)
        self.readers = defaultdict(list)            # net -> [(instance, port)]
        for n, it in self.insts.items():
            for p, net in it["ports"].items():
                if not (p.startswith("out") or p == "return_port"):
                    self.readers[net].append((n, p))

    def register_behind(self, net):
        """The register whose output is this net, possibly through converters; None if it is anything else."""
        while net in self.driver:
            n = self.driver[net]
            if self.insts[n]["typ"].startswith("register"):
                return n
            if not is_conv(n, self.insts[n]):
                return None
            net = self.insts[n]["ports"]["in1"]
        return None

    def readers_of(self, reg) -> list:
        """Whatever reads a register's output, directly or through converters."""
        out, todo, seen = [], [self.insts[reg]["ports"]["out1"]], set()
        while todo:
            net = todo.pop()
            if net in seen:
                continue
            seen.add(net)
            out += [f"assign:{x}" for x, v in self.assigns.items() if re.search(rf"\b{re.escape(net)}\b", v)]
            out += [f"gate:{g}" for g, ins in self.gates.items() if net in ins]
            for n, _ in self.readers.get(net, []):
                if is_conv(n, self.insts[n]):
                    todo.append(self.insts[n]["ports"]["out1"])
                else:
                    out.append(n)
        return out

    def starts(self, unit):
        """The controller's signals that start a unit; None without a start port."""
        net = self.insts[unit]["ports"].get("start_port")
        if net in self.gates:
            return self.gates[net]
        if net in self.assigns and re.fullmatch(r"\w+", self.assigns[net]):
            return [self.assigns[net]]
        return None if net is None else [net]

    def operands(self) -> list:
        """The operands of the shared units, floating-point or a function of the module's own C, that select between two registers."""
        out = []
        for u in (n for n, it in self.insts.items() if {"start_port", "return_port"} <= it["ports"].keys()):
            for p in self.insts[u]["ports"].keys() - {"clock", "reset", "start_port", "done_port", "return_port"}:
                net = self.insts[u]["ports"][p]
                m = self.driver.get(net)
                if m is None or self.insts[m]["typ"] != "MUX_GATE" or len(self.readers[net]) != 1:
                    continue
                r1, r0 = (self.register_behind(self.insts[m]["ports"][x]) for x in ("in1", "in2"))
                if r1 and r0 and r1 != r0:
                    out.append(Operand(m, u, p, r1, r0))
        return out

    def obstacle(self, pair, operands):
        """Why the pair cannot be merged whatever the controller does, or None."""
        for r in pair:
            for reader in self.readers_of(r):
                if reader not in {o.mux for o in operands}:
                    return f"{r} also read by {reader}"
        if width(self.insts[pair[0]]) != width(self.insts[pair[1]]):
            return "register widths differ"
        if any(self.starts(o.unit) is None for o in operands):
            return "no start port"
        return None


def _copies(dp, K, D) -> bool:
    """D's only input is K's output, all of its bits."""
    net, bits = dp.insts[D]["ports"]["in1"], width(dp.insts[D])
    while net in dp.driver:
        n = dp.driver[net]
        if n == K:
            return width(dp.insts[K]) == bits
        if not is_conv(n, dp.insts[n]) or min(width(dp.insts[n]) or 0, width(dp.insts[n], "out1") or 0) < bits:
            return False
        net = dp.insts[n]["ports"]["in1"]
    return False


def _stale(dp, controller, K, D, operands):
    """Why D may differ from K, which it copies, where a unit reads it, or None."""
    init, defaults, states = controller
    equal = {init: {False}}                         # state -> whether D may (not) hold K's value on entering it
    todo = [init]
    while todo:
        s = todo.pop()
        for env, _ in states.get(s, ()):
            k, d = (env.get(_enable(x), defaults.get(_enable(x), 0)) for x in (K, D))
            after = env.get("_next_state", defaults.get("_next_state"))
            if after is None:
                return f"{s}: no next state on a path"
            new = {False} if k != 0 else {True} if d == 1 else set(equal[s])
            if not new <= equal.setdefault(after, set()):
                equal[after] |= new
                todo.append(after)
    for o in operands:
        select, starts = dp.insts[o.mux]["ports"]["sel"], dp.starts(o.unit)
        if starts is None:
            return "no start port"
        for s, paths in states.items():
            for env, _ in paths:
                if s not in equal or all(env.get(x, defaults.get(x, 0)) == 0 for x in starts):
                    continue
                v = env.get(select, defaults.get(select, 0))
                if v not in (0, 1):
                    return f"{o.mux}: select unknown in {s}"
                if (o.reg1 if v == 1 else o.reg0) == D and equal[s] != {True}:
                    return f"{o.mux} reads {D} in {s}, where {K} may have changed"
    return None


def _enable(reg) -> str:
    return "wrenable_" + reg


def _violation(dp, controller, K, D, operands):
    """Why K cannot stand for both registers (checks 1 and 2), or None."""
    init, defaults, states = controller

    def value(env, signal):
        v = env.get(signal, defaults.get(signal, 0))
        return v if v in (0, 1) else "unknown"

    last = defaultdict(set)                         # state -> which of the two may be the last written on entering it
    last[init] = {"none"}
    changed = True
    while changed:
        changed = False
        for s, paths in states.items():
            if not last[s]:
                continue
            for env, _ in paths:
                k, d = value(env, _enable(K)), value(env, _enable(D))
                if k != 0 and d != 0:
                    return f"{s} may write both"
                after = env.get("_next_state", defaults.get("_next_state"))
                if after is None:
                    return f"{s}: no next state on a path"
                written = {"K"} if k == 1 else {"D"} if d == 1 else set(last[s])
                written |= ({"K"} if k == "unknown" else set()) | ({"D"} if d == "unknown" else set())
                if not written <= last[after]:
                    last[after] |= written
                    changed = True
    for o in operands:
        select, starts = dp.insts[o.mux]["ports"]["sel"], dp.starts(o.unit)
        for s, paths in states.items():
            for env, _ in paths:
                if not last[s] or all(value(env, x) == 0 for x in starts):
                    continue
                v = value(env, select)
                if v == "unknown":
                    return f"{o.mux}: select unknown in {s}"
                read = o.reg1 if v == 1 else o.reg0
                if not last[s] <= ({"D"} if read == D else {"K", "none"}):
                    return f"{o.mux} reads {read} in {s}, last written {sorted(last[s])}"
    return None


def rewrite(t):
    """A module's Verilog -> (the rewritten Verilog, report lines)."""
    a, b = block(t, "module datapath_top_level(")
    c0, c1 = block(t, "module controller_top_level(")
    dp, controller = Datapath(t[a:b]), parse_controller(t[c0:c1])
    operands = dp.operands()
    pairs = defaultdict(list)
    for o in operands:
        pairs[frozenset((o.reg1, o.reg0))].append(o)
    merged, copied, notes = [], [], []
    for pair, ops in pairs.items():
        copy = [(K, D) for K, D in ((ops[0].reg0, ops[0].reg1), (ops[0].reg1, ops[0].reg0)) if _copies(dp, K, D)]
        if copy and not _stale(dp, controller, *copy[0], ops):
            copied.append((*copy[0], ops))
            continue
        why = dp.obstacle(sorted(pair), ops)
        for K, D in () if why else ((ops[0].reg0, ops[0].reg1), (ops[0].reg1, ops[0].reg0)):
            why = _violation(dp, controller, K, D, ops)
            if not why:
                merged.append((K, D, ops))
                break
        if why:
            notes.append(f"  {sorted(pair)} stay: {why}")

    text, wires, assigns, bits = {}, [], [], 0      # text: the changed instances, by their place in the datapath
    for K, D, ops in merged:
        reg = dp.insts[K]
        in_k, in_d = reg["ports"]["in1"], dp.insts[D]["ports"]["in1"]
        text[reg["span"]] = t[a:b][slice(*reg["span"])].replace(f".wenable({_enable(K)})", f".wenable(coal_we_{K})", 1)
        wires.append(f"  wire coal_we_{K};")
        assigns.append(f"  assign coal_we_{K} = {_enable(K)} | {_enable(D)};")
        if in_k != in_d:            # else both came from one unit, and its output goes straight into the register, which can then be a DSP's
            wires.append(f"  wire [{width(reg) - 1}:0] coal_in_{K};")
            assigns.append(f"  assign coal_in_{K} = {_enable(D)} ? {in_d} : {in_k};")
            text[reg["span"]] = text[reg["span"]].replace(f".in1({in_k})", f".in1(coal_in_{K})", 1)
    for K, _, ops in merged + copied:
        for o in ops:
            mux, unit = dp.insts[o.mux], dp.insts[o.unit]
            from_k = mux["ports"]["in1" if o.reg1 == K else "in2"]
            before = text.get(unit["span"], t[a:b][slice(*unit["span"])])
            text[unit["span"]] = before.replace(f".{o.port}({unit['ports'][o.port]})", f".{o.port}({from_k})", 1)
            bits += width(mux) or 0
    new = declare(splice(t[a:b], [(s, e, x) for (s, e), x in text.items()]), wires, assigns, "coalesce_registers: merged register pairs")
    return t[:a] + new + t[b:], [
        f"coalesce_registers: merged {len(merged)} of {len(pairs)} register pairs, "
        + (f"read the original of {len(copied)} copies, " if copied else "") + f"removed {sum(len(o) for _, _, o in merged + copied)} "
        f"of {len(operands)} operand multiplexers ({bits} input bits)"] + notes
