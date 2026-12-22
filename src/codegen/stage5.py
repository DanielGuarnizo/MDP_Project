"""Stage 5: a built xclbin -> a verified, timed run on the real card.

    python -m codegen.stage5 --deploy DIR --host hacc-u55c-01 --runs 5

Fully self-contained and parametric: buffer names, sizes and directions come
from the deploy's own `accel_config.json`, the board's XRT path and the card's
BDF are DISCOVERED, and the golden is produced by running the deploy's own C
natively. Nothing about any workload is written into this file.

WHY THE GOLDEN COMES FROM THE C
  Re-deriving each workload's semantics here would be a second implementation
  to keep in sync, and the one that silently drifts is the reference. The C is
  what Bambu compiled, and stage 2 already checks it against an independent CPU
  reference, so running it natively on the same bytes the board gets is both
  parametric and already-validated. A board mismatch then means hardware or
  plumbing -- never arithmetic.

WHY THE DATA IS QUANTISED
  Every input is filled from `0.125 * (1 + rand() % 8)`: values on a 2^-3 grid
  in [0.125, 1]. Products are then multiples of 2^-6 and at most 1, so a sum of
  D of them is a multiple of 2^-6 bounded by D, which float32 holds EXACTLY for
  D < 2^18 = 262,144 -- any realistic reduction depth. So a byte comparison
  tests addressing, lane decode and weight layout rather than floating-point
  associativity, and `cmp` returning 0 is meaningful rather than lucky.
  It also means NO per-buffer role guessing: one grid is correct for all of
  them, which is what keeps this workload-agnostic.

BOARD HYGIENE, each item learned the hard way
  - `ssh-add -l` FIRST. An empty forwarded agent is indistinguishable from a
    lapsed booking and has cost a whole booked night.
  - DISCOVER the BDF. Never hardcode it.
  - DISCOVER XRT. It is at /opt/xilinx/xrt on the board hosts and
    /opt/xilinx/xrt_<ver> on the build host.
  - A card reset is NOT the default. `xbutil reset --force` can drop the card
    off PCIe, recoverable only by a host reboot, which costs the whole window.
    The xclbin download reconfigures the fabric anyway. Pass --reset for a
    multi-run sweep, where stale state has produced results running backwards.
  - `[perf] Kernel cycles` from the host is wall-clock x clock, NOT a hardware
    counter. Reported as such, never as a cycle count.

Exit codes: 0 = all runs byte-identical, 2 = a mismatch or a refusal, 1 = error.
"""
from __future__ import annotations

import json
import pathlib
import re
import shlex
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

GRID_C = "0.125f * (float)(1 + rand() % 8)"
XRT_CANDIDATES = ("/opt/xilinx/xrt", "/opt/xilinx/xrt_2024.2",
                  "/opt/xilinx/xrt_2023.2", "/tools/Xilinx/xrt")

# The U55C shell's static clk_kernel_00 request (the routed report's Clock Summary: 3.333 ns,
# 300.000 MHz). A row-split build's xo/panda.xclbin declares it (CLOCK_FREQ_TOPOLOGY DATA_CLK 300,
# read with xclbinutil on dRP2/rso, Phase C review); no design of this project has routed anywhere
# near it, so an xclbin that declares it computes garbage and is never run.
PLATFORM_DEFAULT_MHZ = 300.0


class Refusal(Exception):
    def __init__(self, code: str, msg: str):
        super().__init__(msg)
        self.code, self.msg = code, msg


def _xclbinutil() -> str | None:
    import os
    for x in [os.environ.get("XCLBINUTIL")] + [f"{c}/bin/xclbinutil" for c in XRT_CANDIDATES]:
        if x and pathlib.Path(x).exists():
            return x
    return None


def declared_kernel_mhz(xclbin: pathlib.Path) -> float | None:
    """The DATA_CLK of the xclbin's CLOCK_FREQ_TOPOLOGY: the clock XRT programs the kernel MMCM to
    at load, and exactly the entry scripts/oc_patch.py (patch_clock.sh) rewrites. None if it
    cannot be read."""
    import tempfile
    xu = _xclbinutil()
    if xu is None:
        return None
    with tempfile.TemporaryDirectory() as td:
        out = pathlib.Path(td) / "cft.json"
        r = subprocess.run([xu, "--dump-section", f"CLOCK_FREQ_TOPOLOGY:JSON:{out}",
                            "--input", str(xclbin), "--force"], capture_output=True, text=True)
        if r.returncode != 0 or not out.exists():
            return None
        ent = [c for c in json.loads(out.read_text())["clock_freq_topology"]["m_clock_freq"]
               if c.get("m_name") == "DATA_CLK"]
        return float(ent[0]["m_freq_Mhz"]) if len(ent) == 1 else None


def choose_xclbin(deploy: pathlib.Path, explicit: str | None, any_clock: bool = False,
                  read=declared_kernel_mhz) -> tuple:
    """(xclbin, record): the xclbin FactorFlow's clock implies, or a Refusal.

    FactorFlow chooses the kernel clock; mk_deploy.sh writes it to <deploy>/kernel_clock.json and
    the build ends with patch_clock.sh writing <deploy>/patch<MHz>/panda.xclbin (refused above the
    routed fmax). The default is THAT file, never xo/panda.xclbin, which declares the platform's
    300 MHz (Phase C review, major 2). Whatever is chosen, its declared DATA_CLK is read back:
    300 MHz is refused always, and a clock other than FactorFlow's unless --any-patched-clock.
    A deploy without kernel_clock.json (the structural baseline) keeps xo/panda.xclbin.
    """
    kc_path = deploy / "kernel_clock.json"
    kc = json.loads(kc_path.read_text()) if kc_path.exists() else {}
    ff = kc.get("kernel_mhz")
    rec = {"kernel_clock_json": str(kc_path) if kc else None, "factorflow_mhz": ff}
    if explicit:
        x, how = pathlib.Path(explicit), "--xclbin"
    elif ff is not None:
        x, how = deploy / f"patch{int(float(ff))}" / "panda.xclbin", "kernel_clock.json -> patch<MHz>"
        if not x.exists():
            raise Refusal("S5.C13-no-clock-patch",
                          f"FactorFlow chose {ff} MHz ({kc_path}) but {x} does not exist. Run "
                          f"`bash src/design_flow/rowsplit/patch_clock.sh {deploy}` (it refuses above the "
                          f"routed fmax); xo/panda.xclbin declares the platform default and is never run")
        pk = (kc.get("patched") or {}).get("xclbin")
        if pk and pathlib.Path(pk).resolve() != x.resolve():
            raise Refusal("S5.C13-no-clock-patch",
                          f"kernel_clock.json records the patch at {pk}, not {x}: the deploy was edited "
                          f"after patch_clock.sh ran")
    else:
        x, how = deploy / "xo" / "panda.xclbin", "default (no kernel_clock.json)"
    if not x.exists():
        raise Refusal("S5.C2-no-xclbin", f"{x} does not exist -- run stage 4 first")
    mhz = read(x)
    rec.update(xclbin=str(x), chosen_by=how, declared_mhz=mhz)
    if mhz is None:
        raise Refusal("S5.C14-clock-unreadable",
                      f"cannot read the DATA_CLK of {x} (xclbinutil: {_xclbinutil()}); a run at an "
                      f"unknown clock is not run")
    if mhz >= PLATFORM_DEFAULT_MHZ:
        raise Refusal("S5.C15-platform-default-clock",
                      f"{x} declares {mhz:g} MHz, the platform default: it is the unpatched build "
                      f"and its output cannot be correct. Run the patch<MHz>/panda.xclbin "
                      f"patch_clock.sh writes at FactorFlow's clock")
    if ff is not None and abs(mhz - float(ff)) > 1e-6 and not any_clock:
        raise Refusal("S5.C16-clock-not-factorflows",
                      f"{x} declares {mhz:g} MHz but FactorFlow chose {ff} MHz ({kc_path}); pass "
                      f"--any-patched-clock to run another patched clock on purpose")
    return x, rec


def sh(cmd: str, timeout: int = 300, cwd: pathlib.Path | None = None):
    return subprocess.run(["bash", "-lc", cmd], capture_output=True, text=True,
                          timeout=timeout, cwd=str(cwd) if cwd else None)


def refuse(code: str, msg: str, out: pathlib.Path | None = None) -> int:
    print(f"\n  REFUSED {code}: {msg}")
    if out:
        (out / "stage5_failure.json").write_text(
            json.dumps({"stage": 5, "code": code, "message": msg}, indent=2))
    return 2


class Board:
    """A board host reached either through an ssh ControlMaster or directly."""

    def __init__(self, host: str, socket: str | None):
        self.host, self.socket = host, socket
        self.prefix = (f"ssh -S {shlex.quote(socket)} {shlex.quote(host)}"
                       if socket else f"ssh -o BatchMode=yes {shlex.quote(host)}")

    def run(self, remote: str, timeout: int = 600):
        return sh(f"{self.prefix} {shlex.quote(remote)}", timeout=timeout)

    def alive(self) -> tuple:
        if self.socket:
            c = sh(f"ssh -S {shlex.quote(self.socket)} -O check "
                   f"{shlex.quote(self.host)}")
            if "Master running" not in (c.stdout + c.stderr):
                return False, (c.stdout + c.stderr).strip()[:200]
        r = self.run("hostname", timeout=60)
        return r.returncode == 0, (r.stdout or r.stderr).strip()[:200]

    def find_xrt(self) -> str | None:
        r = self.run("for d in " + " ".join(XRT_CANDIDATES) +
                     "; do [ -x $d/bin/xbutil ] && echo $d && break; done")
        return (r.stdout or "").strip() or None

    def find_bdf(self, xrt: str) -> dict:
        """Discover the card. Never hardcode a BDF."""
        r = self.run(f"source {xrt}/setup.sh >/dev/null 2>&1; "
                     f"xbutil examine 2>/dev/null | "
                     f"sed -n '/Device(s) Present/,/^$/p'")
        txt = r.stdout or ""
        m = re.search(r"\[([0-9a-fA-F:.]+)\]\s*\|\s*(\S+)\s*\|.*\|\s*(\w+)\s*\|\s*$",
                      txt, re.M)
        if not m:
            m2 = re.search(r"\[([0-9a-fA-F:.]+)\]", txt)
            return {"bdf": m2.group(1) if m2 else None, "raw": txt[-600:]}
        return {"bdf": m.group(1), "shell": m.group(2), "ready": m.group(3),
                "raw": txt[-600:]}


def load_cfg(deploy: pathlib.Path) -> dict:
    cfg = json.loads((deploy / "accel_config.json").read_text())
    bufs = cfg.get("buffers", [])
    for b in bufs:
        b["n_float"] = b["size_bytes"] // 4
    return {"kernel": cfg.get("kernel_name", "panda"), "buffers": bufs}


def find_c_source(deploy: pathlib.Path, explicit: str | None) -> pathlib.Path | None:
    if explicit:
        return pathlib.Path(explicit)
    s4 = deploy / "stage4.json"
    if s4.exists():
        try:
            st2 = pathlib.Path(json.loads(s4.read_text()).get("stage2", ""))
            cs = sorted(st2.glob("*.c"))
            # the kernel C, not a testbench
            for c in cs:
                if "tb" not in c.name:
                    return c
        except Exception:
            pass
    for pat in ("conv.c", "*.c"):
        c = sorted(deploy.glob(pat)) + sorted((deploy / "src").glob(pat))
        if c:
            return c[0]
    return None


def gen_driver(cfg: dict, seed: int) -> str:
    """A C driver that fills the inputs, calls the kernel, dumps everything.

    Generated from accel_config.json, so argument order and every size follow
    the deploy rather than an assumption made here. The kernel is called with
    the buffers in config order, which is the order the generator emitted the
    top-level parameters in.
    """
    bufs = cfg["buffers"]
    args = ", ".join(f"float *{b['name']}" for b in bufs)
    decls, fills, dumps = [], [], []
    for b in bufs:
        n, nm = b["n_float"], b["name"]
        decls.append(f"  float *{nm} = calloc({n}, 4);")
        if b["direction"] in ("input", "inout"):
            fills.append(f"  for (int i = 0; i < {n}; i++) {nm}[i] = {GRID_C};")
            dumps.append(f'  dump(dir, "{nm}.bin", {nm}, {n});')
        if b["direction"] in ("output", "inout"):
            dumps.append(f'  dump(dir, "golden_{nm}.bin", {nm}, {n});')
    call = ", ".join(b["name"] for b in bufs)
    return f"""/* GENERATED by codegen/stage5.py -- do not edit.
   Fills every input on the 0.125 grid, runs the deploy's own kernel natively,
   and dumps the inputs plus the golden outputs as the .bin files the HACC
   harness reads. Grid rationale is in stage5.py's docstring. */
#include <stdio.h>
#include <stdlib.h>
void top_level({args});

static void dump(const char *d, const char *n, const void *p, int nf) {{
  char path[2048]; snprintf(path, sizeof path, "%s/%s", d, n);
  FILE *f = fopen(path, "wb");
  if (!f) {{ perror(path); exit(1); }}
  if (fwrite(p, 4, nf, f) != (size_t)nf) {{ perror("fwrite"); exit(1); }}
  fclose(f); printf("  wrote %8d B  %s\\n", nf * 4, n);
}}

int main(int argc, char **argv) {{
  const char *dir = argc > 1 ? argv[1] : ".";
{chr(10).join(decls)}
  srand({seed});
{chr(10).join(fills)}
  top_level({call});
{chr(10).join(dumps)}
  return 0;
}}
"""


def main(argv: list | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(
        description="Stage 5: run a built xclbin on the card and verify it")
    ap.add_argument("--deploy", required=True)
    ap.add_argument("--host", required=True, help="board host, e.g. hacc-u55c-01")
    ap.add_argument("--socket", default=None,
                    help="an ssh ControlMaster socket, if one is already up")
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--c-source", default=None,
                    help="kernel C for the golden (default: from stage4.json)")
    ap.add_argument("--reset", action="store_true",
                    help="reset the card before each run. NOT the default: it "
                         "can drop the card off PCIe, which costs the window")
    ap.add_argument("--regen", action="store_true",
                    help="regenerate input data even if it is already there")
    ap.add_argument("--xclbin", default=None,
                    help="default: <deploy>/patch<MHz>/panda.xclbin at FactorFlow's clock "
                         "(kernel_clock.json); xo/panda.xclbin only for deploys without one")
    ap.add_argument("--any-patched-clock", action="store_true",
                    help="run an --xclbin whose declared clock is not FactorFlow's "
                         "(the platform default is refused regardless)")
    a = ap.parse_args(argv)

    deploy = pathlib.Path(a.deploy)
    if not (deploy / "accel_config.json").exists():
        return refuse("S5.C1-no-config", f"no accel_config.json in {deploy}")
    try:
        xclbin, xrec = choose_xclbin(deploy, a.xclbin, a.any_patched_clock)
    except Refusal as e:
        return refuse(e.code, e.msg, deploy)
    print(f"  xclbin: {xclbin} (declares {xrec['declared_mhz']:g} MHz; {xrec['chosen_by']}"
          + (f"; FactorFlow's clock {xrec['factorflow_mhz']} MHz" if xrec["factorflow_mhz"] is not None else "")
          + ")")
    host_bin = deploy / "build" / "host" / "bambu_application"
    if not host_bin.exists():
        return refuse("S5.C3-no-host", f"{host_bin} does not exist -- run stage 4 first")

    cfg = load_cfg(deploy)
    prov: dict = {"stage": 5, "deploy": str(deploy), "host": a.host, "xclbin": xrec,
                  "runs_requested": a.runs, "seed": a.seed,
                  "buffers": cfg["buffers"]}
    print(f"stage5: {deploy}")
    print(f"  kernel `{cfg['kernel']}`, {len(cfg['buffers'])} buffers: "
          + ", ".join(f"{b['name']}({b['size_bytes']}B,{b['direction']})"
                      for b in cfg["buffers"]))

    # ---- 1. ssh hygiene. The agent check comes first, deliberately.
    ag = sh("ssh-add -l")
    n_keys = len([l for l in (ag.stdout or "").splitlines() if l.strip()])
    print(f"  ssh-add -l: {n_keys} key(s)"
          + ("" if n_keys or a.socket else
             "  <-- EMPTY AGENT. Without a ControlMaster socket this will look "
             "exactly like a lapsed booking."))
    board = Board(a.host, a.socket)
    ok, who = board.alive()
    if not ok:
        return refuse("S5.C4-unreachable",
                      f"cannot reach {a.host}: {who}. Check the booking window "
                      f"and the socket; an empty agent looks identical to a "
                      f"lapsed booking.", deploy)
    print(f"  board: {who}")

    # ---- 2. discover XRT and the card
    xrt = board.find_xrt()
    if not xrt:
        return refuse("S5.C5-no-xrt",
                      f"no xbutil under any of {XRT_CANDIDATES} on {a.host}",
                      deploy)
    card = board.find_bdf(xrt)
    print(f"  XRT: {xrt}   card: {card.get('bdf')} "
          f"{card.get('shell','')} ready={card.get('ready','?')}")
    if not card.get("bdf"):
        return refuse("S5.C6-no-card", f"no device found on {a.host}", deploy)
    prov["xrt"], prov["card"] = xrt, card

    # ---- 3. data + golden, from the deploy's own C
    in_dir = deploy / "input_data"
    need = a.regen or not all(
        (in_dir / f"{b['name']}.bin").exists()
        for b in cfg["buffers"] if b["direction"] in ("input", "inout"))
    if need:
        csrc = find_c_source(deploy, a.c_source)
        if not csrc or not csrc.exists():
            return refuse("S5.C7-no-c-source",
                          "cannot find the kernel C to derive the golden from; "
                          "pass --c-source", deploy)
        in_dir.mkdir(exist_ok=True)
        gen = deploy / "stage5_gendata.c"
        gen.write_text(gen_driver(cfg, a.seed))
        print(f"  golden from {csrc.name} (run natively on the same bytes)")
        b = sh(f"gcc -O2 -o {deploy}/stage5_gendata {gen} {csrc} -lm")
        if b.returncode != 0:
            return refuse("S5.C8-golden-build",
                          (b.stderr or b.stdout)[-1500:], deploy)
        r = sh(f"{deploy}/stage5_gendata {in_dir}")
        if r.returncode != 0:
            return refuse("S5.C9-golden-run", (r.stderr or r.stdout)[-1500:],
                          deploy)
        print("".join("  " + l + "\n" for l in r.stdout.strip().splitlines()))
        prov["golden"] = {"c_source": str(csrc), "seed": a.seed}
    else:
        print(f"  reusing existing input_data/ (pass --regen to rebuild)")

    goldens = {b["name"]: in_dir / f"golden_{b['name']}.bin"
               for b in cfg["buffers"] if b["direction"] in ("output", "inout")}
    missing = [n for n, p in goldens.items() if not p.exists()]
    if missing:
        return refuse("S5.C10-no-golden", f"no golden for {missing}", deploy)

    # ---- 4. runs
    out_dir = deploy / "output_data"
    reset = (f"source {xrt}/setup.sh >/dev/null 2>&1; "
             f"xbutil reset --force -d {card['bdf']} >/dev/null 2>&1; ") \
        if a.reset else ""
    cmps = " && ".join(f"cmp -s output_data/{n}.bin input_data/golden_{n}.bin"
                       for n in goldens)
    remote = (
        f"source {xrt}/setup.sh >/dev/null 2>&1; cd {deploy}; "
        f"mkdir -p output_data; "
        f"for i in $(seq 1 {a.runs}); do "
        f"  rm -f output_data/*.bin; {reset}"
        f"  OUT=$(./build/host/bambu_application {xclbin} accel_config.json "
        f"input_data output_data 2>&1); "
        f"  RC=$?; "
        f"  K=$(echo \"$OUT\" | grep 'Kernel execution' | sed 's/.*: *//'); "
        f"  F=$(echo \"$OUT\" | grep 'DATA_CLK achieved' | sed 's/.*: *//'); "
        f"  if {cmps}; then V=IDENTICAL; else V=MISMATCH; fi; "
        f"  echo \"RUN|$i|$V|$K|$F|$RC\"; "
        f"done")
    print(f"  running {a.runs}x on {card['bdf']}"
          + ("  (card reset before each)" if a.reset else "") + " ...")
    r = board.run(remote, timeout=max(900, 300 * a.runs))

    runs = []
    for line in (r.stdout or "").splitlines():
        if not line.startswith("RUN|"):
            continue
        _, i, v, k, f, rc = (line.split("|") + [""] * 6)[:6]
        km = re.search(r"([\d.]+)", k or "")
        fm = re.search(r"([\d.]+)", f or "")
        runs.append({"run": int(i), "verdict": v,
                     "kernel_ms": float(km.group(1)) if km else None,
                     "clock_mhz": float(fm.group(1)) if fm else None,
                     "host_rc": rc.strip()})
    if not runs:
        return refuse("S5.C11-no-runs",
                      f"the host produced no parsable output:\n"
                      f"{(r.stdout or '')[-1200:]}\n{(r.stderr or '')[-600:]}",
                      deploy)

    ident = [x for x in runs if x["verdict"] == "IDENTICAL"]
    times = [x["kernel_ms"] for x in runs if x["kernel_ms"]]
    clocks = sorted({x["clock_mhz"] for x in runs if x["clock_mhz"]})
    prov["runs"] = runs
    print()
    for x in runs:
        print(f"    run {x['run']}: {x['verdict']:10s} "
              f"kernel={x['kernel_ms']} ms  clk={x['clock_mhz']} MHz")

    # ---- 5. report
    print(f"\n  correctness: {len(ident)}/{len(runs)} byte-identical "
          f"({', '.join(goldens)})")
    if times:
        mean = sum(times) / len(times)
        prov["timing"] = {"mean_ms": mean, "min_ms": min(times),
                          "max_ms": max(times), "n": len(times)}
        print(f"  kernel time : {mean:.3f} ms mean "
              f"({min(times):.3f}-{max(times):.3f}, n={len(times)})")
        print(f"  clock       : {', '.join(f'{c} MHz' for c in clocks)}  "
              f"(host-reported; `Kernel cycles` is wall-clock x clock, "
              f"NOT a hardware counter)")
    off = [c for c in clocks if abs(c - xrec["declared_mhz"]) > 2.5]
    if off:     # XRT quantises to 5 MHz (#148): more than half a step away is not the declared clock
        prov["clock_mismatch"] = {"declared_mhz": xrec["declared_mhz"], "host_reported_mhz": off}
        print(f"  WARNING: the host reports {off} MHz, the xclbin declares "
              f"{xrec['declared_mhz']:g}: the card did not run at the clock that was patched")
    (deploy / "stage5.json").write_text(json.dumps(prov, indent=2, default=str))
    print(f"  written: {deploy / 'stage5.json'}")

    if len(ident) != len(runs):
        return refuse("S5.C12-mismatch",
                      f"{len(runs) - len(ident)} of {len(runs)} runs did not "
                      f"match the golden", deploy)
    print(f"\n  PASS: {len(runs)}/{len(runs)} runs byte-identical to golden")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
