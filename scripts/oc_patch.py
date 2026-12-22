#!/usr/bin/env python3
"""oc_patch.py <target_int_mhz> <label_mhz_string> <outdir> [src_xclbin]

#147: the achieved DATA_CLK is decided by v++'s AUTO-FREQ-SCALING from the WORST
slack in path group clk_kernel_00 -- and in all six arms built so far that worst
slack sits on an hbm_aclk -> clk_kernel_00 crossing constrained by

    set_max_delay 2.222 -datapath_only

whose requirement does NOT depend on the kernel clock period. The genuinely
period-dependent limit is the INTRA-kernel WNS (m16wd: 1.430 ns -> 116.69 MHz).

The kernel clock MMCM is DRP-reconfigurable at xclbin download time and XRT
takes its target from CLOCK_FREQ_TOPOLOGY, so the clock can be raised without
rebuilding. This rewrites, in one xclbin:

    CLOCK_FREQ_TOPOLOGY  DATA_CLK m_freq_Mhz   <- what XRT programs
    EMBEDDED_METADATA    <clock port="DATA_CLK" frequency="...MHz">
                                                <- what harness.cpp prints
    SYSTEM_METADATA      "achieved_frequency"   <- bookkeeping only

Every substitution is an exact-match-or-abort, so a format change cannot be
silently patched into something plausible but wrong.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

XCLBINUTIL = "/opt/xilinx/xrt_2024.2/bin/xclbinutil"
# The default is the design this patch was developed against (m16wd -> oc116).
# It is a DEFAULT, not a constant: the lever applies to any build, and the
# Bambu-arithmetic design has shorter intra-kernel paths than the fp_mac one,
# so its period-dependent WNS -- the figure that actually decides the clock --
# is a different number and has to be read from its own timing report.
SRC_DEFAULT = "/home/dguarnizo/workspace/deploy/systolic_m16wd/xo/panda.xclbin"


def main():
    f_int, f_lbl, out = sys.argv[1], sys.argv[2], sys.argv[3]
    SRC = sys.argv[4] if len(sys.argv) > 4 else SRC_DEFAULT
    if not os.path.exists(SRC):
        raise SystemExit(f"oc_patch: source xclbin not found: {SRC}")
    print(f"oc_patch: source {SRC}")
    work = tempfile.mkdtemp(prefix="ocpatch.", dir="/scratch/dguarnizo")
    try:
        cft = os.path.join(work, "cft.json")
        emb = os.path.join(work, "emb.xml")
        sysm = os.path.join(work, "sys.json")

        subprocess.run([XCLBINUTIL,
                        "--dump-section", "CLOCK_FREQ_TOPOLOGY:JSON:" + cft,
                        "--dump-section", "EMBEDDED_METADATA:RAW:" + emb,
                        "--dump-section", "SYSTEM_METADATA:RAW:" + sysm,
                        "--input", SRC, "--force"],
                       check=True, stdout=subprocess.DEVNULL)

        # 1. CLOCK_FREQ_TOPOLOGY -- the DATA_CLK entry only.
        with open(cft) as fh:
            d = json.load(fh)
        ent = [c for c in d["clock_freq_topology"]["m_clock_freq"]
               if c["m_name"] == "DATA_CLK"]
        if len(ent) != 1:
            sys.exit("expected exactly one DATA_CLK entry, got %r" % ent)
        old = ent[0]["m_freq_Mhz"]
        ent[0]["m_freq_Mhz"] = str(f_int)
        with open(cft, "w") as fh:
            json.dump(d, fh, indent=4)
        print("  CLOCK_FREQ_TOPOLOGY DATA_CLK %s -> %s" % (old, f_int))

        # 2. EMBEDDED_METADATA -- the string harness.cpp searches for. Its
        #    current value is also what identifies the right SYSTEM_METADATA
        #    entry below, so capture it before substituting.
        blob = open(emb, "rb").read()
        pat = re.compile(rb'(<clock port="DATA_CLK" frequency=")([0-9.]+)(MHz")')
        m = pat.search(blob)
        if not m:
            sys.exit("DATA_CLK clock tag not found in EMBEDDED_METADATA")
        cur_lbl = m.group(2).decode()
        open(emb, "wb").write(
            pat.sub(lambda mm: mm.group(1) + f_lbl.encode() + mm.group(3),
                    blob, count=1))
        print("  EMBEDDED_METADATA   DATA_CLK %sMHz -> %sMHz" % (cur_lbl, f_lbl))

        # 3. SYSTEM_METADATA -- bookkeeping. Several clock entries carry an
        #    achieved_frequency (CPU and PL 0..2), so match on the VALUE rather
        #    than on position. The value to look for is whatever EMBEDDED_METADATA
        #    just reported, NOT a constant: this was hardcoded to 108.8, which is
        #    m16wd's figure, and every other build auto-scales somewhere else
        #    (the Bambu-arithmetic build lands at 106.3). Hardcoding it made the
        #    patcher abort on any design but the one it was written for -- the
        #    exact-match-or-abort rule working, but far too narrowly.
        blob = open(sysm, "rb").read()
        #    SYSTEM_METADATA may store the value as an INT (300) where
        #    EMBEDDED_METADATA wrote a FLOAT (300.0) -- measured on the writer-tree
        #    build, whose DATA_CLK starts at the platform default 300. Match the
        #    numeric value in either form. The "exactly one" guard below is what
        #    keeps this safe: it still aborts rather than patch an ambiguous file.
        num = cur_lbl[:-2] if cur_lbl.endswith(".0") else cur_lbl
        pat = re.compile(rb'("achieved_frequency":\s*)('
                         + re.escape(num.encode()) + rb'(?:\.0+)?)\b')
        hits = pat.findall(blob)
        if len(hits) != 1:
            sys.exit("expected exactly one achieved_frequency of %s in "
                     "SYSTEM_METADATA, found %d" % (cur_lbl, len(hits)))
        open(sysm, "wb").write(
            pat.sub(lambda mm: mm.group(1) + f_lbl.encode(), blob, count=1))
        print("  SYSTEM_METADATA     achieved_frequency %s -> %s"
              % (cur_lbl, f_lbl))

        os.makedirs(out, exist_ok=True)
        dst = os.path.join(out, "panda.xclbin")
        subprocess.run([XCLBINUTIL, "--input", SRC,
                        "--replace-section", "CLOCK_FREQ_TOPOLOGY:JSON:" + cft,
                        "--replace-section", "EMBEDDED_METADATA:RAW:" + emb,
                        "--replace-section", "SYSTEM_METADATA:RAW:" + sysm,
                        "--output", dst, "--force"],
                       check=True, stdout=subprocess.DEVNULL)
        print("  wrote %s (%d B)" % (dst, os.path.getsize(dst)))
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
