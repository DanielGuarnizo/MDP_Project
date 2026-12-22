"""ff_every_point.py LAYER...: every point FactorFlow maps on a layer -> its ff_arch.json
(src/design_flow/targets/rowsplit.spec) -> translate.plan(), which must equal
stage2.plan() of the same point's ff_choice.json (a lean-drain point: the choice path refuses it by design,
translate.plan() builds it). Exit 1 on any refusal or difference.
Run by test_translate.py in a subprocess (FactorFlow's Settings are process-global)."""
import contextlib, io, multiprocessing, os, sys, time

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
sys.path[:0] = [os.path.join(REPO, "FactorFlow"), os.path.join(REPO, "src"), os.path.join(REPO, "src/design_flow/rowsplit")]
os.chdir(REPO)
import targets as FF
from design_flow.boards import get_board
from design_flow.targets import rowsplit as RS
import stage2, translate
B = get_board("alveo-u55c"); TGT = os.path.join(REPO, "src/design_flow/targets/rowsplit.py")
X = {"N": 1, "Pstride": 1, "Qstride": 1, "Rdilation": 1, "Sdilation": 1}
L = {"R2": (16, 32, 8, 8), "R3": (32, 64, 8, 8), "s128": (128, 128, 8, 8), "L64": (64, 64, 56, 56), "L128": (128, 128, 28, 28)}
COLS = ["1", "2", "3", "4", "7", "8", "16"]          # the divisors of M and two counts that pad it
JOBS = max(1, min(12, (os.cpu_count() or 1) // 4))   # one process a `groups` value


def partition(task):
    """The points FactorFlow maps on one layer with one `groups` value (the values partition the space)."""
    name, g = task
    M, C, P, Q = L[name]; wl = dict(M=M, C=C, P=P, Q=Q, R=3, S=3, **X)
    target = FF.load_target(TGT)
    with contextlib.redirect_stdout(io.StringIO()):
        # the adder mix is one number of the spec (test_flow.py): one value of it here, or the space is 6 times larger
        r = FF.explore(target, dict(wl), B, FF.budget_from_board(B, None), "unproven",
                       {"groups": [str(g)], "grp_lut_adders": ["9"], "cols": COLS})
    n = nlean = 0; kinds = {}
    for e in r["ranking"]:
        arch = RS.build(e["params"], wl, B); arch.name = e["key"]
        s = RS.spec(e["params"], wl, B, arch, e["record"],
                    {**FF.ranking_row(e), "latency_cycles": e["latency_cycles"], "fixed_cycles": e["fixed_cycles"],
                     "fastest": None, "most_efficient": None, "baselines": {}, "factorflow": {}})
        try:
            a = translate.plan(s)
        except translate.Refused as x:
            kinds[str(x)[:90]] = kinds.get(str(x)[:90], 0) + 1; continue
        ch = FF.choice_record(target, wl, B, e, [e])
        if e["params"].get("drain_body", "shipped") == "lean":
            # the lean drain is built from ff_arch.json only: the choice path refuses it by design (stage2.validate)
            try:
                stage2.validate(ch)
            except ValueError as x:
                assert "lean drain is built from an ff_arch.json" in str(x), (e["key"], x)
                assert "--body" in [str(v) for v in a["generators"]["drain"]], e["key"]
                n += 1; nlean += 1; continue
            raise AssertionError(f"{e['key']}: the choice path accepted drain_body {e['params']['drain_body']!r}")
        stage2.validate(ch); b = stage2.plan(ch)
        assert all(a[k] == b[k] for k in ("generators", "bambu", "topology", "splice", "modules")), e["key"]
        n += 1
    return name, len(r["ranking"]), n, nlean, kinds


if __name__ == "__main__":
    t0 = time.time()
    tasks = [(name, g) for name in sys.argv[1:]
             for g in RS.params(dict(zip("MCPQ", L[name]), R=3, S=3, **X))["groups"]]
    with multiprocessing.Pool(min(len(tasks), JOBS), maxtasksperchild=1) as pool:
        got = pool.map(partition, tasks, chunksize=1)
    for name in sys.argv[1:]:
        mapped, n, nlean = (sum(x[i] for x in got if x[0] == name) for i in (1, 2, 3))
        kinds = {}
        for x in got:
            for k, v in x[4].items() if x[0] == name else ():
                kinds[k] = kinds.get(k, 0) + v
        if kinds or not n:
            print(f"{name}: FAILED", kinds); sys.exit(1)
        print(f"{name}: {mapped} mapped points, {n} translated ({n - nlean} = stage2.plan(choice), {nlean} lean: "
              f"ff_arch.json only), 0 refused ({time.time()-t0:.0f} s)")
