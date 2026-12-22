"""The Bambu release stage 2 targets, in ONE place (the list of gaps G36).

THE FLOW'S RELEASE IS BAMBU 2024.10 (user decision 2026-11-18, "stick with what works"). On the
card the same 128-channel design (s2n1: 4 groups x 8 columns, W16, stream_last, one-hot, vendor
splice, 100 MHz) ran 3.1672 ms built with 2024.10 and 8.6280 ms built with 2026.11, 5/5
byte-identical each, one host binary, 2026-11-18 (F256, /scratch/dguarnizo/cert_s2b_1118_0955):
Bambu 2026.11 does not pipeline the grp's position loop ("maxII=7 Loop pipelining not possible
for loop (BB7)" in every 2026.11 grp log: 7 cycles per 2 positions against 2024.10's (W+3)/W a
position, F257). 2026.11 stays in RELEASES, reachable with BAMBU_RELEASE=2026.11 (or a spec /
choice that names it), so its records keep re-running exactly.

Every generator's module test (`run.sh`), stage 2's recorded flags (`stage2.json` "bambu"),
`stage3_hls.sh` and `run_fixture.sh` take the release and the device from here. A stage-2
record is re-run with the release IT names (`record_release`), so a 2026.11 record still runs on
2026.11 after the default moved; BAMBU_RELEASE overrides both (the flags' device is renamed).

What differs between the two releases' output, and where the tooling handles it (each found
by running it, 2026-11-13):
  * device: 2024.10 `xcu55c-2Lfsvh2892-VVD`; 2026.11 `xcu55c-2Lfsvh2892` (it rejects -VVD)
  * loops: 2026.11 pipelines them automatically and `#pragma HLS pipeline` inside a loop is an
    error (no generator here emits it)
  * 2026.11 gives every top an extra `idle_port` output (gen_wrapper.py leaves it unconnected)
  * 2026.11 writes library cells to a separate `panda_libtech.v` per module (2024.10 inlines
    them; assemble_rowsplit.sh includes the union once, only where the files exist)
  * fp units: 2024.10 `__float_{add,mul}e8m23b_127nih` are LATENCY 0, 2026.11
    `p_float_...` are latency 1 (splice_vendor.py reads each unit's RTL and splices fp_add_l0 /
    fp_mul_l0, or fp_add_l1_ce / fp_mul_l1, refusing anything else)
  * controllers: 2024.10 names the state register `_present_state`, 2026.11 `present_state`
    (onehot_case.py rewrites either; mk_deploy.sh applies it)
  * the dataflow FIFO: 2024.10's zeroes dout when empty (fifo_nozero.py patches it where the
    line is present), 2026.11's has no such mux
The generated C is the same for both: the 64-channel 8x8 regression R1 is bit-exact on both,
57,934 Verilator cycles on 2024.10 (/scratch/dguarnizo/ffsim64/r17s/s2) and 57,983 on 2026.11
(/scratch/dguarnizo/b2611/r17s).

    python bambu_target.py env   <stage2.json>          -> RELEASE SETTINGS DEVICE of the record
    python bambu_target.py flags <stage2.json> <module> -> that module's Bambu command line
"""
import json
import os
import pathlib
import sys

_HERE = pathlib.Path(__file__).resolve().parent
CLOCK_NS = "8.0"           # every shipped module of this family (rsp80, rsl, rsn, rso, s2n1)

# release -> how to run it. `settings` is `source`d before bambu (it puts bin/ on PATH).
RELEASES = {
    "2024.10": {
        # the vendored clang16 build, "PandA 2024.10 - Revision dceee80..." (bambu --version);
        # every design that ran on the card (rsp80, rsn, rsl, rso, s2n1) was built with it
        "settings": str(_HERE / "bambu_2410_env.sh"),
        "bin": "/home/dguarnizo/workspace/panda-install-clang16/bin",
        "device": "xcu55c-2Lfsvh2892-VVD",
        "card": ("s2n1 (128-ch) 3.1672 ms at 100 MHz, 5/5 byte-identical, ties AutoSA 3.1780 "
                 "(2026-11-18, F256); rso, rsn, rsl, rsp80 (64-ch) earlier (F231-F244)"),
    },
    "2026.11": {
        "settings": "/scratch/dguarnizo/bambu-2026.11/squashfs-root/usr/settings.sh",
        "device": "xcu55c-2Lfsvh2892",
        "card": ("s2n1_b2611 (128-ch) CORRECT but 8.6280 ms at 100 MHz = 2.72x slower than the "
                 "same design on 2024.10 (2026-11-18, F256): the grp position loop is not "
                 "pipelined (F257); routed 620,335 LUT (+28.6%); the 1,024-MAC g8c8_b2611 "
                 "FAILED placement (F255). NOT offered by FactorFlow's space."),
    },
}
FLOW_RELEASE = "2024.10"
RELEASE = os.environ.get("BAMBU_RELEASE", FLOW_RELEASE)
if RELEASE not in RELEASES:
    sys.exit(f"bambu_target: BAMBU_RELEASE={RELEASE!r} is not one of {sorted(RELEASES)}")


def settings(release: str = None) -> str:
    """The file to `source` before running `release` (BAMBU_SETTINGS overrides the default's)."""
    release = release or RELEASE
    if release == RELEASE and os.environ.get("BAMBU_SETTINGS"):
        return os.environ["BAMBU_SETTINGS"]
    return RELEASES[release]["settings"]


def device(release: str = None) -> str:
    return RELEASES[release or RELEASE]["device"]


def flags(release: str = None) -> str:
    """The common part of every module's command line (stage 3 runs it in the module's dir)."""
    return ("bambu conv.c --top-fname=top_level --generate-interface=INFER --compiler=I386_CLANG16 "
            f"--clock-period={CLOCK_NS} --device-name={device(release)} -O3 --range-analysis-mode=skip "
            "--disable-function-proxy")


SETTINGS = settings()
DEVICE = device()
FLAGS = flags()


def release_of_device(dev: str) -> str:
    for r, v in RELEASES.items():
        if v["device"] == dev:
            return r
    raise ValueError(f"device {dev!r} names no known Bambu release")


def record_release(rec: dict) -> str:
    """The release a stage-2 record was generated for: BAMBU_RELEASE if set, else the record's
    "bambu_release", else (a record older than that field) the one its flags' device names."""
    if os.environ.get("BAMBU_RELEASE"):
        return RELEASE
    if rec.get("bambu_release"):
        return rec["bambu_release"]
    any_flags = next(iter(rec["bambu"].values()))
    dev = next(t.split("=", 1)[1] for t in any_flags.split() if t.startswith("--device-name="))
    return release_of_device(dev)


def record_flags(rec: dict, module: str) -> str:
    """The module's recorded command line, with the device of the release it is run with."""
    f, r = rec["bambu"][module], record_release(rec)
    for v in RELEASES.values():
        f = f.replace(f"--device-name={v['device']} ", f"--device-name={device(r)} ")
    return f


def run_sh(d, body: str, jobs: int = 4) -> str:
    """A module test script: Bambu with its testbench, simulated in Verilator."""
    return (f"#!/bin/bash\nsource {SETTINGS}\nexport VERILATOR_BUILD_JOBS={jobs}\n"
            f"cd {pathlib.Path(d).resolve()}\n"
            + body + 'echo "SIM_EXIT=$?" >> df.log\n')


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] in ("env", "flags"):
        rec = json.loads(pathlib.Path(sys.argv[2]).read_text())
        r = record_release(rec)
        if sys.argv[1] == "env":
            print(r, settings(r), device(r))
        else:
            print(record_flags(rec, sys.argv[3]))
    else:
        sys.exit(__doc__.split("\n\n")[-1])
