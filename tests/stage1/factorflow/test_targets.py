"""FactorFlow, parametric architecture spaces (targets.py), on a toy target.

The features stage 1 now lives in, checked independently of any hardware: the
target interface (params / legal / build / board), the whole-device budget,
the evidence filter, the time objective with its tie-breaks, the reuse of
identical architectures, the command-line options and the choice file.
"""
import contextlib
import gzip
import io
import json
import subprocess
import sys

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

def choice(p, wl, bd, arch, record):
    return {"params": {"mesh": p["mesh"]}, "derived": {"macs": p["mesh"]},
            "by_path": {"factorflow_latency": record["latency"]}, "notes": ["toy"]}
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
    """FactorFlow's targets module, with every Setting restored afterwards."""
    import targets
    from settings import Settings
    saved = {k: getattr(Settings, k) for k in dir(Settings)
             if not k.startswith("__") and not callable(getattr(Settings, k))}
    yield targets
    with contextlib.redirect_stdout(io.StringIO()):
        for k, v in saved.items():
            setattr(Settings, k, v)


def explore(T, toy, **kw):
    target = T.load_target(str(toy))
    bd = target.board("toyboard")
    budget = T.budget_from_board(bd, kw.pop("budget_over", None))
    return T.explore(target, dict(LAYER), bd, budget, **kw)


def test_budget_is_the_whole_device_times_the_utilisation_target(T, toy):
    bd = T.load_target(str(toy)).board("toyboard")
    assert T.budget_from_board(bd) == {"lut": 900, "ports": 4}
    assert T.budget_from_board(bd, {"lut": 500}) == {"lut": 500, "ports": 4}
    assert T.budget_from_board(bd, None, 0.5)["lut"] == 500


def test_every_point_gets_a_status_with_its_reason(T, toy):
    r = explore(T, toy)
    c = r["counts"]
    assert c["points"] == 6 * 2 * 3 * 2
    assert c["illegal"] == 2 * 3 * 2                       # mesh 3 does not divide M = 16
    assert "mesh must divide M" in r["excluded"]["illegal"]
    assert c["failed"] == 5 * 2 * 2                        # every "broken" point, never mapped
    assert "failed: variant" in r["excluded"]["failed"]
    assert c["over budget"] == 2 * 2 * 2                   # mesh 16: 1,600 LUT > 900
    assert r["excluded"]["over budget"]["over budget: lut"]["count"] == 8
    assert c["mapped"] == c["points"] - c["illegal"] - c["failed"] - c["over budget"]


def test_ranking_is_by_time_and_ties_go_to_fewer_lut_then_the_key(T, toy):
    rank = explore(T, toy)["ranking"]
    best = rank[0]
    assert best["params"]["mesh"] == 8 and best["clock_mhz"] == 200
    assert best["time_ms"] == pytest.approx((best["latency_cycles"] + 50) / (200 * 1e3))
    # "risky" has the same time and one more LUT; label y has the same time and LUT
    assert [e["key"] for e in rank[:4]] == ["mesh8/200MHz/plain/x", "mesh8/200MHz/plain/y",
                                            "mesh8/200MHz/risky/x", "mesh8/200MHz/risky/y"]
    times = [round(e["time_ms"], 9) for e in rank]
    assert times == sorted(times)
    # the clock divides the time: same architecture at 100 MHz takes twice as long
    slow = next(e for e in rank if e["key"] == "mesh8/100MHz/plain/x")
    assert slow["time_ms"] == pytest.approx(2 * best["time_ms"])


# ------------------------------------------------------------------ the efficiency objective
def _e(key, E, t, lut=0):
    return {"key": key, "efficiency": E, "time_ms": t, "resources": {"lut": lut}}


def test_efficiency_ranks_by_E_and_a_tie_within_one_percent_goes_to_the_faster(T):
    entries = [_e("a", 100.0, 5.0), _e("b", 99.5, 2.0), _e("c", 98.0, 1.0), _e("d", 99.0, 3.0),
               _e("e", 50.0, 0.5)]
    keys = [e["key"] for e in T.rank(entries, "efficiency")]
    # best E 100: a, b, d are within 1% (>= 99.0); b is the fastest. Then a (best left, 100):
    # d is within 1%, a slower -> d. Then a. Then c, e.
    assert keys == ["b", "d", "a", "c", "e"]
    assert [e["rank"] for e in entries if e["key"] == "b"] == [1]
    # outside the tolerance the more efficient wins whatever its time
    assert [e["key"] for e in T.rank([_e("x", 100.0, 9.0), _e("y", 98.9, 1.0)],
                                     "efficiency")] == ["x", "y"]
    # equal E and equal time: fewer LUT, then the key (rank_key)
    assert [e["key"] for e in T.rank([_e("z", 10.0, 1.0, 5), _e("y", 10.0, 1.0, 5),
                                      _e("w", 10.0, 1.0, 9)], "efficiency")] == ["y", "z", "w"]
    assert [e["key"] for e in T.ordered(entries, "time")] == ["e", "c", "b", "d", "a"]


def test_efficiency_is_work_per_second_per_binding_device_fraction(T):
    from types import SimpleNamespace
    bd = SimpleNamespace(device={"lut": 1000, "dsp": 100}, shell={"lut": 100, "dsp": 0},
                         efficiency_resources=("lut", "dsp"))
    e = T.efficiency_of({"lut": 600, "dsp": 20, "bundles": 3}, 2.0, 1e6, bd)
    assert e["fractions"] == {"lut": 0.5, "dsp": 0.2} and e["binding_resource"] == "lut"
    assert e["work_per_s"] == pytest.approx(5e8) and e["efficiency"] == pytest.approx(1e9)
    e = T.efficiency_of({"lut": 150, "dsp": 50}, 2.0, 1e6, bd)
    assert e["binding_resource"] == "dsp" and e["area_fraction"] == 0.5
    # without efficiency_resources or a shell: every device resource the point reports, no overhead
    bare = SimpleNamespace(device={"lut": 1000})
    assert T.efficiency_of({"lut": 250, "ports": 1}, 1.0, 1e3, bare)["area_fraction"] == 0.25
    with pytest.raises(T.TargetError):
        T.efficiency_of({"lut": 100}, 1.0, 1e3, bd)          # within the shell: A = 0


def test_explore_by_efficiency_carries_both_measures(T, toy):
    r = explore(T, toy, objective="efficiency")
    rank = r["ranking"]
    assert r["objective"] == "efficiency" and r["work"] == 16 * 4 * 4 * 4
    assert [e["key"] for e in rank] == [e["key"] for e in T.ordered(rank, "efficiency")]
    for e in rank:
        lut = e["resources"]["lut"]
        assert e["efficiency"] == pytest.approx(r["work"] / (e["time_ms"] * 1e-3) / (lut / 1000))
    fastest = explore(T, toy)["ranking"][0]
    assert fastest["key"] == "mesh8/200MHz/plain/x"
    with pytest.raises(T.TargetError):
        explore(T, toy, objective="latency")


def test_cli_efficiency_writes_the_objective_and_the_fastest(tmp_path, toy):
    r, out = cli(tmp_path, "--target", toy, "--layer", "16,4,4,4,1,1", "--board", "toyboard",
                 "--objective", "efficiency", "--top", "3")
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    ch = json.loads((out / "ff_choice.json").read_text())
    ranking = json.loads((out / "ranking.json").read_text())
    assert ch["objective"] == "efficiency" and ch["factorflow"]["objective"] == "efficiency"
    assert ch["most_efficient"]["key"] == ch["ranking"][0]["key"] == ranking[0]["key"]
    assert ch["fastest"]["time_ms"] == min(e["time_ms"] for e in ranking)
    es = [e["efficiency_gmacs_per_device"] for e in ranking]
    assert es[0] >= max(es) * (1 - 0.01) - 1e-9
    assert "Fastest:" in r.stdout and "E [GMAC/s/dev]" in r.stdout


def test_evidence_filter_keeps_only_points_that_strong(T, toy):
    r = explore(T, toy, evidence_min="measured")
    assert {e["params"]["variant"] for e in r["ranking"]} == {"plain"}
    assert max(e["params"]["mesh"] for e in r["ranking"]) == 4
    assert r["ranking"][0]["key"] == "mesh4/200MHz/plain/x"
    assert r["counts"]["below evidence"] > 0 and r["counts"]["failed"] == 20
    with pytest.raises(T.TargetError):
        explore(T, toy, evidence_min="failed")


def test_identical_architectures_are_mapped_once(T, toy):
    r = explore(T, toy)
    # clock, variant and label change only annotations: one architecture per mesh 1, 2, 4, 8
    assert r["counts"]["architectures mapped"] == 4
    by_mesh = {}
    for e in r["ranking"]:
        by_mesh.setdefault(e["params"]["mesh"], set()).add(e["latency_cycles"])
    assert all(len(v) == 1 for v in by_mesh.values())


def test_overrides_replace_a_parameter_s_values(T, toy):
    r = explore(T, toy, overrides={"mesh": ["2"], "clock_mhz": ["150"]})
    assert {e["params"]["mesh"] for e in r["ranking"]} == {2}
    assert {e["clock_mhz"] for e in r["ranking"]} == {150}
    with pytest.raises(T.TargetError):
        explore(T, toy, overrides={"nonexistent": ["1"]})


def test_weakest_evidence(T):
    assert T.weakest({"a": "measured", "b": "cosim"}) == "cosim"
    assert T.weakest({"a": "model", "b": "unproven"}) == "unproven"
    assert T.weakest({}) == "measured"
    with pytest.raises(T.TargetError):
        T.weakest({"a": "maybe"})


def test_layer_is_m_c_p_q_r_s_or_named(T):
    assert T.parse_layer("128,64,28,14,3,1") == {"M": 128, "C": 64, "P": 28, "Q": 14, "R": 3,
                                                 "S": 1, **T.CONV_EXTRA}
    assert T.parse_layer("M=8,C=4,P=2,Q=2,R=1,S=1,Pstride=2")["Pstride"] == 2
    for bad in ("1,2,3", "M=8,C=4", "1,2,3,4,5,x", "1,2,3,4,5,0"):
        with pytest.raises(T.TargetError):
            T.parse_layer(bad)


def cli(tmp_path, *args):
    out = tmp_path / "out"
    r = subprocess.run([sys.executable, "main_cli.py", *map(str, args), "--out", str(out)],
                       cwd=FF_DIR, capture_output=True, text=True, timeout=600)
    return r, out


def test_cli_writes_the_choice_ranking_space_and_points(tmp_path, toy):
    r, out = cli(tmp_path, "--target", toy, "--layer", "16,4,4,4,1,1", "--board", "toyboard",
                 "--objective", "time", "--top", "3")
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    choice = json.loads((out / "ff_choice.json").read_text())
    assert choice["schema"] == "ff-choice/1" and choice["family"] == "toy"
    assert choice["board"] == "toyboard" and choice["workload"]["M"] == 16
    assert choice["params"] == {"mesh": 8} and choice["derived"] == {"macs": 8}
    assert choice["notes"] == ["toy"]
    levels = {lv["name"]: lv for lv in choice["mapping"]["levels"]}
    assert levels["Cols"]["factors"] == {"M": 8} and levels["Cols"]["order"] == ["M"]
    p = choice["predicted"]
    assert p["clock_mhz"] == 200 and p["fixed_cycles"] == 50
    assert p["time_ms"] == pytest.approx(p["cycles"] / 200e3)
    assert len(choice["ranking"]) == 3 and set(choice["ranking"][0]) == {
        "key", "time_ms", "cycles", "efficiency_gmacs_per_device", "binding_resource",
        "resources", "evidence"}
    assert choice["objective"] == "time" and choice["fastest"]["key"] == choice["ranking"][0]["key"]
    assert set(choice["efficiency"]) == {"gmacs_per_s", "efficiency_gmacs_per_device",
                                         "area_fraction", "binding_resource", "fractions"}
    assert not (out / "ff_arch.json").exists()               # the toy has no spec()
    ranking = json.loads((out / "ranking.json").read_text())
    space = json.loads((out / "space.json").read_text())
    assert len(ranking) == space["counts"]["mapped"]
    with gzip.open(out / "points.jsonl.gz", "rt") as f:
        rows = [json.loads(line) for line in f]
    assert len(rows) == space["counts"]["points"] == 72
    assert {row["status"] for row in rows} == {"illegal", "failed", "over budget", "mapped"}


def test_cli_budget_override_and_nothing_fits(tmp_path, toy):
    r, out = cli(tmp_path, "--target", toy, "--layer", "16,4,4,4,1,1", "--board", "toyboard",
                 "--budget", "lut=50")
    assert r.returncode == 2 and (out / "failure.json").exists()
    assert not (out / "ff_choice.json").exists()


def test_cli_refuses_malformed_requests(tmp_path, toy):
    for args in (["--layer", "16,4,4,4,1,1", "--board", "nope"],
                 ["--layer", "16,4,4"],
                 ["--layer", "16,4,4,4,1,1", "--board", "toyboard", "--objective", "latency"],
                 ["--layer", "16,4,4,4,1,1", "--board", "toyboard", "--evidence", "failed"],
                 ["--layer", "16,4,4,4,1,1", "--board", "toyboard", "--param", "nope=1"]):
        r, _ = cli(tmp_path, "--target", toy, *args)
        assert r.returncode == 1 and "ERROR" in r.stdout, args


def test_time_objective_ranks_an_arch_space_file(tmp_path):
    """--objective time also ranks a plain arch_space file by (latency + fixed) / clock."""
    space = tmp_path / "space.py"
    space.write_text('''
from computations import gemm_coupling
from levels import MemLevel, FanoutLevel, ComputeLevel
from arch import Arch
def toy(name, mesh, clock):
    a = Arch([MemLevel(name="DRAM", size=2**64-1, value_access_energy=1.0, read_bandwidth=64,
                       write_bandwidth=64, bypasses=[]),
              FanoutLevel(name="Cols", mesh=mesh, dims=["M"]),
              MemLevel(name="Registers", size=4, value_access_energy=0.1, read_bandwidth=2,
                       write_bandwidth=2, factors_constraints={"M": 1, "K": 1, "N": 1}, bypasses=[]),
              ComputeLevel(name="Compute", mesh=1, compute_energy=1.0, cycles=1)],
             coupling=gemm_coupling, name=name)
    a.clock_mhz, a.fixed_cycles = clock, 0
    return a
arch_space = [toy("fast-clock", 4, 400), toy("wide", 8, 100)]
''')
    out = tmp_path / "r.json"
    r = subprocess.run([sys.executable, "main_cli.py", str(space), "16", "16", "16", "--threads",
                        "1", "--objective", "time", "--json", str(out)],
                       cwd=FF_DIR, capture_output=True, text=True, timeout=600)
    assert r.returncode == 0, r.stderr[-2000:]
    res = json.loads(out.read_text())
    by = {c["name"]: c for c in res["candidates"]}
    assert by["wide"]["latency"] < by["fast-clock"]["latency"]       # fewer cycles ...
    assert by["fast-clock"]["time_ms"] < by["wide"]["time_ms"]       # ... but slower in time
    assert res["chosen"] == "fast-clock"
