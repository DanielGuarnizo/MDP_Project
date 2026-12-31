"""The search (search.py) is exact: over the row-split space its grids say what the target's own functions and FactorFlow
say, and it chooses what the point-by-point reference (design_space.explore) chooses, whatever the number of processes."""
import json
import random
import subprocess
import sys

import numpy as np
import pytest

from .common import FF_DIR
import design_space as D
from search import search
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


@pytest.mark.parametrize("wl", [LAYERS["large"], LAYERS["128"], LAYERS["512"], D.parse_layer(dict(M=1024, C=64, P=45, Q=30, R=3, S=3)),
                                D.parse_layer(dict(M=2048, C=32, P=40, Q=16, R=1, S=1))], ids=["large", "128", "512", "many outputs", "one tap"])
def test_no_number_of_strips_beats_the_least_time_of_fewer(wl):
    """What the search rests on when it leaves strips out: .least_ms, also from a number of strips with rows below the layer's."""
    space = dict(T.params(wl), groups=[2, 4], cols=[4, 8, 13], m_groups=[1, 4], one_state_ports=[True], one_state=[True], fused_sum=[True], port_streams=[True])
    alike = {}
    for q in T.structures(space, wl):
        alike.setdefault(tuple(v for n, v in q.items() if n != "strips"), []).append(q)
    assert max(map(len, alike.values())) > 3
    for some in random.Random(3).sample(list(alike.values()), 12):
        grids = [T.grid(q, space, wl, BOARD) for q in some]
        for i, g in enumerate(grids):
            assert all((x.time_ms >= g.least_ms * (1 - 1e-12)).all() for x in grids[i:]) and (g.least_ms <= g.time_ms * (1 + 1e-12)).all()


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
    a flow whose feeder has "unaligned" memories, which can be built and is worse in every way (one of one state has no other name for its own), a
    split that is the one of "", and the clocks that only cost time (the test above)."""
    import itertools
    wl = LAYERS["512"]
    space = dict(T.params(wl), groups=[4, 6], cols=[7], block_W=[2, 8, 10, 16], line=[1, 2], wline=[1, 8], p_w=[1, 2, 3],
                 grp_lut_adders=[0, 9], link_bits=[0, 160], slower=[0])
    space.update(some)
    want = {T.key(p) + p["drain_body"] for p in (dict(zip(space, v)) for v in itertools.product(*space.values()))
            if T.legal(p, wl) is None and not (p["grp_ctrl"] == "flow" and p["afeed_memory"] == "unaligned" and not p["one_state_ports"])
            and p["split"] != {4: "4x1x1", 6: "2x3x1"}[p["groups"]]}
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
]


@pytest.mark.parametrize("objective", list(D.OBJECTIVES))
@pytest.mark.parametrize("layer, some", SMALL_SPACES, ids=["128", "512", "small", "sets", "streams", "strips", "strips of few rows"])
def test_the_search_chooses_what_visiting_every_point_chooses(layer, some, objective):
    wl = LAYERS[layer]
    space = dict(T.params(wl), **some)
    ref = D.explore(T, wl, BOARD, BUDGET, space=space, objective=objective)
    r = search(T, wl, BOARD, BUDGET, space=space, objective=objective, workers=4)
    strip = lambda es: [(e["key"], e["time_ms"], e["score"], e["resources"], e["clock_mhz"]) for e in es]
    assert ref["counts"]["mapped"] > 50
    assert strip(r["ranking"]) == strip([e for e in ref["ranking"] if round(e["score"], 9) == round(ref["ranking"][0]["score"], 9)])
    assert (r["counts"]["points"] < ref["counts"]["points"]) if r["counts"]["structures with less memory"] else r["counts"]["points"] == ref["counts"]["points"]
    # the best design of each array size is the reference's
    for a in r["arrays"]:
        mine = [e for e in ref["ranking"] if all(e["params"][k] == v for k, v in a["array"].items())]
        assert a["best"] is None or not a["settled"] or a["best"]["score"] == min(e["score"] for e in mine)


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


def folder(d):
    return {str(p.relative_to(d)): p.read_bytes() for p in d.rglob("*") if p.is_file()}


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
