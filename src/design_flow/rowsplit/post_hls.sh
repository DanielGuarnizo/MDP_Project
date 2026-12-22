#!/bin/bash
# post_hls.sh <stage-2 dir>: the per-module post-HLS passes stage 2 recorded (stage2.json "post_hls": {module: [pass, ..]}),
# applied to each module's own Bambu output v_<module>/top_level.v before the assembly reads it. The Bambu original is kept as
# top_level.bambu.v; a module already patched (its marker line present) is left alone, so REUSE_HLS=1 reruns are safe.
# Passes: coalesce_regs (coalesce_regs.py: the nd grp's phi / intra register pairs in front of the fp units, grp1 2026-12-20),
# fuse_write (fuse_write.py: the nd grp's beat-write state folded into the pair state that computes the beat, W a block),
# zero_reset (zero_reset.py: a register's constant-zero input leg as its synchronous reset). POST_HLS_ZR=grp adds it.
# POST_HLS_COALESCE=grp[,grpc] / POST_HLS_FUSE=grp add coalesce_regs / fuse_write to those modules for an experiment on a
# record without the field; a module's passes run in the order coalesce_regs, fuse_write.
D=$(readlink -f ${1:?stage-2 dir}); HERE=$(dirname $(readlink -f $0))
PASSES=$(python3 -c "
import json, os
r = json.load(open('$D/stage2.json')); ph = {m: list(p) for m, p in (r.get('post_hls') or {}).items()}
for m in [x for x in os.environ.get('POST_HLS_COALESCE', '').split(',') if x]:
    if m in r.get('modules', []) and 'coalesce_regs' not in ph.setdefault(m, []): ph[m].append('coalesce_regs')
for m in [x for x in os.environ.get('POST_HLS_FUSE', '').split(',') if x]:
    if m in r.get('modules', []) and 'fuse_write' not in ph.setdefault(m, []): ph[m].append('fuse_write')
for m in [x for x in os.environ.get('POST_HLS_ZR', '').split(',') if x]:
    if m in r.get('modules', []) and 'zero_reset' not in ph.setdefault(m, []): ph[m].append('zero_reset')
order = {'coalesce_regs': 0, 'fuse_write': 1, 'zero_reset': 2, 'hold_enable': 3}
ph = {m: sorted(ps, key=lambda x: order.get(x, 9)) for m, ps in ph.items()}
print(' '.join(f'{m}:{p}' for m, ps in sorted(ph.items()) for p in ps))")
rc=0
for mp in $PASSES; do
  m=${mp%%:*}; p=${mp#*:}; V=$D/v_$m/top_level.v
  case $p in
    coalesce_regs)
      if grep -q "coalesce_regs.py: merged" $V; then echo "  $m: coalesce_regs already applied"; continue; fi
      cp $V $D/v_$m/top_level.bambu.v
      python3 $HERE/coalesce_regs.py $D/v_$m/top_level.bambu.v $V > $D/v_$m/coalesce.log 2>&1; r=$?
      echo "  $m: $(head -1 $D/v_$m/coalesce.log) (rc $r)"
      [ $r -eq 0 ] || [ $r -eq 3 ] || rc=1 ;;
    fuse_write)
      if grep -q "fuse_write.py: the beat write" $V; then echo "  $m: fuse_write already applied"; continue; fi
      [ -s $D/v_$m/top_level.bambu.v ] || cp $V $D/v_$m/top_level.bambu.v
      python3 $HERE/fuse_write.py $V $V.fw > $D/v_$m/fuse_write.log 2>&1; r=$?
      [ $r -eq 0 ] || [ $r -eq 3 ] && mv $V.fw $V
      echo "  $m: $(head -1 $D/v_$m/fuse_write.log) (rc $r)"
      [ $r -eq 0 ] || [ $r -eq 3 ] || rc=1 ;;
    zero_reset)
      if grep -q "module register_SE_zr(" $V; then echo "  $m: zero_reset already applied"; continue; fi
      [ -s $D/v_$m/top_level.bambu.v ] || cp $V $D/v_$m/top_level.bambu.v
      python3 $HERE/zero_reset.py $V $V.zr > $D/v_$m/zero_reset.log 2>&1; r=$?
      [ $r -eq 0 ] && mv $V.zr $V
      echo "  $m: $(head -1 $D/v_$m/zero_reset.log) (rc $r)"
      [ $r -eq 0 ] || rc=1 ;;
    hold_enable)
      if grep -q "module register_SE_he(" $V; then echo "  $m: hold_enable already applied"; continue; fi
      [ -s $D/v_$m/top_level.bambu.v ] || cp $V $D/v_$m/top_level.bambu.v
      python3 $HERE/hold_enable.py $V $V.he > $D/v_$m/hold_enable.log 2>&1; r=$?
      [ $r -eq 0 ] && mv $V.he $V
      echo "  $m: $(head -1 $D/v_$m/hold_enable.log) (rc $r)"
      [ $r -eq 0 ] || rc=1 ;;
    *) echo "  $m: unknown post-HLS pass $p"; rc=1 ;;
  esac
done
exit $rc
