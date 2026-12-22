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
                                   gen_mapping_header, unbuildable_features)
from codegen.systolic.mesh import (gen_mesh, gen_pe_fp, gen_feeder_struct,  # noqa: E402
                                   gen_conv_top_struct, namespace_modules, gen_drain_struct)
from codegen.stage2 import derived as _derived  # noqa: E402


def build(ff_output: str, workload: dict, drain_v: str = None,
          feeder_v: str = None, outdir: str = None, *,
          top_name: str = "top_level", K: int = 1,
          struct_drain: bool = True,
          dual_gather: bool = False, dbl_buffer: bool = False,
          wb_fuse: bool = False, wb_pipe: bool = False,
          batch_guard: bool = False, w_edge_depth: int = 0,
          wt_pipeline: bool = False, wt_preload: bool = False,
          row_fuse: bool = False,
          counters: bool = False, npos_max: int = None) -> dict:
    if outdir is None:
        raise TypeError("build() needs outdir")
    # Argument preconditions FIRST, before any file is read: the structural
    # path needs no Bambu file, but the legacy one instantiates that module and
    # must refuse loudly rather than emit a top with no drain in it.
    if not struct_drain and drain_v is None:
        raise SystemExit(
            "--bambu-drain instantiates the Bambu drain module, so --drain is "
            "required for it. The structural path needs neither file.")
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

    # A feature FactorFlow can express but this generator cannot build is a
    # REFUSAL WITH A REASON, never a silent substitution (the specification R-IN2).
    # Before this, a strided layer would have been built as if stride were 1 --
    # and the kernel reads whatever buffer the host hands it, so the result
    # would have been quietly wrong rather than failing.
    cannot = unbuildable_features(m)
    if cannot:
        raise SystemExit(
            "this mapping is valid and feasible, but way-2 RTL cannot build it yet:\n  "
            + "\n  ".join(cannot)
            + "\n  (FactorFlow expresses all of these correctly; the gap is in the "
              "generator, and it is listed in the list of gaps)")

    os.makedirs(outdir, exist_ok=True)
    open(f"{outdir}/mesh.v", "w").write(
        gen_mesh(m.rows, m.cols, w_edge_depth=w_edge_depth))
    open(f"{outdir}/pe_fp.v", "w").write(gen_pe_fp())
    open(f"{outdir}/sfeed.v", "w").write(
        gen_feeder_struct(m.rows, m.cols, mapping=m, K=K,
                          wt_pipeline=wt_pipeline, wt_preload=wt_preload,
                          row_fuse=row_fuse, counters=counters))
    open(f"{outdir}/ff_mapping.vh", "w").write(gen_mapping_header(m))
    if struct_drain:
        # This entry point used to emit NO drain at all: it namespaced Bambu's
        # `drain.v` into `drain_ns.v` and left it at that, while
        # `~/bin/mk_deploy.sh` generated `sdrain.v` with `gen_drain_struct`.
        # So the in-repo path produced a different (and incomplete) design from
        # the out-of-repo script that actually built the board deploys -- the
        # A11/G04 lag. It generates the structural drain now, and needs no
        # Bambu file for either the drain or the top (G33).
        # Default to the MAPPING's output-tile size, never gen_drain_struct's
        # 3,136 (which is ex12's P*Q): a larger tile would leave the deploy
        # internally inconsistent, with accel_config promising the kernel more
        # positions than the drain's arrays can hold. See the note in
        # ~/bin/mk_deploy.sh -- found on VGG conv1_1 at 9x8, n_pos = 50,176.
        _npos = npos_max if npos_max is not None else _derived(m)["n_pos"]
        open(f"{outdir}/sdrain.v", "w").write(
            gen_drain_struct(m.cols, npos_max=_npos, dual_gather=dual_gather,
                             dbl_buffer=dbl_buffer, wb_fuse=wb_fuse,
                             wb_pipe=wb_pipe, counters=counters,
                             batch_guard=batch_guard))
    else:
        namespace_modules(drain_v, f"{outdir}/drain_ns.v", "dr_", "drain")
    open(f"{outdir}/{top_name}.v", "w").write(
        gen_conv_top_struct(m.rows, m.cols, feeder_v, drain_v, top_name=top_name,
                            struct_drain=struct_drain, counters=counters))

    g = expected_geometry(m)
    meta = {
        "rows": m.rows, "cols": m.cols, "pes": m.pes, "K": K,
        "row_dims": g["row_dims"], "col_dims": g["col_dims"],
        "temporal": g["temporal"],
        # The MAC floor, MACs/PEs. NOT FactorFlow's predicted latency: for the
        # architecture that models this hardware FF's `Latency` is 662,006 and
        # the board's hardware `run` counter is 721,962, against this 602,112.
        # The field keeps its name for compatibility with existing deploys.
        "predicted_cycles": m.temporal_iterations(),
        "mac_floor": m.temporal_iterations(),
        "macs": m.macs(),
        # Derived in ONE place, from the mapping, including stride and dilation:
        # H = Pstride*(P-1) + Rdilation*(R-1) + 1. HACC/gen_run_config.py
        # hardcoded the stride-1 form `P + R - 1`.
        "input_extent": dict(zip(("H", "W"), m.input_extent())),
        "scales": {k: m.scale(k) for k in ("Pstride", "Qstride",
                                           "Rdilation", "Sdilation")},
        "n_chunk": m.workload["C"] * m.workload["R"] * m.workload["S"] // m.rows,
        "n_mb": m.workload["M"] // m.cols,
        # What the host must do to the weights before loading them.
        # `S_TMP` used to read `m.levels["BRAM"]["S"]` when no BRAM level
        # existed, so it was always 1 and nothing consumed it. The row
        # assignment is what the host actually has to honour.
        "weight_permutation": {
            "ROW_C": m.levels.get("SARows", {}).get("C", 1),
            "ROW_R": m.levels.get("SARows", {}).get("R", 1),
            "ROW_S": m.levels.get("SARows", {}).get("S", 1),
            "row_order": m.loop_order("SARows"),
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
    # No longer required: the structural path's AXI contract is
    # mesh.HACC_AXI_PORTS and its drain is generated (G33). Only --bambu-drain
    # needs them.
    ap.add_argument("--drain", default=None,
                    help="Bambu drain.v; required only with --bambu-drain")
    ap.add_argument("--feeder", default=None,
                    help="Bambu feeder.v; no longer used by the structural path")
    ap.add_argument("--out", required=True)
    ap.add_argument("--K", type=int, default=1,
                    help="activation run-ahead depth, a power of two. K=1 is the "
                         "single-buffer feeder; K=2 overlaps row p+1's memory "
                         "latency with row p's drain (BOTTLENECK_LOG #86)")
    ap.add_argument("--bambu-drain", action="store_true",
                    help="use the Bambu drain instead of the structural one")
    # The switches that select the SHIPPED design. Defaults reproduce the
    # generator's own defaults, so an unset flag changes nothing.
    ap.add_argument("--dual-gather", action="store_true")
    ap.add_argument("--dbl-buffer", action="store_true")
    ap.add_argument("--wb-fuse", action="store_true")
    ap.add_argument("--wb-pipe", action="store_true")
    ap.add_argument("--batch-guard", action="store_true")
    ap.add_argument("--w-edge-depth", type=int, default=0,
                    help="north-edge weight FIFO depth; the SHIPPED design uses "
                         "32 and gen_mesh defaults to 4 (#144)")
    ap.add_argument("--wt-pipeline", action="store_true")
    ap.add_argument("--wt-preload", action="store_true")
    ap.add_argument("--row-fuse", action="store_true")
    ap.add_argument("--npos-max", type=int, default=None,
                    help="drain accumulator depth in output positions. Defaults "
                         "to the MAPPING's P*Q, which is what a self-consistent "
                         "deploy needs; pass it only to reproduce a deploy made "
                         "before that became the default (they used 3136).")
    ap.add_argument("--counters", action="store_true",
                    help="per-FSM-state and AXI beat counters (#136, E6)")
    a = ap.parse_args()
    dims = [int(x) for x in a.workload.split(",")]
    wl = dict(zip(("M", "C", "P", "Q", "R", "S"), dims))
    meta = build(a.ff_output, wl, a.drain, a.feeder, a.out, K=a.K,
                 struct_drain=not a.bambu_drain,
                 dual_gather=a.dual_gather, dbl_buffer=a.dbl_buffer,
                 wb_fuse=a.wb_fuse, wb_pipe=a.wb_pipe,
                 batch_guard=a.batch_guard, w_edge_depth=a.w_edge_depth,
                 wt_pipeline=a.wt_pipeline, wt_preload=a.wt_preload,
                 row_fuse=a.row_fuse, counters=a.counters,
                 npos_max=a.npos_max)
    print(f"mapping -> {meta['rows']}x{meta['cols']} = {meta['pes']} PEs, K={meta['K']}")
    print(f"  rows carry {meta['row_dims']}, cols carry {meta['col_dims']}")
    print(f"  FF predicts {meta['predicted_cycles']:,} cycles for {meta['macs']:,} MACs")
    print(f"  resources: {meta['feasibility']['lut']:,.0f} LUT  "
          f"{meta['feasibility']['dsp']:,.0f} DSP  {meta['feasibility']['bram']:.0f} BRAM")
    print(f"  host must permute weights with {meta['weight_permutation']}")
    print(f"  written to {a.out}")


if __name__ == "__main__":
    main()
