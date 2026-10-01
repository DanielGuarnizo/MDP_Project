"""Parse a FactorFlow mapping into something codegen can be driven BY.

WHY
  Until now `gen_mesh(rows, cols)` took two integers and the FF mapping was
  never read by anything. The bit-exact hardware result therefore proves the
  plumbing works, not that we implemented FF's mapping -- output-vs-golden
  cannot distinguish one correct conv from another (BOTTLENECK_LOG #55).

  This module turns FF's printed mapping into a validated structure, derives
  the mesh geometry and the index decoding it implies, and exposes the per-PE
  assignment so a generated design can be checked AGAINST the mapping rather
  than merely against a golden.

VOCABULARY
  A mapping assigns, per memory/spatial level, a factor to each problem
  dimension. The product over all levels of a dimension's factors must equal
  that dimension's extent -- that is what `validate` enforces. Factors on the
  two spatial levels become mesh rows and columns; everything else is a
  temporal loop.
"""
from __future__ import annotations
import re
from dataclasses import dataclass, field
from math import prod

SPATIAL = ("SARows", "SACols")
DIMS = ("M", "C", "P", "Q", "R", "S")
# Which dimensions are reduced over (summed) versus which index an output.
REDUCTION_DIMS = ("C", "R", "S")
OUTPUT_DIMS = ("M", "P", "Q")


@dataclass
class Mapping:
    levels: dict = field(default_factory=dict)   # level name -> {dim: factor}
    workload: dict = field(default_factory=dict) # dim -> extent
    order: list = field(default_factory=list)    # level names, outer to inner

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
        """Product of every non-spatial factor: FF's cycle count at 100% PE use."""
        return prod(prod(f.values())
                    for lvl, f in self.levels.items() if lvl not in SPATIAL and f) or 1

    def macs(self) -> int:
        return prod(self.workload.values())

    # ── correctness of the mapping itself ───────────────────────────────────
    def validate(self) -> list:
        """Return a list of problems; empty means the mapping is self-consistent."""
        bad = []
        for d in DIMS:
            got = prod(f[d] for f in self.levels.values() if d in f) or 1
            want = self.workload.get(d)
            if want is not None and got != want:
                bad.append(f"{d}: factors multiply to {got}, workload says {want}")
        if self.pes * self.temporal_iterations() != self.macs():
            bad.append(f"PEs x temporal ({self.pes} x {self.temporal_iterations()}"
                       f" = {self.pes*self.temporal_iterations():,}) != MACs ({self.macs():,})")
        # A spatial level carrying a reduction dim means rows must sum; carrying
        # only output dims means they are independent. Both are fine, but mixing
        # reduction and output dims on the SAME level needs a reduction network
        # the simple mesh does not have, so flag it.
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
        L = [f"workload: " + "  ".join(f"{d}={self.workload[d]}" for d in DIMS if d in self.workload),
             f"mesh:     {self.rows} rows x {self.cols} cols = {self.pes} PEs",
             f"temporal: {self.temporal_iterations():,} iterations",
             f"MACs:     {self.macs():,}"]
        for lvl in self.order:
            f = self.levels.get(lvl, {})
            L.append(f"  {lvl:12s} " + (", ".join(f"{d}:{v}" for d, v in f.items()) if f else "-"))
        bad = self.validate()
        L.append("  VALID" if not bad else "  PROBLEMS: " + "; ".join(bad))
        return "\n".join(L)


def parse(text: str, workload: dict) -> Mapping:
    """Parse FactorFlow's printed mapping block.

    Takes the LAST occurrence of each level, because FF prints the mapping
    repeatedly as it explores and only the final block is the chosen result.
    """
    m = Mapping(workload=dict(workload))
    for line in text.splitlines():
        hit = re.match(r"^([A-Za-z]+)\s*-+>?\s*(.*)$", line.strip())
        if not hit:
            continue
        lvl, rest = hit.group(1), hit.group(2).strip()
        if lvl not in ("DRAM", "BRAM", "SACols", "SARows", "InRegister",
                       "WRegister", "OutRegister", "Compute"):
            continue
        factors = {d: int(v) for d, v in re.findall(r"([MCPQRS])\s*:\s*(\d+)", rest)}
        m.levels[lvl] = factors            # last wins
        if lvl not in m.order:
            m.order.append(lvl)
    return m
