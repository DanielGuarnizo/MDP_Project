"""Drive the line index of Bambu's one-line AXI caches.

A cache of one line (the weight feeder with line_count 1) makes Bambu 2024.10 instantiate its cache with zero index
bits. The cache then leaves its index wires undriven, and gives its tag memory an address of zero bits. In xsim both
read as X: the feeder sends zeros and the kernel hangs. In Verilator an undriven wire reads 0, so the kernel works.
On the card the value is whatever synthesis picks. A cache of one line has one index, 0: this drives it, and gives the
tag memory a 1-bit address. A kernel without such a cache is returned unchanged.
"""
import re

from steps import Refused

# a cache's instantiation, with the prefix the assembly gives each module file (wfeed0_...) or none
INST = re.compile(r"(?<![\w$])((?:[A-Za-z_][\w$]*?)?)IOB_cache_axi\s*#\((.*?)\)\s*[A-Za-z_][\w$]*\s*\(", re.S)
BLOCK = re.compile(r"(\n([ \t]*)if\s*\(\s*LINE_OFF_W\s*>\s*0\s*\)[ \t]*\n[ \t]*begin[ \t]*\n"
                   r"[ \t]*assign\s+index\s*=[^\n]*\n[ \t]*assign\s+index_reg\s*=[^\n]*\n[ \t]*end)"
                   r"(?=[ \t]*\n[ \t]*endgenerate)")
ELSE = ("\n{ind}else   /* line_count 1: the one line's index is 0 (Bambu 2024.10 leaves it undriven; "
        "one_line_cache.py) */\n{ind}begin\n{ind}    assign index     = {{INDEX_W{{1'b0}}}};\n"
        "{ind}    assign index_reg = {{INDEX_W{{1'b0}}}};\n{ind}end")


def one_line_prefixes(text):
    """namespace prefixes (e.g. 'wfeed0_') whose IOB cache is instantiated with LINE_OFF_W(0)"""
    out = []
    for m in INST.finditer(text):
        lo = re.search(r"\.LINE_OFF_W\s*\(\s*([^)]*?)\s*\)", m.group(2))
        if lo is None:
            continue
        if not re.fullmatch(r"\d+", lo.group(1)):
            raise Refused(f"one_line_cache: {m.group(1)}IOB_cache_axi has LINE_OFF_W({lo.group(1)}), "
                     f"not a literal: cannot tell whether it is a one-line cache")
        wp = re.search(r"\.WRITE_POL\s*\(\s*([^)]*?)\s*\)", m.group(2))
        if int(lo.group(1)) == 0 and (wp is None or wp.group(1) != "0"):
            raise Refused(f"one_line_cache: {m.group(1)}IOB_cache_axi is a one-line cache with WRITE_POL("
                     f"{wp.group(1) if wp else '?'}): only the write-through (0) form is handled")
        if int(lo.group(1)) == 0 and m.group(1) not in out:
            out.append(m.group(1))
    return out


def correct(text):
    """The kernel's Verilog -> (the corrected Verilog, the names of the corrected caches)."""
    patched = []
    for p in one_line_prefixes(text):
        name = f"{p}IOB_cache_memory"
        mm = re.search(rf"^module\s+{re.escape(name)}\s*\(.*?^endmodule", text, re.S | re.M)
        if mm is None:
            raise Refused(f"one_line_cache: {p}IOB_cache_axi has LINE_OFF_W(0) but there is no module {name}")
        body = mm.group(0)
        blocks = list(BLOCK.finditer(body))
        if len(blocks) != 1:
            raise Refused(f"one_line_cache: {name}: expected ONE 'if (LINE_OFF_W > 0)' index block, found "
                     f"{len(blocks)} -- Bambu's cache changed; read it before patching")
        b = blocks[0]
        body = body[:b.end()] + ELSE.format(ind=b.group(2)) + body[b.end():]
        ram = f"{p}IOB_ram_sp #(.BITSIZE_addr(LINE_OFF_W),"
        if body.count(ram) < 1:
            raise Refused(f"one_line_cache: {name}: no '{ram}' tag memory -- Bambu's cache changed")
        body = body.replace(ram, f"{p}IOB_ram_sp #(.BITSIZE_addr(INDEX_W),   /* one_line_cache.py */")
        text = text[:mm.start()] + body + text[mm.end():]
        patched.append(name)
    return text, patched
