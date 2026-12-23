"""Choosing a design (design_space.py, search.py, choose.py, diagnose.py) on a toy target, independent of any hardware:
the target interface, the budget, the evidence rules, the objective with its tie, and the diagnostic command.
"""
import contextlib
import io
import json
import subprocess
import sys
from types import SimpleNamespace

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
            "variant": ["plain", "risky", "broken"], "label": ["x", "y"]}

def legal(p, wl):
    return None if wl["M"] % p["mesh"] == 0 else "mesh must divide M"

def board(name):
    if name != "toyboard":
        raise KeyError(f"unknown board {name!r}")
    return SimpleNamespace(name="toyboard", device={"lut": 1000}, utilisation_target=0.9,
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
    arch.resources = {"lut": 100 * p["mesh"] + (1 if p["variant"] == "risky" else 0), "ports": 1}
    arch.clock_mhz = p["clock_mhz"]
    arch.fixed_cycles = 50
    arch.evidence = {"mesh": "measured" if p["mesh"] <= 4 else "model",
                     "variant": {"plain": "measured", "risky": "unproven", "broken": "failed"}[p["variant"]]}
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


def test_budget_is_the_whole_device_times_the_utilisation_target(T, toy):
    bd = T.load_target(str(toy)).board("toyboard")
    assert T.budget_from_board(bd) == {"lut": 900, "ports": 4}
    assert T.budget_from_board(bd, {"lut": 500}) == {"lut": 500, "ports": 4}
    assert T.budget_from_board(bd, None, 0.5)["lut"] == 500


def test_every_point_gets_a_status_with_its_reason(T, toy):
    r = explore(T, toy)
    c = r["counts"]
    assert c["points"] == 6 * 2 * 3 * 2
    assert r["excluded"]["illegal"] == {"mesh must divide M": 2 * 3 * 2}          # mesh 3 does not divide M = 16
    assert r["excluded"]["failed"] == {"failed: variant": 5 * 2 * 2}              # every "broken" point, never mapped
    assert r["excluded"]["over budget"] == {"over budget: lut": 2 * 2 * 2}        # mesh 16: 1,600 LUT > 900
    assert c["mapped"] == c["points"] - c["illegal"] - c["failed"] - c["over budget"]


# ------------------------------------------------------------------ the objective
def _e(T, key, t, share, lut=0):
    bd = SimpleNamespace(device={"dsp": 1000})
    need = {"dsp": share * 1000}
    return {"key": key, "time_ms": t, "resources": {"lut": lut}, **T.objective_of(need, t, bd)}


def test_the_objective_is_time_times_the_largest_share_above_the_shell(T):
    bd = SimpleNamespace(device={"lut": 1000, "ff": 2000, "dsp": 100, "bram": 10, "uram": 5},
                         shell={"lut": 100, "ff": 200}, share_resources=("lut", "ff", "dsp", "bram"))
    e = T.objective_of({"lut": 300, "ff": 1200, "dsp": 20, "bram": 1, "uram": 5, "bundles": 3}, 2.0, bd)
    assert e["shares"] == {"lut": 0.2, "ff": 0.5, "dsp": 0.2, "bram": 0.1}       # the registers count; what isn't listed doesn't
    assert (e["share"], e["binding_resource"], e["score"]) == (0.5, "ff", 1.0)
    bare = SimpleNamespace(device={"lut": 1000})
    assert T.objective_of({"lut": 250, "ports": 1}, 1.0, bare)["share"] == 0.25
    with pytest.raises(T.TargetError):
        T.objective_of({"lut": 100, "ff": 200, "dsp": 0, "bram": 0}, 1.0, bd)      # nothing beside the shell


def test_the_u55c_counts_all_four_resources():
    from boards import get_board
    assert set(get_board("alveo-u55c").share_resources) == {"lut", "ff", "bram", "dsp"}


def test_designs_within_the_models_error_are_equal_and_the_fastest_is_first(T):
    assert T.MODEL_ERROR == 0.05
    es = [_e(T, "small", 4.0, 0.25), _e(T, "fast", 1.04, 1.0), _e(T, "too far", 0.53, 2.0), _e(T, "mid", 2.0, 0.51)]
    keys = [e["key"] for e in T.rank(es)]
    # products 1.00, 1.04, 1.06, 1.02: the first, second and fourth are equal, fastest first; 1.06 is not, fast as it is
    assert keys == ["fast", "mid", "small", "too far"]
    assert [e["equal"] for e in T.rank(es)] == [True, True, True, False]
    # the same time: fewer LUT, then the key
    assert [e["key"] for e in T.rank([_e(T, "z", 1.0, 0.5, 5), _e(T, "y", 1.0, 0.5, 5), _e(T, "w", 1.0, 0.5, 9)])] == ["y", "z", "w"]
    # the diagnostic objective is time alone
    assert T.rank([dict(e, score=e["time_ms"]) for e in es], "time")[0]["key"] == "too far"


def test_explore_ranks_by_the_objective(T, toy):
    r = explore(T, toy)["ranking"]
    low = min(e["score"] for e in r)
    for e in r:
        assert e["score"] == pytest.approx(e["time_ms"] * e["resources"]["lut"] / 1000)
        assert e["equal"] == (e["score"] <= low * 1.05)
        assert e["time_ms"] == pytest.approx((e["latency_cycles"] + 50) / (e["clock_mhz"] * 1e3))
    assert r[0]["time_ms"] == min(e["time_ms"] for e in r if e["equal"])
    t = explore(T, toy, objective="time")["ranking"]
    # "risky" has the same time and one more LUT; label y has the same time and LUT
    assert [e["key"] for e in t[:4]] == ["mesh8/200MHz/plain/x", "mesh8/200MHz/plain/y", "mesh8/200MHz/risky/x",
                                         "mesh8/200MHz/risky/y"]


# ------------------------------------------------------------------ evidence, mapping
def test_evidence_filter_keeps_only_points_that_strong(T, toy):
    r = explore(T, toy, evidence_min="measured", objective="time")
    assert {e["params"]["variant"] for e in r["ranking"]} == {"plain"}
    assert r["ranking"][0]["key"] == "mesh4/200MHz/plain/x"
    assert r["counts"]["below evidence"] > 0 and r["counts"]["failed"] == 20
    assert explore(T, toy, evidence_min="failed")["counts"]["failed"] == 0         # diagnostics: refuse nothing


def test_identical_architectures_are_mapped_once(T, toy):
    r = explore(T, toy)
    # clock, variant and label change only annotations: one architecture per mesh 1, 2, 4, 8
    assert r["counts"]["architectures mapped"] == 4


def test_weakest_evidence(T):
    assert T.weakest({"a": "measured", "b": "cosim"}) == "cosim"
    assert T.weakest({"a": "model", "b": "unproven"}) == "unproven"
    assert T.weakest({}) == "measured"
    with pytest.raises(T.TargetError):
        T.weakest({"a": "maybe"})


def test_a_target_without_a_grid_is_searched_point_by_point(T, toy):
    from search import search
    target = T.load_target(str(toy))
    bd = target.board("toyboard")
    r = search(target, dict(LAYER), bd, T.budget_from_board(bd))
    assert [e["key"] for e in r["ranking"]] == [e["key"] for e in explore(T, toy)["ranking"] if e["equal"]]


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
    assert s["equal_designs"][0]["params"] == {"mesh": 2, "clock_mhz": 150, "variant": "plain", "label": "x"}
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
