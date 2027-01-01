"""The search (search.py) is exact: over the row-split space its grids say what the target's own functions and FactorFlow
say, and it chooses what the point-by-point reference (design_space.explore) chooses, whatever the number of processes."""
import itertools
import json
import pathlib
import random
import subprocess
import sys

import numpy as np
import pytest

from .common import FF_DIR
import design_space as D
from search import RUNNER_UPS, search
from targets.rowsplit import cost, floorplan
from targets.rowsplit import target as T
from targets.rowsplit.hardware import KNOB_DEFAULTS, strip

LAYERS = {n: D.parse_layer(dict(zip("MCPQRS", v))) for n, v in
          {"64": (64, 64, 56, 56, 3, 3), "128": (128, 128, 28, 28, 3, 3), "512": (512, 512, 7, 7, 3, 3),
           "taps": (24, 32, 14, 10, 5, 1), "small": (32, 64, 8, 8, 3, 3), "large": (64, 64, 224, 220, 3, 3)}.items()}
BOARD = T.board("alveo-u55c")
BUDGET = D.budget_from_board(BOARD)


def some_structures(wl, space, n, seed=1):
    rng = random.Random(seed)
    space = dict(space, groups=rng.sample(space["groups"], min(3, len(space["groups"]))), cols=rng.sample(space["cols"][:32], 3), m_groups=[1, 2, 5], strips=[1, 4])
    qs = list(T.structures(space, wl))
    one, ports = ([q for q in qs if q[name]] for name in ("one_state", "one_state_ports"))
    return space, rng.sample(qs, min(n, len(qs))) + rng.sample(one, min(n // 4, len(one))) + rng.sample(ports, min(n // 2, len(ports)))


@pytest.mark.parametrize("wl", LAYERS.values(), ids=LAYERS)
def test_a_grid_is_the_point_functions(wl):
    """The resources exactly; the time with the clock no floorplan can beat, which is never above the built design's. A layer in strips takes so many
    times what one of them does, on the hardware of one."""
    space, qs = some_structures(wl, T.params(wl), 40)
    rng = random.Random(2)
    assert qs
    for q in qs:
        g = T.grid(q, space, wl, BOARD)
        assert g.points == np.prod(g.shape)
        for i in rng.sample(range(g.points), min(6, g.points)):
            p = g.point(i)
            assert T.legal(p, wl) is None and set(p) == set(space)
            need = T.resources(p, wl, BOARD)
            assert {r: float(np.broadcast_to(v, g.shape).flat[i]) for r, v in g.resources.items()} == need
            at_best = float(np.broadcast_to(g.time_ms, g.shape).flat[i])
            part = strip(p, wl)
            assert at_best == pytest.approx(p["strips"] * cost.predict(p, part, cost.asked_mhz(p, part))["time_ms"], rel=1e-12)
        e = D.evaluate(T, p, wl, BOARD, {})
        assert isinstance(e, str) or e["time_ms"] >= at_best * (1 - 1e-9)
        least = float(np.broadcast_to(g.wires, g.shape).flat[i])
        assert max(floorplan.wires_of(floorplan.place(p, strip(p, wl))).values()) >= least > 0.23


class Anew(dict):
    """What grids keep of each other, computed anew for every one of them and compared with what was kept."""
    def __contains__(self, k):
        return False

    def __setitem__(self, k, v):
        kept, v = self.get(k), np.asarray(v, float)
        assert kept is None or kept.shape == v.shape and np.all(np.abs(kept - v) <= 1e-7 * (1 + np.abs(v))), f"{k[0]}: a structure takes what another has kept, and it isn't the same"
        super().__setitem__(k, v)


@pytest.mark.parametrize("wl, groups, cols", [("512", 9, 14), ("512", 6, 37), ("512", 2, 23), ("128", 6, 13)])
def test_what_a_grid_keeps_is_what_every_other_would_compute(wl, groups, cols, monkeypatch):
    """A part of the time or the resources that is kept under too few parameters would be wrong for the next structure, and the search could miss the best design."""
    wl = LAYERS[wl]
    space = T.params(wl)
    qs = list(T.structures({**space, "groups": [groups], "cols": [cols]}, wl))
    monkeypatch.setattr(T.Grid, "common", Anew())
    for q in random.Random(3).sample(qs, min(300, len(qs))):
        T.grid(q, space, wl, BOARD)



@pytest.mark.parametrize("seed", range(4))
def test_no_design_is_slower_at_a_faster_clock(seed):
    """What lets a grid and the bounds leave the slower clocks out, of layers whose few passes wait for the memory ports more than others, too."""
    base = json.loads((pathlib.Path(FF_DIR).parent / "tests/generator/specs/two_rows_at_once_in_strips.json").read_text())["point"]["params"]
    rng, n, waiting = random.Random(seed), 0, 0
    some = ("cols", "m_groups", "out_rows", "wide_store", "p_w", "p_out", "drains_per_word", "shared_ports", "narrow_links", "m_inside")
    while n < 80:
        R, P = rng.choice([1, 1, 3, 5]), rng.choice([14, 28, 56, 112])
        wl = D.parse_layer(dict(M=rng.choice([1, 2, 5, 7, 16, 32, 64]), C=rng.choice([1, 3, 16, 32, 64, 128]), P=P, Q=P, R=R, S=R))
        space = T.params(wl)
        ways = {groups: list(shares) for groups, shares in T._ways(space, wl).items() if groups <= 24}
        for _ in range(3000):
            groups = rng.choice([g for g in ways if ways[g]])
            p = {**base, **T.SIZING, "link_registers": True, "port_loaders": True, **{k: rng.choice([v for v in space[k] if k not in T.ARRAY or v <= 16]) for k in some}, "groups": groups, **dict(zip(T.SHARE, rng.choice(ways[groups]))),
                 "strips": 1, "tiles": 1, rng.choice(["strips", "tiles"]): rng.choice([1, 2, 3, 4, 7])}
            if T.legal(p, wl) is None and (top := cost.asked_mhz(p, strip(p, wl))) >= 210:
                part = strip(p, wl)
                times = [cost.predict(p, part, mhz)["time_ms"] for mhz in range(top, 190, -5)]
                assert all(fast <= slow * (1 + 1e-9) for fast, slow in zip(times, times[1:])), T.key(p)
                n, waiting = n + 1, waiting + cost.tail_and_waits(p, part, cost.core(p, part, top))[1]
                break
    assert waiting > 10


@pytest.mark.parametrize("groups, cols, strips, M, C, P, Q, R, S", [(9, 8, 4, 512, 512, 7, 7, 3, 3), (4, 14, 1, 28, 768, 2, 8, 1, 1), (6, 8, 1, 64, 1536, 4, 4, 1, 1)])
def test_a_design_whose_every_pass_waits_for_its_weights_is_no_slower_at_a_faster_clock(groups, cols, strips, M, C, P, Q, R, S):
    """One port brings the weights of all the groups, and behind some passes' the pixels of a chunk. What the port is behind the passes at the end has these waits in it: not to be added again."""
    base = json.loads((pathlib.Path(FF_DIR).parent / "tests/generator/specs/two_rows_at_once_in_strips.json").read_text())["point"]["params"]
    wl = D.parse_layer(dict(M=M, C=C, P=P, Q=Q, R=R, S=S))
    p = {**base, **T.SIZING, "link_registers": True, "port_loaders": True, "groups": groups, "cols": cols, "m_groups": 1, "split": "", "lanes": 16, "taps_per_afeed": R * S, "strips": strips, "tiles": 1,
         "out_rows": 1, "wide_store": 0, "p_w": 1, "p_out": 1, "drains_per_word": 8 if P * Q % 16 else 1, "shared_ports": True, "m_inside": True}
    assert T.legal(p, wl) is None, T.legal(p, wl)
    part = strip(p, wl)
    times = [cost.predict(p, part, mhz)["time_ms"] for mhz in range(295, 190, -5)]
    assert all(fast <= slow * (1 + 1e-9) for fast, slow in zip(times, times[1:]))
    c = cost.core(p, part, 295)
    assert c["n_main"] <= c["n_w_own"] + 20 * c["pass_t"], "the port's time, and what runs before its first beat and after its last"


def test_a_slower_clock_is_left_out_only_where_it_cannot_be_the_best(monkeypatch):
    """A slower clock only saves current. A grid has the clocks down to the one where the current is no longer the largest share, and none of
    the slower ones would have been better for any of its points. With the current the card's sensor shows, the LUTs are the largest share of
    every array of these groups. So the PEs of this test draw a quarter more."""
    monkeypatch.setitem(cost.MAC_PJ["fp32"], "one state", 1.25 * cost.MAC_PJ["fp32"]["one state"])
    wl = LAYERS["64"]
    space = dict(T.params(wl), groups=[4], cols=[12], m_groups=[1, 4], split=[""], pe=["vendor"], port_streams=[True], fused_sum=[True], drains_per_word=[8], p_out=[4],
                 link_registers=[True], one_state=[True], strips=[1, 4])
    rng, clocks = random.Random(4), []
    for q in T.structures(space, wl):
        g = T.grid(q, space, wl, BOARD)
        clocks.append(len(g.axes[0]))
        assert [v["slower"] for v in g.axes[0]] == list(range(clocks[-1]))
        for i in rng.sample(range(g.points), 3):
            p, part = g.point(i), strip(q, wl)
            every = {}
            for n in space["slower"]:
                x = dict(p, slower=n)
                if T.legal(x, wl) is None:
                    ms = p["strips"] * cost.predict(x, part, cost.asked_mhz(x, part))["time_ms"]
                    every[n] = float(D.objective_of(T.resources(x, wl, BOARD), ms, BOARD)["score"])
            assert len(every) > 40 and min(every.values()) == min(every[n] for n in range(clocks[-1]))
    assert min(clocks) == 1 and max(clocks) > 2, "768 of these PEs draw little; of 3,072 at the fastest clock the current is the largest share"


@pytest.mark.parametrize("seed", range(6))
def test_no_design_beats_what_the_target_says_no_design_beats(seed):
    """What the search rests on when it leaves array sizes, families and structures out: least_of_size() and each list of least(), on random layers, some of which can't be
    built whole. The lists are closer and closer."""
    rng, looked, closest = random.Random(seed), 0, 0
    while looked < 60 or closest < 20:
        wl = D.parse_layer(dict(M=rng.choice([1, 8, 64, 128, 512]), C=rng.choice([1, 3, 8, 16, 24, 32, 128, 512]), P=rng.choice([5, 14, 28, 56, 224]), Q=rng.choice([3, 5, 14, 56]),
                                R=rng.choice([1, 2, 3, 5]), S=rng.choice([1, 2, 3, 5])))
        space = T.params(wl)
        size = rng.choice(T.arrays(space, wl))
        every = list(T.families({**space, **{k: [v] for k, v in size.items()}}, wl))
        for q, cuts in rng.sample(every, min(4, len(every))):
            bounds = list(T.least((q, cuts), space, wl, BOARD))
            best = [min(score(*x) for x in T.least_of_size(size, space, wl, BOARD)), *(min(score(*x) for pairs in lists for x in pairs) for lists in bounds)]
            assert all(a <= b * (1 + 1e-5) for a, b in zip(best, best[1:])) and all(len(lists) in (1, len(cuts)) for lists in bounds)
            for k in rng.sample(range(len(cuts)), min(3, len(cuts))):
                g = T.grid({**q, **cuts[k]}, space, wl, BOARD)
                time_ms = np.broadcast_to(g.time_ms, g.shape).ravel()
                for i in (int(time_ms.argmin()), rng.randrange(g.points), rng.randrange(g.points)):
                    need = T.resources(g.point(i), wl, BOARD)
                    for lists in bounds:
                        assert any(ms <= time_ms[i] * (1 + 1e-12) and all(need[r] >= v for r, v in needs.items()) for ms, needs in lists[k % len(lists)])
                looked, closest = looked + 1, closest + (len(bounds) == 3)


def score(ms, needs):
    return float(D.time_per_free_board(ms, max(D.shares_of(needs, BOARD).values())))


# the parameters only the position flow has, at their defaults; its form, with the few values that are left to it
ONE_SET = dict(m_groups=[1], split=[""])
NO_FLOW = {n: [KNOB_DEFAULTS[n]] for n in T.FLOW_ONLY + ("fused_lut_lanes", "drain_blocks", "narrow_links", "shared_ports")}
FLOW = dict(NO_FLOW, block_W=[2], grp_ctrl=["flow"], drain_body=["flow"], linear=[True], stream_last=[True], link_bits=[0], reduce=["drain"],
            pe=["vendor"], link_registers=[True])
STREAMS = dict(FLOW, port_loaders=[True], port_streams=[True], line=[1], wline=[1], wline_count=[4], fused_sum=[False, True], unit_cycles=[1, 5],
               narrow_links=[False, True], shared_ports=[False, True], drain_blocks=[False, True])


@pytest.mark.parametrize("some", [
    dict(NO_FLOW, link_registers=[False], p_out=[1]),
    dict(FLOW, m_groups=[1, 2, 3], split=["", "4x1x1", "2x3x1", "2x1x3"], unit_cycles=[1, 5], port_loaders=[False, True], drains_per_word=[1, 2],
         col_positions=[1, 2], p_out=[1, 2]),
    dict(STREAMS, m_groups=[1, 2], col_positions=[1, 2], drains_per_word=[1, 2], fused_lut_lanes=[0, 8], p_out=[1]),
    dict(STREAMS, m_groups=[1, 2], col_positions=[1, 2], drains_per_word=[1, 8], fused_sum=[True], unit_cycles=[1], weights_on_demand=[True], narrow_pixels=[False, True],
         one_state=[False, True], one_state_ports=[False, True], strips=[1, 2], p_out=[1])], ids=["one set", "sets and splits", "streams", "one state"])
def test_the_structures_hold_every_legal_point_once(some):
    """points() (structures x sizings) against legal() over the whole product, on a space small enough to walk. Left out are only
    a split that is the one of "", and the clocks that only cost time (the test above)."""
    wl = LAYERS["512"]
    space = dict(T.params(wl), groups=[4, 6], cols=[7], block_W=[2, 8, 10, 16], line=[1, 2], wline=[1, 8], p_w=[1, 2, 3],
                 grp_lut_adders=[0, 9], link_bits=[0, 160], slower=[0])
    space.update(some)
    want = {T.key(p) + p["drain_body"] for p in (dict(zip(space, v)) for v in itertools.product(*space.values()))
            if T.legal(p, wl) is None and p["split"] != {4: "4x1x1", 6: "2x3x1"}[p["groups"]]}
    got = [T.key(p) + p["drain_body"] for p in T.points(space, wl)]
    assert len(got) == len(set(got)) > 1_000 and set(got) == want


SMALL_SPACES = [
    ("128", dict(NO_FLOW, groups=[2, 4], cols=[7, 8], block_W=[2, 16], line=[1, 4], wline=[1, 4], wline_count=[4], p_w=[1], link_bits=[0], grp_lut_adders=[0, 6],
                 pe=["vendor"], masters_per_afeed=[2], p_out=[1], link_registers=[False])),
    ("512", dict(FLOW, port_loaders=[False, True], unit_cycles=[1, 5], groups=[4, 8], cols=[7], line=[1, 16], wline=[8, 32], grp_lut_adders=[0, 3], p_w=[2, 4, 8])),
    ("small", dict(NO_FLOW, groups=[2, 3], cols=[4, 8], block_W=[8, 16], line=[1, 8], wline=[1, 4], wline_count=[4], p_w=[1], grp_lut_adders=[0], p_out=[1, 2],
                   link_registers=[False])),
    ("small", dict(FLOW, groups=[3, 6], cols=[2, 4], m_groups=[1, 2, 3], line=[1, 8], wline=[4], p_w=[1, 6], grp_lut_adders=[0], unit_cycles=[5], p_out=[1, 2])),
    ("small", dict(STREAMS, groups=[3], cols=[2, 4], m_groups=[1, 2], col_positions=[1, 2], unit_cycles=[1], p_w=[1, 3], p_out=[1, 2], grp_lut_adders=[0],
                   drains_per_word=[1, 2])),
    ("large", dict(STREAMS, groups=[4], cols=[6, 8], m_groups=[2, 4], fused_sum=[True], unit_cycles=[1], grp_lut_adders=[0], p_w=[1, 2], p_out=[2], drains_per_word=[4],
                   split=["", "1x1x1"], drain_blocks=[False], masters_per_afeed=[1], afeed_memory=["unaligned"], weights_on_demand=[True], one_state=[True],
                   one_state_ports=[True], strips=[1, 2, 3, 5, 9, 13, 14, 16])),
    ("512", dict(STREAMS, groups=[4], cols=[8, 9], m_groups=[2, 4], fused_sum=[True], unit_cycles=[1], grp_lut_adders=[0], p_w=[1, 4], p_out=[1, 2], split=[""],
                 drains_per_word=[2, 4, 8], drain_blocks=[False], masters_per_afeed=[1], afeed_memory=["unaligned"], weights_on_demand=[True], one_state=[True],
                 one_state_ports=[True], strips=[1, 2, 3, 4, 7])),
    ("512", dict(STREAMS, groups=[4], cols=[8, 16], m_groups=[1, 2], col_positions=[1], fused_sum=[True], unit_cycles=[1], grp_lut_adders=[0], p_w=[1, 4], p_out=[1, 4], split=[""],
                 drains_per_word=[2, 8], drain_blocks=[False], masters_per_afeed=[1], afeed_memory=["unaligned"], weights_on_demand=[True], one_state=[True],
                 one_state_ports=[True], strips=[1, 2], tiles=[1, 3, 7], m_inside=[False, True])),
]


@pytest.mark.parametrize("objective", list(D.OBJECTIVES))
@pytest.mark.parametrize("layer, some", SMALL_SPACES, ids=["128", "512", "small", "sets", "streams", "strips", "strips of few rows", "both orders"])
def test_the_search_chooses_what_visiting_every_point_chooses(layer, some, objective):
    wl = LAYERS[layer]
    space = dict(T.params(wl), **some)
    ref = D.explore(T, wl, BOARD, BUDGET, space=space, objective=objective)
    r = search(T, wl, BOARD, BUDGET, space=space, objective=objective, workers=4)
    strip = lambda es: [(e["key"], e["time_ms"], e["score"], e["resources"], e["clock_mhz"]) for e in es]
    assert ref["counts"]["mapped"] > 50
    assert strip(r["ranking"]) == strip([e for e in ref["ranking"] if D.order_of(e) == D.order_of(ref["ranking"][0])])
    # the best design of each of the best array sizes is the reference's
    sizes = {}
    for e in ref["ranking"]:
        sizes.setdefault(tuple(e["params"][n] for n in T.ARRAY), e["key"])
    assert [(tuple(a["array"].values()), a["best"]["key"]) for a in r["arrays"]] == list(sizes.items())[:1 + RUNNER_UPS] and all(a["settled"] for a in r["arrays"])
    assert r["counts"]["array sizes"] == len(T.arrays(space, wl)) and 0 < r["counts"]["structures searched"] <= len(list(T.structures(space, wl)))


def test_of_the_designs_with_the_same_score_the_smallest_is_chosen():
    """Many designs have the same time and the same largest share, where that is the memory ports' or the wires': how their modules are built changes neither."""
    wl = LAYERS["small"]
    space = dict(T.params(wl), **dict(STREAMS, groups=[6], cols=[4], m_groups=[1], p_w=[6], p_out=[4], masters_per_afeed=[2], narrow_links=[False], port_streams=[True],
                                      port_loaders=[True], weights_on_demand=[True], fused_sum=[True], unit_cycles=[1], grp_lut_adders=[0], split=[""],
                                      drains_per_word=[1, 2], fused_lut_lanes=[0, 8, 16], afeed_memory=["copies", "parity"]))
    ref = D.explore(T, wl, BOARD, BUDGET, space=space)["ranking"]
    alike = [e for e in ref if round(e["score"], 9) == round(ref[0]["score"], 9)]
    assert len(alike) > 10 and len({D.order_of(e) for e in alike}) > 10
    r = search(T, wl, BOARD, BUDGET, space=space, workers=4)
    assert [e["key"] for e in r["ranking"]] == [e["key"] for e in alike if D.order_of(e) == D.order_of(ref[0])]


def test_a_grid_that_disagrees_with_factorflow_is_refused(monkeypatch):
    real = T.grid

    def wrong(*a):
        g = real(*a)
        if all(g.shape):
            g.time_ms = g.time_ms * 1.001
        return g
    monkeypatch.setattr(T, "grid", wrong)
    wl = LAYERS["small"]
    with pytest.raises(D.TargetError, match="grid says"):
        search(T, wl, BOARD, BUDGET, space=dict(T.params(wl), **SMALL_SPACES[2][1]), workers=2)


def test_a_bound_that_a_grid_contradicts_is_refused(monkeypatch):
    real = T.least

    def wrong(*a):
        return ([[(ms * 2, needs) for ms, needs in pairs] for pairs in lists] for lists in real(*a))
    monkeypatch.setattr(T, "least", wrong)
    with pytest.raises(D.TargetError, match="the target says that no design"):
        search(T, LAYERS["large"], BOARD, BUDGET, space=dict(T.params(LAYERS["large"]), **SMALL_SPACES[5][1]), workers=2)


def folder(d):
    return {str(p.relative_to(d)): p.read_bytes() for p in d.rglob("*") if p.is_file()}


def test_no_array_size_is_left_out_of_the_report_in_silence(monkeypatch):
    """If the search gives up on a size before it has found a design that can be built, and one could still come before the last that is shown, the report says so; but never on a size
    of which a design is known."""
    layer, some = SMALL_SPACES[3]
    wl = LAYERS[layer]
    space = dict(T.params(wl), **some)
    whole = search(T, wl, BOARD, BUDGET, space=space, workers=2)
    monkeypatch.setattr("search.RUNNER_UP_TRIES", 0)
    monkeypatch.setattr("search.SCOUTS", (32, 1))
    r = search(T, wl, BOARD, BUDGET, space=space, workers=2)
    shown = {tuple(a["array"].values()): a for a in r["arrays"]}
    assert r["ranking"][0]["key"] == whole["ranking"][0]["key"] and any(a["best"] is None for a in shown.values())
    for a in whole["arrays"]:
        b = shown[tuple(a["array"].values())]
        assert (b["best"] is None and not b["settled"]) or b["best"]["key"] == a["best"]["key"]


@pytest.mark.slow
def test_the_result_does_not_depend_on_the_number_of_processes(tmp_path):
    (tmp_path / "config.json").write_text(json.dumps({"workload": dict(zip("MCPQRS", (128, 128, 28, 28, 3, 3))), "precision": "fp32",
                                                      "board": "alveo-u55c"}))
    outs = []
    for n in (5, 16):
        r = subprocess.run([sys.executable, "diagnose.py", str(tmp_path / "config.json"), "--out", str(tmp_path / str(n)), "--workers",
                            str(n), "--pin", "groups=4,8", "--pin", "cols=7,8"], cwd=FF_DIR, capture_output=True, text=True, timeout=1800)
        assert r.returncode == 0, r.stdout[-1500:] + r.stderr[-1500:]
        outs.append(folder(tmp_path / str(n)))
    assert outs[0] == outs[1] and set(outs[0]) == {"ff_arch.json", "check/ff_arch.json", "SUMMARY.txt", "search.json"}
