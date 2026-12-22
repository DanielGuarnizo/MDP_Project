"""Generator-level guards on the structural feeder/drain/top RTL.

These are deliberately NOT string-equality tests on emitted Verilog. Each one
encodes a bug that has already cost real time, and checks the property that bug
violated -- so reformatting the generator does not break them and a real
regression does.
"""
from __future__ import annotations

import collections
import math
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))

from codegen.systolic.mesh import (  # noqa: E402
    gen_conv_top_struct,
    gen_drain_struct,
    gen_feeder_struct,
)

# Bambu-generated feeder/drain, parsed only for their port lists.
_SC = Path("/home/dguarnizo/workspace/systolic_conv")
FEEDER_V, DRAIN_V = _SC / "feeder.v", _SC / "drain.v"

# (1, 16) and (16, 16) added 2026-10-17: the E4 sweep found that at rows=1 the
# feeder emitted `lane[-1:0]` -- `(rows-1).bit_length()` is 0 there -- and
# Vivado rejected the module ("part-select [-1:0] does not match declaration").
# A 1-row mesh is not hypothetical: `plan.choose` picked 1x192 for MobileNet-XI
# and stage 1 called it BUILDABLE. 16 is the feeder's maximum (one 512-bit beat
# per column), so the two ends of the legal range are now both exercised.
MESHES = [(12, 8), (8, 8), (6, 16), (4, 4), (1, 16), (16, 16)]


def _top(rows: int, cols: int) -> str:
    return gen_conv_top_struct(rows, cols, str(FEEDER_V), str(DRAIN_V),
                               32, "top_level", struct_drain=True)


needs_bambu_srcs = pytest.mark.skipif(
    not (FEEDER_V.exists() and DRAIN_V.exists()),
    reason="Bambu feeder.v/drain.v not present; gen_conv_top_struct parses them for ports",
)


# ---------------------------------------------------------------------------
# BOTTLENECK_LOG #82: every AR sideband on all three bundles was undriven, so
# synthesis tied them to zero. ARCACHE=0000 is Device Non-bufferable, i.e.
# NON-MODIFIABLE, which forbids the interconnect from width-converting a
# multi-beat burst -- and the Vitis path must convert 512->256 bit for HBM, so
# it split every burst into single beats. Cost: 3,359 cycles per lane-fill round
# against an ideal of 128. Twenty-nine signals were floating in the shipped
# bitstream and nothing noticed.
# ---------------------------------------------------------------------------
@needs_bambu_srcs
@pytest.mark.parametrize("rows,cols", MESHES)
def test_every_axi_master_output_is_driven_exactly_once(rows, cols):
    v = _top(rows, cols)
    outs = set(re.findall(r"output\s+(?:\[[^\]]*\]\s*)?(m_axi_gmem_\d_[a-z]+)\s*;", v))
    assert outs, "no AXI master outputs found -- did the port style change?"
    assigns = collections.Counter(re.findall(r"assign\s+(m_axi_gmem_\d_[a-z]+)\s*=", v))
    ports = set(re.findall(r"\.[a-z_]+\((m_axi_gmem_\d_[a-z]+)\)", v))

    undriven = sorted(o for o in outs if assigns[o] == 0 and o not in ports)
    assert not undriven, f"floating AXI master outputs: {undriven}"

    doubled = sorted(o for o in outs
                     if assigns[o] > 1 or (assigns[o] == 1 and o in ports))
    assert not doubled, f"multiply-driven AXI master outputs: {doubled}"


@needs_bambu_srcs
def test_cache_bits_are_modifiable_and_ids_are_constant():
    """ARCACHE/AWCACHE must permit width conversion; IDs must be constant.

    AXI guarantees read data ordering only WITHIN an ID, and the feeder's
    receive pointer advances in issue order, so a non-constant ID silently
    misroutes data as soon as more than one request is outstanding.
    """
    v = _top(12, 8)
    for sig, want in (("arcache", "4'b0011"), ("awcache", "4'b0011"),
                      ("arid", "6'd0"), ("awid", "6'd0")):
        got = [val.strip() for _, val in
               re.findall(rf"assign (m_axi_gmem_\d_{sig}) = ([^;]+);", v)]
        assert len(got) == 3, f"{sig}: expected one assign per bundle, got {len(got)}"
        assert all(g == want for g in got), f"{sig} = {got}, want all {want}"


# ---------------------------------------------------------------------------
# BOTTLENECK_LOG #80, the most expensive bug in the project's history.
#   assign w1_din = wbuf[1*12 + wpush[3:0]];
# Per the LRM `1*12` is a 32-bit integer constant, so the sum is 32-bit and
# xsim indexed it correctly -- every simulation passed. Synthesis sized the
# adder to the constant alone, so the index wrapped modulo the next power of
# two and columns 1, 2 and 5 silently used column 0's weights.
#
# Assertions cannot catch this class: the simulator was right and the hardware
# was wrong. Only a lint on the emitted text can. The rule: an index must be a
# single identifier or a pure literal -- never an expression.
# ---------------------------------------------------------------------------
_ARRAY_DECL = re.compile(
    r"\b(?:reg|wire)\s*(?:\[[^\]]*\]\s*)?([A-Za-z_]\w*)\s*\[\s*0\s*:\s*(\d+)\s*\]")
_WIRE_WIDTH = re.compile(r"\b(?:reg|wire)\s*\[\s*(\d+)\s*:\s*0\s*\]\s*([A-Za-z_]\w*)")
_LITERAL = re.compile(r"^(?:\d+'[sbodhSBODH]?[0-9a-fA-FxzXZ_]+|\d+)$")
_IDENT = re.compile(r"^[A-Za-z_]\w*$")
_RANGE = re.compile(r"^\d+\s*:\s*\d+$")
_PARTSEL = re.compile(r"^([A-Za-z_]\w*)\s*\[\s*(\d+)\s*:\s*(\d+)\s*\]$")
# Arithmetic at the index site is the hazard: the LRM sizes `1*12 + wpush[3:0]`
# at 32 bits (so xsim is right) while synthesis sized it to the constant (so the
# hardware wrapped). A literal, a plain identifier, a part-select or an explicit
# concatenation all have an unambiguous width; arithmetic does not.
_ARITH = re.compile(r"[+\-*/%]|<<|>>")


def _indices_of(v: str, name: str):
    """Yield each index expression used on `name`, handling nested brackets."""
    for m in re.finditer(rf"\b{re.escape(name)}\s*\[", v):
        i, depth = m.end(), 1
        while i < len(v) and depth:
            depth += (v[i] == "[") - (v[i] == "]")
            i += 1
        yield v[m.end():i - 1].strip()


def _index_violations(v: str) -> list[str]:
    arrays = {m.group(1): int(m.group(2)) for m in _ARRAY_DECL.finditer(v)}
    widths = {m.group(2): int(m.group(1)) + 1 for m in _WIRE_WIDTH.finditer(v)}
    bad = []
    for name, hi in arrays.items():
        need = max(1, math.ceil(math.log2(hi + 1)))
        for expr in _indices_of(v, name):
            if _RANGE.match(expr) or _LITERAL.match(expr):
                continue                     # declaration range, or a constant
            # Only TOP-LEVEL arithmetic is the hazard. Arithmetic inside a nested
            # bracket is an inner index -- e.g. `acc0[kdl0[LAT-1]]`, where LAT is a
            # localparam resolved at elaboration and the outer index is a 12-bit
            # array element. Blank nested contents before testing.
            flat, depth = [], 0
            for ch in expr:
                depth += (ch == "[") - (ch == "]")
                flat.append(ch if depth == 0 or ch in "[]" else " ")
            if _ARITH.search("".join(flat)):
                bad.append(f"{name}[{expr}] does arithmetic at the index site "
                           f"(depth {hi + 1} needs {need} bits) -- assign it to a "
                           f"sized wire first")
                continue
            if expr.startswith("{"):
                continue                     # explicit concatenation: width is stated
            if ps := _PARTSEL.match(expr):
                if int(ps.group(2)) - int(ps.group(3)) + 1 < need:
                    bad.append(f"{name}[{expr}] part-select is too narrow "
                               f"(needs {need} bits for depth {hi + 1})")
                continue
            if re.match(r"^[A-Za-z_]\w*\s*\[", expr):
                # an array-element read or a non-constant part-select: its width
                # comes from that array's own declaration, which is explicit
                continue
            if _IDENT.match(expr):
                w = widths.get(expr)
                if w is not None and w < need:
                    bad.append(f"{name}[{expr}] index is {w} bits, needs {need} "
                               f"for depth {hi + 1}")
                continue
            bad.append(f"{name}[{expr}] is not a provably sized index "
                       f"(depth {hi + 1} needs {need} bits)")
    return bad


# A RATCHET, not a clean bill of health. These five forms already shipped in the
# bit-exact bitstream and are benign *today* only because their operands are
# 32-bit regs, so the LRM width is 32 and the truncation to the array's address
# width happens to be lossless. #80 differed in one detail -- a literal operand
# (`1*12`) let synthesis size the adder to the constant -- and nobody can tell
# the two cases apart by eye, which is exactly why #80 shipped.
#
# Stage 1 of the plan replaces this storage (beats instead of words, 2-D indexing
# so there is no arithmetic at the index site at all). Until then the test fails
# on anything NEW while recording the known debt, so the guard is live now
# instead of after the refactor.
KNOWN_UNSIZED_INDICES = {
    "wbuf[wcol*{rows} + wi]",      # feeder: weight buffer write, loop variable
    "wraw[wbeat*16 + wi]",         # feeder: two-beat window write
    "wraw[woff + wi]",             # feeder: two-beat window read
}


def _normalise(msg: str) -> str:
    """Collapse generator-parameterised names so the allowlist is mesh-agnostic."""
    s = re.sub(r"^acc\d+\[", "acc{c}[", msg.split(" does arithmetic")[0]
               .split(" is not a provably")[0].split(" part-select")[0]
               .split(" index is")[0])
    s = re.sub(r"wcol\*\d+", "wcol*{rows}", s)
    s = re.sub(r"wr_i / \d+", "wr_i / {cols}", s)
    return s


def _new_violations(v: str) -> list[str]:
    return [m for m in _index_violations(v) if _normalise(m) not in KNOWN_UNSIZED_INDICES]


@pytest.mark.parametrize("rows,cols", MESHES)
def test_feeder_introduces_no_new_unsized_index(rows, cols):
    bad = _new_violations(gen_feeder_struct(rows, cols=cols, width=32))
    assert not bad, "NEW unsized array indices (the #80 bug class):\n  " + "\n  ".join(bad)


@pytest.mark.parametrize("cols", [4, 8, 16])
def test_drain_introduces_no_new_unsized_index(cols):
    bad = _new_violations(gen_drain_struct(cols))
    assert not bad, "NEW unsized array indices (the #80 bug class):\n  " + "\n  ".join(bad)


def test_the_known_debt_is_still_exactly_what_we_think_it_is():
    """If Stage 1 removes a known form, shrink the allowlist -- do not leave it stale."""
    seen = {_normalise(m) for m in _index_violations(gen_feeder_struct(12, cols=8, width=32))}
    seen |= {_normalise(m) for m in _index_violations(gen_drain_struct(8))}
    assert seen <= KNOWN_UNSIZED_INDICES, f"unexpected forms: {seen - KNOWN_UNSIZED_INDICES}"
    gone = KNOWN_UNSIZED_INDICES - seen
    assert not gone, f"these are fixed -- remove them from the allowlist: {gone}"


def test_the_lint_actually_catches_the_original_bug():
    """Guard the guard: the exact #80 line must be rejected."""
    regression = """
    reg [31:0] wbuf [0:95];
    reg [31:0] wpush;
    assign w1_din = wbuf[1*12 + wpush[3:0]];
    """
    assert _index_violations(regression), "the lint would not have caught #80"


# ---------------------------------------------------------------------------
# BOTTLENECK_LOG #88. The chunk counter chain first compared a digit against
# its modulus:
#       if (chd_c + 1 >= 4'd16) begin chd_c <= 0; end
# chd_c is clog2(16) = 4 bits, so `4'd16` is a four-bit literal holding 16,
# which TRUNCATES TO 0. The test became `>= 0`, always true, the outer digit
# reset on every chunk, and one chunk in sixteen read the wrong channel.
#
# This is the #80 family -- a value that does not fit the width it was given --
# but at a comparison rather than an array index, so the index lint above
# cannot see it. A sized literal is the one construct where the author states
# both the value and the width, so disagreement between them is always a bug
# and is always checkable.
# ---------------------------------------------------------------------------
_SIZED_LIT = re.compile(r"\b(\d+)'([sS]?)([dDhHbBoO])([0-9a-fA-F_xXzZ?]+)")
_RADIX = {"d": 10, "h": 16, "o": 8, "b": 2}


def _literal_overflows(v: str) -> list[str]:
    bad = []
    for m in _SIZED_LIT.finditer(v):
        width, signed, radix, digits = int(m.group(1)), m.group(2), m.group(3).lower(), m.group(4)
        text = digits.replace("_", "")
        if any(c in "xXzZ?" for c in text):
            continue                       # don't-care bits carry no value
        try:
            val = int(text, _RADIX[radix])
        except ValueError:
            continue
        # A signed literal spends one bit on the sign.
        limit = (1 << (width - 1)) - 1 if signed else (1 << width) - 1
        if width == 0 or val > limit:
            bad.append(f"{m.group(0)} does not fit {width} bits "
                       f"(value {val}, max {limit}) -- it truncates to "
                       f"{val & ((1 << width) - 1) if width else 0}")
    return bad


@pytest.mark.parametrize("rows,cols", MESHES)
@pytest.mark.parametrize("K", [1, 2, 4, 8])
def test_no_sized_literal_is_narrower_than_its_value(rows, cols, K):
    bad = _literal_overflows(gen_feeder_struct(rows, cols=cols, width=32, K=K))
    assert not bad, "truncating sized literals (the #88 bug class):\n  " + "\n  ".join(bad)


@pytest.mark.parametrize("cols", [4, 8, 16])
def test_drain_has_no_truncating_sized_literal(cols):
    bad = _literal_overflows(gen_drain_struct(cols))
    assert not bad, "truncating sized literals (the #88 bug class):\n  " + "\n  ".join(bad)


@needs_bambu_srcs
@pytest.mark.parametrize("rows,cols", MESHES)
def test_top_has_no_truncating_sized_literal(rows, cols):
    bad = _literal_overflows(_top(rows, cols))
    assert not bad, "truncating sized literals (the #88 bug class):\n  " + "\n  ".join(bad)


def test_the_literal_lint_catches_the_original_bug():
    """Guard the guard: the exact #88 line must be rejected, and the fix accepted."""
    assert _literal_overflows("if (chd_c + 1 >= 4'd16) begin"), \
        "the lint would not have caught #88"
    assert not _literal_overflows("if (chd_c == 4'd15) begin"), \
        "the lint rejects the CORRECT form"
    # and it must not fire on legitimate wide literals or don't-cares
    assert not _literal_overflows("assign x = 32'hDEADBEEF; wire [3:0] y = 4'bxxxx;")
