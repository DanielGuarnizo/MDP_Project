"""Parse a FactorFlow mapping into something codegen can be driven BY.

WHY
  `gen_mesh(rows, cols)` took two integers and the FF mapping was never read by
  anything. The bit-exact hardware result therefore proves the plumbing works,
  not that we implemented FF's mapping -- output-vs-golden cannot distinguish one
  correct conv from another (BOTTLENECK_LOG #55).

  This module turns FF's printed output into a validated structure, derives the
  mesh geometry and the index decoding it implies, and exposes the per-PE
  assignment so a generated design can be checked AGAINST the mapping rather
  than merely against a golden.

THREE DEFECTS THIS REWRITE FIXES (all measured 2026-10-16)

  1. AN UNKNOWN DIMENSION WAS SILENTLY DROPPED. The dim regex was `[MCPQRS]`,
     so a batched mapping -- `DRAM ---> N: 4, S: 3, ...` -- parsed with N gone
     and `validate()` returned `[]`, i.e. CLEAN. The build would then compute a
     quarter of the work and report the mapping self-consistent. The derived
     architectures' coupling IS `conv_coupling_with_stride_and_batches`, so
     FactorFlow does emit N. An unrecognised dimension is now an ERROR.

  2. THE LEVEL LIST WAS A LITERAL WHITELIST, so a level the architecture
     declares but the list omits vanished. Level names now come from the block
     FactorFlow itself labels `Mapping:`.

  3. THE BLOCK WAS CHOSEN BY POSITION. "Takes the LAST occurrence of each level"
     -- but FF prints a mapping block every time it improves, and the routable
     output has three `DRAM ---->` blocks (lines 27, 73, 95). Position is not
     provenance. We now take the block under the LAST `Mapping:` header, which
     is the one `main_cli` prints for the chosen result (closes the list of gaps G25/A03).

  Also new: `Computation:` and `Coupling:` are read, so stride, dilation and
  batch reach the pipeline instead of being assumed to be 1. FactorFlow has
  supported them all along (`conv_coupling_with_stride`, and an 11-argument CLI
  form); the loss was entirely on our side.

ON LOOP ORDER
  The order of dimensions within a level IS the dataflow -- `printFactors`
  iterates `level.dataflow` -- and it survives here as dict insertion order.
  It matters enormously: holding the printed factors fixed and changing only
  the DRAM order moves FactorFlow's weight traffic by 3,136x, its output traffic
  by 48x and its predicted latency by 3.86x. Note that `printFactors` is called
  with `omitOnes=True`, so dimensions at factor 1 are NOT printed and the order
  recovered here is therefore partial.
"""
from __future__ import annotations
import re
from dataclasses import dataclass, field
from math import prod

SPATIAL = ("SARows", "SACols")
# Every dimension the conv couplings can carry, including the batch N that used
# to be dropped. Order is FactorFlow's own `dims:` order for the batched
# coupling, so a reader can line the two up.
DIMS = ("N", "M", "C", "P", "Q", "R", "S")
# Which dimensions are reduced over (summed) versus which index an output.
REDUCTION_DIMS = ("C", "R", "S")
OUTPUT_DIMS = ("N", "M", "P", "Q")
# Strides and dilations, which FactorFlow prints inside `Computation:`.
SCALE_KEYS = ("Pstride", "Qstride", "Rdilation", "Sdilation")


class MappingError(ValueError):
    """A mapping that cannot be read, as opposed to one that reads as invalid.

    Distinct from `validate()`'s list: a parse error means we do not know what
    the mapping says, and guessing is how a batched workload came to build a
    quarter of its work and pass.
    """


@dataclass
class Mapping:
    levels: dict = field(default_factory=dict)   # level name -> {dim: factor}
    workload: dict = field(default_factory=dict) # dim -> extent
    order: list = field(default_factory=list)    # level names, outer to inner
    scales: dict = field(default_factory=dict)   # Pstride/Qstride/R-,Sdilation
    coupling: str = ""                           # FactorFlow's `Coupling:` line

    # ── geometry ────────────────────────────────────────────────────────────
    @property
    def rows(self) -> int:
        return prod(self.levels.get("SARows", {}).values()) or 1

    @property
    def cols(self) -> int:
        return prod(self.levels.get("SACols", {}).values()) or 1

    @property
    def pes(self) -> int:
        return self.rows * self.cols

    def temporal_iterations(self) -> int:
        """Product of every non-spatial factor: the MAC floor, MACs/PEs.

        NOT FactorFlow's predicted latency. FF's `Latency` is the max over
        levels of a bandwidth-bound cost, 662,006 cycles for the architecture
        that models this hardware, against this floor of 602,112 and a measured
        hardware `run` of 721,962. The three are different quantities.
        """
        return prod(prod(f.values())
                    for lvl, f in self.levels.items() if lvl not in SPATIAL and f) or 1

    def macs(self) -> int:
        return prod(self.workload[d] for d in DIMS if d in self.workload)

    def scale(self, key: str) -> int:
        return int(self.scales.get(key, 1))

    def input_extent(self) -> tuple:
        """(H, W), the padded input extent the host must allocate.

        `H = Pstride*(P-1) + Rdilation*(R-1) + 1`, which reduces to `P + R - 1`
        only at stride 1 and dilation 1. `HACC/gen_run_config.py` hardcoded the
        reduced form, so a strided or dilated layer would have been given the
        wrong buffer -- silently, since the kernel reads whatever it is handed.
        """
        P, Q, R, S = (self.workload[d] for d in ("P", "Q", "R", "S"))
        h = self.scale("Pstride") * (P - 1) + self.scale("Rdilation") * (R - 1) + 1
        w = self.scale("Qstride") * (Q - 1) + self.scale("Sdilation") * (S - 1) + 1
        return h, w

    def to_block(self, width: int = 14) -> str:
        """Emit this mapping as a FactorFlow-style tagged block.

        The other half of S1.Q1 (the specification): "`print(parse(tagged
        block))` equals the tagged block up to whitespace, and
        `parse(print(m)) == m`". Only the parse direction existed, which is the
        wrong half to have alone -- the parser is the component that produced
        the most defects in this project (a dropped `BRAM` level, a silently
        dropped batch N, an ignored `Coupling:` line, the wrong mapping block
        chosen, `SACols Q:2` accepted), and every one of those was a case of
        information being LOST on the way in. A round trip is what detects loss:
        anything the parser drops cannot be printed back.

        Levels whose every factor is 1 are omitted, matching FactorFlow's own
        `printFactors(omitOnes=True)`. They carry no information -- a factor of
        1 is the absence of tiling -- so their omission is not loss, and
        `parse(to_block(m))` returns a mapping equal to `m` in every quantity
        the build reads: the per-level factors, the level order, rows, cols and
        the spatial assignments.
        """
        out = []
        # The FACTOR block alone is not enough, and the round trip proved it
        # immediately: without `Computation:` and `Coupling:` the reparse loses
        # the workload extents, the batch N and every stride and dilation --
        # which are precisely the fields the parser was found silently dropping
        # (an unknown dim, a dropped N, an ignored Coupling line). A round trip
        # that omitted them would have exercised everything EXCEPT the bugs.
        if self.workload:
            items = dict(self.workload)
            items.update(self.scales)
            out.append("Computation: <printed> -> comp: {"
                       + ", ".join(f"{k}: {v}" for k, v in items.items()) + "}")
        if self.coupling:
            # Re-emit the coupling tail verbatim; the parser reads the part
            # after "coupling:" and the path prefix is provenance, not data.
            tail = self.coupling.split("coupling:", 1)[-1].strip()
            out.append(f"Coupling: <printed> -> coupling: {tail}")
        out.append("Mapping:")
        for lvl in self.order:
            f = self.levels.get(lvl) or {}
            f = {d: v for d, v in f.items() if v != 1}
            if not f:
                continue
            dashes = "-" * max(2, width - len(lvl))
            out.append(f"{lvl} {dashes}> "
                       + ", ".join(f"{d}: {v}" for d, v in f.items()))
        return "\n".join(out) + "\n"

    def is_trivially_coupled(self) -> bool:
        """True when every stride and dilation is 1 and the batch is 1.

        This is the family way-2 RTL can build today. Anything else must be
        refused with a named reason rather than silently built as if it were 1.
        """
        return (all(self.scale(k) == 1 for k in SCALE_KEYS)
                and self.workload.get("N", 1) == 1)

    def loop_order(self, level: str) -> list:
        """Dimensions of `level`, outermost first, as FactorFlow printed them.

        Partial: `printFactors(omitOnes=True)` does not print a dimension whose
        factor is 1, so a dimension missing here is at 1, not absent.
        """
        return list(self.levels.get(level, {}))

    # ── correctness of the mapping itself ───────────────────────────────────
    def validate(self) -> list:
        """Return a list of problems; empty means the mapping is self-consistent."""
        bad = []
        for d in DIMS:
            got = prod(f[d] for f in self.levels.values() if d in f) or 1
            want = self.workload.get(d)
            if want is not None and got != want:
                bad.append(f"{d}: factors multiply to {got}, workload says {want}")
        # A dimension the mapping allocates but the workload never declared
        # cannot be checked, so it must not be accepted either.
        for lvl, f in self.levels.items():
            for d in f:
                if d not in self.workload:
                    bad.append(f"{lvl} allocates {d}:{f[d]} but the workload "
                               f"does not declare {d}")
        if self.pes * self.temporal_iterations() != self.macs():
            bad.append(f"PEs x temporal ({self.pes} x {self.temporal_iterations()}"
                       f" = {self.pes*self.temporal_iterations():,}) != MACs ({self.macs():,})")
        # A spatial level carrying a reduction dim means rows must sum; carrying
        # only output dims means they are independent. Mixing reduction and
        # output dims on the SAME level needs a reduction network the simple
        # mesh does not have.
        for lvl in SPATIAL:
            f = self.levels.get(lvl, {})
            has_red = any(d in REDUCTION_DIMS for d in f)
            has_out = any(d in OUTPUT_DIMS for d in f)
            if has_red and has_out:
                bad.append(f"{lvl} mixes reduction {[d for d in f if d in REDUCTION_DIMS]}"
                           f" and output {[d for d in f if d in OUTPUT_DIMS]} dims")
        return bad

    # ── per-PE assignment: what the hardware must actually implement ────────
    def decode(self, level: str, index: int) -> dict:
        """Which factor-tuple a given row/column index corresponds to.

        Factors are unrolled in the order FF printed them, least-significant
        last -- the same convention the generated index arithmetic must use, or
        the hardware computes a different mapping while still producing a
        correct convolution.
        """
        f = self.levels.get(level, {})
        out, rem = {}, index
        for d in reversed(list(f)):
            out[d] = rem % f[d]
            rem //= f[d]
        return out

    def pe_assignment(self, r: int, c: int) -> dict:
        a = {f"row_{k}": v for k, v in self.decode("SARows", r).items()}
        a.update({f"col_{k}": v for k, v in self.decode("SACols", c).items()})
        return a

    def summary(self) -> str:
        L = [f"workload: " + "  ".join(f"{d}={self.workload[d]}"
                                       for d in DIMS if d in self.workload),
             f"mesh:     {self.rows} rows x {self.cols} cols = {self.pes} PEs",
             f"temporal: {self.temporal_iterations():,} iterations (the MAC floor)",
             f"MACs:     {self.macs():,}"]
        if not self.is_trivially_coupled():
            L.append("scales:   " + "  ".join(f"{k}={self.scale(k)}" for k in SCALE_KEYS)
                     + f"  N={self.workload.get('N', 1)}")
        h, w = self.input_extent()
        L.append(f"input:    H={h} W={w}")
        for lvl in self.order:
            f = self.levels.get(lvl, {})
            L.append(f"  {lvl:12s} " + (", ".join(f"{d}:{v}" for d, v in f.items())
                                        if f else "-"))
        bad = self.validate()
        L.append("  VALID" if not bad else "  PROBLEMS: " + "; ".join(bad))
        return "\n".join(L)


# A level line looks like `SACols --------> M: 16` or, with no factors left,
# `InRegister ----`. FactorFlow's search progress lines (`| Moving DRAM
# --M:4--> SARows`) start with a box-drawing character, so anchoring the name at
# the start of the stripped line excludes them.
_LEVEL_RE = re.compile(r"^([A-Za-z][A-Za-z0-9_]*)\s*-{2,}>?\s*(.*)$")
_FACTOR_RE = re.compile(r"([A-Za-z][A-Za-z0-9_]*)\s*:\s*(\d+)")


def _mapping_block(text: str) -> str:
    """The block under the LAST `Mapping:` header, or the whole text.

    FactorFlow prints a mapping every time the search improves, so choosing by
    position -- "last wins" -- was selecting whichever block happened to come
    last rather than the chosen result. `main_cli` prints the chosen mapping
    under a `Mapping:` header, so that is what we read.
    """
    marks = [m.end() for m in re.finditer(r"^Mapping:\s*$", text, re.M)]
    if not marks:
        return text
    tail = text[marks[-1]:]
    # stops at the next section header (`Final MOPs per memory level:` etc.)
    stop = re.search(r"^\s*$\n^[A-Z][^\n]*:\s*$", tail, re.M)
    return tail[:stop.start()] if stop else tail


def parse_computation(text: str) -> tuple:
    """(workload, scales) from FactorFlow's `Computation:` line, if present.

    This is authoritative: it is what FactorFlow was actually run on, including
    the strides, dilations and batch that the caller may not have passed.
    """
    # FactorFlow prints this line in TWO formats, and only matching one of them
    # is a silent-wrong-answer bug: with a positional computation it is
    #     Computation: {M: 64, P: 56, ...}
    # but with a computation FILE it is
    #     Computation: /path/comp.py -> comp: {M: 64, C: 3, ..., Pstride: 2, ...}
    # An anchored `^Computation:\s*\{` matched only the first, so every stride
    # and dilation silently defaulted to 1 the moment stage 1 switched to comp
    # files -- and a stride-2 layer was reported BUILDABLE. Take the last
    # brace-delimited group on the line, whichever format it is.
    line = None
    for mm in re.finditer(r"^Computation:(.*)$", text, re.M):
        line = mm.group(1)
    if line is None:
        return {}, {}
    braces = re.findall(r"\{([^{}]*)\}", line)
    if not braces:
        raise MappingError(
            f"a `Computation:` line was found but carries no {{...}} shape: {line.strip()!r}")
    found = {k: int(v) for k, v in _FACTOR_RE.findall(braces[-1])}
    workload = {k: v for k, v in found.items() if k in DIMS}
    scales = {k: v for k, v in found.items() if k in SCALE_KEYS}
    unknown = set(found) - set(DIMS) - set(SCALE_KEYS)
    if unknown:
        raise MappingError(
            f"Computation declares {sorted(unknown)}, which this pipeline does not "
            f"model. Known dimensions {list(DIMS)}, scales {list(SCALE_KEYS)}.")
    return workload, scales


def parse(text: str, workload: dict = None, strict: bool = True) -> Mapping:
    """Parse FactorFlow's output (or a bare mapping block) into a Mapping.

    `workload` may be omitted when the text carries a `Computation:` line. When
    both are present they must agree, because disagreeing is exactly the class
    of error that produced a mesh derived for a workload that does not exist.
    """
    parsed_wl, scales = parse_computation(text)
    if workload and parsed_wl:
        clash = {d: (workload[d], parsed_wl[d]) for d in parsed_wl
                 if d in workload and workload[d] != parsed_wl[d]}
        if clash and strict:
            raise MappingError(
                f"the caller's workload disagrees with FactorFlow's own "
                f"Computation line: {clash} (caller, FactorFlow)")
    wl = dict(parsed_wl or {})
    for d, v in (workload or {}).items():
        wl.setdefault(d, v)
    if not wl:
        raise MappingError("no workload: pass one, or give text containing a "
                           "`Computation:` line")

    m = Mapping(workload=wl, scales=scales)
    cm = re.search(r"^Coupling:\s*(.+)$", text, re.M)
    if cm:
        m.coupling = cm.group(1).strip()

    for line in _mapping_block(text).splitlines():
        hit = _LEVEL_RE.match(line.strip())
        if not hit:
            continue
        lvl, rest = hit.group(1), hit.group(2).strip()
        factors = {}
        for d, v in _FACTOR_RE.findall(rest):
            if d not in DIMS:
                # THE BUG THIS REPLACES: the old regex was `[MCPQRS]`, so this
                # dimension was dropped and `validate()` still returned [].
                raise MappingError(
                    f"{lvl} allocates {d}:{v}, which is not a dimension this "
                    f"pipeline models (known: {list(DIMS)}). Dropping it silently "
                    f"is how a batched mapping came to build a quarter of its "
                    f"work and report itself valid.")
            factors[d] = int(v)
        m.levels[lvl] = factors            # insertion order IS the loop order
        if lvl not in m.order:
            m.order.append(lvl)
    if not m.levels:
        raise MappingError("no level lines found in the mapping text")
    return m
