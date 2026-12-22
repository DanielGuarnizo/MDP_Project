#!/usr/bin/env python3
"""deploy_bundles.py <deploy dir> [--expect N]: fit a deploy laid out from the 10-bundle skeleton
(dD/c32w16tree, mk_deploy.sh) to THIS kernel's AXI bundle count, 1..32.

Five files of the skeleton depend on the number of AXI bundles; this rewrites exactly those,
from the deploy's own src/top_level.v and input_data/, and touches nothing else:

  src/panda_wrapper.v,         the Vitis wrapper and the AXI-Lite translator, from HACC/hacc_gen
  src/top_level_translator.v   (the generator that wrote the skeleton's: it regenerates both byte
                               for byte from D's top). Register dram_i at 0x10 + 4i.
  script_to_xo.tcl             the block from "# Associate s_axi_control ..." to "# Frequency
                               tolerance ..." (bus interfaces, register map, register-to-bundle
                               association), hacc_gen's; the deploy's own edits elsewhere are kept
  xo_to_xclbin.sh              one --connectivity.sp line per bundle, m_axi_gmem<i> -> HBM[i % 8]
                               (hacc_gen's rule: HBM[8..31] lie outside the kernel's 4 GB aperture)
  accel_config.json            one buffer per bundle, dram_<i>, sized from input_data/dram_<i>.bin

Refuses (exit 2) a top whose bundles are not m_axi_gmem0..N-1 with scalars dram_0..N-1, N
outside 1..32 (the board's limit, boards.py), a bundle with no host buffer or a host buffer
with no bundle, and an HBM bank whose buffers exceed its 512 MiB. For the skeleton's own top
the five files come out byte-identical to the skeleton (tests/stage2/rowsplit).
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys

HACC = pathlib.Path(__file__).resolve().parents[3] / "HACC"
sys.path.insert(0, str(HACC))
from hacc_gen import gen_tcl  # noqa: E402
from hacc_gen.gen_translator import gen_translator_v  # noqa: E402
from hacc_gen.gen_wrapper import gen_wrapper_v  # noqa: E402
from hacc_gen.parser import parse_interface  # noqa: E402

MAX_BUNDLES = 32                  # boards.py fixed_limits (alveo-u55c)
HBM_BANKS, BANK_BYTES = 8, 512 << 20   # HBM[0..7]: 8 pseudo-channels of 512 MiB in the aperture
PLATFORM = "xilinx_u55c_gen3x16_xdma_3_202210_1"
TCL_FROM, TCL_TO = "# Associate s_axi_control and all AXI masters to ap_clk\n", "# Frequency tolerance for ap_clk\n"
SP = re.compile(r"(?:  --connectivity\.sp panda_1\.m_axi_gmem\d+:HBM\[\d+\] \\\n)+")


class Refused(SystemExit):
    def __init__(self, msg):
        print(f"REFUSED: {msg}")
        super().__init__(2)


def _block(text, a, b, what):
    i, j = text.find(a), text.find(b)
    if text.count(a) != 1 or text.count(b) != 1 or j < i:
        raise Refused(f"{what}: the markers {a.strip()!r} .. {b.strip()!r} are not where they were")
    return i, j


def fit(dep: pathlib.Path, expect: int = 0) -> dict:
    iface = parse_interface(str(dep / "src" / "top_level.v"))
    n = len(iface.axi_bundles)
    if not 1 <= n <= MAX_BUNDLES:
        raise Refused(f"the kernel has {n} AXI bundles; the U55C deploy takes 1..{MAX_BUNDLES}")
    if expect and n != expect:
        raise Refused(f"the kernel has {n} AXI bundles, the topology {expect}")
    if iface.axi_bundles != [f"m_axi_gmem{i}" for i in range(n)] or \
            iface.scalar_args != [f"dram_{i}" for i in range(n)]:
        raise Refused(f"bundles {iface.axi_bundles[:3]}... / scalars {iface.scalar_args[:3]}...: "
                      f"expected m_axi_gmem0..{n - 1} and dram_0..{n - 1}")
    have = sorted(int(m.group(1)) for f in (dep / "input_data").iterdir()
                  if (m := re.fullmatch(r"dram_(\d+)\.bin", f.name)))
    if have != list(range(n)):
        raise Refused(f"host buffers dram_{have} for {n} bundles")
    sizes = [(dep / "input_data" / f"dram_{i}.bin").stat().st_size for i in range(n)]
    for k in range(HBM_BANKS):
        tot = sum(s for i, s in enumerate(sizes) if i % HBM_BANKS == k)
        if tot > BANK_BYTES:
            raise Refused(f"HBM[{k}] would hold {tot:,} bytes of buffers, more than its {BANK_BYTES:,}")

    (dep / "src" / "panda_wrapper.v").write_text(gen_wrapper_v(iface))
    (dep / "src" / "top_level_translator.v").write_text(gen_translator_v(iface))

    f = dep / "script_to_xo.tcl"
    t, g = f.read_text(), gen_tcl.gen_script_to_xo(iface)
    i, j = _block(t, TCL_FROM, TCL_TO, f.name)
    gi, gj = _block(g, TCL_FROM, TCL_TO, "hacc_gen's script_to_xo.tcl")
    f.write_text(t[:i] + g[gi:gj] + t[j:])

    f = dep / "xo_to_xclbin.sh"
    t = f.read_text()
    sp = SP.findall(gen_tcl.gen_xo_to_xclbin(iface, PLATFORM, "hw", "HBM[0]") + "\n")
    if len(SP.findall(t)) != 1 or len(sp) != 1:
        raise Refused(f"{f.name}: the --connectivity.sp block is not where it was")
    f.write_text(SP.sub(lambda m: sp[0], t))

    f = dep / "accel_config.json"
    cfg = json.loads(f.read_text())
    cfg["buffers"] = [{"name": f"dram_{i}", "size_bytes": s, "direction": "inout", "group_id": i,
                       "axi_bundle": f"m_axi_gmem{i}", "n_float": s // 4} for i, s in enumerate(sizes)]
    f.write_text(json.dumps(cfg, indent=2))
    banks = [f"HBM[{i % HBM_BANKS}]" for i in range(n)]
    print(f"  {n} AXI bundles: wrapper, translator, register map, connectivity "
          f"({', '.join(sorted(set(banks), key=banks.index))}) and accel_config.json fitted")
    print("  buffers:", [(b["name"], b["size_bytes"]) for b in cfg["buffers"]])
    return {"bundles": n, "banks": banks, "sizes": sizes}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("deploy")
    ap.add_argument("--expect", type=int, default=0, help="the topology's bundle count (stage2.json)")
    a = ap.parse_args(argv)
    fit(pathlib.Path(a.deploy), a.expect)
    return 0


if __name__ == "__main__":
    sys.exit(main())
