from __future__ import annotations
import re
from typing import Dict
from mapping_types import MappingInfo


_ARCH_RE = re.compile(r"^\s*Architecture:\s*([A-Za-z0-9_\-]+)\s*$")
_COMP_RE = re.compile(r"^\s*Computation:\s*\{(.+)\}\s*$")


# Fields of FactorFlow's "Final MOPs per memory level:" table.
# NOTE: "Our_R" is a typo in FactorFlow itself (FactorFlow/prints.py:146) for
# the output-read count. It is what is actually written to the file, so it is
# what we must match; we normalise it to "Out_R" on the way in.
_MOP_FIELD_RE = re.compile(r"(\d+)\s+(In_R|W_R|Our_R|Out_R|In_W|W_W|Out_W|Tot_R|Tot_W)\b")
_MOP_LEVEL_RE = re.compile(r"^\s*([A-Za-z0-9_]+):\s+(.*)$")


def _parse_ff_mops(text: str) -> Dict[str, Dict[str, int]]:
    """Parse the "Final MOPs per memory level:" table into {level: {field: count}}.

    Format (FactorFlow/prints.py:134-156) -- a level's record is TWO physical
    lines, the second a bare continuation starting with tabs:

        DRAM:\t\t222720 In_R, 73728 W_R, 0 Our_R, 296448 Tot_R,
        \t\t0 In_W, 0 W_W, 200704 Out_W, 200704 Tot_W

    and MAY be preceded by a buffet line (only when 'out' is not bypassed):

        DRAM:\t\tOut_R = 0 (reads) + 0 (drains), Out_W = 200704 (updates) + 0 (fills)

    Parsing notes, each one load-bearing:
      * The separator after "NAME:" is TABS whose count varies with the name
        length, so we split on ':' + whitespace and never match tabs literally.
      * The buffet line's "Out_R = ..." / "Out_W = ..." use an '=' and would be
        picked up by a naive field scan; requiring "<digits> <FIELD>" order
        excludes them, since there the number follows the field name.
      * Only MemLevels appear here -- FanoutLevel (SACols/SARows) is skipped and
        ComputeLevel breaks the loop (prints.py), so SA levels are never present.
      * A level missing from this table is missing from the ARCHITECTURE, not
        bypassed; bypassed operands appear as explicit 0.
    """
    start = text.find("Final MOPs per memory level")
    if start == -1:
        return {}
    section = text[start:]
    end = section.find("Totals:")
    if end != -1:
        section = section[:end]

    mops: Dict[str, Dict[str, int]] = {}
    current: str | None = None
    for line in section.splitlines():
        m = _MOP_LEVEL_RE.match(line)
        if m and _MOP_FIELD_RE.search(m.group(2)):
            # A record header: "DRAM:<tabs>222720 In_R, ..."
            current = m.group(1)
            mops.setdefault(current, {})
        if current is None:
            continue
        for val, fld in _MOP_FIELD_RE.findall(line):
            if fld == "Our_R":
                fld = "Out_R"
            mops[current][fld] = int(val)
    return mops


def _parse_dim_dict(braced: str) -> Dict[str, int]:
    # "M: 4, P: 4, Q: 4, C: 4, R: 3, S: 3"
    out: Dict[str, int] = {}
    parts = [p.strip() for p in braced.split(",")]
    for p in parts:
        if not p:
            continue
        k, v = [x.strip() for x in p.split(":")]
        out[k] = int(v)
    return out


def _infer_arch_and_workload(arch_workload: str) -> tuple[str, str | None]:
    # e.g. "eyeriss-conv" -> ("eyeriss","CONV"), "eyeriss" -> ("eyeriss", None)
    toks = arch_workload.strip().lower().split("-")
    if len(toks) < 2:
        # No workload suffix — defer inference to after dims are parsed
        return toks[0], None
    arch = "-".join(toks[:-1])
    wl = toks[-1]
    if wl == "conv":
        wl = "CONV"
    elif wl == "gemm":
        wl = "GEMM"
    else:
        wl = wl.upper()
    return arch, wl


def parse_ff_output(path: str) -> MappingInfo:
    """
    Eyeriss-focused parsing (robust enough for future extension):
    - parses Architecture and Computation
    - parses mapping lines like:
        DRAM ----------> Q: 2
        SACols --------> Q: 2, M: 4
    """
    info = MappingInfo()

    with open(path, "r") as f:
        lines = f.readlines()

    # ---- parse header ----
    for ln in lines[:80]:
        m = _ARCH_RE.match(ln)
        if m:
            info.arch_workload = m.group(1).strip()
            info.arch, info.workload = _infer_arch_and_workload(info.arch_workload)
            continue

        m = _COMP_RE.match(ln)
        if m:
            info.dims = _parse_dim_dict(m.group(1))

    if not info.arch_workload:
        raise RuntimeError("FF_output missing 'Architecture: ...' line.")
    if not info.dims:
        raise RuntimeError("FF_output missing 'Computation: {...}' line.")

    # Infer workload from dims when arch had no workload suffix (e.g. "eyeriss")
    if info.workload is None:
        dims = info.dims
        if "K" in dims and "N" in dims and "R" not in dims:
            info.workload = "GEMM"
        else:
            raise RuntimeError(
                f"Cannot infer workload for arch '{info.arch_workload}' from dims {set(dims)}"
            )

    # ---- parse mapping block (levels) ----
    # Only parse after the LAST "Final condition:" or "Mapping:" marker so we
    # don't pick up the initial condition block (which shows all dims at DRAM).
    map_line = re.compile(r"^\s*([A-Za-z0-9_]+)\s*-+\>\s*(.+)\s*$")
    section_marker = re.compile(r"^\s*(Final condition|Mapping)\s*:", re.IGNORECASE)

    final_start = 0
    for i, ln in enumerate(lines):
        if section_marker.match(ln):
            final_start = i

    for ln in lines[final_start:]:
        mm = map_line.match(ln)
        if not mm:
            continue

        lvl = mm.group(1).strip()
        rhs = mm.group(2).strip()

        # rhs: "Q: 2, M: 4" or "Q: 2"
        til: Dict[str, int] = {}
        for part in rhs.split(","):
            part = part.strip()
            if not part:
                continue
            if ":" not in part:
                continue
            d, v = [x.strip() for x in part.split(":")]
            # ignore expressions like P+R if ever shown here
            if re.match(r"^\d+$", v):
                til[d] = int(v)

        if til:
            if lvl not in info.tiling:
                info.tiling[lvl] = {}
            info.tiling[lvl].update(til)
            if lvl not in info.spatial_levels:
                info.spatial_levels.append(lvl)

    # FactorFlow's own predicted traffic, for codegen-fidelity checking.
    info.ff_mops = _parse_ff_mops("".join(lines))

    # Block unsupported arch combinations
    if info.arch not in ("eyeriss", "alveo-u55c", "alveo-u55c-routable"):
        raise RuntimeError(f"Unsupported arch: {info.arch_workload!r}")

    return info