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
from targets.rowsplit import target as T

LAYERS = {n: D.parse_layer(dict(zip("MCPQRS", v))) for n, v in
          {"64": (64, 64, 56, 56, 3, 3), "128": (128, 128, 28, 28, 3, 3), "512": (512, 512, 7, 7, 3, 3),
           "taps": (24, 32, 14, 10, 5, 1), "small": (32, 64, 8, 8, 3, 3)}.items()}
BOARD = T.board("alveo-u55c")
BUDGET = D.budget_from_board(BOARD)


def some_structures(wl, space, n, seed=1):
    rng = random.Random(seed)
    space = dict(space, groups=rng.sample(space["groups"], min(3, len(space["groups"]))), cols=rng.sample(space["cols"], 3))
    qs = list(T.structures(space, wl))
    return space, rng.sample(qs, min(n, len(qs)))


@pytest.mark.parametrize("wl", LAYERS.values(), ids=LAYERS)
def test_a_grid_is_the_point_functions(wl):
    space, qs = some_structures(wl, T.params(wl), 40)
    rng = random.Random(2)
    assert qs
    for q in qs:
        g = T.grid(q, space, wl, BOARD, True)
        assert g.points == np.prod(g.shape)
        for i in rng.sample(range(g.points), min(6, g.points)):
            p = g.point(i)
            assert T.legal(p, wl) is None and set(p) == set(space)
            need = T.resources(p, wl, BOARD)
            assert {r: float(np.broadcast_to(v, g.shape).flat[i]) for r, v in g.resources.items()} == need
            assert np.broadcast_to(g.time_ms, g.shape).flat[i] == pytest.approx(T.predict(p, wl)["time_ms"], rel=1e-12)


def test_the_structures_hold_every_legal_point_once():
    """points() (structures x sizings) against legal() over the whole product, on a space small enough to walk."""
    import itertools
    wl = LAYERS["512"]
    space = dict(T.params(wl), groups=[4, 6], cols=[7], block_W=[2, 8, 10, 16], line=[1, 2], wline=[1, 8], p_w=[1, 2, 3],
                 clock_mhz=[100, 120], grp_lut_adders=[0, 9], link_bits=[0, 160])
    want = {T.key(p) + p["drain_body"] for p in (dict(zip(space, v)) for v in itertools.product(*space.values()))
            if T.legal(p, wl) is None}
    got = [T.key(p) + p["drain_body"] for p in T.points(space, wl)]
    assert len(got) == len(set(got)) > 1_000 and set(got) == want


SMALL_SPACES = [
    ("128", dict(groups=[2, 4], cols=[7, 8], block_W=[8, 16], wline=[1, 4], p_w=[1, 2], clock_mhz=[90, 100, 110], grp_lut_adders=[0, 6])),
    ("512", dict(groups=[4, 8], cols=[7], block_W=[2], wline=[8, 32], clock_mhz=[100, 110, 120], grp_lut_adders=[0, 3], p_w=[2, 4, 8])),
    ("small", dict(groups=[2, 3], cols=[4, 8], block_W=[8, 16], wline=[1, 4], p_w=[1], clock_mhz=[100], grp_lut_adders=[0])),
]


@pytest.mark.parametrize("objective", list(D.OBJECTIVES))
@pytest.mark.parametrize("layer, some", SMALL_SPACES, ids=[x[0] for x in SMALL_SPACES])
def test_the_search_chooses_what_visiting_every_point_chooses(layer, some, objective):
    wl = LAYERS[layer]
    space = dict(T.params(wl), **some)
    ref = D.explore(T, wl, BOARD, BUDGET, space=space, objective=objective)
    r = search(T, wl, BOARD, BUDGET, space=space, objective=objective, workers=4)
    strip = lambda es: [(e["key"], e["time_ms"], e["score"], e["resources"], e["evidence"]) for e in es if e["equal"]]
    assert ref["counts"]["mapped"] > 50 and strip(r["ranking"]) == strip(ref["ranking"])
    assert r["counts"]["points"] == ref["counts"]["points"]
    # the best design of each array size is the reference's
    for a in r["arrays"]:
        mine = [e for e in ref["ranking"] if all(e["params"][k] == v for k, v in a["array"].items())]
        assert a["best"] is None or a["best"]["score"] == min(e["score"] for e in mine)


def test_an_evidence_floor_is_respected():
    wl = LAYERS["64"]
    space = dict(T.params(wl), groups=[4], cols=[8], block_W=[16], clock_mhz=[80, 100], grp_ctrl=["nested"], drain_body=["shipped"],
                 grp_coalesce=[False], grp_zero_reset=[False])
    r = search(T, wl, BOARD, BUDGET, "measured", space, workers=2)
    assert r["ranking"] and all(set(e["evidence"].values()) == {"measured"} for e in r["ranking"])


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
