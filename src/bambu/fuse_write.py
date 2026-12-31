"""Write the compute group's beat in the state that computes it.

With nd control a block of W positions takes W/2 iterations of two states and one state more, X, which only starts the
FIFO writes of the finished beat (Bambu 2024.10 never puts a FIFO write in the state of a block's branch). For every
such X this proves on Bambu's own controller and datapath that

  (1) X has one predecessor, P; every path of P into X writes the register D that holds each writer's data, and no
      other transition writes it;
  (2) X does nothing but start its writers, write registers and branch on `all FIFOs took their beat`; and P assigns
      none of the signals X assigns;
  (3) the state that waits for a full FIFO starts no writer and writes no register;

and then P does X's work itself, on its way into X. A writer reads, in P, what D is about to capture, and in the wait
state what D holds: one 2:1 multiplexer a bit, except for the bits that cannot change in between. Values, their order
and every FIFO's contents stay the same, and every block takes one cycle less. A state that fails a check stays as it
is, and the report says why. Runs after coalesce_registers.
"""
import re
from collections import namedtuple

from bambu.bambu_verilog import block, declare, drivers, parse_controller, parse_datapath, splice

# a FIFO writer's instance type
WRITER = re.compile(r"\w+_bambu_artificial_ParmMgr_Write_fifo_modgen$")
CONVERTERS = ("UUdata_converter_FU", "IUdata_converter_FU", "UIdata_converter_FU", "IIdata_converter_FU")
NOTHING = frozenset()
WIDEST = 4096                                       # bits: wider than any net of a module

# a write state X that P can take over: the state that waits for a full FIFO, the writers X starts, the register D
# behind each writer, and the registers that may change between P and the end of the wait
Fusion = namedtuple("Fusion", "write before wait writers beat changing")


class Cone:
    """What every bit of a datapath net is computed from: a list, bit 0 first, of sets of registers, units and inputs."""

    def __init__(self, insts, assigns):
        self.insts, self.assigns, self.driver, self.known = insts, assigns, drivers(insts), {}

    def bits(self, net) -> list:
        net = net.strip()
        if net not in self.known:
            self.known[net] = None
            self.known[net] = self._bits(net)
        if self.known[net] is None:
            raise ValueError(f"combinational loop through {net}")
        return self.known[net]

    def _bits(self, net) -> list:
        if net in self.assigns and net not in self.driver:
            return [_union(b for x in re.findall(r"[A-Za-z_]\w*", self.assigns[net]) for b in self.bits(x))] * WIDEST
        if net not in self.driver:
            return [frozenset([net])] * WIDEST              # an input, of any width
        n = self.driver[net]
        it = self.insts[n]
        kind, ports, width = it["typ"], it["ports"], int(_parameter(it, "BITSIZE_out1") or 1)

        def operand(p) -> list:
            b = self.bits(ports[p])[:int(_parameter(it, "BITSIZE_" + p) or width)]
            return b + [NOTHING] * (WIDEST - len(b))

        if kind == "constant_value":
            return [NOTHING] * width
        if kind.startswith(("register", "__float_")):
            return [frozenset([n])] * width
        if kind in CONVERTERS:
            b = operand("in1")
            size = int(_parameter(it, "BITSIZE_in1") or width)
            return [b[size - 1] if kind[0] == "I" and i >= size else b[i] for i in range(width)]
        if kind in ("ui_lshift_expr_FU", "ui_rshift_expr_FU"):
            by = self._constant(ports["in2"])
            b = operand("in1")
            if by is None:
                return [_union(b)] * width
            by = -by if kind == "ui_lshift_expr_FU" else by
            return [b[i + by] if i + by >= 0 else NOTHING for i in range(width)]
        if kind in ("ui_bit_ior_expr_FU", "ui_bit_and_expr_FU", "ui_bit_xor_expr_FU"):
            return [x | y for x, y in zip(operand("in1"), operand("in2"))][:width]
        if kind == "ui_cond_expr_FU":
            select = _union(operand("in1"))
            return [select | x | y for x, y in zip(operand("in2"), operand("in3"))][:width]
        if kind == "MUX_GATE":
            return [frozenset([ports["sel"]]) | x | y for x, y in zip(operand("in1"), operand("in2"))][:width]
        # anything else: every bit from every bit of every input, and from the unit itself
        inputs = [x for p, x in ports.items() if not p.startswith("out") and p not in ("clock", "reset", "return_port")]
        return [frozenset([n]) | _union(b for x in inputs for b in self.bits(x))] * width

    def _constant(self, net):
        n = self.driver.get(net.strip())
        m = re.fullmatch(r"\d+'b([01]+)", _parameter(self.insts[n], "value") or "") if n else None
        return int(m.group(1), 2) if m and self.insts[n]["typ"] == "constant_value" else None


def _union(sets) -> frozenset:
    return NOTHING.union(*sets)


def _parameter(inst, name):
    m = re.search(rf"\.{name}\(([^()]*)\)", inst["params"])
    return m.group(1) if m else None


def _state_text(ctl, state) -> tuple:
    """(start, end) of what a state does, `begin ... end`, in the controller."""
    i = ctl.index("case (_present_state)")
    i += re.search(rf"\n\s+{state}\s*:\s*\n", ctl[i:]).end()
    depth = 0
    for t in re.finditer(r"\b(begin|end|case|casez|casex|endcase)\b", ctl[i:]):
        depth += -1 if t.group(1).startswith("end") else 1
        if depth == 0:
            return i, i + t.end()
    raise ValueError(state)


def _next(env):
    return env.get("_next_state")


def _plan(X, starts, insts, ctl, controller):
    """The fusion of write state X, or why it is not possible. starts: {writer: the signal that starts it}."""
    reset, defaults, states = controller
    value = lambda env, s: env.get(s, defaults.get(s, 0))                                   # noqa: E731
    before = {s for s, paths in states.items() if any(_next(env) == X for env, _ in paths)}
    if len(before) != 1 or X in before or X == reset:
        return f"{X}: predecessors {sorted(before)}, not one other state"
    P = next(iter(before))
    writers = [w for w, s in starts.items() if any(value(env, s) == 1 for env, _ in states[X])]
    # (1) every path of P into X writes every writer's register, and nothing else does
    beat, driver = {}, drivers(insts)
    for w in writers:
        D = beat[w] = driver.get(insts[w]["ports"]["in2"])
        if D is None or not insts[D]["typ"].startswith("register"):
            return f"{X}: the data of {w} is not a register's output"
        for s, paths in states.items():
            for env, _ in paths:
                into, v = s == P and _next(env) == X, value(env, f"wrenable_{D}")
                if into and v != 1:
                    return f"{X}: {P} goes to {X} without writing {D}"
                if not into and v != 0:
                    return f"{X}: {D} also written in {s}"
    # (2) X only starts its writers, writes registers and branches
    signals = {k for env, _ in states[X] for k in env} - {"_next_state"}
    for k in sorted(signals):
        if not k.startswith(("selector_IN_UNBOUNDED_", "wrenable_reg_", "muenable_")):
            return f"{X} assigns {k}"
        if k.startswith("selector_IN_UNBOUNDED_") and k not in starts.values():
            return f"{X} starts a unit other than its writers ({k})"
    after = {_next(env) for env, _ in states[X]}
    waits = [s for s in after if any(_next(env) == s for env, _ in states.get(s, []))]
    if len(after) != 2 or len(waits) != 1:
        return f"{X} goes to {sorted(after)}, not to one wait state and one other"
    wait = waits[0]
    text = ctl[slice(*_state_text(ctl, P))]
    for k in sorted(signals):
        if re.search(rf"\b{re.escape(k)}\s*=", text):
            return f"{P} assigns {k}, which {X} assigns"
    if text.count(f"_next_state = {X};") != 1:
        return f"{P} names {X} {text.count(f'_next_state = {X};')} times"
    # (3) the wait state changes nothing
    for env, _ in states[wait]:
        for k, v in env.items():
            if k.startswith(("wrenable_reg_", "selector_IN_UNBOUNDED_")) and v != 0:
                return f"wait state {wait} sets {k}"
        if _next(env) not in after:
            return f"wait state {wait} leaves to {_next(env)}"
    changing = {k[len("wrenable_"):] for s, paths in states.items() for env, _ in paths
                if (s == P and _next(env) == X) or s in (X, wait) for k, v in env.items() if k.startswith("wrenable_reg_") and v != 0}
    return Fusion(X, P, wait, sorted(writers), beat, changing)


def _fused_data(D, insts, cone, changing) -> tuple:
    """What a writer reads in P and in the wait state -> (expression, bits multiplexed, bits read from D's input). A bit
    computed only from registers that do not change in between needs no multiplexer."""
    new, held = insts[D]["ports"]["in1"], insts[D]["ports"]["out1"]
    bits = cone.bits(new)[:int(_parameter(insts[D], "BITSIZE_in1"))]
    fixed = [all(x in insts and insts[x]["typ"].startswith("register") and x not in changing for x in b) for b in bits]
    parts, i = [], 0
    while i < len(fixed):                           # runs of equal kind
        j = i
        while j + 1 < len(fixed) and fixed[j + 1] == fixed[i]:
            j += 1
        parts.append(f"{new}[{j}:{i}]" if fixed[i] else f"(wrenable_{D} ? {new}[{j}:{i}] : {held}[{j}:{i}])")
        i = j + 1
    return "{" + ", ".join(reversed(parts)) + "}", fixed.count(False), fixed.count(True)


def _take_over(ctl, f) -> str:
    """The controller with X's statements where P went to X."""
    body = ctl[slice(*_state_text(ctl, f.write))]
    lines = [x for x in body[body.index("begin") + 5:body.rindex("end")].splitlines() if x.strip()]
    margin = min(len(x) - len(x.lstrip()) for x in lines)
    a, b = _state_text(ctl, f.before)
    text, jump = ctl[a:b], f"_next_state = {f.write};"
    k = text.index(jump)
    indent = text[text.rfind("\n", 0, k) + 1:k]
    work = f"// fuse_write: the beat write of {f.write}\n" + "\n".join(indent + x[margin:] for x in lines)
    return ctl[:a] + text[:k] + work + text[k + len(jump):] + ctl[b:]


def rewrite(t):
    """A module's Verilog -> (the rewritten Verilog, report lines)."""
    a, b = block(t, "module datapath_top_level(")
    c0, c1 = block(t, "module controller_top_level(")
    dp, ctl = t[a:b], t[c0:c1]
    insts, _, assigns = parse_datapath(dp)
    controller = parse_controller(ctl)
    starts = {n: it["ports"]["start_port"].strip("{} ") for n, it in insts.items() if WRITER.match(it["typ"])}
    _, defaults, states = controller
    write_states = sorted(s for s, paths in states.items()
                          if any(env.get(x, defaults.get(x, 0)) == 1 for env, _ in paths for x in starts.values()))
    plans = [_plan(X, starts, insts, ctl, controller) for X in write_states]
    fusions = [p for p in plans if isinstance(p, Fusion)]

    cone = Cone(insts, assigns)
    edits, wires, connect, multiplexed, direct = [], [], [], 0, 0
    for f in fusions:
        for w in f.writers:
            data, m, d = _fused_data(f.beat[w], insts, cone, f.changing)
            multiplexed, direct = multiplexed + m, direct + d
            wires.append(f"  wire [{m + d - 1}:0] fuse_in2_{w};")
            connect.append(f"  assign fuse_in2_{w} = {data};")
            s, e = insts[w]["span"]
            edits.append((s, e, dp[s:e].replace(f".in2({insts[w]['ports']['in2']})", f".in2(fuse_in2_{w})", 1)))
        ctl = _take_over(ctl, f)
    dp = declare(splice(dp, edits), wires, connect, "fuse_write: the writers' data, D's input in the fused state and D in the wait state")
    parse_controller(ctl)                           # it must still read as a controller
    done = ", ".join(f"{f.write} into {f.before}, wait {f.wait}" for f in fusions)
    return t[:a] + dp + t[b:c0] + ctl + t[c1:], [
        f"fuse_write: fused {len(fusions)} of {len(write_states)} write states ({done}); {multiplexed} data bits multiplexed, "
        f"{direct} read from D's input directly"] + [f"  stays: {p}" for p in plans if not isinstance(p, Fusion)]
