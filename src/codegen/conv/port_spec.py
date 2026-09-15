from __future__ import annotations

from dataclasses import dataclass
from typing import List

from mapping_types import MappingInfo


@dataclass(frozen=True)
class ConvBankSpec:
    """AXI port counts for input, weight, and output channels."""
    input_ports: int
    weight_ports: int
    physical_ports: int
    output_ports: int      # min(N_out, physical_ports)


def _infer_eyeriss_port_spec(mapping: MappingInfo, n_out: int, physical_ports: int) -> ConvBankSpec:
    tiling = getattr(mapping, "tiling", {}) or {}
    sarows = tiling.get("SARows", {}) or {}
    sacols = tiling.get("SACols", {}) or {}
    input_ports = 1
    for lvl_tiling in (sarows, sacols):
        for dim, fac in lvl_tiling.items():
            if dim == 'C':
                input_ports *= int(fac)
    input_ports = max(1, input_ports)
    weight_ports = input_ports
    output_ports = min(n_out, physical_ports)
    return ConvBankSpec(
        input_ports=input_ports,
        weight_ports=weight_ports,
        physical_ports=physical_ports,
        output_ports=output_ports,
    )


# Default AXI cache / bus-width settings. See _emit_headers_and_pragmas for why.
AXI_CACHE_DEFAULTS = {
    # Default ON so every generated experiment is board-deployable without
    # per-workload tuning. Opt out with "axi_cache": {"enabled": false}.
    "enabled": True,
    # Number of PHYSICAL AXI masters. Logical ports (and therefore writeback
    # parallelism) are unchanged -- several pointers simply share one master via
    # `bundle = gmem_{i % axi_bundles}`. This is the half of the fix that the
    # bus width alone does not give you:
    #     32 masters x  32-bit = 1,024 bits/cycle   (original, fails routing)
    #     32 masters x 512-bit = 1,024 -> same count, +84% total port wire
    #      8 masters x 512-bit = 4,096 bits/cycle   <- 4x bandwidth, 1/4 masters
    # physical_ports is untouched: it still sets output_ports parallelism.
    "axi_bundles": 8,
    "bus_size": 512,              # AXI data width in bits (16 floats per beat)
    # line_size is in FRONT-END words (32-bit floats) per cache line. Bambu
    # requires the line to be at least as wide as the bus:
    #   (1 << ceil_log2(line_size)) * 32 >= bus_size
    # or it aborts with "Cache line of N bits is smaller than bus size".
    # So line_size >= bus_size/32 (16 for a 512-bit bus). None means "derive
    # the minimum from bus_size", which is what you almost always want.
    "line_size": None,
    "line_count": 32,             # lines per bundle
    "ways": 1,
    "num_write_outstanding": 2,
    "rep_policy": "lru",
    "write_policy": "wt",
}


def axi_bus_bytes(axi_cache: dict | None) -> int:
    """Bytes per AXI beat implied by the cache config (used to pad tb buffer sizes).

    Bambu's MDPI testbench aligns every buffer to line_size*bus_size/8 bytes
    (mdpi_wrapper_c_writer.cpp:278-283) and takes the max over all interfaces.
    A buffer whose size is not a whole number of beats lets the final burst read
    past its end, so conv_tb_param_sizes rounds up to this granule.
    """
    cfg = _resolve_axi_cache(axi_cache)
    if not cfg.get("enabled", True):
        return 4
    return max(4, int(cfg["line_size"]) * int(cfg["bus_size"]) // 8)


def _resolve_axi_cache(axi_cache: dict | None) -> dict:
    """Merge user config over defaults and derive line_size if unset."""
    cfg = {**AXI_CACHE_DEFAULTS, **(axi_cache or {})}
    if int(cfg.get("axi_bundles") or 0) < 1:
        raise ValueError("axi_cache axi_bundles must be >= 1")
    min_line = max(1, int(cfg["bus_size"]) // 32)   # 32 = sizeof(float) in bits
    if cfg.get("line_size") is None:
        cfg["line_size"] = min_line
    elif int(cfg["line_size"]) < min_line:
        raise ValueError(
            f"axi_cache line_size={cfg['line_size']} is too small for "
            f"bus_size={cfg['bus_size']}: Bambu requires a cache line at least "
            f"as wide as the bus, i.e. line_size >= {min_line}."
        )
    return cfg


def _emit_headers_and_pragmas(
    input_ports: int,
    weight_ports: int,
    output_ports: int,
    physical_ports: int,
    axi_cache: dict | None = None,
) -> str:
    """Emit #define and AXI pragma block.

    Logical ports share a smaller set of PHYSICAL AXI masters via modulo, so
    exactly `axi_bundles` unique gmem_N names are emitted regardless of how many
    logical ports exist. Consolidating masters is what relieves interconnect;
    the bus width alone does not (it widens each master without removing any).
    """
    cfg0 = _resolve_axi_cache(axi_cache)
    n_bundles = int(cfg0["axi_bundles"]) if cfg0.get("enabled", True) else physical_ports
    n_bundles = max(1, min(n_bundles, physical_ports))
    lines = []
    lines.append("#define DTYPE float")
    lines.append("")
    lines.append("/* AXI pragmas: inputs and outputs share bundles (time-multiplexed) */")
    for i in range(input_ports):
        lines.append(
            f"#pragma HLS interface port = dram_input_p{i} mode = m_axi offset = direct bundle = gmem_{i % n_bundles}"
        )
    for i in range(weight_ports):
        lines.append(
            f"#pragma HLS interface port = dram_weight_p{i} mode = m_axi offset = direct bundle = gmem_{i % n_bundles}"
        )
    for i in range(output_ports):
        lines.append(
            f"#pragma HLS interface port = dram_output_p{i} mode = m_axi offset = direct bundle = gmem_{i % n_bundles}"
        )
    lines.append("")

    # ---- AXI cache / wide-bus pragmas -----------------------------------
    # WHY: Bambu derives the m_axi data width from the C pointer type, so
    # `DTYPE *dram_input_p0` (float) yields a 32-bit master. With 28-32 such
    # masters the design exhausts SLR0 routing on the U55C and fails to route
    # while the device is 82% empty (17.1% LUT) -- interconnect, not logic, is
    # the binding resource.
    #
    # This pragma is the supported way to widen it. InterfaceInfer.cpp:2203-2214:
    #     backEndBitsize = iface_cache_bus_size present ? bus_size : info.bitwidth
    #     rwtypeIn (..., info.bitwidth)     <- kernel side stays 32-bit float
    #     rwtypeOut(..., backEndBitsize)    <- AXI side widens to bus_size
    # so the kernel body is untouched and only the AXI back-end widens. Bambu's
    # own adapter handles narrow-to-wide packing, which matters because the
    # access strides here (R*S=9, W=58, Qtiles=7) are not 16-aligned.
    #
    # The cache also absorbs the Phase-1 weight re-reads (392x on ex12_u55c),
    # which is the other measured limitation.
    #
    # NOTE: bus_size REQUIRES line_size -- mdpi_wrapper_c_writer.cpp:278-283
    # does .at(iface_cache_line_size) unconditionally once bus_size is present.
    cfg = cfg0
    if cfg.get("enabled", True):
        lines.append("/* AXI cache: widens the m_axi back-end to bus_size bits and")
        lines.append("   caches repeated reads. Kernel-side accesses stay 32-bit. */")
        for b in range(n_bundles):
            lines.append(
                f"#pragma HLS cache bundle = gmem_{b}"
                f" line_count = {cfg['line_count']}"
                f" line_size = {cfg['line_size']}"
                f" bus_size = {cfg['bus_size']}"
                f" ways = {cfg['ways']}"
                f" num_write_outstanding = {cfg['num_write_outstanding']}"
                f" rep_policy = {cfg['rep_policy']}"
                f" write_policy = {cfg['write_policy']}"
            )
        lines.append("")

    return "\n".join(lines)


def _emit_top_signature(input_ports: int, weight_ports: int, output_ports: int) -> str:
    args: List[str] = []
    for i in range(input_ports):
        args.append(f"DTYPE *dram_input_p{i}")
    for i in range(weight_ports):
        args.append(f"DTYPE *dram_weight_p{i}")
    for i in range(output_ports):
        args.append(f"DTYPE *dram_output_p{i}")
    return "void top_level(" + ", ".join(args) + ")"
