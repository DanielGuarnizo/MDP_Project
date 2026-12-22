from __future__ import annotations
import re
from typing import Dict
from mapping_types import MappingInfo


_ARCH_RE = re.compile(r"^\s*Architecture:\s*([A-Za-z0-9_\-]+)\s*$")
_COMP_RE = re.compile(r"^\s*Computation:\s*\{(.+)\}\s*$")

# STAGE-1 BUNDLE FORM. FactorFlow prints the architecture and computation
# differently depending on how it was invoked. A registered architecture gives
#     Architecture: alveo-u55c-conv
#     Computation: {M: 4, P: 4, ...}
# while a GENERATED one -- which is what `codegen.stage1` produces, since it
# builds the architecture for the workload instead of naming a registry entry --
# gives the file-and-symbol form
#     Architecture: /path/arch.py -> arch
#     Computation: /path/comp.py -> comp: {M: 64, C: 64, ..., Pstride: 1, ...}
# The bare-name regexes do not match that, so a stage-1 bundle could not be
# read by this parser at all: `FF_output missing 'Architecture: ...' line`.
# That is the one thing standing between stage 1 and the C generator.
_ARCH_PATH_RE = re.compile(r"^\s*Architecture:\s*(\S+\.py)\s*->\s*(\w+)\s*$")
_COMP_PATH_RE = re.compile(
    r"^\s*Computation:\s*(\S+\.py)\s*->\s*\w+:\s*\{(.+)\}\s*$")

# Dimensions the generated computation carries that a REGISTERED one does not.
# They are identity for the family the C generator can build, and each must be CHECKED
# rather than dropped: silently discarding a batch of 4 would generate a
# quarter of the work and report nothing (the defect recorded for
# `codegen/ff_mapping.py`, whose dim regex was `[MCPQRS]`).
_EXTRA_DIMS = ("N", "Pstride", "Qstride", "Rdilation", "Sdilation")


def _arch_from_generated_file(path: str) -> str:
    """Identify a generated architecture by reading the file FF was given.

    Returns the family name the dispatcher expects. The provenance is VERIFIED,
    not assumed: the file must declare that `codegen.ff_arch_build` wrote it.
    Anything else is refused by name, because the one thing this parser must
    never do is accept an architecture it cannot vouch for and hand the
    generator a mapping built for different hardware.
    """
    import pathlib as _pl

    f = _pl.Path(path)
    if not f.exists():
        raise RuntimeError(
            f"FF_output names a generated architecture that is not on disk: "
            f"{path}. The bundle is incomplete -- re-run stage 1.")
    head = f.read_text()[:2000]
    if "ff_arch_build" not in head:
        raise RuntimeError(
            f"{path} is not an architecture built by codegen.ff_arch_build, so "
            f"this parser cannot tell what hardware its mapping targets. "
            f"Refusing rather than guessing a family.")
    # ff_arch_build builds exactly one family: the U55C weight-stationary
    # systolic mesh (rows carry the flattened C/R/S reduction, cols carry M).
    return "alveo-u55c-conv"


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
    # Both invocation forms are accepted; see _ARCH_PATH_RE above.
    for ln in lines[:80]:
        m = _ARCH_RE.match(ln)
        if m:
            info.arch_workload = m.group(1).strip()
            info.arch, info.workload = _infer_arch_and_workload(info.arch_workload)
            continue

        m = _ARCH_PATH_RE.match(ln)
        if m:
            info.arch_workload = _arch_from_generated_file(m.group(1))
            info.arch, info.workload = _infer_arch_and_workload(info.arch_workload)
            info.arch_source = m.group(1)
            continue

        m = _COMP_RE.match(ln)
        if m:
            info.dims = _parse_dim_dict(m.group(1))
            continue

        m = _COMP_PATH_RE.match(ln)
        if m:
            info.dims = _parse_dim_dict(m.group(2))

    if not info.arch_workload:
        raise RuntimeError("FF_output missing 'Architecture: ...' line.")
    if not info.dims:
        raise RuntimeError("FF_output missing 'Computation: {...}' line.")

    # CONV is the only workload. The GEMM branch that used to live here was
    # removed with the GEMM generator; a mapping whose dims do not describe a
    # convolution is a refusal, not a second code path.
    if info.workload is None:
        raise RuntimeError(
            f"Cannot infer workload for arch '{info.arch_workload}' from dims "
            f"{set(info.dims)}; this pipeline is CONV only.")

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

    # Block unsupported arch combinations. U55C ONLY -- the eyeriss
    # architectures were removed on 2026-10-18 along with their fixtures and
    # the GEMM generator, because this project targets one device and one
    # workload and nine ways to describe a device is how they drift apart.
    if info.arch not in ("alveo-u55c", "alveo-u55c-routable"):
        raise RuntimeError(
            f"Unsupported arch: {info.arch_workload!r}. This pipeline is U55C "
            f"CONV only; a generated architecture must come from "
            f"codegen.ff_arch_build.")

    # A generated computation carries batch, stride and dilation. The C
    # generator implements none of them, so each is CHECKED and the dims dict
    # handed downstream is reduced to the six it does implement. A refusal
    # here names the feature; dropping it silently would generate a fraction
    # of the work and report success.
    extras = {k: info.dims[k] for k in _EXTRA_DIMS if k in info.dims}
    bad = {k: v for k, v in extras.items() if v != 1}
    if bad:
        raise RuntimeError(
            "the C generator implements stride 1, dilation 1 and batch 1 only; "
            f"this mapping needs {bad}. This is a GENERATOR gap, not a mapping "
            f"error -- FactorFlow expresses it correctly.")
    for k in extras:
        del info.dims[k]

    return info