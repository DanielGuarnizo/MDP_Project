#!/usr/bin/env python3
"""oc_analyse.py <one_arm3 log> ...

Paired statistics for the #147 clock-patch series. Only same-card paired
measurements count (the two U55Cs read 2.08% apart), so this reports per-arm
spread AND the paired deltas cycle by cycle, plus whether the samples overlap --
the test that killed the m16wd wall-clock claim in #144.
"""
import re
import statistics as st
import sys

CYCLE = re.compile(r'^#{3,}\s*cycle\s+(\d+)\s+(\S+)')
WALL = re.compile(r'Kernel execution\s*:\s*([0-9.]+)\s*ms')
CLK = re.compile(r'DATA_CLK achieved\s*:\s*([0-9.]+)\s*MHz')
DEVCLK = re.compile(r'\[dev\]\s+DATA_CLK \(Data\)\s*:\s*([0-9.]+)\s*MHz')
RUN = re.compile(r'\[cnt\] run\s+(\d+)')
HOSTCYC = re.compile(r'Kernel cycles\s*:\s*(\d+)')
BITEX = re.compile(r'BITEXACT: 0 differing bytes over (\d+) B')
BITNO = re.compile(r'BITEXACT: NO')


def main():
    runs = []          # (cycle, arm, dict)
    cyc, arm, cur = None, None, None
    for path in sys.argv[1:]:
        for line in open(path, errors="replace"):
            m = CYCLE.match(line.strip())
            if m:
                if cur is not None:
                    runs.append((cyc, arm, cur))
                cyc, arm, cur = int(m.group(1)), m.group(2), {}
                continue
            if cur is None:
                continue
            for key, pat, cast in (("wall", WALL, float), ("clk", CLK, float),
                                   ("devclk", DEVCLK, float), ("run", RUN, int),
                                   ("hostcyc", HOSTCYC, int),
                                   ("bytes", BITEX, int)):
                m = pat.search(line)
                if m:
                    cur[key] = cast(m.group(1))
            if BITNO.search(line):
                cur["bitexact"] = False
            elif BITEX.search(line):
                cur["bitexact"] = True
    if cur is not None:
        runs.append((cyc, arm, cur))

    arms = []
    for _, a, _ in runs:
        if a not in arms:
            arms.append(a)

    print("=== per-run ===")
    for c, a, d in runs:
        print("  cycle %d  %-7s wall %8.3f ms  printed %6.1f  dev %6.1f  "
              "run %s  bitexact %s"
              % (c, a, d.get("wall", float("nan")), d.get("clk", float("nan")),
                 d.get("devclk", float("nan")), d.get("run", "-"),
                 d.get("bitexact", "?")))

    print("\n=== per-arm ===")
    walls = {}
    for a in arms:
        w = [d["wall"] for _, x, d in runs if x == a and "wall" in d]
        walls[a] = w
        if not w:
            continue
        sd = st.stdev(w) if len(w) > 1 else 0.0
        bad = [(c, d) for c, x, d in runs if x == a
               and d.get("bitexact") is not True]
        print("  %-7s n=%d  mean %8.4f ms  sd %7.4f (%.3f%%)  min %.3f  max %.3f"
              "  byte-exact %s"
              % (a, len(w), st.mean(w), sd, 100 * sd / st.mean(w),
                 min(w), max(w), "ALL" if not bad else "FAILED %r" % bad))

    print("\n=== paired deltas (same cycle, same card) ===")
    base = arms[0]
    for a in arms[1:]:
        pairs = []
        for c, x, d in runs:
            if x != a or "wall" not in d:
                continue
            b = [dd for cc, xx, dd in runs
                 if xx == base and cc == c and "wall" in dd]
            if b:
                pairs.append((c, b[0]["wall"], d["wall"]))
        if not pairs:
            continue
        deltas = [100 * (y - x) / x for _, x, y in pairs]
        print("  %s vs %s:" % (a, base))
        for c, x, y in pairs:
            print("    cycle %d  %8.3f -> %8.3f ms  %+7.3f%%"
                  % (c, x, y, 100 * (y - x) / x))
        mean = st.mean(deltas)
        sd = st.stdev(deltas) if len(deltas) > 1 else 0.0
        print("    mean %+.3f%%  sd %.3f  (n=%d)" % (mean, sd, len(deltas)))
        bw, aw = walls[base], walls[a]
        if bw and aw:
            disjoint = max(aw) < min(bw) or min(aw) > max(bw)
            print("    samples %s  (%s [%.3f, %.3f] vs %s [%.3f, %.3f])"
                  % ("DISJOINT" if disjoint else "OVERLAPPING",
                     a, min(aw), max(aw), base, min(bw), max(bw)))

    print("\n=== hardware cycles (clock-independent; must NOT move) ===")
    for a in arms:
        r = [d["run"] for _, x, d in runs if x == a and "run" in d]
        if r:
            print("  %-7s n=%d  mean %.1f  min %d  max %d"
                  % (a, len(r), st.mean(r), min(r), max(r)))
        else:
            print("  %-7s no counters in this series" % a)


if __name__ == "__main__":
    main()
