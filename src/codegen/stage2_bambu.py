"""Stage 2, the required path: a mapping bundle -> C -> BAMBU -> Verilog.

THE CONSTRAINT THIS MODULE EXISTS TO SATISFY
  The Verilog must be produced by Bambu from a generated C file. Emitting
  Verilog directly from Python is not an acceptable deliverable, in any
  proportion -- a version that gave Bambu only the MAC and generated the array
  from `codegen/systolic/mesh.py` was rejected.

  `codegen/systolic/mesh.py`, `mapping_to_hw.py` and the shipped bitstreams
  (`oc116`, 6.3820 ms, 108.2x, byte-exact) remain as REFERENCE: they show what
  the Bambu-produced Verilog should look like and what performance the
  resulting bitstream should reach. They are the target, not the artefact.

WHAT WAS IN THE WAY, AND WHAT IT COST TO FIX
  `src/ff_parser.py` could not read a stage-1 bundle at all. FactorFlow prints
  a REGISTERED architecture as `Architecture: alveo-u55c-conv` and a GENERATED
  one -- which is what stage 1 produces, since it builds the architecture for
  the workload rather than naming a registry entry -- as
  `Architecture: /path/arch.py -> arch`. The parser's regex accepted only the
  bare-name form, so stage 1's output hit
  `FF_output missing 'Architecture: ...' line`. Both forms are now accepted and
  the generated architecture's provenance is VERIFIED by reading the file it
  names.

WHY A MAPPING CAN BE REFUSED HERE
  The C generator keeps each PE's accumulator in registers. If the mapping puts
  output loops INSIDE the inner reduction run, that accumulator needs
  `N_PE x (product of those loops)` entries -- 192 x 3,136 = 602,112 for the
  stage-1 ex12 mapping, against a 16,384 budget. Unrolling those loops keeps it
  in registers but replicates the compute body 3,136x; not unrolling spills it
  to BRAM and serialises every PE accumulate. Neither is buildable, so the
  generator raises, and this module turns that into a NAMED refusal with exit 2
  rather than letting it surface as a traceback.

  Note that the C generator's limits are NOT the RTL generator's. The family rule (rows carry the
  flattened C/R/S reduction, columns carry M) is a property of the hand-written
  feeder and drain. Bambu has no feeder: it unrolls spatial levels into
  accumulator dimensions, so a mapping with `SACols Q:2` is fine here and is
  not fine there. Do not import the RTL generator's gate.

USAGE
    python -m codegen.stage2_bambu --stage1 runs/ex12 --out /scratch/x/ex12
    python -m codegen.stage2_bambu --stage1 runs/ex12 --out ... --no-bambu

Exit codes: 0 = C generated (and Verilog, unless --no-bambu); 2 = refused,
with `failure.json` naming the reason and no Verilog written.
"""
from __future__ import annotations

import json
import pathlib
import subprocess
import sys
import time

_SRC = pathlib.Path(__file__).resolve().parents[1]
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

BAMBU = pathlib.Path("/home/dguarnizo/workspace/panda-install/bin/bambu")

# The device and compiler the U55C way-1 experiments use. `physical_ports` is
# FIXED at 32 by decision -- it is core to executor performance and must never
# be reduced to make something fit.
DEFAULT_BAMBU_CFG = {
    "clock_period": 8,
    "compiler": "I386_GCC8",
    "opt_level": 3,
    "device": {"name": "xcu55c-2Lfsvh2892-VVD", "physical_ports": 32},
    "channels_number": 8,
    "range_analysis_mode": "skip",
}

# Bambu's adder instance constraint. `-C` must be ONE comma-separated flag:
# Bambu's option handler overwrites rather than appends, so two `-C` flags
# silently discard the first, and for a long time only the adder was ever
# constrained while the multiplier was left eligible for aggressive sharing.
# Do NOT set the multiplier equal to the PE count -- that crashes Bambu.
DEFAULT_ADDER_CONSTRAINT = 64


def load_mapping(stage1_dir):
    """Parse a stage-1 bundle into the C generator's `MappingInfo`."""
    from ff_parser import parse_ff_output

    p = pathlib.Path(stage1_dir)
    ff = p / "FF_output.txt"
    if not ff.exists():
        raise SystemExit(f"stage2_bambu: {ff} not found -- not a stage-1 bundle")
    return parse_ff_output(str(ff))


def generate_c(mapping, out_dir, bambu_cfg: dict | None = None) -> dict:
    """Emit the C for this mapping, or raise with the generator's own reason.

    The generator is the authority on what it can build; this does not
    re-implement its budgets.
    """
    from codegen.conv.generator import generate_experiment

    out = pathlib.Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    cfg = {"bambu": dict(bambu_cfg or DEFAULT_BAMBU_CFG),
           "layout": {"ff_output_dir": "FF_output"}}
    generate_experiment(mapping=mapping, config=cfg, out_dir=out)
    return cfg


def run_bambu(out_dir, top_c: str = "top_level_sa.c",
              adder: int | None = DEFAULT_ADDER_CONSTRAINT,
              clock_ns: float = 8.0,
              device: str = "xcu55c-2Lfsvh2892-VVD",
              timeout_s: int = 86_400) -> dict:
    """Compile the generated C to Verilog with Bambu.

    `--simulate` is deliberately NOT passed. It triggers Bambu's Verilator
    testbench build, which is hardcoded to `make -j 1` and measured at ~26 h for
    a kernel this size. Verilog is what this stage owes; simulation is a
    separate, optional step.
    """
    out = pathlib.Path(out_dir)
    cmd = [str(BAMBU), top_c,
           "--top-fname=top_level",
           "--generate-interface=INFER",
           "--compiler=I386_GCC8",
           f"--clock-period={clock_ns}",
           f"--device-name={device}",
           "-O3", "-v3",
           "--range-analysis-mode=skip"]
    if adder:
        cmd.append(f"-C=__float_adde8m23b_127nih={adder}")
    t0 = time.time()
    log = out / "bambu.log"
    with log.open("w") as fh:
        r = subprocess.run(cmd, cwd=str(out), stdout=fh,
                           stderr=subprocess.STDOUT, timeout=timeout_s)
    dt = time.time() - t0
    v = out / "top_level.v"
    return {"returncode": r.returncode, "seconds": round(dt, 1),
            "verilog": str(v) if v.exists() else None,
            "verilog_bytes": v.stat().st_size if v.exists() else 0,
            "command": " ".join(cmd), "log": str(log)}


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(
        description="Stage 2: mapping bundle -> C -> Bambu -> Verilog")
    ap.add_argument("--stage1", required=True, help="a stage-1 mapping bundle")
    ap.add_argument("--config", default=None,
                    help="a run config.json whose `bambu` section gives the "
                         "device, clock and port count. Without it the "
                         "built-in defaults are used and that is recorded in "
                         "provenance, so a deploy always states which it was.")
    ap.add_argument("--out", required=True, help="where the C and Verilog go")
    ap.add_argument("--no-bambu", action="store_true",
                    help="emit the C and stop (for inspecting it)")
    ap.add_argument("--adder", type=int, default=DEFAULT_ADDER_CONSTRAINT,
                    help="-C adder instance limit (0 to leave unconstrained)")
    ap.add_argument("--clock-ns", type=float, default=8.0)
    a = ap.parse_args(argv)

    out = pathlib.Path(a.out)
    out.mkdir(parents=True, exist_ok=True)

    def refuse(predicate: str, detail: str) -> int:
        (out / "failure.json").write_text(json.dumps(
            {"predicate": predicate, "detail": detail,
             "stage1": str(a.stage1)}, indent=2))
        print(f"REFUSED [{predicate}]: {detail}")
        print(f"  written: {out / 'failure.json'}")
        return 2

    m = load_mapping(a.stage1)
    print(f"stage 2 (Bambu): {a.stage1}")
    print(f"  arch   : {m.arch_workload}")
    print(f"  dims   : {m.dims}")
    print(f"  tiling : {m.tiling}")

    # the bundle's FF_output must travel with the C, so the C is reproducible
    (out / "FF_output").mkdir(exist_ok=True)
    (out / "FF_output" / "FF_output.txt").write_text(
        (pathlib.Path(a.stage1) / "FF_output.txt").read_text())

    # THE DEVICE COMES FROM THE CONFIG WHEN ONE IS GIVEN. `physical_ports` in
    # particular is fixed at 32 by decision -- it is core to executor
    # performance and must never be reduced to make something fit -- so taking
    # it from a built-in default while a config sits next to the workload is
    # how the two drift apart.
    bcfg = None
    if a.config:
        with open(a.config) as fh:
            bcfg = json.load(fh).get("bambu")
        if not bcfg:
            return refuse("S2.C4-config-has-no-bambu-section",
                          f"{a.config} has no `bambu` section")
        print(f"  device : {bcfg.get('device', {}).get('name')} "
              f"(physical_ports {bcfg.get('device', {}).get('physical_ports')}), "
              f"clock {bcfg.get('clock_period')} ns  [from {a.config}]")
    else:
        print(f"  device : {DEFAULT_BAMBU_CFG['device']['name']} "
              f"(built-in default; pass --config to pin it)")

    try:
        cfg = generate_c(m, out, bcfg)
    except NotImplementedError as e:
        # The generator's own refusal. It names the budget and the loops, which
        # is more informative than anything re-derived here.
        return refuse("S2.C1-accumulator-budget", str(e))
    except Exception as e:  # noqa: BLE001 - classify, then re-raise unknowns
        return refuse(f"S2.C0-{type(e).__name__}", str(e))

    cs = sorted(p.name for p in out.glob("*.c"))
    print(f"  C      : {', '.join(cs)}")

    prov = {"stage1": str(a.stage1), "config": a.config,
            "bambu_cfg_source": a.config or "built-in default",
            "dims": m.dims,
            "tiling": {k: v for k, v in m.tiling.items()},
            "arch": m.arch_workload, "bambu_cfg": cfg["bambu"],
            "c_files": cs}

    if a.no_bambu:
        (out / "provenance.json").write_text(json.dumps(prov, indent=2))
        print("  --no-bambu: stopping before Verilog")
        return 0

    if not BAMBU.exists():
        return refuse("S2.C2-bambu-missing", f"{BAMBU} not found")

    print(f"  running Bambu (no --simulate; Verilog only) ...")
    # the clock and device Bambu is invoked with must be the ones the C was
    # generated for, not a second set of defaults
    _clk = float(cfg["bambu"].get("clock_period", a.clock_ns))
    res = run_bambu(out, adder=(a.adder or None), clock_ns=_clk,
                    device=cfg["bambu"]["device"]["name"])
    prov["bambu"] = res
    (out / "provenance.json").write_text(json.dumps(prov, indent=2))

    if res["returncode"] != 0 or not res["verilog"]:
        return refuse("S2.C3-bambu-failed",
                      f"bambu exited {res['returncode']} after "
                      f"{res['seconds']}s; see {res['log']}")
    print(f"  Verilog: {res['verilog']}  "
          f"({res['verilog_bytes']:,} B, {res['seconds']}s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
