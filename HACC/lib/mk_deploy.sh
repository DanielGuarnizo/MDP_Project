#!/usr/bin/env bash
# mk_deploy.sh <name> <K> [cols]  -- build a deploy dir from the CURRENT generator.
#
# `cols` defaults to 8 (the 12x8 design that runs bit-exact). Passing 16 selects
# the 192-PE mapping, which keeps SARows (and therefore the feeder decode, the
# psum chain depth, the west-edge FIFO depth and the de-duplication grouping)
# exactly as validated, and widens only SACols. It also changes n_mb, because
# n_mb * cols must equal M = 64 -- the script patches accel_config.json for it.
#
# Copies the proven systolic_nb_fix deploy (host, scalars, tcl, input data),
# regenerates the RTL from the generator at run-ahead depth K, and prints the
# diff against the shipped design so the change set is auditable BEFORE a 4.5 h
# link. It refuses if mesh.v or pe_fp.v moved, because those must be untouched:
# if the generator no longer reproduces the bit-exact mesh byte for byte, the
# feeder work is not the only variable in the experiment.
set -euo pipefail
NAME="$1"; K="$2"; COLS="${3:-8}"
REPO=/home/dguarnizo/workspace/MDP_Project
BASE=/home/dguarnizo/workspace/deploy/systolic_nb_fix
D=/home/dguarnizo/workspace/deploy/$NAME
SC=/home/dguarnizo/workspace/systolic_conv

rm -rf "$D"; mkdir -p "$D"
rsync -a --exclude 'build/' --exclude '*.rpt' --exclude '*.pb' --exclude '*.rpv' \
      --exclude 'dram_out*.bin' --exclude '*.log' --exclude '*.jou' \
      --exclude 'xo/' "$BASE/" "$D/"
mkdir -p "$D/build" "$D/xo"
rsync -a "$BASE/build/host/" "$D/build/host/" 2>/dev/null || true
rm -f "$D/BOARD_RESULT.txt"

cd "$REPO"
.venv/bin/python - "$D" "$K" "$SC" "$COLS" <<'PY'
import sys, pathlib, json, subprocess
sys.path.insert(0, "src")
from codegen.ff_mapping import parse
from codegen.systolic.mesh import (gen_mesh, gen_pe_fp, gen_feeder_struct,
                                   gen_conv_top_struct, gen_drain_struct)
out, K, SC, COLS = pathlib.Path(sys.argv[1]), int(sys.argv[2]), sys.argv[3], int(sys.argv[4])
WL = {"M": 64, "C": 64, "P": 56, "Q": 56, "R": 3, "S": 3}
# M = 64 = DRAM M-factor x SACols M-factor, so widening the columns narrows
# the batch loop. SARows is untouched, which is the point: rows carry the
# reduction and every row-derived quantity stays as validated.
assert 64 % COLS == 0, f"cols={COLS} must divide M=64"
MAP = f"""
DRAM ----------> R: 3, C: 16, M: {64 // COLS}, Q: 56, P: 56
SACols --------> M: {COLS}
SARows --------> S: 3, C: 4
"""
m = parse(MAP, WL)
assert (m.rows, m.cols) == (12, COLS), (m.rows, m.cols)
problems = m.validate()
assert not problems, problems
src = out / "src"
(src / "sfeed.v").write_text(gen_feeder_struct(m.rows, m.cols, mapping=m, K=K))
(src / "mesh.v").write_text(gen_mesh(m.rows, m.cols))
# sdrain.v was COPIED from the baseline before, so a generator change to the
# drain silently did not reach the board. It is generated here now.
(src / "sdrain.v").write_text(gen_drain_struct(m.cols))
(src / "pe_fp.v").write_text(gen_pe_fp())
(src / "top_level.v").write_text(gen_conv_top_struct(
    m.rows, m.cols, f"{SC}/feeder.v", f"{SC}/drain.v", 32, "top_level",
    struct_drain=True))
# Provenance, because none of the 49 existing deploys records what made it and
# this mapping had to be reverse-engineered out of RTL (plan Step 8).
(out / "provenance.json").write_text(json.dumps({
    "generator_commit": subprocess.run(["git", "rev-parse", "HEAD"],
                                       capture_output=True, text=True).stdout.strip(),
    # Ignore submodule pointers: FactorFlow and PandA-bambu carry local
    # patches (the Verilator -j fix) and are permanently "dirty", which would
    # mark every deploy dirty and make the flag useless.
    "generator_dirty": bool(subprocess.run(
        ["git", "status", "--porcelain", "--ignore-submodules=all"],
        capture_output=True, text=True).stdout.strip()),
    "workload": WL, "mapping": MAP.strip(), "rows": m.rows, "cols": m.cols,
    "run_ahead_K": K, "precision": "fp32", "pes": m.pes,
    "n_mb": m.levels["DRAM"].get("M"), "n_chunk": 48,
    "baseline_deploy": "systolic_nb_fix",
    "stages": ["axi_sidebands(#82)", "4kb_split(#85)", "issue_receive_split(#86)",
               "lane_dedup(#87)", "chunk_counter_chain(#88)", "packed_writeback(#90)"],
}, indent=2))
print(f"generated {m.rows}x{m.cols} = {m.pes} PEs, K={K}, n_mb={m.levels['DRAM'].get('M')}")
PY

# Declare the masters' outstanding-read capability. The baseline deploy does
# NOT declare it, so the interconnect used its own default -- and the feeder
# issues a whole row of requests back to back and runs K rows ahead, so an
# undeclared depth below that silently serialises the fill. Same failure mode
# as the non-modifiable bursts, and equally invisible in a report (#86).
python3 - "$D/script_to_xo.tcl" <<'PYTCL'
import sys, pathlib
p = pathlib.Path(sys.argv[1]); s = p.read_text()
if "NUM_READ_OUTSTANDING" in s:
    print("  script_to_xo.tcl already declares outstanding reads"); raise SystemExit
anchor = "ipx::associate_bus_interfaces -busif m_axi_gmem_2 -clock ap_clk [ipx::current_core]\n"
assert anchor in s, "cannot find the bus-interface association to patch"
s = s.replace(anchor, anchor + """
foreach bname {m_axi_gmem_0 m_axi_gmem_1 m_axi_gmem_2} {
    set bif [ipx::get_bus_interfaces $bname -of_objects $core]
    foreach {pname pval} {NUM_READ_OUTSTANDING 32 NUM_WRITE_OUTSTANDING 32 \\
                          MAX_READ_BURST_LENGTH 16 MAX_WRITE_BURST_LENGTH 16} {
        if {[llength [ipx::get_bus_parameters $pname -of_objects $bif]] == 0} {
            ipx::add_bus_parameter $pname $bif
        }
        set_property value $pval [ipx::get_bus_parameters $pname -of_objects $bif]
    }
    puts "PKG: $bname outstanding=[get_property value \\
          [ipx::get_bus_parameters NUM_READ_OUTSTANDING -of_objects $bif]]"
}
""", 1)
p.write_text(s)
print("  script_to_xo.tcl: declared NUM_READ_OUTSTANDING=32 on all three bundles")
PYTCL

# n_mb and n_pass follow the mesh shape; everything else in the config, and
# the input data and weight layout, are unchanged (the permutation depends on
# SARows, which did not move).
.venv/bin/python - "$D" "$COLS" <<'PYCFG'
import json, sys, pathlib
d = pathlib.Path(sys.argv[1]); cols = int(sys.argv[2])
p = d / "accel_config.json"; c = json.loads(p.read_text())
n_mb = 64 // cols; n_chunk = 48
for s_ in c["scalars"]:
    if s_["name"] == "n_mb":   s_["value"] = n_mb
    if s_["name"] == "n_pass": s_["value"] = n_mb * n_chunk
    if s_["name"] == "n_w":    s_["value"] = 12
p.write_text(json.dumps(c, indent=2))
print(f"  accel_config: n_mb={n_mb} n_pass={n_mb*n_chunk}")
PYCFG

echo "--- diff vs the shipped bit-exact design (src/*.v) ---"
# pe_fp.v must be byte-identical: it is the datapath that produced the
# bit-exact result and nothing in the performance work should touch it.
if ! diff -q "$BASE/src/pe_fp.v" "$D/src/pe_fp.v" >/dev/null; then
    echo "REFUSING: pe_fp.v differs from the bit-exact design"
    diff -u "$BASE/src/pe_fp.v" "$D/src/pe_fp.v" | head -20; exit 1
fi
echo "  pe_fp.v  identical"
# mesh.v may differ ONLY in sfifo DEPTH/AW. The west-edge FIFOs are sized to
# the psum chain latency (#100), so byte-equality is the wrong guard -- but a
# change to the PE wiring or the psum topology still has to be refused.
# A different mesh SHAPE has nothing meaningful to diff against the 12x8
# baseline, so compare only when the shape matches. pe_fp.v stays the
# invariant either way -- that is the datapath that produced the bit-exact
# result, and no performance or shape change should touch it.
if [ "$COLS" != "8" ]; then
    echo "  mesh.v   12x$COLS -- different shape, byte-compare skipped"
    echo "deploy ready: $D"
    exit 0
fi
mdiff=$(diff "$BASE/src/mesh.v" "$D/src/mesh.v" | grep '^[<>]' || true)
if [ -n "$mdiff" ]; then
    bad=$(echo "$mdiff" | grep -v 'sfifo #(\.WIDTH(WIDTH), \.DEPTH([A-Za-z0-9_]*), \.AW([0-9]*))' || true)
    if [ -n "$bad" ]; then
        echo "REFUSING: mesh.v differs outside sfifo depth:"; echo "$bad" | head -10; exit 1
    fi
    echo "  mesh.v   differs only in sfifo depth ($(echo "$mdiff" | grep -c '^>') lines) -- OK"
else
    echo "  mesh.v   identical"
fi
for f in sfeed.v top_level.v sdrain.v; do
    echo "  $f  $(diff -u "$BASE/src/$f" "$D/src/$f" | grep -c '^[+-][^+-]') changed lines"
done
echo "deploy ready: $D"
