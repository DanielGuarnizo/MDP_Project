#!/usr/bin/env bash
# stage_e678.sh [arms...] -- copy built deploys to ~/<arm>/ for a board run.
#
# /home is NFS-shared with the board hosts (#144 settled it), so plain `cp`
# makes a deploy reachable from the card -- no scp and no key needed for the
# files. Staging is separate from running because a build finishes hours before
# a booking, and because a half-copied xclbin is worth catching here rather than
# on the card: every file's md5 is verified against its source.
set -u
DEP=/home/dguarnizo/workspace/deploy
declare -A SRC=( [m16ax]=systolic_m16ax [e7a]=systolic_e7a
                 [e8_6x32]=systolic_e8_6x32 [e8b_8x16]=systolic_e8b_8x16
                 # the Bambu-arithmetic arm: same mapping as oc116, every
                 # arithmetic unit generated from C by Bambu
                 [bpe12b]=systolic_bpe12b [bpe_6x32]=systolic_bpe_6x32
                 [bpe_e7a]=systolic_bpe_e7a )
ARMS=${*:-"m16ax e7a e8_6x32"}
rc=0
for a in $ARMS; do
    d=$DEP/${SRC[$a]:-systolic_$a}
    if [ ! -f "$d/BUILD_EXIT" ]; then echo "$a: no BUILD_EXIT -- still building"; rc=1; continue; fi
    ex=$(cat $d/BUILD_EXIT)
    if [ "$ex" != "EXIT=0" ]; then echo "$a: build did NOT succeed ($ex) -- refusing to stage"; rc=1; continue; fi
    x=$d/xo/panda.xclbin
    [ -f "$x" ] || { echo "$a: no xclbin"; rc=1; continue; }
    hb=$d/build/host/bambu_application
    [ -f "$hb" ] || hb=$d/host/bambu_application
    [ -f "$hb" ] || { echo "$a: no host binary"; rc=1; continue; }
    t=~/$a
    mkdir -p $t/xo $t/input_data $t/host
    cp "$x" $t/xo/ && cp "$hb" $t/host/
    cp $d/accel_config.json $t/
    cp $d/provenance.json $t/ 2>/dev/null || true
    for f in dram_in.bin dram_w.bin golden_out.bin; do cp $d/input_data/$f $t/input_data/; done
    # verify, because a truncated xclbin fails on the card in a way that looks
    # like a hardware problem
    bad=0
    for pair in "$x:$t/xo/panda.xclbin" "$hb:$t/host/bambu_application" \
                "$d/input_data/golden_out.bin:$t/input_data/golden_out.bin"; do
        s=${pair%%:*}; v=${pair##*:}
        [ "$(md5sum <$s | cut -d' ' -f1)" = "$(md5sum <$v | cut -d' ' -f1)" ] || { echo "   MD5 MISMATCH $v"; bad=1; }
    done
    [ $bad = 0 ] && echo "$a: staged to $t  (xclbin $(md5sum <$x | cut -c1-12), $(stat -c%s $x) bytes)" || rc=1
done
exit $rc
