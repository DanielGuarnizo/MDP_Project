"""Give the floating-point units of a flow kernel's module three or five cycles instead of one.

An addition is the longest path of the kernel, and a multiplication behind the choice of its operand the next. The compute
group and the drain of a flow kernel are pipelines without a short feedback, so a result may come later, as long as all
that meet are late by the same: FactorFlow counts these cycles in the words that lead and follow the stream
(rowsplit/flow.py), and the C is written with those counts. Two cases. On Bambu's controller (every state, every path)
this proves which one a unit is, or refuses the module:

  late   registers behind the unit, enabled by its start: with two, its result comes two starts later. The result is stored on
         every path of every state the unit works in, and in no other state of the loop, and no operand depends on an earlier
         result: all of the group's units, and the first level of the drain's tree. xilinx_cores.py replaces unit and registers by a core that has them inside.
  held   operands and result are stored at the end of the one state S the unit works in, and another state always lies
         between two visits of S: the operands hold for two cycles or more. Nothing changes but the unit's name, by which
         the timing constraints (src/vitis) give its paths two cycles (the drain's accumulation, and its tree after the
         first level).
"""
import re

from steps import Refused, need

from bambu.bambu_verilog import block, is_conv, parse_controller, splice
from bambu.coalesce_registers import Datapath

UNITS = ("__float_adde8m23b_127nih", "__float_mule8m23b_127nih")
CYCLES = (3, 5)    # of a late unit. With two, a core has its register next to the operands or the result, and is hardly faster


def rewrite(text, cycles) -> tuple:
    """A module's Verilog, the cycles of its late units -> (the Verilog with the registers, a report)."""
    need(cycles in CYCLES, f"units of {cycles} cycles: {CYCLES} exist")
    i, j = block(text, "module datapath_top_level(")
    a, b = block(text, "module controller_top_level(")
    module = _Module(text[i:j], parse_controller(text[a:b]))
    edits, count, starts = [], {}, set()
    for name, it in module.data.insts.items():
        if it["typ"] in UNITS:
            case, start = module.case(name)
            kind = (case, it["typ"])
            if case == "late":
                need(name not in module.after_unit(name), f"{name}: it adds to its own earlier result, which cannot come later, and its operands do not hold")
                starts.add(start)
            count[kind] = count.get(kind, 0) + 1
            s, e = (i + x for x in it["span"])
            edits.append((s, e, text[s:e].replace(it["typ"], named(it["typ"], case, cycles), 1)))
    need(edits, "no floating-point unit to give a register")
    need(len(starts) <= 1, f"the late units start in different states {sorted(map(sorted, starts))}: their results would not stay together")
    new = splice(text, edits).rstrip() + "\n" + "".join("\n" + behind(*kind, cycles) + "\n" for kind in sorted(count))
    return new, ["pipeline_units: " + ", ".join(f"{n} {'adders' if '_add' in unit else 'multipliers'} {case}" + (f", {cycles} cycles" if case == "late" else "") for (case, unit), n in sorted(count.items()))]


def named(unit, case, cycles) -> str:
    return f"{unit}_{case}{cycles if case == 'late' else ''}"


def case_of(name):
    """(unit, late or held, its cycles or None) of a module that behind() wrote, or None."""
    m = re.fullmatch(r"(.*)_(?:(late)(\d+)|(held))", name, re.S)
    return m and (m.group(1), m.group(2) or m.group(4), m.group(3) and int(m.group(3)))


def behind(case, unit, cycles) -> str:
    """Bambu's unit as one of this case. Its text, less the last newline, is the module's."""
    late = range(cycles - 1) if case == "late" else ()
    return (f"module {named(unit, case, cycles)}(clock, reset, start_port, done_port, a, b, return_port);\n"
            "  input clock; input reset; input start_port;\n  input [63:0] a; input [63:0] b;\n"
            "  output done_port; output [63:0] return_port;\n  wire [63:0] sum;\n"
            f"  {unit} u (.clock(clock), .reset(reset), .start_port(start_port), .done_port(done_port), .a(a), .b(b), .return_port(sum));\n"
            + (f"  reg [63:0] {', '.join(f'late{k}' for k in late)};\n  always @(posedge clock) if (start_port) begin "
               + " ".join(f"late{k} <= {f'late{k - 1}' if k else 'sum'};" for k in late) + " end\n" if late else "")
            + f"  assign return_port = {f'late{late[-1]}' if late else 'sum'};\nendmodule")


class _Module:
    def __init__(self, datapath, controller):
        self.data = Datapath(datapath)
        self.init, self.defaults, self.states = controller
        self.after = {s: {self._value(env, "_next_state") for env, _ in paths} for s, paths in self.states.items()}

    def _value(self, env, signal):
        return env.get(signal, self.defaults.get(signal, 0))

    def _reached(self, todo) -> set:
        seen, todo = set(), set(todo)
        while todo:
            s = todo.pop()
            if s not in seen:
                seen.add(s)
                todo |= self.after.get(s, set())
        return seen

    def _inner(self) -> set:
        """The states of the loop itself: they reach themselves without passing the reset state again."""
        cut = {s: n - {self.init} for s, n in self.after.items()}
        out = set()
        for s in self.states:
            seen, todo = set(), set(cut[s])
            while todo:
                x = todo.pop()
                if x not in seen:
                    seen.add(x)
                    todo |= cut.get(x, set())
            if s in seen:
                out.add(s)
        return out

    def when(self, signals) -> dict:
        """{state of the loop: whether one of the signals is set on "every" path or on "some"} where it can be set."""
        out = {}
        for s in self._inner():
            on = [any(self._value(env, x) != 0 for x in signals) for env, _ in self.states[s]]
            sure = [any(self._value(env, x) == 1 for x in signals) for env, _ in self.states[s]]
            if any(on):
                out[s] = "every" if all(sure) else "some"
        return out

    def enables(self, register) -> list:
        """The controller's signals that write a register."""
        net = self.data.insts[register]["ports"]["wenable"]
        return re.findall(r"wrenable_\w+", self.data.assigns[net]) if net in self.data.assigns else [net]

    def sources(self, net) -> set:
        """The registers a net reads: directly, through converters, or through one multiplexer."""
        out, todo = set(), [net]
        while todo:
            n = self.data.driver.get(todo.pop())
            need(n is not None, "an adder's operand is not a register")
            it = self.data.insts[n]
            if it["typ"].startswith("register"):
                out.add(n)
            elif is_conv(n, it):
                todo.append(it["ports"]["in1"])
            else:
                raise Refused(f"an adder's operand comes from {it['typ']}")
        return out

    def results(self, net) -> set:
        """The registers that store a unit's result: through converters, the merged registers' inputs, and wiring."""
        out, todo, seen = set(), [net], set()
        while todo:
            n = todo.pop()
            if n in seen:
                continue
            seen.add(n)
            for x, _ in self.data.readers.get(n, []):
                it = self.data.insts[x]
                if it["typ"].startswith("register"):
                    out.add(x)
                else:
                    need(is_conv(x, it) or re.match(r"MUX_GATE|ui_(bit_ior|lshift)_expr", it["typ"]), f"an adder's result feeds {it['typ']}")
                    todo.append(it["ports"]["out1"])
            todo += [x for x, v in self.data.assigns.items() if re.search(rf"\b{re.escape(n)}\b", v)]
        return out

    def after_unit(self, unit) -> set:
        """Everything in the datapath that a unit's result can reach."""
        if not hasattr(self, "_reads"):             # net -> what it goes into: instances, and the nets assigned from it
            self._reads = {n: {x for x, _ in r} for n, r in self.data.readers.items()}
            for x, v in self.data.assigns.items():
                for n in re.findall(r"[A-Za-z_]\w*", v):
                    self._reads.setdefault(n, set()).add(("net", x))
        out, todo = set(), [("net", self.data.insts[unit]["ports"]["return_port"])]
        while todo:
            _, net = todo.pop()
            for x in self._reads.get(net, ()):
                if x not in out:
                    out.add(x)
                    todo += [x] if isinstance(x, tuple) else [("net", n) for p, n in self.data.insts[x]["ports"].items() if p.startswith("out") or p == "return_port"]
        return out

    def case(self, unit) -> tuple:
        """(late or held, the states it starts in)."""
        ports = self.data.insts[unit]["ports"]
        start = self.when(self.data.starts(unit))
        need(start and set(start.values()) == {"every"}, f"{unit}: it does not start on every path of the states it works in")
        results = [self.when(self.enables(r)) for r in self.results(ports["return_port"])]
        need({s for r in results for s in r} == set(start) and all(v == "every" for r in results for v in r.values()),
             f"{unit}: its result is not stored in every state it works in, and there only")
        if len(start) > 1:
            return "late", frozenset(start)
        (s,) = start
        need(s not in self.after[s], f"{unit}: {s} can follow itself")
        operands = [self.when(self.enables(r)) for p in ("a", "b") for r in self.sources(ports[p])]
        return "held" if operands and all(set(o) == {s} for o in operands) else "late", frozenset(start)
