"""The row-split family as FactorFlow sees it (targets/rowsplit/target.py, spec.py): what is legal and why, that its
architectures give the closed form of cost.py, that the groups' pairs are the mapping, and that the specification states
the point completely.
"""
import itertools
import json

import pytest

from . import common  # noqa: F401  (puts FactorFlow on sys.path)
import design_space as D
from targets.rowsplit import cost, floorplan
from targets.rowsplit import target as T
from targets.rowsplit.hardware import bundles_of, groups_of, group_pairs, hw_layer, layer_dims, positions, rows_split

BOARD = T.board("alveo-u55c")


def L(*dims):
    return D.parse_layer(dict(zip("MCPQRS", dims)))


L64, L128, L512 = L(64, 64, 56, 56, 3, 3), L(128, 128, 28, 28, 3, 3), L(512, 512, 7, 7, 3, 3)
R2, R3, W8 = L(16, 32, 8, 8, 3, 3), L(32, 64, 8, 8, 3, 3), L(512, 512, 8, 8, 3, 3)
BASE = dict(precision="fp32", groups=4, cols=8, block_W=16, line=1, wline=1, masters_per_afeed=2, p_w=1, stream_last=False,
            pe="vendor")
ND = dict(BASE, grp_ctrl="nd", grp_coalesce=True, grp_zero_reset=True)
FLOW = dict(ND, grp_ctrl="flow", drain_body="flow", block_W=2, linear=True, stream_last=True)


# ------------------------------------------------------------------ the space and its limits
REFUSED = [
    (L128, dict(BASE, precision="int8"), "precision"), (L128, dict(BASE, pe="hls"), "pe ="), (L128, dict(BASE, masters_per_afeed=4), "masters"),
    (L128, dict(BASE, link_bits=96), "link_bits"), (L128, dict(BASE, line=8), "line"), (dict(L128, Pstride=2), BASE, "stride"),
    (L(128, 40, 28, 28, 3, 3), BASE, "multiple of 16"), (L128, dict(BASE, groups=5), "do not divide the 72"),
    (L128, dict(BASE, groups=72, cols=4), "more multipliers"), (L128, dict(BASE, p_w=3), "weight feeders do not divide"),
    (L128, dict(BASE, wline=128), "4 KB"), (L128, dict(BASE, wline_count=1), "longer than one beat"),
    (L128, dict(ND, pe="bambu", grp_lut_adders=3), "only Xilinx's"),
    # blocks: whole ones on the grid, in accumulator words
    (L128, dict(BASE, block_W=14), "accumulator words"), (L128, dict(BASE, block_W=24), "divides the 784"),
    (L512, dict(BASE, block_W=24), "divides the 64"), (L128, dict(BASE, block_W=6), "adder tree"),
    (L(64, 64, 9, 9, 3, 3), dict(BASE, linear=True), "too long"),
    # links, chains, drains
    (L128, dict(BASE, link_bits=160), "does not divide a block"), (L128, dict(BASE, link_bits=128, stream_last=True), "stream_last"),
    (L128, dict(ND, link_bits=128, grp_fuse_write=True), "grp_fuse_write"), (L128, dict(BASE, reduce="chain"), "a chain needs"),
    (L128, dict(ND, groups=1, reduce="chain"), "a chain needs"), (L128, dict(ND, link_bits=128, reduce="chain"), "whole links"),
    (L128, dict(BASE, block_W=8, stream_last=True), "stream_last"),
    (L512, dict(ND, block_W=10, linear=True, stream_last=True), "a whole linear pass"),
    (L512, dict(ND, block_W=10, linear=True, stream_last=True, drain_body="lean"), "when it is full"),
    (L512, dict(ND, block_W=10, linear=True, link_bits=160, drain_body="lean"), "whole iterations"),
    # the position flow is one form
    (L512, dict(FLOW, block_W=16), "one form"), (L512, dict(FLOW, drain_body="lean"), "one form"), (L512, dict(ND, block_W=2), "one form"),
    (L512, dict(FLOW, linear=False), "linear positions"), (L512, dict(FLOW, stream_last=False), "stream_last"),
    (L512, dict(FLOW, cols=25), "position pairs"), (L(64, 64, 7, 3, 3, 3), FLOW, "at most one row"),
    (L(64, 16, 8, 8, 1, 2), dict(FLOW, groups=2), "one pass a group"),
]


@pytest.mark.parametrize("wl, p, why", REFUSED)
def test_what_cannot_be_built_is_illegal(wl, p, why):
    assert why in (T.legal(p, wl) or "legal")


@pytest.mark.parametrize("wl, p", [
    (L128, BASE), (L128, dict(BASE, cols=11)), (L128, dict(ND, groups=2, cols=40)), (L512, ND), (L128, dict(BASE, line=4)),
    (L128, dict(BASE, wline=64, wline_count=1)), (L512, dict(ND, block_W=50, linear=True, stream_last=True)),
    (L128, dict(ND, block_W=8, drain_body="lean", stream_last=True)), (L128, dict(ND, link_bits=128, drain_body="lean", stream_last=True)),
    (L128, dict(ND, reduce="chain")), (L128, dict(ND, reduce="chain", drain_body="lean", stream_last=True)),
    (L128, dict(ND, reduce="chain", pe="bambu", stream_last=True)), (L512, FLOW), (L128, FLOW), (L64, FLOW)])
def test_what_the_generator_can_write_is_legal(wl, p):
    """Whether it was ever built, simulated or run makes no difference: FactorFlow doesn't know."""
    assert T.legal(p, wl) is None


@pytest.mark.parametrize("Q, S", itertools.product((4, 5, 7, 8), (1, 2, 3, 5)))
def test_two_banks_serve_every_pair_of_pixels_whose_addresses_differ_in_parity(Q, S):
    """The pairs of the linear positions, at their addresses in rows of Q + S - 1 pixels."""
    at = lambda n: n // Q * (Q + S - 1) + n % Q                                              # noqa: E731
    split = all((at(n) + at(n + 1)) % 2 for n in range(0, 6 * Q, 2))
    p, wl = dict(FLOW, afeed_memory="parity", groups=1), L(64, 64, 8, Q, 3, S)
    assert (T.legal(p, wl) is None) == split and T.legal(dict(p, afeed_memory="copies"), wl) is None


def test_the_feeders_memory_and_its_requests():
    assert "unaligned" not in [v["afeed_memory"] for v in T.axes_of(FLOW, T.params(L128), L128)[0]], "worse in every way"
    assert "4 lines" in T.legal(dict(FLOW, line=8), L128) and T.legal(dict(FLOW, line=8, afeed_memory="copies"), L128) is None
    assert "afeed_memory" in T.legal(dict(ND, afeed_memory="copies"), L128)


def test_the_space_offers_only_values_a_point_can_have():
    for wl in (L64, L128, L512, L(24, 32, 14, 10, 5, 1)):
        space = T.params(wl)
        assert space["cols"] == list(range(1, wl["M"] + 1)) and set(T.SIZING) < set(space)
        used = {n: set() for n in space}
        for q in T.structures(dict(space, groups=space["groups"][:3], cols=[1, 2]), wl):
            for n, v in q.items():
                used[n].add(v)
        assert all(used[n] <= set(space[n]) for n in space)
        assert used["pe"] == {"vendor", "bambu"} and used["reduce"] == {"drain", "chain"} and "flow" in used["grp_ctrl"]


@pytest.mark.parametrize("P, Q, hw", [(7, 7, (8, 8)), (6, 10, (8, 10)), (16, 15, (16, 16)), (28, 28, (28, 28)), (5, 3, (8, 4)), (1, 1, (8, 2))])
def test_the_padded_grid(P, Q, hw):
    """Q rounded up to even, then whole rows until the grid fills whole output beats."""
    assert hw_layer(P, Q) == hw


@pytest.mark.parametrize("W, n", [(50, 50), (10, 50), (52, 52), (26, 52), (16, 64), (8, 56), (2, 50)])
def test_linear_positions_round_to_even_then_to_whole_blocks(W, n):
    assert positions(dict(BASE, block_W=W, linear=True), L512) == n


def test_a_key_names_every_parameter_that_is_not_the_plain_one():
    assert T.key(BASE) == "4g8c/W16/l1/lw1/m2/pw1/dump/vendor"
    assert T.key(dict(FLOW, wline=8, wline_count=1, grp_lut_adders=9)) == "4g8c/W2/l1/lw8/m2/pw1/stream/vendor/flow/lin/lc1/co/la9/zr"
    space = dict(T.params(L512), groups=[8], cols=[7], p_w=[1, 2])
    keys = [T.key(p) for p in itertools.islice(T.points(space, L512), 40_000)]
    assert len(keys) == len(set(keys)) == 40_000


# ------------------------------------------------------------------ FactorFlow's architecture
POINTS = [
    (L64, BASE), (L64, dict(BASE, groups=3, cols=16, block_W=32, line=2, wline=4)), (L128, dict(BASE, groups=6, wline=4)),
    (L128, dict(BASE, groups=24, cols=4, block_W=8, masters_per_afeed=1)), (L128, dict(BASE, groups=8, cols=16, block_W=8, line=4, wline=4)),
    (L128, dict(BASE, groups=72, cols=1, block_W=56, pe="bambu")), (W8, dict(BASE, groups=1, cols=16)),
    (R2, dict(BASE, groups=6, stream_last=True)), (R3, dict(ND, groups=3, cols=16, masters_per_afeed=1, stream_last=True)),
    (L512, dict(FLOW, wline=32, p_w=4)), (L128, dict(ND, reduce="chain", drain_body="lean"))]


@pytest.mark.parametrize("wl, p", POINTS)
def test_factorflows_latency_is_the_closed_form(wl, p):
    assert T.legal(p, wl) is None
    e = D.evaluate(T, p, wl, BOARD, {})
    if isinstance(e, str):
        assert "than a region has" in e
        return
    c = cost.predict(p, wl, e["clock_mhz"])
    assert e["clock_mhz"] == cost.asked_mhz(p, wl, floorplan.place(p, wl))
    assert e["latency_cycles"] == pytest.approx(c["n_main"], rel=1e-9) and e["cycles"] == pytest.approx(c["cycles"], rel=1e-9)
    levels = {lv["name"]: lv for lv in e["record"]["levels"]}
    M, C, P, Q, R, S = layer_dims(T.mapped_layer(p, wl))
    dram = levels["DRAM"]
    assert dram["reads"]["in"] == C * (P + R - 1) * (Q + S - 1) and dram["reads"]["w"] == M * C * R * S      # each word once
    assert dram["writes"]["out"] == M * P * Q
    f = {n: lv["factors"] for n, lv in levels.items()}
    assert f["SACols"] == ({"M": p["cols"]} if p["cols"] > 1 else {})
    assert T.math.prod(f["SARows"].values()) == 16 * p["groups"]
    assert T.math.prod([*f["DRAM"].values(), *f["ABuf"].values()]) == c["n_pass"]


def test_a_design_that_does_not_fit_a_region_is_refused_and_nothing_else_is():
    """One group is one module: it sits in one region, whose 2,880 DSPs are 46 columns' at 62 each."""
    assert D.evaluate(T, dict(ND, groups=1, cols=44), L128, BOARD, {})["clock_mhz"] > 0
    assert "dsp" in D.evaluate(T, dict(ND, groups=1, cols=50), L128, BOARD, {})


# ------------------------------------------------------------------ the groups' pairs are the mapping
@pytest.mark.parametrize("wl", [L64, L128, L512, R2, R3], ids=["64ch", "128ch", "512ch", "R2", "R3"])
def test_the_groups_pairs_cover_every_chunk_and_tap_once(wl):
    chunks = wl["C"] // 16
    every = set(itertools.product(range(chunks), range(wl["R"]), range(wl["S"])))
    for G in T.params(wl)["groups"]:
        gp = group_pairs(wl, G)
        assert len(gp) == G and all(len(g) == len(every) // G for g in gp)
        seen = [tuple(t) for g in gp for t in g]
        assert len(seen) == len(set(seen)) and set(seen) == every
        cg, rg, sg = rows_split(layer_dims(wl), G)
        assert cg * rg * sg == G and chunks % cg == wl["R"] % rg == wl["S"] % sg == 0
        assert groups_of(layer_dims(wl), G)[2] == chunks // cg == max(len({t[0] for t in g}) for g in gp)


@pytest.mark.parametrize("wl, G", [(L64, 4), (L128, 4), (L128, 6), (L128, 9), (L128, 24), (R2, 6), (R3, 3)])
def test_the_mapping_levels_are_the_groups_pairs(wl, G):
    """The pairs rebuilt from the specification's mapping alone: SARows the inner digit of each reduction dimension, ABuf
    the outer one, ABuf's loop order the order of the passes."""
    p = dict(BASE, groups=G, cols=1, masters_per_afeed=1)
    s = T.spec(p, wl, BOARD, D.evaluate(T, p, wl, BOARD, {})["record"])
    f = {lv["name"]: lv for lv in s["mapping"]["levels"]}
    space = {d: f["SARows"]["factors"].get(d, 1) // (16 if d == "C" else 1) for d in "CRS"}
    out = []
    for at in itertools.product(*(range(space[d]) for d in "CRS")):
        group = []
        for t in itertools.product(*(range(f["ABuf"]["factors"][d]) for d in f["ABuf"]["order"])):
            when = {"C": 0, "R": 0, "S": 0, **dict(zip(f["ABuf"]["order"], t))}
            group.append([when[d] * space[d] + i for d, i in zip("CRS", at)])
        out.append(group)
    assert out == group_pairs(wl, G) == [i["pairs"] for m in s["modules"] if m["kind"] == "afeed" for i in m["instances"]]


# ------------------------------------------------------------------ the specification
@pytest.mark.parametrize("wl, p", [(L64, dict(BASE, stream_last=True)), (L128, dict(ND, p_w=2, wline=4, link_bits=128)),
                                   (L512, dict(FLOW, wline=8, p_w=4)), (L128, dict(ND, reduce="chain")), (L512, dict(ND, groups=9, cols=5))])
def test_the_specification_is_whole_and_consistent(wl, p):
    s = json.loads(json.dumps(T.spec(p, wl, BOARD)))
    names = [n for n, _ in s["topology"]["instances"]]
    assert sorted(names) == sorted(i["name"] for m in s["modules"] for i in m["instances"]) and len(names) == len(set(names))
    assert set(s["predicted"]["floorplan"]["assignment"]) == set(names)
    ends = [f[k] for f in s["fifos"] for k in ("from", "to")]
    assert len(ends) == len(set(ends)) and {e.split(".")[0] for e in ends} == set(names), "every FIFO has its own two ports"
    # every memory port has its buffer and its bank, in turn over the banks the kernel can address
    assert [a["bundle"] for a in s["axi"]] == list(range(len(s["axi"]))) == [b["bundle"] for b in s["host_buffers"]]
    assert [a["hbm_bank"] for a in s["axi"]] == [i % BOARD.hbm_banks for i in range(len(s["axi"]))]
    assert len(s["axi"]) == s["predicted"]["resources"]["bundles"] == bundles_of(p)
    size = {b["name"]: b["bytes"] for b in s["host_buffers"]}
    weights = sum(size[a["buffer"]] for a in s["axi"] if a["port"] == "dw")
    assert weights == T.hw_channels(wl["M"], p["cols"]) * wl["C"] * wl["R"] * wl["S"] * 4
    assert s["point"]["key"] == T.key(p) and s["clock"]["kernel_mhz"] == s["predicted"]["clock_mhz"]
    assert {k: s["point"]["params"].get(k, T.KNOB_DEFAULTS.get(k)) for k in p} == p


def test_the_simulated_layer_gets_the_designs_own_clock_and_floorplan():
    p, small = dict(ND, groups=8), L(16, 128, 4, 28, 3, 3)
    whole, check = T.spec(p, L128, BOARD), T.spec(p, small, BOARD, chosen_for=L128)
    assert whole["point"] == check["point"] and whole["clock"] == check["clock"]
    assert whole["predicted"]["floorplan"] == check["predicted"]["floorplan"]
    assert whole["workload"] != check["workload"]


def test_a_mapping_that_is_not_the_hardwares_is_refused():
    record = json.loads(json.dumps(D.evaluate(T, BASE, L128, BOARD, {})["record"]))
    T.spec(BASE, L128, BOARD, record)
    record["levels"][0]["factors"]["M"] *= 2
    with pytest.raises(ValueError, match="the hardware runs"):
        T.spec(BASE, L128, BOARD, record)
