"""Decode Bambu's one-hot controllers with one state bit per test.

Bambu writes every controller as `case (_present_state) S_18 : ...` with one-hot state constants. Vivado does not see
a state machine in it and compares the whole state register for every state, two or three levels of logic in front of
every enable and select of the datapath. The state register only ever holds one of the constants, so testing its one
set bit is the same: `case (1'b1) _present_state[18] : ...`. Assignments to the next state keep the constants.
"""
import re

from steps import Refused


def rewrite(text) -> tuple:
    """The kernel's Verilog -> (the rewritten Verilog, the number of controllers rewritten)."""
    out, pos, n = [], 0, 0
    for mod in re.finditer(r"^module\s+\w+.*?^endmodule", text, re.S | re.M):
        body = mod.group(0)
        states = dict(re.findall(r"\b(S_\d+)\s*=\s*\d+'b([01]+)", body))
        if len(states) < 2 or any(v.count("1") != 1 for v in states.values()):
            continue
        bit = {k: len(v) - 1 - v.index("1") for k, v in states.items()}
        new, i = [], 0
        for m in re.finditer(r"case \(_present_state\)", body):
            if m.start() < i:
                continue
            depth, end = 1, None                    # the matching endcase: Bambu nests case blocks in the states
            for t in re.finditer(r"\b(case|casez|casex|endcase)\b", body[m.end():]):
                depth += -1 if t.group(1) == "endcase" else 1
                if depth == 0:
                    end = m.end() + t.start()
                    break
            assert end is not None, "unbalanced case/endcase"
            items, k = re.subn(r"(?m)^(\s*)(S_\d+)(\s*:)", lambda g: f"{g.group(1)}_present_state[{bit[g.group(2)]}]{g.group(3)}",
                               body[m.end():end])
            if k:
                new += [body[i:m.start()], "(* parallel_case *) case (1'b1)", items, "endcase"]
                i = end + len("endcase")
                n += 1
        out += [text[pos:mod.start()], *new, body[i:]]
        pos = mod.end()
    if not n:
        raise Refused("onehot_states: no one-hot controller found: Bambu's output is not what this rewrites")
    return "".join(out) + text[pos:], n
