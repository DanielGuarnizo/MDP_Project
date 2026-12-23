"""The row-split target's parameters, one by one: what each costs, against its measurement, and where it is legal: the
narrow group-to-drain links, the lean drain, the weight feeders, the requested clock (test_rowsplit_knobs.py: the block
control, linear positions, the weight lines; test_rowsplit_chain.py: the chain)."""
import pytest

from . import common  # noqa: F401  (puts FactorFlow on sys.path)
from targets.rowsplit import target as T

R1 = dict(M=64, C=64, P=8, Q=8, R=3, S=3)
L64 = dict(M=64, C=64, P=56, Q=56, R=3, S=3)
L128 = dict(M=128, C=128, P=28, Q=28, R=3, S=3)
R1P = dict(precision="fp32", groups=4, cols=8, block_W=16, line=1, wline=1, masters_per_afeed=2,
           p_w=1, stream_last=False, pe="vendor", clock_mhz=100, release="2024.10", link_bits=0)
P128 = dict(R1P, block_W=8, wline=4, grp_ctrl="nd", wline_count=1)


# ------------------------------------------------------------------ the group-to-drain links
def test_factorflow_prices_the_links_cycles_as_measured():
    w, n = T.core(dict(R1P), L128), T.core(dict(R1P, link_bits=128), L128)
    assert n["link_words"] == 4 and w["link_words"] == 1
    assert n["grp_pass"] - w["grp_pass"] == pytest.approx(w["blocks"] * 3 * T.GRP_LINK_WORD_CYCLES)
    assert n["drain_pop"] == pytest.approx(w["blocks"] * (T.DRAIN_LINK_CYCLES_A + 4 * T.DRAIN_LINK_CYCLES_B))
    assert n["drain_adders"] >= w["drain_adders"]
    # at 8 groups the 128-bit drain's word period limits the pass (DRAIN_WORD_*, the composed g8
    # fixture): the pass is its words x the period, and no adder count shortens it
    g8 = dict(T.FP_ANCHOR)
    g8n = T.core(dict(g8, link_bits=128), L128)
    assert g8n["drain_pass"] == pytest.approx(g8n["blocks"] * 4 * T.DRAIN_WORD_CYCLES_G8[128])
    assert g8n["pass_t"] == g8n["drain_pass"] > g8n["grp_pass"] + g8n["c_wl"]
    assert g8n["drain_adders"] >= T.core(g8, L128)["drain_adders"]


def test_factorflow_prices_the_narrow_fifos_and_logic():
    """LUT: the G x cols FIFOs 384 bits narrower, the measured grp link logic, the drain priced at
    its own 4-position beat, and the drain adders the extra beats cost (vendor 237 LUT, 2 DSP)."""
    w, n = T.resources(dict(R1P), L128), T.resources(dict(R1P, link_bits=128), L128)
    G, cols = 4, 8
    da = T.core(dict(R1P, link_bits=128), L128)["drain_adders"] - T.core(dict(R1P), L128)["drain_adders"]
    lut = (-T.FIFO_LUTRAM_PER_BIT * (512 - 128) * G * cols + G * cols * T.GRP_LINK_LUT_PER_COL
           - cols * (T.shipped_drain_lut(G, 16, False) - T.shipped_drain_lut(G, 4, False))
           + cols * da * T.OPERATORS["vendor"]["add"][0])
    assert n["lut"] - w["lut"] == pytest.approx(lut, abs=2)
    assert n["dsp"] - w["dsp"] == cols * da * T.OPERATORS["vendor"]["add"][1]


def test_link_is_a_point_parameter_with_its_own_legality():
    assert T.params(R1)["link_bits"] == [0, 128, 160]          # 160: the linear layout only (LINK_RUN)
    assert "linear" in T.legal(dict(R1P, link_bits=160, block_W=40), dict(R1, P=10))
    assert T.legal(dict(R1P, link_bits=128), R1) is None
    assert "link_bits" in T.legal(dict(R1P, link_bits=96), R1)
    assert "2024.10" in T.legal(dict(R1P, link_bits=128, release="2026.11"), R1)
    assert "stream_last" in T.legal(dict(R1P, link_bits=128, stream_last=True), R1)
    assert T.legal(dict(R1P, stream_last=True), R1) is None
    assert T.key(dict(R1P, link_bits=128)).endswith("/link128") and "link" not in T.key(dict(R1P))


# ------------------------------------------------------------------ the lean drain
def test_the_rule_builds_what_was_measured():
    assert T.lean_drain(dict(P128, block_W=8)) == dict(pp=4, slice="select", late_store=False, bambu_adders=16,
                                                       units=8, states=2, beat_cycles=6.0)
    assert T.lean_drain(dict(P128, block_W=16))["beat_cycles"] == 10.0
    w10 = T.lean_drain(dict(P128, block_W=10))
    assert (w10["pp"], w10["slice"], w10["units"], w10["beat_cycles"]) == (2, "shift", 8, 11.0)


def test_lean_is_offered_and_legal_only_where_built():
    assert T.params(L128)["drain_body"] == ["shipped", "lean", "flow"]  # FF chooses (2026-12-20; flow 2026-12-21)
    lean = dict(P128, drain_body="lean")
    assert T.legal(lean, L128) is None and T.key(lean).endswith("/lean")
    assert T.legal(dict(lean, stream_last=True), L128) is None          # stream_last at any W
    assert T.legal(dict(P128, stream_last=True), L128) is not None      # the shipped body: W 16 only
    assert T.legal(dict(lean, link_bits=128), L128) is not None
    assert T.legal(dict(lean, reduce="chain"), L128) is not None
    assert T.legal(dict(lean, release="2026.11"), L128) is not None


def test_the_default_point_is_unchanged():
    assert "/lean" not in T.key(P128) and "drain_body" not in T.point_params(P128)
    assert T.predict(P128, L128)["drain_adders"] == 8


def test_the_rule_gives_only_forms_bit_exact_in_a_composed_fixture():
    """(positions an iteration, slice) of the lean drains that ran in a composed fixture; (4, "shift") passed its module
    tests and FAILED composed."""
    for w in (8, 10, 12, 14, 16):
        r = T.lean_drain(dict(P128, block_W=w))
        assert (r["pp"], r["slice"], r["late_store"]) in {(4, "select", False), (2, "shift", False)}


# ------------------------------------------------------------------ the weight feeders
def test_p_w_is_searched_and_legal_only_when_it_divides_the_groups():
    assert T.params(R1)["p_w"] == [1, 2, 3, 4, 6, 9, 12, 18]          # divisors of the group counts
    assert T.legal(dict(R1P, p_w=3), R1).startswith("p_w = 3 weight feeders must divide the 4 groups")
    assert T.legal(dict(R1P, p_w=4), R1) is None
    assert T.resources(dict(R1P, p_w=4), R1)["bundles"] == 4 * 2 + 4 + 1


def test_the_weight_path_is_divided_across_the_feeders():
    w1 = T.predict(R1P, R1)
    for p_w in (2, 4):
        w = T.predict(dict(R1P, p_w=p_w), R1)
        assert w["n_w_own"] == pytest.approx(w1["n_w_own"] / p_w)
        assert w["n_comp"] == w1["n_comp"] and w["n_load"] == w1["n_load"]
    assert T.evidence(R1P, R1)["p_w"] == "measured"


# ------------------------------------------------------------------ the requested clock
def test_clock_offered_and_legality():
    assert all(f % 5 == 0 for f in T.CLOCK_OFFERED) and max(T.CLOCK_OFFERED) == T.MAX_CLOCK_MHZ == 120      # XRT's grid
    p, wl = dict(R1P, stream_last=True), L64
    assert T.legal(dict(p, clock_mhz=120), wl) is None
    assert "clock_mhz 125" in str(T.legal(dict(p, clock_mhz=125), wl))


def test_requested_clock_costs_6_5_percent_lut_and_is_model_evidence():
    """The kernel's LUT grow by the measured replication; the platform's, the same whatever is asked, do not."""
    wl, p = L64, dict(R1P, stream_last=True)
    a, b = T.resources(p, wl), T.resources(dict(p, clock_mhz=115), wl)
    kernel = a["lut"] - T.platform_lut(a["bundles"])
    assert b["lut"] - a["lut"] == pytest.approx(0.0654 * kernel, abs=0.0001 * kernel)
    assert b["dsp"] == a["dsp"] and b["bram"] == a["bram"] and T.resources(dict(p, clock_mhz=85), wl) == a
    t100, t120 = T.predict(p, wl)["time_ms"], T.predict(dict(p, clock_mhz=120), wl)["time_ms"]
    assert 1.1 < t100 / t120 <= 1.2     # ~1/f: the HBM latency is fixed in ns, so a cycle count grows a little
