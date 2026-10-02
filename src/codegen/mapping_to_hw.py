#!/usr/bin/env python3
"""One entry point: FactorFlow mapping -> gated, mapping-driven RTL + data.

This is the 1-to-1 relationship, made executable. Given FF's output it:

  1. PARSES and VALIDATES the mapping (every dimension's factors must multiply
     back to its extent; PEs x temporal iterations must equal the MAC count).
  2. GATES it against the device using calibration from designs that actually
     routed -- refusing 4,096-lane mappings before any build time is spent.
  3. CHECKS the mesh can host it: rows must carry only reduction dims and
     columns only output dims, because a row broadcasts its activation east.
  4. GENERATES RTL driven BY the mapping, so the hardware IS that mapping
     rather than merely computing the same convolution.
  5. EMITS the host-side weight permutation, because a mapping constrains the
     memory layout as much as the datapath (BOTTLENECK_LOG #57).

Each step refuses rather than warns: every one of these has silently produced a
valid-looking design that could not work.
"""
from __future__ import annotations
import argparse, json, os, sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from codegen.ff_mapping import parse                      # noqa: E402
from codegen.feasibility import check_mapping             # noqa: E402
from codegen.mapping_check import (compare_geometry, expected_geometry,  # noqa: E402
                                   gen_mapping_header)
from codegen.systolic.mesh import (gen_mesh, gen_pe_fp, gen_feeder_struct,  # noqa: E402
                                   gen_conv_top_struct, namespace_modules)


def build(ff_output: str, workload: dict, drain_v: str, feeder_v: str,
          outdir: str, top_name: str = "top_level", K: int = 1,
          struct_drain: bool = True) -> dict:
    m = parse(open(ff_output).read(), workload)

    problems = m.validate()
    if problems:
        raise SystemExit("mapping is not self-consistent:\n  " + "\n  ".join(problems))

    verdict = check_mapping(m)
    if not verdict.feasible:
        raise SystemExit(f"mapping will not fit this device:\n{verdict}")

    mismatch = compare_geometry(m, m.rows, m.cols)
    if mismatch:
        raise SystemExit("mesh cannot host this mapping:\n  " + "\n  ".join(mismatch))

    os.makedirs(outdir, exist_ok=True)
    open(f"{outdir}/mesh.v", "w").write(gen_mesh(m.rows, m.cols))
    open(f"{outdir}/pe_fp.v", "w").write(gen_pe_fp())
    open(f"{outdir}/sfeed.v", "w").write(
        gen_feeder_struct(m.rows, m.cols, mapping=m, K=K))
    open(f"{outdir}/ff_mapping.vh", "w").write(gen_mapping_header(m))
    namespace_modules(drain_v, f"{outdir}/drain_ns.v", "dr_", "drain")
    open(f"{outdir}/{top_name}.v", "w").write(
        gen_conv_top_struct(m.rows, m.cols, feeder_v, drain_v, top_name=top_name,
                            struct_drain=struct_drain))

    g = expected_geometry(m)
    meta = {
        "rows": m.rows, "cols": m.cols, "pes": m.pes, "K": K,
        "row_dims": g["row_dims"], "col_dims": g["col_dims"],
        "temporal": g["temporal"],
        "predicted_cycles": m.temporal_iterations(),
        "macs": m.macs(),
        # What the host must do to the weights before loading them.
        "weight_permutation": {
            "ROW_C": m.levels.get("SARows", {}).get("C", 1),
            "ROW_R": m.levels.get("SARows", {}).get("R", 1),
            "S_TMP": m.levels.get("BRAM", {}).get("S", 1),
        },
        "feasibility": {"lut": verdict.need["lut"], "dsp": verdict.need["dsp"],
                        "bram": verdict.need["bram"]},
    }
    json.dump(meta, open(f"{outdir}/mapping_meta.json", "w"), indent=2)
    return meta


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("ff_output")
    ap.add_argument("--workload", required=True,
                    help="M,C,P,Q,R,S e.g. 64,64,56,56,3,3")
    ap.add_argument("--drain", required=True)
    ap.add_argument("--feeder", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--K", type=int, default=1,
                    help="activation run-ahead depth, a power of two. K=1 is the "
                         "single-buffer feeder; K=2 overlaps row p+1's memory "
                         "latency with row p's drain (BOTTLENECK_LOG #86)")
    ap.add_argument("--bambu-drain", action="store_true",
                    help="use the Bambu drain instead of the structural one")
    a = ap.parse_args()
    dims = [int(x) for x in a.workload.split(",")]
    wl = dict(zip(("M", "C", "P", "Q", "R", "S"), dims))
    meta = build(a.ff_output, wl, a.drain, a.feeder, a.out, K=a.K,
                 struct_drain=not a.bambu_drain)
    print(f"mapping -> {meta['rows']}x{meta['cols']} = {meta['pes']} PEs, K={meta['K']}")
    print(f"  rows carry {meta['row_dims']}, cols carry {meta['col_dims']}")
    print(f"  FF predicts {meta['predicted_cycles']:,} cycles for {meta['macs']:,} MACs")
    print(f"  resources: {meta['feasibility']['lut']:,.0f} LUT  "
          f"{meta['feasibility']['dsp']:,.0f} DSP  {meta['feasibility']['bram']:.0f} BRAM")
    print(f"  host must permute weights with {meta['weight_permutation']}")
    print(f"  written to {a.out}")


if __name__ == "__main__":
    main()
