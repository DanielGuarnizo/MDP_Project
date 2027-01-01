"""Choosing a design (design_space.py, search.py, choose.py, diagnose.py) on a toy target, independent of any hardware:
the target interface, the budget, the refusals, the objective with its tie, and the diagnostic command.
"""
import contextlib
import io
import json
import subprocess
import sys
from types import SimpleNamespace

import numpy as np
import pytest

from .common import FF_DIR

TOY = '''
from types import SimpleNamespace
from computations import conv_coupling_with_stride_and_batches as COUPLING
from levels import MemLevel, FanoutLevel, ComputeLevel
from arch import Arch

NAME = "toy"

def params(workload):
    return {"mesh": [1, 2, 3, 4, 8, 16], "clock_mhz": [100, 200],
            "variant": ["plain", "larger", "unroutable"], "label": ["x", "y"]}

def legal(p, wl):
    return None if wl["M"] % p["mesh"] == 0 else "mesh must divide M"

def board(name):
    if name != "toyboard":
        raise KeyError(f"unknown board {name!r}")
    return SimpleNamespace(name="toyboard", device={"lut": 1000}, usable={"lut": 0.9},
                           fixed_limits={"ports": 4})

def key(p):
    return f"mesh{p['mesh']}/{p['clock_mhz']}MHz/{p['variant']}/{p['label']}"

def build(p, wl, bd):
    dims = COUPLING.dims
    full = lambda first: list(first) + [d for d in dims if d not in first]
    arch = Arch([
        MemLevel(name="DRAM", size=2**64-1, value_access_energy=1.0, read_bandwidth=64,
                 write_bandwidth=64, dataflow_constraints=full(["M"]), bypasses=[]),
        FanoutLevel(name="Cols", mesh=p["mesh"], dims=["M"], factors_constraints={"M": p["mesh"]}),
        MemLevel(name="Registers", size=4, value_access_energy=0.1, read_bandwidth=2,
                 write_bandwidth=2, dataflow_constraints=full([]),
                 factors_constraints={d: 1 for d in dims}, bypasses=[]),
        ComputeLevel(name="Compute", mesh=1, compute_energy=1.0, cycles=1),
    ], coupling=COUPLING, name="toy")
    arch.resources = {"lut": 100 * p["mesh"] + (1 if p["variant"] == "larger" else 0), "ports": 1}
    arch.clock_mhz = p["clock_mhz"]
    arch.fixed_cycles = 50
    arch.refused = "more wires than the chip has" if p["variant"] == "unroutable" else None
    return arch

'''
LAYER = {"M": 16, "C": 4, "P": 4, "Q": 4, "R": 1, "S": 1,
         "N": 1, "Pstride": 1, "Qstride": 1, "Rdilation": 1, "Sdilation": 1}


@pytest.fixture
def toy(tmp_path):
    path = tmp_path / "toy.py"
    path.write_text(TOY)
    return path


@pytest.fixture
def T():
    """FactorFlow's design_space module, with every Setting restored afterwards."""
    import design_space
    from settings import Settings
    saved = {k: getattr(Settings, k) for k in dir(Settings)
             if not k.startswith("__") and not callable(getattr(Settings, k))}
    yield design_space
    with contextlib.redirect_stdout(io.StringIO()):
        for k, v in saved.items():
            setattr(Settings, k, v)


def explore(T, toy, budget_over=None, space=None, **kw):
    target = T.load_target(str(toy))
    bd = target.board("toyboard")
    sp = {**T.target_params(target, LAYER), **(space or {})}
    return T.explore(target, dict(LAYER), bd, T.budget_from_board(bd, budget_over), space=sp, **kw)


def test_the_budget_is_what_a_design_can_use_of_the_board(T, toy):
    bd = T.load_target(str(toy)).board("toyboard")
    assert T.budget_from_board(bd) == {"lut": 900, "ports": 4}
    assert T.budget_from_board(bd, {"lut": 500}) == {"lut": 500, "ports": 4}
    assert T.budget_from_board(bd, None, 0.5)["lut"] == 500


def test_every_point_gets_a_status_with_its_reason(T, toy):
    r = explore(T, toy)
    c = r["counts"]
    assert c["points"] == 6 * 2 * 3 * 2
    assert r["excluded"]["illegal"] == {"mesh must divide M": 2 * 3 * 2}          # mesh 3 does not divide M = 16
    assert r["excluded"]["over budget"] == {"over budget: lut": 3 * 2 * 2}        # mesh 16: 1,600 LUT > 900
    assert r["excluded"]["refused"] == {"more wires than the chip has": 4 * 2 * 2}         # what only building it tells
    assert c["mapped"] == c["points"] - c["illegal"] - c["refused"] - c["over budget"] == 4 * 2 * 2 * 2


# ------------------------------------------------------------------ the objective
def _e(T, key, t, share, lut=0):
    bd = SimpleNamespace(device={"dsp": 1000})
    need = {"dsp": share * 1000}
    return {"key": key, "time_ms": t, "resources": {"lut": lut, **need}, **T.objective_of(need, t, bd)}


def test_the_objective_is_the_time_over_what_the_largest_share_leaves_shell_included(T):
    bd = SimpleNamespace(device={"lut": 1000, "ff": 2000, "dsp": 100, "bram": 10, "uram": 5},
                         shell={"lut": 100, "ff": 200}, share_resources=("lut", "ff", "dsp", "bram"))
    e = T.objective_of({"lut": 300, "ff": 1200, "dsp": 20, "bram": 1, "uram": 5, "bundles": 3}, 2.0, bd)
    assert e["shares"] == {"lut": 0.3, "ff": 0.6, "dsp": 0.2, "bram": 0.1}       # the registers count; what isn't listed doesn't
    assert (e["share"], e["binding_resource"], e["score"]) == (0.6, "ff", 2.0 / (1 - 0.6))
    bare = SimpleNamespace(device={"lut": 1000})
    assert T.objective_of({"lut": 250, "ports": 1}, 1.0, bare)["share"] == 0.25
    with pytest.raises(T.TargetError):
        T.objective_of({"lut": 0, "ff": 0, "dsp": 0, "bram": 0}, 1.0, bd)
    # nothing left, or less than nothing: no design is worse, whatever its time
    assert T.objective_of({"lut": 1000}, 1.0, bare)["score"] == T.objective_of({"lut": 1200}, 0.1, bare)["score"] == float("inf")
    assert list(T.OBJECTIVES[T.OBJECTIVE](np.array([1.0, 2.0, 3.0]), np.array([0.5, 1.0, 1.5]))) == [2.0, float("inf"), float("inf")]


@pytest.mark.parametrize("T0, W, n", [(0.0, 1.0, 40), (0.0, 1000.0, 40), (0.25, 1.0, 14.330), (0.25, 10.0, 29.282)])
def test_every_layer_has_one_best_size(T, T0, W, n):
    """The formula at the top of design_space.py. A size of 0.01 of the board, the shell 0.2 of it: without a start the best array
    takes half of what the shell leaves, however long the layer is, and with one it is smaller, the more so the shorter the layer."""
    B0, u = 0.2, 0.01
    best = W / T0 * ((1 + (1 - B0) * T0 / (W * u)) ** 0.5 - 1) if T0 else (1 - B0) / (2 * u)
    assert best == pytest.approx(n, abs=1e-3)
    bd = SimpleNamespace(device={"lut": 1.0})
    v = [T.objective_of({"lut": B0 + u * best * x}, T0 + W / (best * x), bd)["score"] for x in (0.25, 0.5, 0.8, 1, 1.25, 1.5, 1.9)]
    assert v[:4] == sorted(v[:4], reverse=True) and v[3:] == sorted(v[3:]) and len(set(v)) == len(v)


def test_units_and_the_shell_change_no_choice(T):
    """Time in seconds, or the free board counted from what the shell leaves, multiply every score by the same number."""
    f = T.OBJECTIVES[T.OBJECTIVE]
    designs = [(4.0, 0.25), (1.04, 0.9), (2.0, 0.51), (1.2, 0.7)]
    assert all(f(t * 1e-3, s) == pytest.approx(f(t, s) * 1e-3) for t, s in designs)
    order = sorted(designs, key=lambda d: f(*d))
    assert order == sorted(designs, key=lambda d: d[0] / ((1 - d[1]) / (1 - 0.2)))


def test_the_u55c_counts_everything_a_design_can_run_out_of(T):
    from boards import get_board
    bd = get_board("alveo-u55c")
    assert set(bd.share_resources) == {"lut", "ff", "bram", "dsp", "bundles", "milliamps"}
    # a design can use 70% of the LUTs: 756,792 of them are a larger share of the board than 25 of its 32 memory channels
    need = {"lut": 756_792, "ff": 721_968, "bram": 710, "dsp": 4_324, "bundles": 25}
    e = T.objective_of(need, 1.0, bd)
    assert e["share"] == pytest.approx(756_792 / (0.70 * 1_303_680)) and e["binding_resource"] == "lut"
    e = T.objective_of({**need, "bundles": 28}, 1.0, bd)
    assert (e["share"], e["binding_resource"]) == (28 / 32, "bundles")
    # the current is not usable in part: the platform's budget already has the margin it wants
    e = T.objective_of({**need, "milliamps": 90_000}, 1.0, bd)
    assert (e["share"], e["binding_resource"]) == (0.9, "milliamps")


def test_the_smallest_time_per_free_board_is_first(T):
    es = [_e(T, "small", 4.0, 0.25), _e(T, "full", 0.1, 1.0), _e(T, "best", 1.99, 0.5), _e(T, "fast", 1.0, 0.76)]
    assert [(e["key"], e["rank"]) for e in T.rank(es)] == [("best", 1), ("fast", 2), ("small", 3), ("full", 4)]
    # the same score: less of all the resources together, then the key
    a, b, c = _e(T, "z", 1.0, 0.5), _e(T, "y", 1.0, 0.5), _e(T, "w", 1.0, 0.5)
    c["shares"], c["resources"] = {**c["shares"], "another": 0.4}, {**c["resources"], "another": 4}
    a["shares"] = {**a["shares"], "wires": 0.1}               # known only once a design is built: they don't count here
    assert [e["key"] for e in T.rank([a, b, c])] == ["y", "z", "w"]


def test_explore_ranks_by_the_objective(T, toy):
    r = explore(T, toy)["ranking"]
    assert [e["score"] for e in r] == sorted(e["score"] for e in r)
    for e in r:
        assert e["share"] == max(e["shares"].values()) and e["shares"]["lut"] == e["resources"]["lut"] / 900      # of the 1000, 900 can be used
        assert e["score"] == pytest.approx(e["time_ms"] / (1 - e["share"]))
        assert e["time_ms"] == pytest.approx((e["latency_cycles"] + 50) / (e["clock_mhz"] * 1e3))
    t = explore(T, toy, objective="time")["ranking"]
    # "larger" has the same time and one more LUT; label y has the same time and LUT
    assert [e["key"] for e in t[:4]] == ["mesh8/200MHz/plain/x", "mesh8/200MHz/plain/y", "mesh8/200MHz/larger/x",
                                         "mesh8/200MHz/larger/y"]


# ------------------------------------------------------------------ mapping
def test_identical_architectures_are_mapped_once(T, toy):
    r = explore(T, toy)
    # clock, variant and label change only annotations: one architecture per mesh 1, 2, 4, 8
    assert r["counts"]["architectures mapped"] == 4


def test_a_target_without_a_grid_is_searched_point_by_point(T, toy):
    from search import search
    target = T.load_target(str(toy))
    bd = target.board("toyboard")
    r = search(target, dict(LAYER), bd, T.budget_from_board(bd))
    ref = explore(T, toy)["ranking"]
    assert [e["key"] for e in r["ranking"]] == [e["key"] for e in ref if e["score"] == pytest.approx(ref[0]["score"], abs=1e-9)]


# ------------------------------------------------------------------ diagnose.py
def diagnose(tmp_path, *args, board="toyboard", out="out"):
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"workload": {k: LAYER[k] for k in "MCPQRS"}, "precision": "fp32", "board": board}))
    r = subprocess.run([sys.executable, "diagnose.py", str(cfg), "--out", str(tmp_path / out), *map(str, args)],
                       cwd=FF_DIR, capture_output=True, text=True, timeout=600)
    return r, tmp_path / out


def test_a_diagnostic_run_says_what_it_imposed(tmp_path, toy):
    r, out = diagnose(tmp_path, "--target", toy, "--pin", "mesh=1,2", "--pin", "clock_mhz=150", "--budget", "lut=850",
                      "--objective", "time")
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    s = json.loads((out / "search.json").read_text())
    assert s["kind"] == "diagnostic"
    assert s["imposed"] == {"pinned": {"mesh": ["1", "2"], "clock_mhz": ["150"]}, "budget": {"lut": 850},
                            "objective": "time", "target": "toy.py"}
    assert s["chosen"]["params"] == {"mesh": 2, "clock_mhz": 150, "variant": "plain", "label": "x"}
    assert (out / "SUMMARY.txt").read_text().startswith("DIAGNOSTIC RUN: this is NOT FactorFlow's choice")
    assert not (out / "ff_arch.json").exists()                    # the toy has no spec()


def test_diagnose_refuses_malformed_requests(tmp_path, toy):
    for args, why in ((["--pin", "nope=1"], "no such parameter"), (["--pin", "mesh"], "name=value"),
                      (["--pin", "mesh=x"], "not a number"), (["--budget", "lut=50"], "no design"),
                      (["--utilisation", "2"], "fraction"), (["--workers", "0"], "positive")):
        r, out = diagnose(tmp_path, "--target", toy, *args)
        assert r.returncode == 1 and why in r.stdout, (args, r.stdout)
        assert not (out / "search.json").exists()
    r, _ = diagnose(tmp_path, "--target", toy, board="nope")
    assert r.returncode == 1 and "unknown board" in r.stdout


def test_a_diagnostic_never_overwrites_a_choice(tmp_path, toy):
    out = tmp_path / "out"
    out.mkdir()
    (out / "ff_arch.json").write_text(json.dumps({"provenance": {"kind": "choice"}}))
    r, _ = diagnose(tmp_path, "--target", toy)
    assert r.returncode == 1 and "FactorFlow's own choice" in r.stdout
    assert json.loads((out / "ff_arch.json").read_text())["provenance"]["kind"] == "choice"


def test_the_wires_count_like_any_resource(T):
    from boards import get_board
    bd = get_board("alveo-u55c")
    need = {"lut": 400_000, "ff": 400_000, "bram": 500, "dsp": 2_000, "bundles": 6}
    free, tight = (T.objective_of(need, 2.0, bd, wires={"region wires": 0.1, "boundary wires": x}) for x in (0.1, 0.6))
    assert free["binding_resource"] == "lut" and free["score"] == T.objective_of(need, 2.0, bd)["score"]
    assert (tight["binding_resource"], tight["share"], tight["score"]) == ("boundary wires", 0.6, 2.0 / (1 - 0.6))
