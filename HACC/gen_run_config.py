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
    # cols defaults to rows only because every mesh until the 12x8 was square.
    # The two are NOT interchangeable: rows split the reduction (Crs) and cols
    # split the output channels (M). Using rows for both gave the 12x8 design
    # n_mb = 64//12 = 5 instead of 64//8 = 8, so the drain wrote only channels
    # 0..39 and the PEs accumulated over 240 passes instead of 384 (#75).
    cols = int(sys.argv[4]) if len(sys.argv) > 4 else rows
    M, C, P, Q, Rk, Sk = 64, 64, 56, 56, 3, 3
    H, W = P + Rk - 1, Q + Sk - 1
    Crs = C * Rk * Sk
    if Crs % rows or M % cols:
        sys.exit(f"mesh {rows}x{cols} does not divide the workload: "
                 f"Crs={Crs} % rows={Crs % rows}, M={M} % cols={M % cols}")
    n_chunk, n_mb = Crs // rows, M // cols
    vals = {"n_w": rows, "n": P * Q, "n_pass": n_chunk * n_mb,
            "H": H, "W": W, "P": P, "Q": Q, "Rk": Rk, "Sk": Sk,
            "n_mb": n_mb, "n_chunk": n_chunk, "Crs": Crs, "n_pos": P * Q}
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
    print(f"kernel={kname}  mesh={rows}x{cols}  buffers={len(cfg['buffers'])}  scalars={len(cfg['scalars'])}")
    for b in cfg["buffers"]:
        print(f"  buf  [{b['group_id']:2d}] {b['name']:9s} {b['size_bytes']:>9d} B  {b['axi_bundle']}")
    for s in cfg["scalars"]:
        print(f"  scal [{s['index']:2d}] {s['name']:9s} = {s['value']}")

main()
