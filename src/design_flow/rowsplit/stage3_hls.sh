#!/bin/bash
# stage3_hls.sh <stage-2 dir>: Bambu (the release the record names, bambu_target.py; the flow's is 2024.10) on every module
# stage 2 recorded (stage2.json "modules", with the flags in "bambu"), in parallel, no
# simulation. Each v_<module>/hls.log ends HLS_EXIT=<rc>.
D=$(readlink -f ${1:?stage-2 dir}); PY=/home/dguarnizo/workspace/MDP_Project/.venv/bin/python
HERE=$(dirname $(readlink -f $0))
# the release the record was generated for (bambu_target.record_release; BAMBU_RELEASE overrides)
read RELEASE SETTINGS DEVICE <<< "$($PY $HERE/bambu_target.py env $D/stage2.json)"
[ -n "$DEVICE" ] || { echo "no Bambu release for $D/stage2.json"; exit 1; }
MODS=$($PY -c "import json; r = json.load(open('$D/stage2.json')); print(' '.join(r.get('modules') or r['bambu']))")
for m in $MODS; do
  FL=$($PY $HERE/bambu_target.py flags $D/stage2.json $m)   # the device of $RELEASE
  (source $SETTINGS; cd $D/v_$m && timeout 7200 nice -n 10 $FL > hls.log 2>&1; echo "HLS_EXIT=$?" >> hls.log) &
done; wait
bad=0; for m in $MODS; do
  if grep -q "HLS_EXIT=0" $D/v_$m/hls.log && [ -s $D/v_$m/top_level.v ]; then echo "  $m: ok"; else echo "  $m: HLS FAILED"; bad=1; fi
done
# the post-HLS passes stage 2 recorded (stage2.json "post_hls"), on each module's own Verilog before mk_deploy.sh assembles it
[ $bad -eq 0 ] && { bash $HERE/post_hls.sh $D || bad=1; }
exit $bad
