#!/usr/bin/env python3
"""Generate accel_config.json from the PACKAGED kernel.xml.

The argument indices and pointer/scalar split must match what the .xo actually
declares. Hand-writing that produced a config listing scalars as buffers with
size_bytes=0, and the mismatch only surfaced at runtime on the board
(BOTTLENECK_LOG #52). Reading the packaged XML makes the config correct by
construction.
"""
import json, re, subprocess, sys, zipfile, io, os

def kernel_args(xo_path):
    with zipfile.ZipFile(xo_path) as z:
        name = next(n for n in z.namelist() if n.endswith("kernel.xml"))
        xml = z.read(name).decode("utf-8", "replace")
    args = []
    for m in re.finditer(r'<arg name="([^"]+)" addressQualifier="(\d)" id="(\d+)" port="([^"]+)"', xml):
        args.append(dict(name=m.group(1), ptr=m.group(2) == "1",
                         index=int(m.group(3)), port=m.group(4)))
    kname = re.search(r'<kernel name="([^"]+)"', xml)
    return (kname.group(1) if kname else "panda"), args

def main():
    xo, out_json, rows = sys.argv[1], sys.argv[2], int(sys.argv[3])
    M, C, P, Q, Rk, Sk = 64, 64, 56, 56, 3, 3
    H, W = P + Rk - 1, Q + Sk - 1
    Crs = C * Rk * Sk
    vals = {"n_w": rows, "n": P * Q, "n_pass": (Crs // rows) * (M // rows),
            "H": H, "W": W, "P": P, "Q": Q, "Rk": Rk, "Sk": Sk,
            "n_mb": M // rows, "n_chunk": Crs // rows, "Crs": Crs, "n_pos": P * Q}
    sizes = {"dram_in": C * H * W * 4, "dram_w": M * C * Rk * Sk * 4,
             "dram_out": M * P * Q * 4}
    dirs = {"dram_in": "input", "dram_w": "input", "dram_out": "output"}

    kname, args = kernel_args(xo)
    cfg = {"kernel_name": kname, "buffers": [], "scalars": [], "golden": "golden_out.bin"}
    for a in args:
        if a["ptr"]:
            cfg["buffers"].append({"name": a["name"], "size_bytes": sizes[a["name"]],
                                   "direction": dirs[a["name"]], "group_id": a["index"],
                                   "axi_bundle": a["port"]})
        else:
            cfg["scalars"].append({"name": a["name"], "index": a["index"],
                                   "value": vals[a["name"]]})
    json.dump(cfg, open(out_json, "w"), indent=2)
    print(f"kernel={kname}  buffers={len(cfg['buffers'])}  scalars={len(cfg['scalars'])}")
    for b in cfg["buffers"]:
        print(f"  buf  [{b['group_id']:2d}] {b['name']:9s} {b['size_bytes']:>9d} B  {b['axi_bundle']}")
    for s in cfg["scalars"]:
        print(f"  scal [{s['index']:2d}] {s['name']:9s} = {s['value']}")

main()
