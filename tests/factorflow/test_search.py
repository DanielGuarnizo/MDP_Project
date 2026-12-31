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

LAYERS = {n: D.parse_layer(dict(zip("MCPQRS", v))) for n, v in
          {"64": (64, 64, 56, 56, 3, 3), "128": (128, 128, 28, 28, 3, 3), "512": (512, 512, 7, 7, 3, 3),
           "taps": (24, 32, 14, 10, 5, 1), "small": (32, 64, 8, 8, 3, 3)}.items()}
BOARD = T.board("alveo-u55c")
BUDGET = D.budget_from_board(BOARD)


def some_structures(wl, space, n, seed=1):
    rng = random.Random(seed)
    space = dict(space, groups=rng.sample(space["groups"], min(3, len(space["groups"]))), cols=rng.sample(space["cols"][:32], 3), m_groups=[1, 2, 5])
    qs = list(T.structures(space, wl))
    return space, rng.sample(qs, min(n, len(qs)))


@pytest.mark.parametrize("wl", LAYERS.values(), ids=LAYERS)
def test_a_grid_is_the_point_functions(wl):
    """The resources exactly; the time with the clock no floorplan can beat, which is never above the built design's."""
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
            assert at_best == pytest.approx(cost.predict(p, wl, cost.asked_mhz(p, wl))["time_ms"], rel=1e-12)
        e = D.evaluate(T, p, wl, BOARD, {})
        assert isinstance(e, str) or e["time_ms"] >= at_best * (1 - 1e-9)
        least = float(np.broadcast_to(g.wires, g.shape).flat[i])
        assert max(floorplan.wires_of(floorplan.place(p, wl)).values()) >= least > 0.23


@pytest.mark.parametrize("some", [
    dict(m_groups=[1], split=[""]),
    dict(m_groups=[1, 2, 3], split=["", "4x1x1", "2x3x1", "2x1x3"], block_W=[2], grp_ctrl=["flow"], drain_body=["flow"], link_bits=[0],
         reduce=["drain"], pe=["vendor"])], ids=["one set", "sets and splits"])
def test_the_structures_hold_every_legal_point_once(some):
    """points() (structures x sizings) against legal() over the whole product, on a space small enough to walk. Left out are only
    a flow whose feeder has "unaligned" memories, which can be built and is worse in every way, and a split that is the one of ""."""
    import itertools
    wl = LAYERS["512"]
    space = dict(T.params(wl), groups=[4, 6], cols=[7], block_W=[2, 8, 10, 16], line=[1, 2], wline=[1, 8], p_w=[1, 2, 3],
                 grp_lut_adders=[0, 9], link_bits=[0, 160])
    space.update(some)
    want = {T.key(p) + p["drain_body"] for p in (dict(zip(space, v)) for v in itertools.product(*space.values()))
            if T.legal(p, wl) is None and not (p["grp_ctrl"] == "flow" and p["afeed_memory"] == "unaligned")
            and p["split"] != {4: "4x1x1", 6: "2x3x1"}[p["groups"]]}
    got = [T.key(p) + p["drain_body"] for p in T.points(space, wl)]
    assert len(got) == len(set(got)) > 1_000 and set(got) == want


ONE_SET = dict(m_groups=[1], split=[""])
SMALL_SPACES = [
    ("128", dict(groups=[2, 4], cols=[7, 8], block_W=[2, 8, 16], line=[1, 4], wline=[1, 4], p_w=[1], link_bits=[0], grp_lut_adders=[0, 6], **ONE_SET)),
    ("512", dict(groups=[4, 8], cols=[7], block_W=[2], wline=[8, 32], grp_lut_adders=[0, 3], p_w=[2, 4, 8], **ONE_SET)),
    ("small", dict(groups=[2, 3], cols=[4, 8], block_W=[8, 16], wline=[1, 4], p_w=[1], grp_lut_adders=[0], **ONE_SET)),
    ("small", dict(groups=[3, 6], cols=[2, 4], m_groups=[1, 2, 3], block_W=[2], line=[1, 8], wline=[4], p_w=[1, 6], pe=["vendor"],
                   grp_lut_adders=[0], unit_cycles=[5], p_out=[1, 2])),
]


@pytest.mark.parametrize("objective", list(D.OBJECTIVES))
@pytest.mark.parametrize("layer, some", SMALL_SPACES, ids=["128", "512", "small", "sets"])
def test_the_search_chooses_what_visiting_every_point_chooses(layer, some, objective):
    wl = LAYERS[layer]
    space = dict(T.params(wl), **some)
    ref = D.explore(T, wl, BOARD, BUDGET, space=space, objective=objective)
    r = search(T, wl, BOARD, BUDGET, space=space, objective=objective, workers=4)
    strip = lambda es: [(e["key"], e["time_ms"], e["score"], e["resources"], e["clock_mhz"]) for e in es]
    assert ref["counts"]["mapped"] > 50
    assert strip(r["ranking"]) == strip([e for e in ref["ranking"] if round(e["score"], 9) == round(ref["ranking"][0]["score"], 9)])
    assert r["counts"]["points"] == ref["counts"]["points"]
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
