"""The error of FactorFlow's models against every build and card run in tests/results/builds.py, as a table:

    python -m pytest tests/factorflow/test_results.py -s

The bounds are loose on purpose: this test measures. A prediction outside them means that the model lost something it knew,
or that a new build taught us something it doesn't know yet."""
import pytest

from tests.factorflow import common                                  # noqa: F401  (FactorFlow on the import path)
from boards.alveo_u55c import card_watts
from targets.rowsplit import cost, floorplan
from targets.rowsplit.hardware import bundles_of
from tests.results.builds import BUILDS, weight_copies_lut
from tests.results.wires import PLACED

# FactorFlow doesn't model Bambu 2026.11, nor the controllers from before the one-hot rewrite (their LUTs and their clock)
MODELLED = [b for b in BUILDS if b.point["release"] == "2024.10"]
RESOURCES = {"lut": 0.05, "ff": 0.05, "bram": 0.05, "dsp": 0.05}
CYCLES, CLOCK = 0.05, 0.10
XRT_US, HOST_US = 235, 80  # these kernels were started by XRT's scheduler, which took 155 to 250 us (seven kernels); the flow starts them through
                           # their registers now, and FactorFlow counts that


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
        started = (XRT_US - cost.HOST_START_US) * mhz + b.whole_first_pass * common.whole_first_pass(p, wl)
        out["cycles"] = error(cost.predict(p, wl, mhz)["cycles"] + started, ms * mhz * 1e3)
    if b.routed and b.one_hot:       # the tools stop at the clock they are asked for: meeting it says only that the kernel reaches it
        clock = cost.clock_of(p, wl)
        out["clock"] = error(clock if b.routed_mhz < b.asked_mhz else min(clock, b.routed_mhz), b.routed_mhz)
    return out


def test_the_current_of_the_core_supply():
    """Against the card's sensor. Vivado's estimates for the same designs, which guess that a register changes in one cycle of eight, are 25% too low to
    20% too high: too low with a core for every operation, too high with units that add all products in one."""
    rows = [(b, mhz, amps, error(cost.core_milliamps(cost.kernel_milliamps(b.point, mhz)), amps * 1e3)) for b in BUILDS for mhz, amps in b.card_amps]
    print("\ncurrent of the core supply: measured, predicted / measured - 1\n" + "\n".join(f"{b.name:14}{mhz:5} MHz{amps:7.1f} A{text(e):>9}" for b, mhz, amps, e in rows))
    assert len(rows) >= 7 and all(abs(e) < 0.05 for *_, e in rows)


def test_the_power_of_the_card():
    """Against its sensors, while the kernel runs without a pause: from the current that is predicted, and from the one that was measured with it."""
    rows = [(b, mhz, w, *(error(card_watts({"milliamps": ma}), w) for ma in (cost.core_milliamps(cost.kernel_milliamps(b.point, mhz)), amps * 1e3)))
            for b in BUILDS for (mhz, amps), w in zip(b.card_amps, b.card_watts)]
    print("\npower of the card: measured, predicted / measured - 1, from the measured current\n" + "\n".join(f"{b.name:14}{mhz:5} MHz{w:7.1f} W{text(e):>9}{text(f):>9}" for b, mhz, w, e, f in rows))
    assert len(rows) >= 8 and all(abs(e) < 0.08 and abs(f) < 0.05 for *_, e, f in rows)


@pytest.mark.parametrize("b", [b for b in MODELLED if b.direct], ids=lambda b: b.name)
def test_the_time_of_a_run(b):
    """Started as the flow starts it, the host's part included."""
    p, wl, (mhz, ms) = {k: v for k, v in b.point.items() if k != "release"}, dict(zip("MCPQRS", b.layer)), b.direct[:2]
    assert cost.predict(p, wl, mhz)["time_ms"] == pytest.approx(ms, rel=0.01)


def text(x, form="{:+.1%}"):
    return "-" if x is None else form.format(x)


# Results the models don't predict. g8c4free: 86.7 MHz, where the clock's law says 100; its drains take 8 links of 512 bits; not
# explained. L512flow: a fault of our synthesis, since corrected (src/vitis/floorplan.py, whole()), and not one of the model.
# L64flow: synthesis put the delay line of one drain of 13 in flip-flops, the others in LUTs. g8c8m2l2: its placer paired 8% of the LUTs,
# where the others pair 10 to 14%; it did not route.
UNEXPLAINED = {("g8c4free", "clock"), ("L512flow", "clock"), ("L64flow", "ff"), ("g8c8m2l2", "lut")}


@pytest.mark.parametrize("b", [b for b in MODELLED if b.kernel_us], ids=lambda b: b.name)
def test_the_kernels_own_time(b):
    """Without the host: the law of the cycles against the kernel's control registers. Within 1% at 110 and 115 MHz; the two kernels at
    200 MHz take 1% and 3% less than it says."""
    p, wl, mhz = {k: v for k, v in b.point.items() if k != "release"}, dict(zip("MCPQRS", b.layer)), b.card[0]
    c = cost.core(p, wl, mhz)
    cycles = c["n_main"] + cost.tail(p, wl, c) + b.whole_first_pass * common.whole_first_pass(p, wl)
    assert cycles / mhz == pytest.approx(b.kernel_us, rel=0.01 if mhz < 200 else 0.03)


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


def wires(k) -> dict:
    """{what: predicted / measured - 1} of a placed kernel's wires: all of them, the links', and those inside each kind of module.
    The links' by how far they went, whatever floorplan FactorFlow would choose today."""
    p, wl = k.point, dict(zip("MCPQRS", k.layer))
    sizes, inside = cost.module_sizes(p, wl), {}
    for kind in set(sizes) & set(k.modules):
        lut, _, bram, ff = sizes[kind]
        inside[kind] = floorplan.module_wire(lut + ff, bram, "small" if kind != "grp" else "one" if p.get("one_state") else "fused" * p.get("fused_sum", False))
    near, far = floorplan.WIRE_PER_LINK_END[p["link_registers"]]
    links = 2 * near * k.bits[0] + 2 * far * sum(k.bits[1:]) + floorplan.REGION_ROWS * k.bits[2] + (near + floorplan.SHARED_LINK_ROWS) * k.shared
    law = links + sum(k.modules[kind][0] * w for kind, w in inside.items())
    return {"all": error(law, k.links + sum(n * w for n, w, _ in k.modules.values())), "links": error(links, k.links),
            **{kind: error(w, k.modules[kind][1]) for kind, w in inside.items()}}


def test_the_wires_of_placed_kernels():
    """The groups and the links take nine tenths of a kernel's wires; of the small modules' only the sum matters. The same groups placed
    twice differ by 15%."""
    rows = [(k, wires(k)) for k in PLACED]
    names = ["all", "links", "grp", "afeed", "drain", "merge", "wfeed", "writer"]
    print("\nwires: predicted / measured - 1\n" + f"{'':18}" + "".join(f"{n:>9}" for n in names))
    for k, e in rows:
        print(f"{k.name:18}" + "".join(f"{text(e.get(n), '{:+.0%}'):>9}" for n in names))
        assert abs(e["all"]) < 0.15 and abs(e["links"]) < 0.15 and abs(e["grp"]) < 0.2
