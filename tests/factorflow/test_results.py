"""The error of FactorFlow's models against every build and card run in tests/results/builds.py, as a table:

    python -m pytest tests/factorflow/test_results.py -s

The bounds are loose on purpose: this test measures. A prediction outside them means that the model lost something it knew,
or that a new build taught us something it doesn't know yet."""
import pytest

from tests.factorflow import common                                  # noqa: F401  (FactorFlow on the import path)
from targets.rowsplit import cost, floorplan
from tests.results.builds import BUILDS, weight_copies_lut

# FactorFlow doesn't model Bambu 2026.11, nor the controllers from before the one-hot rewrite (their LUTs and their clock)
MODELLED = [b for b in BUILDS if b.point["release"] == "2024.10"]
RESOURCES = {"lut": 0.05, "ff": 0.05, "bram": 0.05, "dsp": 0.05}
CYCLES, CLOCK = 0.05, 0.10
HOST_US = 80        # XRT's scheduler took 155 to 250 us to start these kernels (seven of them); FactorFlow counts 235


def error(predicted, measured):
    return None if measured is None or predicted is None else predicted / measured - 1


def errors(b) -> dict:
    """{quantity: predicted / measured - 1, or None where nothing was measured} of one build."""
    p, wl = {k: v for k, v in b.point.items() if k != "release"}, dict(zip("MCPQRS", b.layer))
    r = cost.whole_device(p, wl)
    r["lut"] += b.weight_copies * p["groups"] * p.get("m_groups", 1) * weight_copies_lut(p) * (1 - cost.PAIRED_LUT)
    if b.asked_mhz > 1.1 * cost.clock_of(p, wl):       # the tools copy logic for a clock out of reach; FactorFlow never asks for one
        r["lut"] = None
    out = {k: error(r[k], getattr(b, k)) for k in RESOURCES}
    if not b.one_hot:
        out["lut"] = None
    if b.card:
        mhz, ms = b.card[:2]
        out["cycles"] = error(cost.predict(p, wl, mhz)["cycles"], ms * mhz * 1e3)
    if b.routed and b.one_hot:       # the tools stop at the clock they are asked for: meeting it says only that the kernel reaches it
        clock = cost.clock_of(p, wl)
        out["clock"] = error(clock if b.routed_mhz < b.asked_mhz else min(clock, b.routed_mhz), b.routed_mhz)
    return out


def text(x, form="{:+.1%}"):
    return "-" if x is None else form.format(x)


# Results the models don't predict. g8c4free: 86.7 MHz, where the clock's law says 100; its drains take 8 links of 512 bits; not
# explained. L512flow: a fault of our synthesis, since corrected (src/vitis/floorplan.py, whole()), and not one of the model.
# L64flow: synthesis put the delay line of one drain of 13 in flip-flops, the others in LUTs. g8c8m2l2: its placer paired 8% of the LUTs,
# where the others pair 10 to 14%; it did not route.
UNEXPLAINED = {("g8c4free", "clock"), ("L512flow", "clock"), ("L64flow", "ff"), ("g8c8m2l2", "lut")}


@pytest.mark.parametrize("b", [b for b in MODELLED if b.kernel_us], ids=lambda b: b.name)
def test_the_kernels_own_time(b):
    """Without the host: the law of the cycles against the kernel's control registers. Within 1% at 110 and 115 MHz; at 200 MHz the
    kernels take up to 3% less than it says."""
    p, wl, mhz = {k: v for k, v in b.point.items() if k != "release"}, dict(zip("MCPQRS", b.layer)), b.card[0]
    c = cost.core(p, wl, mhz)
    assert (c["n_main"] + cost.tail(p, wl, c)) / mhz == pytest.approx(b.kernel_us, rel=0.01 if mhz < 200 else 0.03)


def test_the_error_of_every_prediction():
    rows = [(b, errors(b)) for b in MODELLED]
    names = [*RESOURCES, "cycles", "clock"]
    print("\npredicted / measured - 1\n" + f"{'':14}{'outcome':17}" + "".join(f"{n:>9}" for n in names))
    for b, e in rows:
        print(f"{b.name:14}{b.outcome:17}" + "".join(f"{text(e.get(n)):>9}" for n in names))
    print(f"{'worst':31}" + "".join(f"{text(max((e[n] for _, e in rows if e.get(n) is not None), key=abs)):>9}" for n in names))
    bound = lambda b, n: {**RESOURCES, "clock": CLOCK, "cycles": CYCLES + HOST_US / (b.card[1] * 1e3) if b.card else None}[n]        # noqa: E731
    assert {(b.name, n) for b, e in rows for n in names if e.get(n) is not None and abs(e[n]) > bound(b, n)} == UNEXPLAINED


def test_what_the_routing_was_asked_for():
    """The share of the fullest region and boundary: of FactorFlow's best floorplan, and as the tools placed the design (some
    builds had another floorplan, or none). It says how far the shares are from telling what routes."""
    print("\nshare of the fullest region or boundary, FactorFlow's floorplan / placed\n"
          + f"{'':14}{'outcome':17}" + "".join(f"{n:>15}" for n in ("lut", "dsp", "bram", "crossings", "wiring")))
    for b in MODELLED:
        p, wl = {k: v for k, v in b.point.items() if k != "release"}, dict(zip("MCPQRS", b.layer))
        r = floorplan.routing_of(floorplan.place(p, wl))
        placed = {**{k: max(v) for k, v in (b.regions or {}).items()}, "crossings": b.sll and max(b.sll) / floorplan.SLL_PER_BOUNDARY}
        print(f"{b.name:14}{b.outcome:17}" + "".join(f"{f'{r[k]:.2f} / ' + text(placed.get(k), '{:.2f}'):>15}"
                                                     for k in ("lut", "dsp", "bram", "crossings", "wiring")))
        assert all(v > 0 for v in r.values())


@pytest.mark.parametrize("b", BUILDS, ids=lambda b: b.name)
def test_a_build_is_recorded_whole(b):
    assert b.outcome in ("routed", "not routed", "not placed", "not synthesized") and b.where
    assert b.routed == (b.routed_mhz is not None), "a routed clock, and only then"
    assert b.card is None or b.routed
