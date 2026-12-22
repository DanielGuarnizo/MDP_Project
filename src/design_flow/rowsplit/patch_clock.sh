#!/bin/bash
# patch_clock.sh <deploy dir>     (stage 4, after the build: FactorFlow's kernel clock -> the xclbin)
#
# FactorFlow chooses the kernel clock (ff_arch.json clock.kernel_mhz); stage 2 records it
# (stage2.json derived.kernel_mhz) and mk_deploy.sh writes it to <deploy>/kernel_clock.json.
# Vitis implements every build at a 100 MHz constraint and --kernel_frequency changes nothing
# (#145/#147); XRT programs the kernel MMCM from the xclbin's CLOCK_FREQ_TOPOLOGY, so the clock
# the card runs at is set HERE, by patching the built xclbin (scripts/oc_patch.py, no rebuild),
# exactly as /scratch/dguarnizo/polar/mk_patches.sh did for the shipped builds.
#
# Refuses (exit 2), writing nothing, when
#   - kernel_clock.json has no clock, or the clock is not on XRT's 5 MHz grid (XRT quantises
#     the request to 5 MHz and the card then runs at a clock nobody chose, #148);
#   - the clock is above the routed kernel fmax = 1000 / (period x MC - WNS of clk_kernel_00), read
#     by routed_clock.py from the deploy's own report, pre_impl_relax.tcl and implementation log
#     (the target is 3.333 ns x MC, 10 ns only at MC 3: Phase C review major 1); the output cannot
#     be correct above it. routed_clock.py itself refuses when the three readings of MC disagree.
# Writes <deploy>/patch<MHz>/panda.xclbin, checks its BITSTREAM section is byte-identical to the
# routed one, and records the patch in kernel_clock.json ("patched").
set -e
DEP=$(readlink -f ${1:?deploy dir}); XU=${XCLBINUTIL:-/opt/xilinx/xrt_2024.2/bin/xclbinutil}
HERE=$(dirname $(readlink -f $0)); OC=$HERE/../../../scripts/oc_patch.py
KC=$DEP/kernel_clock.json; X=$DEP/xo/panda.xclbin
RPT=$DEP/build/vpp/reports/link/imp/impl_1_hw_bb_locked_timing_summary_postroute_physopted.rpt
[ -s $KC ] || { echo "REFUSED: no $KC (mk_deploy.sh writes FactorFlow's clock there)"; exit 2; }
MHZ=$(python3 -c "import json; v = json.load(open('$KC')).get('kernel_mhz'); print('' if v is None else v)")
[ -n "$MHZ" ] || { echo "REFUSED: $KC names no kernel_mhz"; exit 2; }
python3 -c "import sys; f = float('$MHZ'); sys.exit(0 if f > 0 and f == int(f) and int(f) % 5 == 0 else 1)" \
  || { echo "REFUSED: kernel_mhz $MHZ is not a positive multiple of 5 MHz (XRT's clock grid)"; exit 2; }
MHZ=$(python3 -c "print(int(float('$MHZ')))")
[ -s $X ] || { echo "REFUSED: no built xclbin $X"; exit 2; }
[ -s $RPT ] || { echo "REFUSED: no routed timing summary $RPT"; exit 2; }
RC=$(python3 $HERE/routed_clock.py $DEP) || { echo "$RC"; exit 2; }
read FMAX WNS TGT MC <<< $(python3 -c "import json,sys; r = json.loads(sys.argv[1]); print(r['fmax_mhz'], r['wns_ns'], r['target_ns'], r['mc'])" "$RC")
python3 -c "import sys; sys.exit(0 if $MHZ <= $FMAX else 1)" \
  || { echo "REFUSED: FactorFlow's clock $MHZ MHz is above the routed kernel fmax $FMAX MHz (WNS $WNS ns at the $TGT ns target, MC $MC): the output cannot be correct"; exit 2; }
bmd5 () { local t=$(mktemp -d $DEP/.bmd5.XXXX); $XU --dump-section BITSTREAM:RAW:$t/b --input $1 --force >/dev/null 2>&1; md5sum $t/b | cut -c1-32; rm -rf $t; }
REFM=$(bmd5 $X)
python3 $OC $MHZ $MHZ.0 $DEP/patch$MHZ $X > $DEP/patch$MHZ.log 2>&1 || { echo "FAIL: oc_patch.py (see $DEP/patch$MHZ.log)"; exit 1; }
M=$(bmd5 $DEP/patch$MHZ/panda.xclbin)
[ "$M" = "$REFM" ] || { echo "FAIL: patch$MHZ changed the BITSTREAM ($M vs $REFM): do not use it"; exit 1; }
python3 - $KC $DEP/patch$MHZ/panda.xclbin "$RC" $M <<'PY'
import json, sys
kc, x, rc, md5 = sys.argv[1:]
d = json.load(open(kc)); r = json.loads(rc)
d["patched"] = {"xclbin": x, "routed_fmax_mhz": r["fmax_mhz"], "kernel_wns_ns": r["wns_ns"],
                "target_ns": r["target_ns"], "mc": r["mc"], "routed_clock": r,
                "bitstream_md5": md5, "bitstream_identical": True}
json.dump(d, open(kc, "w"), indent=1)
PY
echo "patch_clock: $MHZ MHz (FactorFlow) <= routed fmax $FMAX MHz (target $TGT ns, MC $MC, WNS $WNS) -> $DEP/patch$MHZ/panda.xclbin (bitstream identical)"
