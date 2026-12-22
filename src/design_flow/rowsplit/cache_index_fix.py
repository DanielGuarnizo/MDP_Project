#!/usr/bin/env python3
"""cache_index_fix.py IN.v OUT.v -- drive the line index of Bambu's ONE-LINE AXI caches (post-HLS fix).

WHAT. `#pragma HLS cache ... line_count=1` (the weight feeder at wline_count 1, gen_small
--wline-count 1) makes Bambu 2024.10 instantiate its IOb cache with LINE_OFF_W = 0. The cache's
IOB_cache_memory declares `wire [INDEX_W-1:0] index, index_reg` (INDEX_W = 1 when LINE_OFF_W = 0)
but assigns them only inside `generate if (LINE_OFF_W > 0)`, so at LINE_OFF_W = 0 both wires have
NO driver, and the one-way branch reads the valid bit as `v <= v_reg[index]`.

WHY IT MATTERS (HANG agent, 2026-12-18, /scratch/dguarnizo/polar_chain/hang). In xsim an undriven
wire is Z, `v_reg[Z]` is X, so `v`, `hit` and `ready` are X for the whole run: the weight feeder
pushed ZEROS into its fifo without issuing one AXI read and stopped one pass short (mini 2g2c:
430/432 beats; FactorFlow's free 512-ch #1 at M=32: 2296/2304), the grp waited on the last pass's
weights and the shipped-form fixture TIMED OUT (polar_integ/b512, CHAIN512_STATUS). Verilator
(--x-initial 0) reads the undriven wire as 0, which is why every composed Verilator fixture with
wline_count 1 passed. On silicon the value is whatever synthesis ties the floating net to -- the
design would be correct only by luck. Verilator's lint flags it (-Wall: UNDRIVEN 'index').

SECOND DEFECT, same cause (found once the index was driven: the valid bit then worked and the tag
did not). The one-way branch keeps its tag in IOB_ram_sp #(.BITSIZE_addr(LINE_OFF_W)) -- a ZERO-width
address, `input [-1:0] addr`, 2 bits by Verilog's rules, against ram[0:0]; xsim's read of it stays X
after the tag is written, so `hit` is X again. (The N_WAYS > 1 branch and the data memory have
_no_addr variants for LINE_OFF_W = 0; this tag memory has none.)

THE FIX. A one-line cache has exactly one index, 0:
  1. add the missing `else` branch,
       else begin assign index = {INDEX_W{1'b0}}; assign index_reg = {INDEX_W{1'b0}}; end
  2. size every IOB_ram_sp tag memory's address by INDEX_W (= LINE_OFF_W > 0 ? LINE_OFF_W : 1)
     instead of LINE_OFF_W: a 1-bit address driven by index = 0.
in the IOB_cache_memory of every module namespace whose cache is instantiated with
`.LINE_OFF_W(0)`. With LINE_OFF_W > 0 both edits are no-ops (the branch does not elaborate,
INDEX_W == LINE_OFF_W); they are applied ONLY where a LINE_OFF_W(0) instantiation exists, so a
kernel without a one-line cache is copied byte for byte (every design built before wline_count 1).
A one-line WRITE-BACK cache is refused (its flush path slices flush_addr[LINE_OFF_W - 1 : 0] too;
no generator emits one). Exit 1, writing nothing, if a LINE_OFF_W(0) cache's cache_memory does not
have the expected text.
"""
import re
import sys

# a cache_axi instantiation, with the namespace prefix assemble_rowsplit.sh gives each module file
# (wfeed0_...) or none (Bambu's own top_level.v)
INST = re.compile(r"(?<![\w$])((?:[A-Za-z_][\w$]*?)?)IOB_cache_axi\s*#\((.*?)\)\s*[A-Za-z_][\w$]*\s*\(", re.S)
BLOCK = re.compile(r"(\n([ \t]*)if\s*\(\s*LINE_OFF_W\s*>\s*0\s*\)[ \t]*\n[ \t]*begin[ \t]*\n"
                   r"[ \t]*assign\s+index\s*=[^\n]*\n[ \t]*assign\s+index_reg\s*=[^\n]*\n[ \t]*end)"
                   r"(?=[ \t]*\n[ \t]*endgenerate)")
ELSE = ("\n{ind}else   /* line_count 1: the one line's index is 0 (Bambu 2024.10 leaves it undriven; "
        "cache_index_fix.py) */\n{ind}begin\n{ind}    assign index     = {{INDEX_W{{1'b0}}}};\n"
        "{ind}    assign index_reg = {{INDEX_W{{1'b0}}}};\n{ind}end")


def one_line_prefixes(text):
    """namespace prefixes (e.g. 'wfeed0_') whose IOB cache is instantiated with LINE_OFF_W(0)"""
    out = []
    for m in INST.finditer(text):
        lo = re.search(r"\.LINE_OFF_W\s*\(\s*([^)]*?)\s*\)", m.group(2))
        if lo is None:
            continue
        if not re.fullmatch(r"\d+", lo.group(1)):
            sys.exit(f"cache_index_fix: {m.group(1)}IOB_cache_axi has LINE_OFF_W({lo.group(1)}), "
                     f"not a literal: cannot tell whether it is a one-line cache")
        wp = re.search(r"\.WRITE_POL\s*\(\s*([^)]*?)\s*\)", m.group(2))
        if int(lo.group(1)) == 0 and (wp is None or wp.group(1) != "0"):
            sys.exit(f"cache_index_fix: {m.group(1)}IOB_cache_axi is a one-line cache with WRITE_POL("
                     f"{wp.group(1) if wp else '?'}): only the write-through (0) form is handled")
        if int(lo.group(1)) == 0 and m.group(1) not in out:
            out.append(m.group(1))
    return out


def fix(text):
    """-> (fixed text, [patched module names])"""
    patched = []
    for p in one_line_prefixes(text):
        name = f"{p}IOB_cache_memory"
        mm = re.search(rf"^module\s+{re.escape(name)}\s*\(.*?^endmodule", text, re.S | re.M)
        if mm is None:
            sys.exit(f"cache_index_fix: {p}IOB_cache_axi has LINE_OFF_W(0) but there is no module {name}")
        body = mm.group(0)
        if "cache_index_fix.py" in body:        # already fixed: idempotent
            continue
        blocks = list(BLOCK.finditer(body))
        if len(blocks) != 1:
            sys.exit(f"cache_index_fix: {name}: expected ONE 'if (LINE_OFF_W > 0)' index block, found "
                     f"{len(blocks)} -- Bambu's cache changed; read it before patching")
        b = blocks[0]
        body = body[:b.end()] + ELSE.format(ind=b.group(2)) + body[b.end():]
        ram = f"{p}IOB_ram_sp #(.BITSIZE_addr(LINE_OFF_W),"
        if body.count(ram) < 1:
            sys.exit(f"cache_index_fix: {name}: no '{ram}' tag memory -- Bambu's cache changed")
        body = body.replace(ram, f"{p}IOB_ram_sp #(.BITSIZE_addr(INDEX_W),   /* cache_index_fix.py */")
        text = text[:mm.start()] + body + text[mm.end():]
        patched.append(name)
    return text, patched


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__.splitlines()[0])
    src = open(sys.argv[1]).read()
    out, patched = fix(src)
    open(sys.argv[2], "w").write(out)
    print(f"  cache_index_fix: {len(patched)} one-line cache(s) given index 0: {', '.join(patched)}"
          if patched else "  cache_index_fix: no one-line (LINE_OFF_W 0) cache to fix (or already fixed), copied unchanged")
