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
from targets.rowsplit.hardware import bundles_of, groups_of, group_pairs, hw_layer, layer_dims, positions, row_padding, rows_split, strip

BOARD = T.board("alveo-u55c")


def L(*dims):
    return D.parse_layer(dict(zip("MCPQRS", dims)))


L64, L128, L512 = L(64, 64, 56, 56, 3, 3), L(128, 128, 28, 28, 3, 3), L(512, 512, 7, 7, 3, 3)
LARGE = L(64, 64, 224, 220, 3, 3)                   # its input alone fills more block RAM than the board has
R2, R3, W8 = L(16, 32, 8, 8, 3, 3), L(32, 64, 8, 8, 3, 3), L(512, 512, 8, 8, 3, 3)
BASE = dict(precision="fp32", groups=4, cols=8, block_W=16, line=1, wline=1, masters_per_afeed=2, p_w=1, stream_last=False,
            pe="vendor")
ND = dict(BASE, grp_ctrl="nd", grp_coalesce=True, grp_zero_reset=True)
FLOW = dict(ND, grp_ctrl="flow", drain_body="flow", block_W=2, linear=True, stream_last=True)
ONE_STATE = dict(FLOW, masters_per_afeed=1, fused_sum=True, port_loaders=True, port_streams=True, weights_on_demand=True, one_state=True, one_state_ports=True,
                 drains_per_word=8)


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
    # sets of groups, and other splits of the reduction
    (L128, dict(BASE, m_groups=2), "position flow"), (L128, dict(BASE, groups=6, split="2x1x3"), "position flow"),
    (L128, dict(FLOW, groups=6, split="2x1x2"), "split"), (L128, dict(FLOW, groups=6, split="6x1x1"), "split"),
    (L128, dict(FLOW, groups=6, split="6"), "split"), (L128, dict(FLOW, groups=6, split="2x1x3x1"), "split"),
    (L128, dict(FLOW, groups=4, cols=30, m_groups=3), "more multipliers"), (L128, dict(FLOW, m_groups=0), "more multipliers"),
    (L128, dict(FLOW, groups=4, cols=3, m_groups=3, p_w=8), "weight feeders"), (L128, dict(FLOW, cols=3, m_groups=3, p_out=2), "output ports"),
    (L(64, 64, 6, 5, 3, 3), FLOW, "middle of its four positions"), (L(64, 64, 1, 6, 3, 3), dict(FLOW, cols=2), "last output beat"),
    # output positions on the columns
    (L128, dict(ND, col_positions=2), "position flow"), (L128, dict(FLOW, col_positions=3), "col_positions"),
    (L512, dict(FLOW, cols=13, col_positions=2), "13 position pairs"), (L512, dict(FLOW, cols=7, col_positions=4), "7 position pairs"),
    (L128, dict(FLOW, groups=36, col_positions=2), "36 x 16 columns"), (L128, dict(FLOW, cols=7, col_positions=2, p_out=4), "14 columns"),
    (L512, dict(FLOW, cols=2, m_groups=2, col_positions=2, afeed_memory="parity"), "m_groups and col_positions"),
    (L128, dict(ND, narrow_pixels=True), "narrow_pixels"),
    (L128, dict(ONE_STATE, one_state=False), "one_state_ports"), (L128, dict(ONE_STATE, masters_per_afeed=2), "one_state_ports"),
    (L128, dict(ONE_STATE, afeed_memory="copies"), "one_state_ports"),
    # tiles of rows
    (L128, dict(ONE_STATE, one_state_ports=False, strips=2), "strips"), (L512, dict(ONE_STATE, strips=8), "strips"), (L128, dict(ONE_STATE, strips=0), "strips"),
    (L(128, 128, 9, 9, 3, 3), dict(ONE_STATE, strips=8), "none of the 9 rows"),
    # the clock
    (L128, dict(ONE_STATE, slower=-1), "no clock"), (L128, dict(ONE_STATE, slower=60), "no clock"),
]


@pytest.mark.parametrize("wl, p, why", REFUSED)
def test_what_cannot_be_built_is_illegal(wl, p, why):
    assert why in (T.legal(p, wl) or "legal")


@pytest.mark.parametrize("wl, p", [
    (L128, BASE), (L128, dict(BASE, cols=11)), (L128, dict(ND, groups=2, cols=40)), (L512, ND), (L128, dict(BASE, line=4)),
    (L128, dict(BASE, wline=64, wline_count=1)), (L512, dict(ND, block_W=50, linear=True, stream_last=True)),
    (L128, dict(ND, block_W=8, drain_body="lean", stream_last=True)), (L128, dict(ND, link_bits=128, drain_body="lean", stream_last=True)),
    (L128, dict(ND, reduce="chain")), (L128, dict(ND, reduce="chain", drain_body="lean", stream_last=True)),
    (L128, dict(ND, reduce="chain", pe="bambu", stream_last=True)), (L512, FLOW), (L128, FLOW), (L64, FLOW),
    (L512, dict(FLOW, cols=12, col_positions=2)), (L512, dict(FLOW, cols=6, col_positions=4)), (L64, dict(FLOW, cols=1, col_positions=4, p_out=4))])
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


@pytest.mark.parametrize("N, Q, S", itertools.product((2, 4), (4, 5, 7, 8, 28), (1, 2, 3, 5)))
def test_banks_serve_a_word_of_a_wide_feeder_at_once(N, Q, S):
    """With output positions on the columns: the 2N pixels of every word are in different banks, for every tap."""
    p, wl = dict(FLOW, afeed_memory="parity", groups=1, cols=1, col_positions=N), L(64, 64, 9, Q, 3, S)
    width, n = Q + S - 1 + row_padding(p, wl), 2 * N
    for first in range(0, positions(p, wl), n):
        for tap in range(3 * width):
            assert len({(tap + t // Q * width + t % Q) % n for t in range(first, first + n)}) == n
    assert T.legal(p, wl) is None and row_padding(dict(p, afeed_memory="copies"), wl) == 0


def test_the_feeders_memory_and_its_requests():
    assert "unaligned" not in [v["afeed_memory"] for v in T.axes_of(FLOW, T.params(L128), L128)[0]], "worse in every way"
    assert "4 lines" in T.legal(dict(FLOW, line=8), L128) and T.legal(dict(FLOW, line=8, afeed_memory="copies"), L128) is None
    assert "afeed_memory" in T.legal(dict(ND, afeed_memory="copies"), L128)


def test_the_space_offers_only_values_a_point_can_have():
    for wl in (L64, L128, L512, L(24, 32, 14, 10, 5, 1)):
        space = T.params(wl)
        assert space["cols"] == list(range(1, wl["M"] + 1)) and set(T.SIZING) < set(space)
        used = {n: set() for n in space}
        for q in T.structures(dict(space, groups=space["groups"][:3], cols=[1, 2], m_groups=[1, 2]), wl):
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
    (L512, dict(FLOW, wline=32, p_w=4)), (L128, dict(ND, reduce="chain", drain_body="lean")),
    (L512, dict(FLOW, cols=5, m_groups=2, p_w=8, p_out=2)), (L128, dict(FLOW, groups=3, cols=3, m_groups=3, split="1x1x3", p_w=9)),
    (L128, dict(FLOW, groups=2, cols=20, split="2x1x1")), (L512, dict(FLOW, cols=5, m_groups=2, p_w=8, port_loaders=True)),
    (L64, dict(FLOW, cols=8, col_positions=2, afeed_memory="parity")), (L512, dict(FLOW, groups=8, cols=5, col_positions=2, afeed_memory="copies", p_w=8)),
    (L512, dict(FLOW, cols=3, col_positions=4, afeed_memory="parity", wline=8, p_w=2, unit_cycles=5)),
    (L128, dict(FLOW, cols=6, col_positions=2, afeed_memory="parity", port_loaders=True)),
    # the pixels come behind the weights of the passes that need them, or over ports of their own, or some of both; one, two and nine passes a chunk
    (L64, dict(ONE_STATE, m_groups=4, p_w=2, shared_ports=True)), (L128, dict(ONE_STATE, m_groups=4, p_w=2)), (L128, dict(ONE_STATE, p_w=4)),
    (LARGE, dict(ONE_STATE, m_groups=4, p_w=2, shared_ports=True, strips=16)), (L64, dict(ONE_STATE, p_w=2, strips=4)), (L512, dict(ONE_STATE, p_w=4, strips=4)),
    (L512, dict(ONE_STATE, cols=11, m_groups=3, p_w=4, shared_ports=True)), (L512, dict(ONE_STATE, groups=2, cols=11, m_groups=3, p_w=6, shared_ports=True)),
    (L(64, 256, 8, 8, 1, 1), dict(ONE_STATE, shared_ports=True)), (L(64, 256, 8, 8, 1, 1), ONE_STATE), (L(64, 256, 8, 8, 2, 1), dict(ONE_STATE, shared_ports=True))]


@pytest.mark.parametrize("wl, p", POINTS)
def test_factorflows_latency_is_the_closed_form(wl, p):
    assert T.legal(p, wl) is None
    e = D.evaluate(T, p, wl, BOARD, {})
    if isinstance(e, str):
        assert "of a region than a design can use" in e
        return
    n, part = p.get("strips", 1), strip(p, wl)
    c = cost.predict(p, part, e["clock_mhz"])
    assert e["clock_mhz"] == cost.asked_mhz(p, part, floorplan.place(p, part))
    assert e["latency_cycles"] == pytest.approx(n * c["n_main"], rel=1e-9) and e["cycles"] == pytest.approx(n * c["cycles"], rel=1e-9)
    levels = {lv["name"]: lv for lv in e["record"]["levels"]}
    M, C, P, Q, R, S = layer_dims(T.mapped_layer(p, wl))
    dram = levels["DRAM"]
    # each word once, but the weights once a strip. The rows that two strips have in common are read twice; FactorFlow's engine takes them for kept
    assert dram["reads"]["in"] == C * (P + R - 1) * (Q + S - 1) and dram["reads"]["w"] == n * M * C * R * S
    assert dram["writes"]["out"] == M * P * Q
    f = {n: lv["factors"] for n, lv in levels.items()}
    T.spec(p, wl, BOARD, e["record"])                # FactorFlow kept the order of the hardware's loops, though another reads less
    assert f["SACols"] == {d: n for d, n in (("M", p["cols"]), ("Q", p.get("col_positions", 1))) if n > 1}
    assert T.math.prod(f["SARows"].values()) == 16 * p["groups"] * p.get("m_groups", 1)
    assert f["SARows"].get("M", 1) == p.get("m_groups", 1)
    assert T.math.prod([*f["DRAM"].values(), *f["ABuf"].values()]) == n * c["n_pass"] and f["DRAM"].get("P", 1) == n


def test_a_slower_clock_is_the_same_hardware():
    """It draws less current and takes longer, and nothing else of the design changes."""
    p = dict(ONE_STATE, m_groups=4, p_w=2)
    slow = dict(p, slower=10)
    s, t = T.spec(slow, L64, BOARD), T.spec(p, L64, BOARD)
    assert s["clock"] == {**t["clock"], "kernel_mhz": t["clock"]["kernel_mhz"] - 50} and s["point"]["key"] == t["point"]["key"] + "/sl10"
    changed = {"point", "clock", "predicted", "provenance"}
    assert {k: v for k, v in s.items() if k not in changed} == {k: v for k, v in t.items() if k not in changed}
    a, b = s["predicted"], t["predicted"]
    assert a["reached_mhz"] == b["reached_mhz"] and a["floorplan"] == b["floorplan"] and a["time_ms"] > b["time_ms"]
    assert a["resources"].pop("milliamps") < b["resources"].pop("milliamps") and a["resources"] == b["resources"]


@pytest.mark.parametrize("wl, p", [(LARGE, dict(ONE_STATE, m_groups=4, p_w=2, shared_ports=True)), (L64, dict(ONE_STATE, p_w=2, p_out=2)), (L(32, 32, 15, 8, 3, 3), dict(ONE_STATE, groups=2))],
                         ids=["large", "64", "small"])
@pytest.mark.parametrize("n", [2, 8])
def test_a_layer_in_strips_is_the_hardware_of_one_strip_started_for_each(wl, p, n):
    """Tiling P gives the memories: everything but them, the mapping's outermost loop and the host's buffers is the design of a layer of a strip's rows."""
    cut, part = dict(p, strips=n), strip(dict(p, strips=n), wl)
    assert part["P"] == -(-wl["P"] // n) and T.resources(cut, wl, BOARD) == T.resources(p, part, BOARD)
    less, whole = T.resources(cut, wl, BOARD), T.resources(p, wl, BOARD)
    assert less["lut"] <= whole["lut"] and (less["bram"] < whole["bram"] or less["bram"] == whole["bram"] and wl["P"] < 16)       # a block is the least
    time = lambda q, l: cost.predict(q, l, 250)["time_ms"]          # noqa: E731
    assert n * time(cut, part) > time(p, wl), "strips never make a design faster"
    s, t = T.spec(cut, wl, BOARD), T.spec(p, part, BOARD)
    assert all(s[k] == t[k] for k in ("array", "schedule", "index_map", "modules", "fifos", "topology", "clock")) and s["workload"] == {**t["workload"], "P": wl["P"]}
    assert s["strips"] == {"count": n, "rows": part["P"]} and "strips" not in t
    for b, own in zip(s["host_buffers"], t["host_buffers"]):
        assert b["bytes"] == n * b["strip_bytes"] and b["strip_data_bytes"] == own["bytes"] and "strip_bytes" not in own
        assert b["strip_bytes"] % 4096 == 0 <= b["strip_bytes"] - own["bytes"] < 4096
    addresses = cost.start_us(cut) - cost.start_us(p)               # each strip has its own part of the buffers, so the host writes them before each start
    assert addresses > 0 and s["predicted"]["time_ms"] == pytest.approx(n * (t["predicted"]["time_ms"] + addresses / 1e3))
    assert s["predicted"]["resources"] == t["predicted"]["resources"]


def test_a_design_that_does_not_fit_a_region_is_refused_and_nothing_else_is():
    """One group is one module: it sits in one region, whose wires are enough for 34 columns and 80% of its DSPs for 39."""
    assert D.evaluate(T, dict(ND, groups=1, cols=34), L128, BOARD, {})["clock_mhz"] > 0
    assert "dsp" in D.evaluate(T, dict(ND, groups=1, cols=40), L128, BOARD, {})


# ------------------------------------------------------------------ the groups' pairs are the mapping
@pytest.mark.parametrize("wl", [L64, L128, L512, R2, R3], ids=["64ch", "128ch", "512ch", "R2", "R3"])
def test_the_groups_pairs_cover_every_chunk_and_tap_once(wl):
    """As the groups split the reduction by themselves, and in every other way."""
    chunks = wl["C"] // 16
    every = set(itertools.product(range(chunks), range(wl["R"]), range(wl["S"])))
    splits = [s for s in T.params(wl)["split"] if s]
    assert len(splits) == len(set(splits)) == T.math.prod(len(T.divisors(n)) for n in (chunks, wl["R"], wl["S"])) - 1
    for G, split in [(G, "") for G in T.params(wl)["groups"]] + [(T.math.prod(map(int, s.split("x"))), s) for s in splits]:
        assert split == "" or T.legal(dict(FLOW, groups=G, cols=1, split=split), wl) is None or G == len(every)
        gp = group_pairs(wl, G, split)
        assert len(gp) == G and all(len(g) == len(every) // G for g in gp)
        seen = [tuple(t) for g in gp for t in g]
        assert len(seen) == len(set(seen)) and set(seen) == every
        cg, rg, sg = rows_split(layer_dims(wl), G, split)
        assert cg * rg * sg == G and chunks % cg == wl["R"] % rg == wl["S"] % sg == 0
        assert groups_of(layer_dims(wl), G, split)[2] == chunks // cg == max(len({t[0] for t in g}) for g in gp)


@pytest.mark.parametrize("wl, G, split", [(L64, 4, ""), (L128, 4, ""), (L128, 6, ""), (L128, 9, ""), (L128, 12, ""), (R2, 6, ""), (R3, 3, ""),
                                          (L128, 3, "1x1x3"), (L128, 6, "2x1x3"), (L(64, 48, 8, 8, 3, 3), 3, "1x3x1"), (L128, 2, "")])
def test_the_mapping_levels_are_the_groups_pairs(wl, G, split):
    """The pairs rebuilt from the specification's mapping alone: SARows the inner digit of each reduction dimension, ABuf
    the outer one, ABuf's loop order the order of the passes."""
    p = dict(BASE, groups=G, cols=1, masters_per_afeed=1) if not split else dict(FLOW, groups=G, cols=1, split=split, m_groups=2)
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
    assert out == group_pairs(wl, G, split) == [i["pairs"] for m in s["modules"] if m["kind"] == "afeed" for i in m["instances"]]


# ------------------------------------------------------------------ the specification
@pytest.mark.parametrize("wl, p", [(L64, dict(BASE, stream_last=True)), (L128, dict(ND, p_w=2, wline=4, link_bits=128)),
                                   (L512, dict(FLOW, wline=8, p_w=4)), (L128, dict(ND, reduce="chain")), (L512, dict(ND, groups=9, cols=5)),
                                   (L512, dict(FLOW, cols=3, m_groups=4, p_w=8, p_out=2)), (L128, dict(FLOW, groups=6, cols=2, m_groups=2, split="2x1x3")),
                                   (L128, dict(FLOW, groups=4, cols=6, port_loaders=True)),
                                   (L512, dict(FLOW, groups=4, cols=3, m_groups=2, p_w=4, p_out=2, port_loaders=True)),
                                   (L128, dict(FLOW, cols=6, port_loaders=True, narrow_pixels=True)),
                                   (L512, dict(FLOW, cols=6, col_positions=2, afeed_memory="parity", p_out=4)), (L128, dict(FLOW, cols=6, col_positions=2, afeed_memory="parity", port_loaders=True))])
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
    zeros = p.get("weights_on_demand", False) * T.out_cols(p) * p["groups"] * 64           # those of a pass more
    assert weights == T.hw_channels(wl["M"], T.out_cols(p)) * wl["C"] * wl["R"] * wl["S"] * 4 + zeros
    assert s["point"]["key"] == T.key(p) and s["clock"]["kernel_mhz"] == s["predicted"]["clock_mhz"]
    assert {k: s["point"]["params"].get(k, T.KNOB_DEFAULTS.get(k)) for k in p} == p


def test_the_pixels_go_over_in_halves():
    """From one port of a feeder to all its groups, and every other link stays as it was."""
    p = dict(FLOW, groups=2, cols=4, m_groups=3)
    whole, halves = (T.spec(dict(p, narrow_pixels=x), L128, BOARD)["fifos"] for x in (False, True))
    pixels = [f for f in halves if f["to"].endswith(".a")]
    assert [(f["from"], f["to"], f["pieces"], f["burst"]) for f in pixels] == [(f"afeed{u // 3}.o", f"grp{u}.a", 2, 2) for u in range(6)]
    assert [f["width_bits"] for f in pixels] == [f["width_bits"] for f in whole if f["to"].endswith(".a")]
    assert [f for f in halves if f not in pixels] == [f for f in whole if not f["to"].endswith(".a")]


def test_the_groups_that_ask_for_their_weights_have_no_pacer():
    """The feeder's words go to them, with a pass of zeros at the end, over links that name the port that asks. Nothing else changes."""
    p = dict(FLOW, groups=2, cols=4, m_groups=3)
    paced, asks = (T.spec(dict(p, weights_on_demand=x), L128, BOARD) for x in (False, True))
    count = {m["kind"]: m["count"] for m in paced["modules"]}
    assert count.pop("wpace") == 6 and count == {m["kind"]: m["count"] for m in asks["modules"]}
    weights = [f for f in asks["fifos"] if f["to"].endswith(".w")]
    assert [(f["from"], f["to"], f["on_demand"]) for f in weights] == [(f"wfeed.o{u}", f"grp{u}.w", "take") for u in range(6)]
    passes = [next(m["params"]["n_pass"] for m in s["modules"] if m["kind"] == "wfeed") for s in (paced, asks)]
    assert passes[1] == passes[0] + 1
    rest = [[f for f in s["fifos"] if not f["to"].endswith(".w")] for s in (paced, asks)]
    assert rest[0] == rest[1]
    assert "only the flow" in T.legal(dict(ND, weights_on_demand=True), L128)


@pytest.mark.parametrize("K, p_w, p_out", [(2, 1, 1), (3, 4, 2), (2, 2, 4)])
def test_a_set_of_groups_has_its_own_drains_and_shares_the_feeders(K, p_w, p_out):
    """Group module g*K + k: feeder g sends it the activations, and the drains k*cols ... add it up, in the order of the reduction."""
    p = dict(FLOW, groups=4, cols=4, m_groups=K, p_w=p_w, p_out=p_out)
    s = T.spec(p, L512, BOARD)
    count = {m["kind"]: m["count"] for m in s["modules"]}
    assert count == {"afeed": 4, "grp": 4 * K, "wpace": 4 * K, "wfeed": p_w, "drain": 4 * K, "merge": p_out, "writer": p_out}
    links = {(f["from"].split(".")[0], f["to"]) for f in s["fifos"]}
    for u in range(4 * K):
        assert (f"afeed{u // K}", f"grp{u}.a") in links
        for d in range(4 * K):
            assert ((f"grp{u}", f"drain{d}.s{u // K}") in links) == (d // 4 == u % K)
    r, one = T.resources(p, L512, BOARD), T.resources(dict(p, m_groups=1, cols=4 * K), L512, BOARD)
    assert r["dsp"] == one["dsp"] and r["bram"] == one["bram"] and r["bundles"] == one["bundles"]
    # the same mapping in smaller modules: the same passes, and nothing but the groups' own logic, their FIFOs and the feeders' outputs more
    assert T.core(p, L512, 250)["n_pass"] == T.core(dict(p, m_groups=1, cols=4 * K), L512, 250)["n_pass"]
    assert 0 < r["lut"] - one["lut"] < 4 * (K - 1) * 3_000


def test_the_simulated_layer_gets_the_designs_own_clock_and_floorplan():
    p, small = dict(ND, groups=8), L(16, 128, 4, 28, 3, 3)
    whole, check = T.spec(p, L128, BOARD), T.spec(p, small, BOARD, chosen_for=L128)
    assert whole["point"] == check["point"] and whole["clock"] == check["clock"]
    assert whole["predicted"]["floorplan"] == check["predicted"]["floorplan"]
    assert whole["workload"] != check["workload"]


@pytest.mark.parametrize("rows", [224, 217])
def test_the_simulation_of_a_layer_in_strips_runs_two_of_them(rows):
    """The hardware doesn't know how many there are, nor that the last one can have rows below the layer's."""
    wl, p = L(64, 64, rows, 24, 3, 3), dict(ONE_STATE, m_groups=4, p_w=2, shared_ports=True, strips=16)
    small, _ = T.check_layer(p, wl)
    s, whole = T.spec(p, small, BOARD, chosen_for=wl), T.spec(p, wl, BOARD)
    assert whole["strips"] == {"count": 16, "rows": 14} and s["strips"]["count"] == 2 and small["P"] <= 2 * 14
    assert s["point"] == whole["point"] and s["predicted"]["floorplan"] == whole["predicted"]["floorplan"] and s["clock"] == whole["clock"]
    assert next(lv for lv in s["mapping"]["levels"] if lv["name"] == "DRAM")["factors"]["P"] == 2


def test_a_mapping_that_is_not_the_hardwares_is_refused():
    record = json.loads(json.dumps(D.evaluate(T, BASE, L128, BOARD, {})["record"]))
    T.spec(BASE, L128, BOARD, record)
    record["levels"][0]["factors"]["M"] *= 2
    with pytest.raises(ValueError, match="the hardware runs"):
        T.spec(BASE, L128, BOARD, record)


def test_every_word_of_the_flow_is_taken():
    """A word left in a FIFO would be the first of the kernel's next run: the drains take all that the groups send."""
    from targets.rowsplit import flow as F
    odd = 0
    for npos, cols, nin, npass in itertools.product((50, 98, 392, 1568), (4, 7, 16), (1, 2, 4, 8), (9, 18, 36)):
        for units, fused, streams in ((1, False, False), (3, False, False), (5, False, True), (1, True, False), (1, True, True)):
            if units > 1 and F.slow_levels(nin) is None:
                continue
            a, late = (npos, nin, npass, units, fused, streams), F.late(nin, units, fused)
            words, first = npass * (npos // 2), F.first_pairs(npos, cols)
            sent = words + F.lead(npos, cols, nin, units, fused) - 1 - 2 + F.flush(*a) - late
            taken = F.lead(npos, cols, nin, units, fused) + words + F.drain_flush(*a)
            assert taken - sent == 2 and (first + words + F.tail_words(*a)) % 2 == 0
            assert cols < first <= npos // 2 and (npos // 2 - first) % 2 == 0      # every column's weights, and each pass starts as after a whole one
            odd += F.spare(*a)
    assert odd, "no case with a spare word"
