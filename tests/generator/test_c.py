"""The generated C: it does not change for the designs that already work, and it is the design FactorFlow specified."""
import hashlib
import itertools
import json
import pathlib
import re

import pytest

from tests.common import SPECS, module, spec

from generator import drain, one_state, output, ports, read_spec, weight_feeder
from steps import Refused

MD5 = json.loads((pathlib.Path(__file__).parent / "c_md5.json").read_text())


@pytest.mark.parametrize("name", SPECS)
def test_the_c_of_earlier_designs_is_unchanged(name):
    """Byte for byte. r1, r2, r3, rso, s128 and the 128- and 512-channel picks were simulated or built from this C."""
    got = {n: hashlib.md5(m["c"].encode()).hexdigest() for n, m in read_spec.read(spec(name))["modules"].items()}
    assert got == MD5[name]


@pytest.mark.parametrize("name", SPECS)
def test_the_ports_are_the_specified_links_and_axi_masters(name):
    plan = read_spec.read(spec(name))
    ports.check(plan["modules"], plan["topology"])


def test_no_counter_of_a_loop_of_one_state_has_17_to_23_bits():
    """With one Bambu 2024.10 gives the loop a second state."""
    c = one_state._counters(a=1, b=2 ** 16 - 1, c=2 ** 16, d=2 ** 23 - 1, e=2 ** 24 - 1, f=2 ** 24)
    assert re.findall(r"_BitInt\((\d+)\)", c) == ["1", "16", "24", "24", "24", "25"]


# ---------------------------------------------------------------- the loops FactorFlow counted cycles for
def _number(text, c) -> int:
    """The value of a constant expression over the C's #defines."""
    define = dict(re.findall(r"^#define (\w+) (.+)$", c, re.M))
    while names := set(re.findall(r"[A-Z]\w*", text)):
        for n in names:
            text = re.sub(rf"\b{n}\b", f"({define[n]})", text)
    assert re.fullmatch(r"[\d\s()+\-*/]+", text), text
    return eval(text.replace("/", "//"))


def _loops(c) -> list:
    """(variable, iterations) of every counted loop; a bound that is one more in the last pass counts without it."""
    out = []
    for var, bound, step in re.findall(r"for \(int (\w+) = 0; \w+ < ([^;]+); \w+(?:\+\+| \+= (\d+))\)", c):
        out.append((var, -(-_number(re.sub(r" \+ \(ps == NPASS - 1\)", "", bound), c) // int(step or 1))))
    return out


def _iterations(loops) -> int:
    n = 1
    for x in loops:
        n *= -(-x["bound"] // x.get("step", 1))
    return n


@pytest.mark.parametrize("name", [n for n in SPECS if "loops" in spec(n)["modules"][0]])
def test_the_loops_have_the_specified_bounds(name):
    """On the specifications that still listed the loops; since then FactorFlow states only the parameters they follow from."""
    s = spec(name)
    c = {n: m["c"] for n, m in read_spec.read(s)["modules"].items()}
    for kind, var in (("wfeed", "pass"), ("merge", "main"), ("writer", "main")):
        if kind in c:
            assert _loops(c[kind]) == [(x["var"], x["bound"]) for x in module(s, kind)["loops"][var]]
    if "wpace" in c:                    # counted by its exits: the weights of a pass, the pass, the end; and the passes
        p, first = module(s, "wpace")["params"], module(s, "wpace")["loops"]["main"][0]
        assert [int(n) + 1 for n in re.findall(r"k == (\d+);", c["wpace"])] == [p["cols"], p["words_per_pass"],
                                                                             p["first_words"] + p["tail_words"]]
        assert _number("NPASS", c["wpace"]) == p["n_pass"] == first["bound"]
    grp, d = module(s, "grp"), module(s, "drain")
    control, L = grp["params"].get("control", "nested"), grp["loops"]
    if control == "nested":
        assert _loops(c["grp"]) == [(x["var"], x["bound"]) for x in L["pass"] + L["blocks"]]
    elif control == "nd":
        assert _number(re.search(r"lq = k == \(NB \+ \(ps == NPASS - 1\)\) \* (\d+) - 1;", c["grp"]).group(1) + " * NB", c["grp"]) \
            == _iterations(L["pairs"])
        assert int(re.search(r"jj = \(jj == (\d+)\)", c["grp"]).group(1)) + 1 == _iterations(L["block_pairs"])
        assert _number("NPASS", c["grp"]) == _iterations(L["pass"])
    else:
        assert int(re.search(r"tot = (\d+);", c["grp"]).group(1)) + 1 == _iterations(L["pairs"])
    p = d["params"]
    assert _number("NMB", c["drain"]) == p["n_mb"] and _number("NCHUNK", c["drain"]) == p["passes_per_group"]
    assert _number("NPOS", c["drain"]) == p["n_pos"]
    for v in module(s, "afeed")["variants"]:
        stream = [x["bound"] // x.get("step", 1) for x in (v.get("loops") or module(s, "afeed")["loops"])["stream"]]
        if control == "flow":
            assert _loops(c[v["module"]])[-1][1] == stream[0]


# ---------------------------------------------------------------- the mapping
@pytest.mark.parametrize("name", SPECS)
def test_the_groups_compute_what_the_mapping_gives_them(name):
    """FactorFlow's mapping -- the reductions C, R, S on the rows (SARows) and in time (ABuf) -- is exactly what the generated groups compute: in every pass the products that the mapping
    gives it, each once. Where every group has a tap for itself, each has its own (chunk, r, s), in the mapping's order. And the columns are SACols' M, the tiles and strips DRAM's P."""
    s = spec(name)
    f = {x["name"]: x["factors"] for x in s["mapping"]["levels"]}
    rows, time = (lambda k: f["SARows"].get(k, 1)), (lambda k: f["ABuf"].get(k, 1))
    data = read_spec.read(s)["data"]
    channels = data.get("channels", 16)
    chunks, passes = rows("C") // channels, list(itertools.product(range(time("C")), range(time("R")), range(time("S"))))
    for j, (ct, rt, st) in enumerate(passes):
        got = [(pairs[j][0] * channels + first + k, pairs[j][1] + down, pairs[j][2] + right)
               for pairs in data["group_pairs"] for of in data.get("sources") or [[(0, 0, 0, channels)]] for down, right, first, n in of for k in range(n)]
        assert sorted(got) == [(c, rt * rows("R") + r, st * rows("S") + q) for c in range(ct * rows("C"), (ct + 1) * rows("C")) for r in range(rows("R")) for q in range(rows("S"))]
    if "sources" not in data:
        assert data["group_pairs"] == [[[ct * chunks + c, rt * rows("R") + r, st * rows("S") + q] for ct, rt, st in passes] for c in range(chunks) for r in range(rows("R")) for q in range(rows("S"))]
    assert (data["cols"], data["m_groups"], data["n_mb"]) == (f["SACols"].get("M", 1), f["SARows"].get("M", 1), f["DRAM"].get("M", 1) * f["Acc"].get("M", 1))
    assert data.get("tiles", 1) * data.get("strips", 1) == f["DRAM"].get("P", 1)


def test_a_feeder_pushes_the_same_words_into_all_its_outputs():
    """In one statement, so in one state of Bambu's controller; and nothing else differs from a feeder with one output."""
    s = spec("flow_sets")
    c = read_spec.read(s)["modules"]["afeed"]["c"]
    del module(s, "afeed")["params"]["outputs"]
    one = read_spec._c_code("afeed", module(s, "afeed"), s, {})["afeed"][0]
    assert c.count("o0[") == c.count("o1[") == c.count(" = o1[") == 2
    c = re.sub(r"#pragma HLS interface port = o1 .*\n", "", c).replace(", obeat_t *restrict o1", "")
    assert re.sub(r"\bo0\b", "o", re.sub(r" = o1\[[^]]*\]", "", c)) == one


@pytest.mark.parametrize("passes, zeros, ordered", [(12, 60, True), (24, 96, True), (31, 62, True), (32, 160, True), (12, 61, False),
                                                    (18, 54, False), (24, 60, False), (2_088, 54, False)])
def test_the_pacers_loops_are_not_merged(passes, zeros, ordered):
    """Compiled by Bambu and simulated alone: without the volatile, a pacer whose last loop could be merged with its loop of
    passes sends the weights too late; with it, every word is in its place."""
    c = weight_feeder.pacer_c_code(cols=1, n_pass=passes, words_per_pass=25, first_words=5, tail_words=zeros - 5)
    assert c.replace("volatile beat_t *o", "beat_t *o") != c if ordered else "volatile" not in c


@pytest.mark.parametrize("pixels, passes", [(288, 18), (288, 19), (3364, 36), (720, 45), (720, 48), (900, 56), (15, 9), (16, 1)])
def test_the_weights_wait_for_the_pixels_of_their_port(pixels, passes):
    """The compiler merges two loops of as many rounds: the feeder of 288 beats and 18 passes sent 16 beats of pixels and a pass of
    weights in turns, and the kernel stopped. The loops never have as many, and every beat is passed on once, in order."""
    c = weight_feeder.c_code(groups=2, cols=4, n_pass=passes, line=1, line_count=4, feeders=1, stream=True, flow=True, pixels=pixels)
    (_, rounds), (_, weights) = _loops(c)
    assert weights == passes != rounds
    body, rest = c[c.index("for (int k"):c.index("for (int ps")].split("    }\n", 1)
    each = [int(i) for i in re.findall(r"a\[k \* \d+ \+ (\d+)\] = d\[k \* \d+ \+ \1\];", body)]
    after = [int(i) for i in re.findall(r"a\[(\d+)\] = d\[\1\];", rest)]
    assert [k * len(each) + i for k in range(rounds) for i in each] + after == list(range(pixels))


@pytest.mark.parametrize("cols, share, writes", [(8, 4, 1), (8, 8, 1), (16, 1, 8), (13, 1, 13), (15, 1, 15), (15, 8, 1), (32, 4, 4)])
def test_a_merge_that_writes_several_words_a_step_keeps_their_order(cols, share, writes):
    """Nothing tells Bambu that the writes of one iteration to a FIFO depend on each other: the twelfth word of 13 and of 15 columns left first, in
    the compiled module and in a whole kernel. A pointer to volatile keeps the order, and costs no cycle and no register."""
    c = output.merge_c_code(cols=cols, n_mb=2, positions=128, share=share, burst=16)
    assert c.count("        o[x++] = ") == writes and ("volatile ob_t *restrict o" in c) == (writes > 1)


def test_the_writer_and_the_feeder_follow_the_specification():
    s = spec("flow_small")
    module(s, "writer")["params"].update(cache=module(s, "writer")["params"]["cache"].replace("outstanding=16", "outstanding=32"))
    module(s, "afeed")["params"].update(memory="parity", line_count=1, line=8)
    c = {n: m["c"] for n, m in read_spec.read(s)["modules"].items()}
    assert "num_write_outstanding = 32" in c["writer"] and "line_count=1 line_size=8" in c["afeed"]
    assert "aligned(64)" in c["afeed"] and "even[" in c["afeed"] and "buf2" not in c["afeed"]


# ---------------------------------------------------------------- refusals
def _edit(name, change):
    s = spec(name)
    change(s)
    return s


@pytest.mark.parametrize("what, change", [
    ("schema", lambda s: s.update(schema="ff-arch/2")),
    ("precision", lambda s: s.update(precision="int8")),
    ("Pstride", lambda s: s["workload"].update(Pstride=2)),
    ("no template", lambda s: s["modules"].append({"kind": "pool", "params": {}, "instances": []})),
    ("no template", lambda s: module(s, "grp")["params"].update(control="ring")),
    ("no template", lambda s: module(s, "drain")["params"].update(body="ring")),
    ("table", lambda s: module(s, "afeed")["instances"][1]["pairs"].reverse()),
    ("instances", lambda s: s["topology"]["instances"].pop())])
def test_a_specification_without_a_template_is_refused(what, change):
    with pytest.raises(Refused, match=what):
        read_spec.read(_edit("nested", change))


@pytest.mark.parametrize("what, change", [
    ("bits wide", lambda s: s["fifos"][0].update(width_bits=512)),
    ("linked twice", lambda s: s["fifos"].append(dict(s["fifos"][0]))),
    ("no link reaches", lambda s: s["fifos"].pop()),
    ("AXI masters", lambda s: s["topology"]["instances"].reverse()),
    ("cache", lambda s: s["axi"][-1].update(cache=None))])
def test_c_that_is_not_the_specification_is_refused(what, change):
    plan = read_spec.read(_edit("nested", change))
    with pytest.raises(Refused, match=what):
        ports.check(plan["modules"], plan["topology"])


# ---------------------------------------------------------------- the drain
@pytest.mark.parametrize("n", range(1, 13))
def test_both_forms_of_the_drains_tree_add_in_the_same_order(n):
    names = [f"x{i}" for i in range(n)]
    nodes = list(names)
    for level in drain.tree_levels(n):
        nodes = [f"({nodes[p[0]]} + {nodes[p[1]]})" if len(p) == 2 else nodes[p[0]] for p in level]
    assert nodes == [drain.tree(names)]


def _drain(passes, stream_last):
    return drain.c_code(body="shipped", n_pos=64, passes=passes, n_mb=2, inputs=2, W=16, acc_word=8, skip_beats=1,
                        stream_last=stream_last, partial=False)


def test_two_passes_keep_the_last_pass_inside_the_loop():
    """Bambu fuses two neighbouring loops of equal length and interleaves their pops: every output was wrong."""
    assert "ps < NCHUNK;" in _drain(2, True) and "ps < NCHUNK - 1;" in _drain(3, True)


def test_the_discarded_beats_stay_observable_with_one_pass():
    """With one pass nothing reads the accumulator: the compiler deleted the test, and the pops with it."""
    assert "== 1u) sout[" in _drain(1, True) and "== 1u) acc_w[0]" in _drain(2, True)


@pytest.mark.parametrize("W, passes, stream_last", [(16, 1, False), (16, 5, True), (32, 5, False)])
def test_with_one_input_the_first_pass_is_an_addition(W, passes, stream_last):
    """A first pass that only copies its beat into the accumulator came out of Bambu as zeros: the kernel of every
    design with one row group lost it. tests/bambu/test_run.py simulates such a design."""
    c = drain.c_code(body="shipped", n_pos=64, passes=passes, n_mb=2, inputs=1, W=W, acc_word=8, skip_beats=1,
                     stream_last=stream_last, partial=False)
    first = c[c.index("if (ps == 0) {"):c.index("} else {")]
    assert first.count("c.f = o") == W and first.count("start ? 0x80000000u") == W and not re.search(r"c\.f = v", c)
