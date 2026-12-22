"""ff_arch.json FULLY determines the build: every single-field edit changes the build or is refused.

    python -m pytest tests/stage2/rowsplit/test_spec_edits.py

The review of Phase B (/scratch/dguarnizo/polar_b/phase_b_result.json) found 28 of 39 hand-picked
single-field edits IGNORED by stage 2 (same plan, byte-identical files, no refusal), the mapping
and the kernel clock among them. This test makes the property exhaustive: it edits EVERY leaf of
the file (a number +1, a string, a flag flipped, a null set), every list (reversed, its last entry
dropped) and every key (deleted), one at a time, and requires each edit to be

  refused   translate.plan() or translate.check_spec() raise Refused (stage2.run exits 2 naming
            the field), or the file lacks a field the translator reads (KeyError) or holds a
            malformed value (ValueError), both of which stage2.run reports as REFUSED, exit 2, or
  changed   the plan stage 2 generates from (generators, Bambu flags, topology, splice, derived
            numbers -- the clock among them) differs from the unedited file's.

Nothing may be IGNORED, and no edit may crash the translator with anything else.
"""
import copy
import json
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src" / "design_flow" / "rowsplit"))
sys.path.insert(0, str(ROOT / "src"))
import translate  # noqa: E402
from design_flow.targets import rowsplit as T  # noqa: E402

DATA = pathlib.Path(__file__).resolve().parent / "data"
PLAN_KEYS = ("generators", "bambu", "topology", "splice", "modules", "derived", "params")


def _padded_spec():
    """A padded 7x7 layer (the 512-channel case's grid), stream_last, 1 master per afeed."""
    p = dict(precision="fp32", groups=4, cols=2, block_W=16, line=1, wline=1, masters_per_afeed=1,
             p_w=1, stream_last=True, pe="vendor", clock_mhz=100)
    wl = dict(M=32, C=64, P=7, Q=7, R=3, S=3)
    assert T.legal(p, wl) is None
    return json.loads(json.dumps(T.build_spec(p, wl, T.board("alveo-u55c"))))


def _pw_spec(p_w):
    """R1 (64,64,8,8,3,3, 4 groups x 8 cols) with p_w weight feeders: the fields that describe
    the feeders (instances and their groups, fifos from each, one AXI master and host buffer each,
    the output bundle after them) must be as binding as every other field."""
    p = dict(precision="fp32", groups=4, cols=8, block_W=16, line=1, wline=1, masters_per_afeed=2,
             p_w=p_w, stream_last=False, pe="vendor", clock_mhz=100)
    wl = dict(M=64, C=64, P=8, Q=8, R=3, S=3)
    assert T.legal(p, wl) is None
    return json.loads(json.dumps(T.build_spec(p, wl, T.board("alveo-u55c"))))


# every FactorFlow-written file in data/ (R1-R3, rso, s128, s2n1), a padded point, R1 at p_w 2 and 4
SPECS = {n: (lambda n=n: json.loads((DATA / f"{n}_ff_arch.json").read_text()))
         for n in ("r1", "r2", "r3", "rso", "s128", "s2n1")}
SPECS["pad7"] = _padded_spec
SPECS["pw2"] = lambda: _pw_spec(2)
SPECS["pw4"] = lambda: _pw_spec(4)


def _edits(node, path=()):
    """(path, kind, new value or None) for every single edit of the tree."""
    if isinstance(node, dict):
        for k, v in node.items():
            yield path + (k,), "delete", None
            yield from _edits(v, path + (k,))
    elif isinstance(node, list):
        if len(node) > 1 and list(reversed(node)) != node:
            yield path, "set", list(reversed(node))
        if node:
            yield path, "set", node[:-1]
        for i, v in enumerate(node):
            yield from _edits(v, path + (i,))
    elif isinstance(node, bool):
        yield path, "set", not node
    elif isinstance(node, int):
        yield path, "set", node + 1
    elif isinstance(node, float):
        yield path, "set", node * 1.5 + 1
    elif isinstance(node, str):
        yield path, "set", node + " (edited)"
    elif node is None:
        yield path, "set", 1


def _apply(s, path, kind, val):
    o = s
    for k in path[:-1]:
        o = o[k]
    if kind == "delete":
        del o[path[-1]]
    else:
        o[path[-1]] = val


def _outcome(s, base):
    try:
        p = translate.plan(s)
        translate.check_spec(s, p["params"])
    except KeyError:
        return "refused"            # stage2.run: "REFUSED: the ff-arch file has no field ..."
    except ValueError:              # translate.Refused is one; stage2.run reports both, exit 2
        return "refused"
    return "changed" if any(p[k] != base[k] for k in PLAN_KEYS) else "IGNORED"


@pytest.mark.parametrize("name", sorted(SPECS))
def test_the_unedited_file_is_accepted(name):
    s = SPECS[name]()
    p = translate.plan(s)
    translate.check_spec(s, p["params"])


@pytest.mark.parametrize("name", sorted(SPECS))
def test_every_single_field_edit_changes_the_build_or_is_refused(name):
    s0 = SPECS[name]()
    base = translate.plan(copy.deepcopy(s0))
    seen, bad = {"refused": 0, "changed": 0}, []
    for path, kind, val in _edits(s0):
        s = copy.deepcopy(s0)
        _apply(s, path, kind, val)
        try:
            r = _outcome(s, base)
        except Exception as e:                       # a crash is not a refusal
            r = f"CRASH {type(e).__name__}: {e}"[:160]
        if r in seen:
            seen[r] += 1
        else:
            bad.append(f"{'.'.join(map(str, path))} {kind} -> {r}")
    assert not bad, f"{len(bad)} edits neither change the build nor are refused: " + "; ".join(bad[:12])
    assert seen["refused"] > 100


def test_the_reviews_ignored_edits_are_now_refused():
    """The review's IGNORED cases (perturb.py), by name: each now refused, the clock included."""
    s0 = SPECS["r1"]()
    base = translate.plan(copy.deepcopy(s0))
    mod = lambda s, k: next(m for m in s["modules"] if m["kind"] == k)
    cases = {
        "mapping.levels reversed": lambda s: s["mapping"]["levels"].reverse(),
        "mapping.SACols M:4": lambda s: [l["factors"].__setitem__("M", 4) for l in s["mapping"]["levels"]
                                         if l["name"] == "SACols"],
        "kernel_mhz=300": lambda s: s["clock"].__setitem__("kernel_mhz", 300),
        "datatype.bits=16": lambda s: s["datatype"].__setitem__("bits", 16),
        "axi0.width_bits=256": lambda s: s["axi"][0].__setitem__("width_bits", 256),
        "array.block_W=8": lambda s: s["array"].__setitem__("block_W", 8),
        "schedule.afeed_K=4": lambda s: s["schedule"].__setitem__("afeed_K", 4),
        "writer.params.cache": lambda s: mod(s, "writer")["params"].__setitem__("cache", "line_count=2"),
        "topology.fifo_depth=8": lambda s: s["topology"].__setitem__("fifo_depth", 8),
        "host0.layout": lambda s: s["host_buffers"][0].__setitem__("layout", "anything"),
        "workload.macs*2": lambda s: s["workload"].__setitem__("macs", s["workload"]["macs"] * 2),
        "drain.accumulator_words*2": lambda s: mod(s, "drain")["params"].__setitem__("accumulator_words", 16),
        "grp.tree": lambda s: mod(s, "grp")["params"].__setitem__("tree", "linear chain"),
    }
    for name, fn in cases.items():
        s = copy.deepcopy(s0)
        fn(s)
        assert _outcome(s, base) in ("refused", "changed"), name


def test_a_clock_edit_is_refused_by_the_clocks_name():
    """kernel_mhz 300 is on XRT's grid and the target's legal(); it is refused as clock.kernel_mhz
    (not as the first derived number it moves), because FactorFlow's point is at 100 MHz."""
    s = SPECS["s128"]()
    s["clock"]["kernel_mhz"] = 300
    p = translate.plan(s)
    with pytest.raises(translate.Refused, match=r"clock\.kernel_mhz builds clock_mhz = 300.*clock_mhz = 100"):
        translate.check_spec(s, p["params"])
