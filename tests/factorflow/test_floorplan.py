"""The floorplan (targets/rowsplit/floorplan.py): its counted cost against the same cost module by module, what it assumes of
the platform against placed designs, and what routing_of() says and refuses."""
import itertools
import json
import pathlib
import random

import numpy as np
import pytest

from . import common  # noqa: F401  (puts FactorFlow on sys.path)
from boards import alveo_u55c as U
from targets.rowsplit import cost
from targets.rowsplit import floorplan as F
from targets.rowsplit import target as T
from targets.rowsplit.hardware import bundles_of, is_chain, link_words
from tests.results.builds import BUILDS

BOARD = T.board("alveo-u55c")
BUILT = {b.name: b for b in BUILDS}


def L(*dims):
    return dict(zip("MCPQRS", dims))


R1, L7, G8 = L(64, 64, 8, 8, 3, 3), L(64, 128, 7, 7, 3, 3), L(128, 128, 8, 8, 3, 3)
L128, L512 = L(128, 128, 28, 28, 3, 3), L(512, 512, 7, 7, 3, 3)
BASE = dict(precision="fp32", groups=4, cols=8, block_W=16, line=1, wline=1, masters_per_afeed=2, p_w=1, stream_last=False,
            pe="vendor")
CHAIN = dict(BASE, grp_ctrl="nd", reduce="chain")
FLOW = dict(BASE, groups=8, cols=7, block_W=2, wline=8, p_w=8, wline_count=1, stream_last=True, grp_ctrl="flow", linear=True,
            drain_body="flow", grp_coalesce=True, grp_zero_reset=True, grp_lut_adders=9)
SHAPES = {"tree": (BASE, R1), "one group": (dict(BASE, groups=1), R1), "feeders": (dict(BASE, groups=6, cols=5, p_w=3), R1),
          "narrow": (dict(BASE, groups=8, link_bits=128, p_w=2), L128), "chain": (CHAIN, R1), "flow": (FLOW, L512),
          "two output ports": (dict(FLOW, cols=8, p_out=2), L512), "four output ports": (dict(BASE, p_out=4), R1),
          "two sets": (dict(FLOW, groups=4, cols=5, m_groups=2, p_w=4), L512),
          "three sets": (dict(FLOW, groups=2, cols=4, m_groups=3, p_w=3, p_out=4, masters_per_afeed=1), L512),
          "loaders": (dict(FLOW, cols=8, port_loaders=True), L512),
          "loaders, two sets": (dict(FLOW, groups=4, cols=5, m_groups=2, p_w=4, port_loaders=True), L512),
          "registers, two sets": (dict(FLOW, groups=4, cols=5, m_groups=2, p_w=4, port_loaders=True, link_registers=True), L512),
          "shared registers, three sets": (dict(FLOW, groups=2, cols=4, m_groups=3, p_w=3, port_loaders=True, link_registers=True,
                                                narrow_pixels=True, weights_on_demand=True), L512),
          "wide words": (dict(FLOW, cols=4, col_positions=2, afeed_memory="parity"), L512),
          "wide words, loaders": (dict(FLOW, cols=4, col_positions=2, afeed_memory="parity", port_loaders=True), L512),
          "long chain": (dict(CHAIN, groups=8, block_W=10, wline=8, masters_per_afeed=1, p_w=8, linear=True), L7)}


def several_rows(name):
    """The point and the layer of a specification that computes several rows of the output at the same time."""
    spec = json.loads((pathlib.Path(__file__).parents[1] / "generator" / "specs" / f"{name}.json").read_text())
    return spec["point"]["params"], {k: spec["workload"][k] for k in "MCPQRS"}


SEVERAL_ROWS = ("three_rows_at_once_and_wide_stores", "two_rows_at_once_in_strips")


def shape_of(p, wl) -> F.Shape:
    shape, options = F.shape_of(p, wl, cost.module_sizes(p, wl))
    return F.shape_for(*shape, **options)


def module_by_module(spec, region, p, wl):
    """shares(), written independently: every instance, FIFO and memory port of the specification, one after the other."""
    kind = {i["name"]: i.get("module", "grp") if m["kind"] == "grp" else m["kind"] for m in spec["modules"] for i in m["instances"]}
    sizes, loaders = cost.module_sizes(p, wl), p.get("port_loaders", False)
    use = [[*x, 0.0] for x in U.platform(len(spec["axi"]))]
    wires, (near, far) = list(U.PLATFORM_SLL), F.WIRE_PER_LINK_END[p.get("link_registers", False)]      # rows of a bit, in the region of each of its ends
    for s in range(3):
        use[s][3] = U.PLATFORM_WIRE[s] + (U.PLATFORM_WIRE_PER_BUNDLE * len(spec["axi"]) if s == U.HBM_SLR else 0)

    def link(a, b, bits, ends):
        """What a link takes in each of its ends' regions, all the rows of a region between them, its boundaries."""
        for x in ends:
            use[x][3] += near * bits
        for x in {a, b} if a != b else ():
            use[x][3] += (far - near) * bits
        for x in range(min(a, b) + 1, max(a, b)):
            use[x][3] += U.REGION_ROWS * bits
        for x in range(*sorted((a, b))):
            wires[x] += bits
    for name, k in kind.items():
        if k == "wpace":                                             # counted with its group
            continue
        size = sizes["afeed" if k.startswith("afeed") else k]
        for r in range(3):
            use[region[name]][r] += size[r]
        use[region[name]][3] += F.module_wire(size[0] + size[3], size[2], "small" if loaders and not k.startswith("grp") else "")
    shared = {}                    # the ends of an activation feeder's data where several groups get them: one net, or registers they share
    pixels = 1024 // (1 + p.get("narrow_pixels", False))
    for f in spec["fifos"]:
        a, b = (f[k].split(".")[0] for k in ("from", "to"))
        if a.startswith("wpace"):
            continue
        if a.startswith("afeed") and "m_groups" in spec["array"] and (p.get("narrow_pixels") or not p.get("link_registers")):
            shared.setdefault(a, []).append(region[b])
            use[region[b]][3] += near * pixels + F.SHARED_LINK_ROWS * (pixels + F.HANDSHAKE) * p.get("link_registers", False)
            f = dict(f, width_bits=0)
            use[region[b]][0] += cost.fifo_lut(1024) - cost.fifo_lut(0)
        use[region[b]][0] += cost.fifo_lut(f["width_bits"])
        link(region[a], region[b], f["width_bits"] + F.HANDSHAKE, (region[a], region[b]))
    for a, ends in shared.items():
        use[region[a]][3] += near * pixels
        low, high = min(region[a], *ends), max(region[a], *ends)
        for x in {low, high} - {region[a]}:
            use[x][3] += (far - near) * pixels
            use[region[a]][3] += (far - near) * pixels
        for x in range(low, high):
            wires[x] += pixels
        for x in set(range(low + 1, high)) - {region[a]}:
            use[x][3] += U.REGION_ROWS * pixels
    for a in spec["axi"]:
        link(U.HBM_SLR, region[a["instance"]], F.AXI_WIRES[a["direction"]], (region[a["instance"]],))
    return ([[u / c for u, c in zip(use[s], (*(n * U.USABLE[r] for n, r in zip(U.SITES[s], ("lut", "dsp", "bram"))), U.REGION_WIRE / F.WIRE_PEAK))] for s in range(3)], [w / U.SLL_PER_BOUNDARY for w in wires])


@pytest.mark.parametrize("p, wl", SHAPES.values(), ids=SHAPES)
def test_the_counted_cost_is_the_cost_module_by_module(p, wl):
    assert T.legal(p, wl) is None
    spec, shape, rng = json.loads(json.dumps(T.spec(p, wl, BOARD))), shape_of(p, wl), random.Random(4)
    states = [shape.best()]
    while len(states) < 12:                                          # any state, not only good ones
        states.append(rng.choice(list(shape.moves(states[-1]))))
        if is_chain(p):
            states[-1] = (*states[-1][:5], rng.randrange(2))
    for state in states:
        fill, crossings = shape.shares(state)
        want_fill, want_crossings = module_by_module(spec, shape.regions(state), p, wl)
        assert crossings == pytest.approx(want_crossings) and [x for f in fill for x in f] == pytest.approx([x for f in want_fill for x in f])
        inside = [n for n, _ in spec["topology"]["instances"]]
        assert set(inside) <= set(shape.regions(state))
        # the link bits that enter the worst drain, or in a chain the worst group, counted FIFO by FIFO
        at, bits = shape.regions(state), {}
        for f in spec["fifos"]:
            a, b = (f[k].split(".")[0] for k in ("from", "to"))
            if a.startswith("grp") and at[a] != at[b]:
                bits[b] = bits.get(b, 0) + f["width_bits"]
        assert shape.cut_bits(state) == max(bits.values(), default=0)


@pytest.mark.parametrize("name", SEVERAL_ROWS)
def test_what_several_groups_take_together_crosses_a_boundary_once(name):
    """The bits that cross each boundary, counted FIFO by FIFO: the weights of the groups that compute different rows of the output, and the pixels of those that take the same ones."""
    p, wl = several_rows(name)
    spec, shape, rng = json.loads(json.dumps(T.spec(p, wl, BOARD))), shape_of(p, T.strip(p, wl)), random.Random(5)
    together = [f for f in spec["fifos"] if f.get("together")]
    assert len(together) == p["out_rows"] * len({f["from"] for f in together}) and all(f["to"].startswith("grp") for f in together)
    state, seen = shape.best(), set()
    for _ in range(60):
        state = rng.choice(list(shape.moves(state)))
        at, want, ends = shape.regions(state), list(U.PLATFORM_SLL), {}
        for f in spec["fifos"]:
            a, b = (at.get(f[k].split(".")[0], U.HBM_SLR) for k in ("from", "to"))
            low, high = ends.get(f["from"], (a, a))
            ends[f["from"]] = min(low, b), max(high, b)
            for s in range(*sorted((a, b))):
                want[s] += F.HANDSHAKE
        for f in {f["from"]: f for f in spec["fifos"]}.values():
            for s in range(*ends[f["from"]]):
                want[s] += f["width_bits"] // (f.get("pieces") or 1)
        assert [x * U.SLL_PER_BOUNDARY for x in shape.shares(state)[1]] == pytest.approx(want)
        seen.add(tuple(want))
    assert len(seen) > 10


@pytest.mark.parametrize("size, layer", [((6, 13, 1, 2, 1), L(64, 64, 56, 56, 3, 3)), ((6, 20, 3, 1, 1), L512), ((12, 1, 1, 5, 1), L(1, 64, 256, 256, 3, 3)), ((1, 1, 1, 22, 1), L(1, 1, 224, 224, 3, 3)),
                                         ((3, 8, 3, 1, 1), L128)])
def test_no_floorplan_takes_less_of_the_wires_than_said(size, layer):
    """The best floorplans that are found, and any other."""
    space, rng = T.params(layer), random.Random(6)
    sized = {**space, **{k: [v] for k, v in zip(("groups", "cols", "m_groups", "out_rows", "strips"), size) if k in space}}
    q, cuts = rng.choice([x for x in T.families(sized, layer) if x[0].get("link_registers") and x[0].get("port_loaders")])              # without loaders nothing is said
    g = T.grid({**q, **rng.choice(cuts)}, sized, layer, BOARD)
    for i in rng.sample(range(g.points), 3):
        p, least = g.point(i), g.wires_at(i)
        shape = shape_of(p, T.strip(p, layer))
        state = shape.best()
        fits, close = 0, []
        for n in range(200):
            fill, crossings = shape.shares(state)
            if max(x for f in fill for x in f[:3]) <= 1:
                fits += 1
                close.append(max(*(f[3] for f in fill), *crossings))
            state = rng.choice(list(shape.moves(state if n % 20 else shape.best())))
        assert not fits if least == float("inf") else min(close, default=1) >= least
        assert least >= F.least_wires(*F.wiring_of(p, T.strip(p, layer), cost.module_sizes(p, T.strip(p, layer)))) * 0.9


def test_rounding_the_sizes_moves_the_wires_less_than_the_limit_allows_for():
    """A placement rounds the modules' sizes and the limit of the search doesn't: with many drains of half a block RAM the limit was above a placement (whole numbers: -1.2%)."""
    half = 0
    for f in sorted((pathlib.Path(__file__).parents[1] / "generator" / "specs").glob("*.json")):
        spec = json.loads(f.read_text())
        p, wl = spec["point"]["params"], T.strip(spec["point"]["params"], spec["workload"])
        sizes = cost.module_sizes(p, wl)
        half += any(x[2] % 1 for x in sizes.values())
        assert F.wiring_of(p, wl, dict(F.rounded(sizes)))[0] == pytest.approx(F.wiring_of(p, wl, sizes)[0], rel=F.ROUNDING), f.name
    assert half > 10


@pytest.mark.parametrize("p, wl", SHAPES.values(), ids=SHAPES)
def test_no_single_move_improves_the_floorplan(p, wl):
    shape = shape_of(p, wl)
    best = shape.best()
    assert shape.score(best) <= min(shape.score(s) for s in shape.starts())
    assert all(shape.score(s) >= shape.score(best) for s in shape.moves(best))
    first = "0" if p.get("p_out", 1) > 1 else ""
    assert F.place(p, wl)["regions"].keys() >= {"merge" + first, "writer" + first, "drain0", "grp0"}


def test_the_starts_are_the_best_of_every_split():
    """The vectorised search against the plain cost of every state it claims to have seen."""
    p = dict(BASE, groups=3, cols=3)
    shape = shape_of(p, R1)
    every = [([[x[r] * (down[r] == a) for r in range(3)] for a in range(3)], list(y), [f], [m], [0], 0)
             for x in F.compositions(3) for y in F.compositions(3) for f in range(3) for m in range(3)
             for down in ((0, 1, 2), (0, 1, 1), (0, 1, 0), (0, 0, 2), (0, 0, 1), (0, 0, 0))]
    assert min(shape.score(s) for s in shape.starts()) == min(shape.score(s) for s in every)


@pytest.mark.parametrize("G, cols, K, p_w, seed", [(2, 1, 2, 1, 1), (2, 1, 2, 2, 2), (1, 2, 3, 1, 3), (1, 1, 4, 2, 4)])
def test_the_floorplan_of_several_sets_is_the_best_of_all(G, cols, K, p_w, seed):
    """Against every state of a few large modules (their writer at the HBM)."""
    rng = random.Random(seed)
    big, drain = rng.uniform(1, 3) / (G * K), rng.uniform(0.2, 2) / (cols * K)
    sizes = dict(grp=(360_000 * big, 3_600 * big, 0, 0), drain=(24_000 * drain, 200 * drain, 0, 0), afeed=(9_000, 0, 57, 0),
                 wfeed=(5_000, 0, 20, 0), merge=(2_500, 0, 0, 0), writer=(1_900, 0, 0, 0))
    shape = F.shape_for(G, cols, p_w, 1, 512, sizes, False, 1, K)
    places = lambda n: [*itertools.product(range(3), repeat=n)]                              # noqa: E731
    drains = [sum(y, ()) for y in itertools.product(F.compositions(cols), repeat=K)]
    every = np.array([sum(v, ()) for v in itertools.product(places(G), places(G * K), drains, places(p_w), places(1), [(0,)])])
    best = int(min(shape.scores(v).min() for v in np.array_split(every, 9)))
    assert shape.score(shape.best())[:2] <= (best // 10 ** 12 / 1e4, best // 10 ** 6 % 10 ** 6 / 1e4)      # it may move the writer too


def test_the_floorplan_takes_the_smallest_share_of_the_wires_that_fits():
    """What the objective charges for, not the fullest region: a module of a design grows, all else equal, and its wires never
    take less."""
    share = [max(F.wires_of(F.place(dict(FLOW, wline=n), L512)).values()) for n in (8, 16, 32)]
    assert share == sorted(share)


def test_a_feeder_of_several_groups_crosses_a_boundary_with_one_net():
    """Two groups beyond the boundary: the data once, the FIFOs' control wires twice."""
    def crossings(a, r0, r1):
        shape = F.shape_for(1, 1, 1, 1, 64, cost.module_sizes(FLOW, L512), False, 1, 2)
        return shape.shares((a, r0, r1, 1, 0, 0, 1, 0, 0, 0, 0, 0))[1][0] * U.SLL_PER_BOUNDARY
    links = 64 + F.HANDSHAKE + 512 + F.HANDSHAKE                                   # to its drain and from the weight feeder
    assert crossings(0, 0, 1) - crossings(0, 0, 0) == pytest.approx(1024 + F.HANDSHAKE + links)
    assert crossings(0, 1, 1) - crossings(0, 0, 1) == pytest.approx(F.HANDSHAKE + links)


def test_a_chain_crosses_a_boundary_once():
    state = ([[1, 0, 0], [0, 4, 0], [0, 0, 3]], [8, 0, 0], [0, 0, 0, 0], [0], [0])
    sizes = dict(cost.module_sizes(BASE, G8), grpc=cost.module_sizes(BASE, G8)["grp"])
    tree, chain = (F.Shape(8, 8, 4, 1, 512, sizes, c).shares((*state, d))[1][0] for c, d in ((False, 0), (True, 1)))
    # 7 groups above the boundary feed the 8 drains below it; the chain has one hop, its last group is beside the drains
    assert (tree - chain) * U.SLL_PER_BOUNDARY == pytest.approx(514 * (7 * 8 - 8))


# ------------------------------------------------------------------ what it assumes, against placed designs
# The kernel as the floorplan of the build had it: (LUT, DSP) of each region, wires over each boundary; block RAM of its synthesis
KERNEL = {"g4c8w8free": ([(80_354, 496), (159_865, 1_104), (60_656, 512)], (6_752, 4_634), 256),
          "g4c8w16lean": ([(11_432, 16), (195_990, 1_584), (52_623, 512)], (8_184, 7_194), 192),
          "g8c4free": ([(38_307, 0), (244_827, 1_542), (91_861, 514)], (9_580, 10_038), 320),
          "g8c8n128": ([(211_125, 1_488), (215_193, 1_216), (194_344, 1_488)], (10_412, 7_570), 576),
          "p8g7c": ([(184_314, 924), (228_419, 1_392), (60_252, 372)], (9_600, 3_822), 512),
          "p8g7c_fp2": ([(175_137, 924), (248_775, 1_456), (49_073, 308)], (10_014, 2_002), 512),
          "p8g6c": ([(185_730, 1_200), (210_227, 1_392), (0, 0)], (8_810, 0), 512)}


@pytest.mark.parametrize("name", KERNEL)
def test_the_platforms_share_of_each_region_and_boundary(name):
    kernel, wires, bram = KERNEL[name]
    b = BUILT[name]
    platform = U.platform(bundles_of(b.point))
    for s in range(3):
        for r, near in ((0, 0.05), (1, 0.0015)):
            assert (kernel[s][r] + platform[s][r]) / U.SITES[s][r] == pytest.approx(b.regions[("lut", "dsp")[r]][s], abs=near)
    assert [k + x for k, x in zip(wires, U.PLATFORM_SLL)] == pytest.approx(b.sll, rel=0.015)
    assert abs(sum(round(f * U.SITES[s][2]) - platform[s][2] for s, f in enumerate(b.regions["bram"])) - bram) <= 2


def test_the_wires_a_region_has():
    assert U.REGION_WIRE == 14_776_320 and max(U.PLATFORM_WIRE) < 0.12 * U.REGION_WIRE


# ------------------------------------------------------------------ routing_of
def test_a_design_is_refused_for_what_the_chip_does_not_have():
    fp = {"fill": [dict(lut=0.99, dsp=0.5, bram=1.0, wiring=0.7), dict(lut=0.2, dsp=0.9, bram=0.1, wiring=0.4)], "crossings": [0.3, 0.98]}
    assert F.routing_of(fp) == dict(lut=0.99, dsp=0.9, bram=1.0, wiring=0.7, crossings=0.98)
    assert F.unroutable(fp) is None
    for r in F.routing_of(fp):
        full = json.loads(json.dumps(fp))
        if r == "crossings":
            full[r][0] = 1.01
        else:
            full["fill"][1][r] = 1.01
        assert F.unroutable(full).endswith(f"{r} 101%")


def test_more_memory_ports_need_more_of_the_first_region():
    two, one = (F.place(dict(FLOW, masters_per_afeed=m), L512) for m in (2, 1))
    assert F.routing_of(one)["wiring"] < F.routing_of(two)["wiring"]
    assert sum(U.SITES[s][0] for s in range(3)) == BOARD.device["lut"] and sum(s[1] for s in U.SITES) == BOARD.device["dsp"]


# ------------------------------------------------------------------ the registers of the links
def test_a_link_has_a_register_in_every_region_it_passes_and_only_then():
    wl = L512
    for p in (FLOW, dict(FLOW, link_registers=True)):
        assert T.legal(p, wl) is None
        spec, region = T.spec(p, wl, T.board("alveo-u55c")), F.place(p, wl)["regions"]
        for f in spec["fifos"]:
            a, b = (region[f[k].split(".")[0]] for k in ("from", "to"))
            want = [*range(a, b + 1)] if a < b else [*range(a, b - 1, -1)]
            assert f.get("regions") == (want if p.get("link_registers") and a != b else None)
        assert ("control_registers" in spec["topology"]) == bool(p.get("link_registers"))
        assert any("regions" in f for f in spec["fifos"]) == bool(p.get("link_registers")), "no link of this design crosses a boundary"


def test_the_nets_of_a_large_module_are_longer():
    """Up to some size every register and LUT needs as much wire; above it the nets that cross the module take over."""
    small, large = F.module_wire(50_000), F.module_wire(500_000)
    assert small == pytest.approx(F.WIRE_PER_CELL * 50_000) and F.module_wire(100_000) == pytest.approx(2 * small)
    assert large == pytest.approx(F.WIRE_ACROSS * 500_000 ** 1.5) and large > 10 * small
