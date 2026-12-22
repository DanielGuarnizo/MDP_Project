#!/usr/bin/env python3
"""deploy_clock.py <stage2.json> <deploy>/kernel_clock.json -- FactorFlow's kernel clock -> the deploy.

FactorFlow chooses the clock (ff_arch.json clock.kernel_mhz); stage 2 records it in stage2.json
(derived.kernel_mhz; an ff_choice.json run: predicted.clock_mhz). mk_deploy.sh writes it here, and
patch_clock.sh applies it to the built xclbin: Vitis implements at 100 MHz whatever it is asked
(--kernel_frequency is a dead knob, #145/#147), XRT programs the clock the xclbin declares.
Exit 2 (REFUSED) when the record names no clock.
"""
import json
import sys


def kernel_clock(rec: dict) -> tuple:
    mhz = rec.get("derived", {}).get("kernel_mhz")
    if mhz is not None:
        return mhz, "stage2.json derived.kernel_mhz (ff_arch.json clock.kernel_mhz)"
    mhz = (rec.get("predicted") or {}).get("clock_mhz")
    return mhz, "stage2.json predicted.clock_mhz (ff_choice.json)"


def request_ns(mhz):
    """The implementation clock to REQUEST (ns): 1000/kernel_mhz when above 100 MHz, else None (today's
    behaviour: the build is timed against the platform's multicycle target, nothing requested)."""
    return round(1000.0 / mhz, 3) if mhz is not None and mhz > 100 else None


def main(argv) -> int:
    rec = json.load(open(argv[1]))
    mhz, src = kernel_clock(rec)
    if mhz is None:
        print("REFUSED: stage2.json names no kernel clock (FactorFlow's clock.kernel_mhz): nothing to deploy at")
        return 2
    rec_out = {"kernel_mhz": mhz, "source": src, "stage2": argv[1],
               "applied_by": "src/design_flow/rowsplit/patch_clock.sh <deploy> after the build"}
    req = request_ns(mhz)
    if req is not None:   # only above 100 MHz: a 100 MHz deploy's file stays byte-identical
        rec_out["request_ns"] = req
        rec_out["request_applied_by"] = "mk_deploy.sh: set_clock_uncertainty block in pre_impl_relax.tcl"
    json.dump(rec_out, open(argv[2], "w"), indent=1)
    print(f"  kernel clock: {mhz} MHz (FactorFlow) -> {argv[2]}; patch_clock.sh applies it after the build")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
