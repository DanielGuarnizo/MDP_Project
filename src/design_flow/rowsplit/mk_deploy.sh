#!/bin/bash
# mk_deploy.sh <stage-2 dir> <deploy dir> <MC> [REQ ns]  (REQ: requested implementation clock, see the REQ block below; default none)  (design flow, row-split template; stage 3 -> stage 4 inputs)
# = polar/mk_rsl_deploy.sh (rsl, rsn) with the host buffers taken from the stage-2 directory
# (host_data.py for THIS layer) instead of rsp80's fixed input_data.
# Assemble the row-split pipe kernel (topology from stage2.json), splice the vendor fp leaves
# when stage 2 chose pe = "vendor" (stage2.json "splice"), and lay out a deploy dir from D's
# silicon-proven skeleton (dD/c32w16tree, 10 AXI bundles). ANY bundle count 1..32 deploys:
# deploy_bundles.py regenerates the five files that depend on it (Vitis wrapper, AXI-Lite
# translator, script_to_xo.tcl's register map, xo_to_xclbin.sh's connectivity, accel_config.json)
# from this kernel's own top; at 10 bundles they are the skeleton's byte for byte.
# (pre-2026-11-14 version, 10 bundles only: /scratch/dguarnizo/backup_20261114_pre_b/src/design_flow/rowsplit/)
set -e
HERE=$(dirname $(readlink -f $0))
S=$(readlink -f ${1:?stage-2 dir}); DEP=$(readlink -m ${2:?deploy dir}); MC=${3:?MC}; REQ=${4:-}   # absolute: assemble_rowsplit.sh cd's into its output
SK=/scratch/dguarnizo/dD/c32w16tree
NB=$(python3 -c "import json; r = json.load(open('$S/stage2.json')); t = r.get('topology'); print(len(t['bundles']) if t else 2 * r['derived']['stages'] + 2)")
NSK=$(python3 -c "import json; print(len(json.load(open('$SK/accel_config.json'))['buffers']))")
[ "$NB" -ge 1 ] && [ "$NB" -le 32 ] || { echo "REFUSED: the topology has $NB AXI bundles; the U55C deploy takes 1..32"; exit 2; }
NSPLICE=$(python3 -c "import json; r = json.load(open('$S/stage2.json')); print(sum(r.get('splice', {'grp': 2, 'drain': 1}).values()))")
source /tools/Xilinx/Vivado/2024.2/settings64.sh >/dev/null 2>&1
bash /scratch/dguarnizo/polar/assemble_rowsplit.sh $S > $S/assemble.log 2>&1
grep -E "%Error|top_level.v:|Bambu FIFOs|AXI bundles" $S/assemble.log
# Bambu 2024.10's one-line AXI cache (line_count=1: wline_count 1) leaves its line index undriven
# and its tag RAM with a zero-width address: X in xsim (the free 512-ch #1 hung, HANG 2026-12-18),
# 0 in Verilator, whatever synthesis ties it to on silicon. cache_index_fix.py drives both; a kernel
# without a one-line cache is left byte-identical.
python3 $HERE/cache_index_fix.py $S/verilog1/top_level.v $S/verilog1/top_level.v \
  || { echo "FAIL: cache_index_fix.py"; exit 1; }
rm -f $S/verilog1/fp_cores.tcl
if [ "$NSPLICE" -gt 0 ]; then
  python3 /scratch/dguarnizo/splice_vendor.py $S/verilog1/top_level.v $S/verilog1/top_level_spliced.v $NSPLICE \
    --cores-tcl $S/verilog1/fp_cores.tcl | grep -E "SPLICED|FAIL|wrote"
  [ -s $S/verilog1/fp_cores.tcl ] || { echo "FAIL: splice_vendor.py wrote no core list"; exit 1; }
  # FactorFlow's DSP-free adders (stage2.json "lut_adders"; nothing to do without it)
  python3 $HERE/add_mix.py $S $S/verilog1/top_level_spliced.v $S/verilog1/top_level_spliced.v $S/verilog1/fp_cores.tcl \
    || { echo "FAIL: add_mix.py"; exit 1; }
else
  cp $S/verilog1/top_level.v $S/verilog1/top_level_spliced.v; echo "  pe = bambu: Bambu's own fp units shipped, no splice"
fi
rm -rf $DEP; mkdir -p $DEP/src
for it in host script_to_xo.tcl xo_to_xclbin.sh build_all.sh post_place.tcl post_route.tcl pre_impl_relax.tcl xrt.ini accel_config.json; do cp -r $SK/$it $DEP/; done
cp $SK/src/panda_libtech.v $SK/src/panda_wrapper.v $SK/src/top_level_translator.v $DEP/src/
# fifo_nozero only where the FIFO still has the zero-on-empty mux. assemble_rowsplit.sh takes the
# ONE shared dataflow_fifo from ms12's 2024.10 top (--fifo-from), which has it, so 2026.11 kernels
# are patched too (R2, R3 on 2026-11-14); the composed fixture simulates the unpatched FIFO.
if grep -qF "assign dout = (write_idx == read_idx) ? 'd0 : circ_fifo[read_idx];" $S/verilog1/top_level_spliced.v; then
  python3 /scratch/dguarnizo/polar/fifo_nozero.py $S/verilog1/top_level_spliced.v $S/verilog1/top_level_spliced_nz.v
else
  cp $S/verilog1/top_level_spliced.v $S/verilog1/top_level_spliced_nz.v; echo "  fifo_nozero: skipped, no zero-on-empty line"
fi
# one-hot controller decode (onehot_case.py, F242/F243: the clock limiter; rso and s2n1 closed
# 100 MHz with it): every all-one-hot `case (_present_state)` (2024.10) / `case (present_state)`
# (2026.11) tests ONE state bit. It exits 1 when it rewrites nothing, which is a failure here.
python3 /scratch/dguarnizo/polar/onehot_case.py $S/verilog1/top_level_spliced_nz.v $DEP/src/top_level.v \
  || { echo "FAIL: onehot_case.py rewrote no controller"; exit 1; }
cp $S/verilog1/*.mem $DEP/src/ 2>/dev/null || true
sed -i "s/^set MC [0-9]*/set MC $MC/" $DEP/pre_impl_relax.tcl
# REQ (ns, optional 4th argument; default none = no change to pre_impl_relax.tcl): a requested implementation clock.
# Vitis times the kernel domain at period x MC; asking REQ < that adds a setup uncertainty of (period x MC - REQ) on
# the domain so place/route work for REQ (clock study 2026-12-21, polar_clk/RESULTS.md). The card's clock is still
# set by patch_clock.sh from kernel_clock.json. When the argument is absent it is derived from stage2.json's kernel
# clock (deploy_clock.request_ns, also written to kernel_clock.json) only for kernel_mhz > 100 (ff_arch.json clock.kernel_mhz).
if [ -z "$REQ" ]; then
  REQ=$(python3 -c "
import sys, json; sys.path.insert(0, '$HERE'); import deploy_clock as d
v = d.request_ns(d.kernel_clock(json.load(open('$S/stage2.json')))[0]); print('' if v is None else v)")
fi
if [ -n "$REQ" ]; then
python3 -c "import sys; v = float(sys.argv[1]); sys.exit(0 if v > 0 else 1)" "$REQ" \
  || { echo "REFUSED: REQ '$REQ' is not a positive period in ns"; exit 2; }
cat >> $DEP/pre_impl_relax.tcl <<TCL

# Requested implementation clock (mk_deploy.sh REQ): the domain is timed at per*MC; ask for REQ ns.
set REQ $REQ
if {\$REQ < [expr {\$per*\$MC}]} {
  set_clock_uncertainty -setup [expr {\$per*\$MC - \$REQ}] -from \$c -to \$c
  puts "RELAX: requested \$REQ ns (target [expr {\$per*\$MC}] ns): setup uncertainty [expr {\$per*\$MC - \$REQ}] ns on \$c"
}
TCL
fi
cat >> $DEP/post_route.tcl <<'TCL'

# 5. Critical paths in detail (rsp80 kept only summaries, so its 12.169 ns limiter was unknown)
catch {
    report_timing -max_paths 100 -nworst 1 -sort_by slack -path_type summary \
        -file [file join $_deploy_dir impl_1_worst_paths_routed.rpt]
    report_design_analysis -timing -max_paths 50 -setup \
        -file [file join $_deploy_dir impl_1_design_analysis_routed.rpt]
    report_timing -max_paths 3 -nworst 1 -sort_by slack -path_type full -input_pins \
        -file [file join $_deploy_dir impl_1_worst3_full_routed.rpt]
    puts "=== Detailed timing paths written ==="
}
TCL
# packaging: the skeleton creates 2024.10's latency-0 cores (fp_add_l0, fp_mul_l0); create exactly
# the cores the splice instantiated instead (2024.10: fp_add_l0 / fp_mul_l0; 2026.11: latency-1
# fp_add_l1_ce / fp_mul_l1; splice_vendor.py reads each unit's latency from its RTL), or none
python3 - $DEP $S/verilog1/fp_cores.tcl <<'PY'
import re, sys, pathlib
dep, cores = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
f = dep / "script_to_xo.tcl"; t = f.read_text()
pat = re.compile(r"foreach \{nm op\} \{fp_add_l0 Add_Subtract fp_mul_l0 Multiply\} \{\n.*?\n\}\nsynth_ip \[get_ips\]\n", re.S)
if len(pat.findall(t)) != 1: sys.exit("FAIL: the skeleton's create_ip block is not where it was -- refusing to guess")
new = (cores.read_text() + "foreach nm [get_ips] { generate_target {synthesis} [get_ips $nm] }\nsynth_ip [get_ips]\n"
       if cores.exists() else "")
f.write_text(pat.sub(lambda m: new, t))
print("  fp cores in script_to_xo.tcl:", re.findall(r"foreach \{nm op lat ce dsp\} \{([^}]*)\}", new) or "none (pe = bambu)")
PY
# packaging: add exactly the .mem files this kernel references
python3 - $DEP <<'PY'
import re, sys, pathlib
dep = pathlib.Path(sys.argv[1]); t = (dep / "script_to_xo.tcl").read_text()
v = (dep / "src/top_level.v").read_text(errors="ignore")
# "array.mem"/"array_a.mem"/"array_b.mem" are parameter DEFAULTS in Bambu's library RAM modules,
# always overridden at instantiation; every other referenced name must be shipped
DEFAULTS = {"array.mem", "array_a.mem", "array_b.mem"}
mems = sorted(set(re.findall(r'"([\w.]+\.mem)"', v)) - DEFAULTS)
missing = [m for m in mems if not (dep / "src" / m).exists()]
if missing: sys.exit(f"FAIL: referenced .mem not in src: {missing}")
blk = "".join(f"add_files -norecurse -fileset sources_1 [file join $SRC_DIR {m}]\n"
              f"set_property file_type {{Memory Initialization Files}} [get_files [file join $SRC_DIR {m}]]\n" for m in mems)
t2, n = re.subn(r"(add_files -norecurse -fileset sources_1 \[file join \$SRC_DIR [\w.]+\.mem\]\n"
                r"set_property file_type \{Memory Initialization Files\} \[get_files \[file join \$SRC_DIR [\w.]+\.mem\]\]\n)+", blk, t)
if n != 1: sys.exit("FAIL: could not find the .mem block in script_to_xo.tcl")
(dep / "script_to_xo.tcl").write_text(t2)
print(f"  .mem referenced and packaged: {mems}")
PY
# host buffers + golden (row-split layout); the bundle-count-dependent files fitted to THIS top
# (wrapper, translator, register map, connectivity, accel_config.json with the buffer sizes)
cp -r $S/input_data $DEP/input_data
# FactorFlow's kernel clock -> the deploy. Vitis implements at 100 MHz whatever it is asked
# (--kernel_frequency is a dead knob, #145/#147): the clock the card runs at is set after the
# build by patch_clock.sh, which reads this file (and refuses above the routed fmax).
python3 $HERE/deploy_clock.py $S/stage2.json $DEP/kernel_clock.json
# ... and the build ends by applying it: the routed xo/panda.xclbin declares the platform default
# (300 MHz, the output cannot be correct there), so build_all.sh's last step writes
# patch<MHz>/panda.xclbin at FactorFlow's clock (or says loudly why it refused).
grep -q 'DEPLOY_DIR' $DEP/build_all.sh || { echo "FAIL: build_all.sh has no DEPLOY_DIR"; exit 1; }
cat >> $DEP/build_all.sh <<EOF

echo "=== [clock] FactorFlow's kernel clock -> the xclbin (patch_clock.sh, kernel_clock.json) ==="
bash $HERE/patch_clock.sh "\$DEPLOY_DIR" || echo "=== CLOCK PATCH NOT APPLIED: do NOT run xo/panda.xclbin (it declares the platform default clock) ==="
EOF
/home/dguarnizo/workspace/MDP_Project/.venv/bin/python $HERE/deploy_bundles.py $DEP --expect $NB
# SLR floorplan (G39, 2026-11-19; opt-in FLOORPLAN=1 until a floorplanned build has routed):
# floorplan.py assigns every module instance to an SLR from ff_arch.json's topology (link and
# AXI widths -> SLLs per boundary, module sizes -> fill per SLR) and writes floorplan.tcl, run
# as the PLACE_DESIGN.TCL.PRE hook. With no FLOORPLAN_ARGS it applies what FactorFlow priced (2026-12-17:
# FF's module sizes, FF's whole-design envelope (2026-12-22: kernel + platform per SLR, floorplan.ENVELOPE /
# SLL_ENVELOPE), FF's counted assignment = ff_arch.json predicted.floorplan);
# FLOORPLAN_ARGS passes e.g. "--sizes <hier.rpt>" (measured sizes, then a search) or "--pin x=1".
if [ "${FLOORPLAN:-0}" = 1 ]; then
  /home/dguarnizo/workspace/MDP_Project/.venv/bin/python $HERE/floorplan.py $S $DEP ${FLOORPLAN_ARGS:-}
  grep -q 'PLACE_DESIGN.TCL.POST' $DEP/xo_to_xclbin.sh || { echo "FAIL: no PLACE_DESIGN.TCL.POST line to hook the floorplan before"; exit 1; }
  sed -i '/PLACE_DESIGN.TCL.POST/i \  --vivado.prop run.impl_1.STEPS.PLACE_DESIGN.TCL.PRE="${SCRIPT_DIR}/floorplan.tcl" \\' $DEP/xo_to_xclbin.sh
  echo "  floorplan: $DEP/floorplan.tcl hooked at PLACE_DESIGN.TCL.PRE"
fi
# Placer directive (G39): PLACE_DIRECTIVE=SSI_BalanceSLRs etc. -- the SSI placer modes balance
# SLR fill or SLL use without a floorplan (g8c8m2l2 failed with SLR1 at 99.8% CLB, F260).
if [ -n "${PLACE_DIRECTIVE:-}" ]; then
  sed -i "/PLACE_DESIGN.TCL.POST/i \  --vivado.prop run.impl_1.STEPS.PLACE_DESIGN.ARGS.DIRECTIVE=$PLACE_DIRECTIVE \\\\" $DEP/xo_to_xclbin.sh
  echo "  place_design -directive $PLACE_DIRECTIVE"
fi
[ "$NB" = "$NSK" ] && python3 - $SK/src/top_level.v $DEP/src/top_level.v <<'PY'
import re, sys, pathlib
def ports(p):
    t = pathlib.Path(p).read_text(errors="ignore"); m = re.search(r"^module top_level\s*\((.*?)\);", t, re.S | re.M)
    return [x.strip() for x in m.group(1).replace("\n", " ").split(",") if x.strip()]
a, b = ports(sys.argv[1]), ports(sys.argv[2])
print("  top ports identical to D:", a == b, f"({len(b)} ports)")
if a != b: print("   only in D:", sorted(set(a) - set(b))[:8], " only in new:", sorted(set(b) - set(a))[:8])
PY
echo "  MC=$(grep -oE '^set MC [0-9]+' $DEP/pre_impl_relax.tcl | awk '{print $3}')"
