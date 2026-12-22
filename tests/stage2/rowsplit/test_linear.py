"""Linear positions (params.linear, FactorFlow's knob `linear`), polar_512/padw 2026-12-15,
integrated 2026-12-17 (the padw study's weight-load modes, --wmode, were NOT integrated: weight
double buffering is not reachable on Bambu 2024.10, and the 'wide' word's 4096-bit FIFO was never
synthesised).

Linear positions: the P*Q positions in row-major order n = p*Q + q, two a 1024-bit afeed word
across output-row boundaries, P*Q rounded up to even and to whole W blocks (7x7: 50 instead of
the padded grid's 64). The composed fixture of 32,32,7,7,3,3 (2g2c, W50 one block, stream) was
bit-exact, 2048/2048 (padw/fx/l50). These tests pin the host layout, the plan and the C shape.
"""
import json
import pathlib
import subprocess
import sys

import numpy as np
import pytest

ROOT = pathlib.Path(__file__).resolve().parents[3]
RS = ROOT / "src" / "design_flow" / "rowsplit"
sys.path.insert(0, str(RS))
import host_data  # noqa: E402
import stage2  # noqa: E402


def choice(W=50, stream=True, linear=True, M=32, C=32, P=7, Q=7, G=2, cols=2, **extra):
    ch = {"schema": "ff-choice/1",
          "workload": {"M": M, "C": C, "P": P, "Q": Q, "R": 3, "S": 3, "N": 1, "Pstride": 1, "Qstride": 1,
                       "Rdilation": 1, "Sdilation": 1},
          "precision": "fp32", "board": "alveo-u55c", "family": "row-split-pipe",
          "params": {"cols": cols, "groups": G,
                     "group_pairs": [[list(t) for t in g] for g in host_data.legacy_pairs(C, 3, 3, G)],
                     "block_W": W, "line": 1, "wline": 4, "masters_per_afeed": 2, "p_w": G,
                     "stream_last": stream, "pe": "vendor", "release": "2024.10"},
          "mapping": {"levels": []}, "predicted": None}
    if linear:
        ch["params"]["linear"] = True
    ch["params"].update(extra)
    ch["derived"] = {**stage2.derive(ch), "drain_adders": 8}
    return ch


@pytest.mark.parametrize("P,Q,W,want", [(7, 7, 50, 50), (7, 7, 10, 50), (7, 7, 16, 64), (7, 7, 2, 50),
                                        (8, 8, 16, 64), (5, 5, 26, 26), (28, 28, 16, 784)])
def test_linear_positions_round_to_even_then_to_whole_blocks(P, Q, W, want):
    assert host_data.lin_npos(P, Q, W) == want


def test_linear_golden_is_the_layer_in_row_major_order_with_zeros_past_the_stream():
    rng = np.random.default_rng(3)
    M, C, P, Q, R, S, cols, nc = 4, 16, 7, 7, 3, 3, 2, 50
    x = rng.uniform(-1, 1, (C, P + R - 1, Q + S - 1)).astype(np.float32)
    w = rng.uniform(-1, 1, (M, C, R, S)).astype(np.float32)
    xp = host_data.pad_input_lin(x, P, Q, R, S, nc)
    assert xp.shape == (C, 8 + R - 1, Q + S - 1)            # ceil(50/7) = 8 output rows
    bufs, gold, o = host_data.buffers(xp, w, cols, stages=1, masters=2, linear=nc)
    ref = host_data.reference(x, w, cols, stages=1)          # the unpadded layer
    assert np.array_equal(host_data.crop_lin(gold, M, P, Q, cols, nc), ref)
    g = np.frombuffer(gold, "<f4").reshape(M // cols, 4, cols, 16)
    assert len(gold) == M * 4 * 64                           # 4 output beats a column
    assert not g[:, 3, :, nc - 48:].any()                    # positions 50..63: zeros
    assert len(bufs["dram_3"]) == M * 4 * 64                 # the output buffer (afeed 0, 1; weights 2): M x NBO beats


def test_plan_of_a_linear_choice():
    p = stage2.plan(choice())
    g = p["generators"]
    a = g["afeed"]
    assert a[a.index("--linear") + 1] == 50 and a[a.index("--k") + 1] == 14 and a[a.index("--P") + 1] == 7
    assert g["grp"][g["grp"].index("--npos") + 1] == 50 and g["grp"][g["grp"].index("--wpack") + 1] == 50
    d = g["drain"]
    assert "--partial" in d and d[d.index("--accw") + 1] == "2" and "--stream_last" in d
    s = g["small"]
    assert s[s.index("--npos") + 1] == 64 and s[s.index("--nout") + 1] == 32 * 4
    assert g["host"][-2:] == ["--linear", 50]
    assert stage2.validate(choice())[0].startswith("linear positions: 49 -> 50")


def test_the_default_plan_is_unchanged_by_the_new_fields():
    a = stage2.plan(choice(W=16, linear=False, P=8, Q=8))
    assert "--linear" not in a["generators"]["afeed"] and "--partial" not in a["generators"]["drain"]
    assert "--ctrl" not in a["generators"]["grp"] and "--wline-count" not in a["generators"]["small"]


@pytest.mark.parametrize("edit,msg", [
    (dict(W=10, stream=True), "stream_last with linear positions"),
    (dict(Q=9, P=9, W=82), "2Q > 14"),
    (dict(grp_ctrl="bogus"), "grp_ctrl"),
    (dict(wline_count=2), "wline_count"),
])
def test_linear_and_knob_refusals(edit, msg):
    with pytest.raises(ValueError, match=msg):
        stage2.validate(choice(**edit))


def _gen(script, args, tmp_path):
    out = tmp_path / script
    subprocess.run([sys.executable, str(RS / script), *map(str, args), "--out", str(out)], check=True,
                   capture_output=True)
    return out


def test_linear_afeed_streams_two_rows_with_fixed_offsets(tmp_path):
    d = _gen("gen_afeed.py", ["--P", 7, "--Q", 7, "--nmb", 2, "--k", 14, "--pack", 2, "--tail", 52,
                              "--linear", 50, "--nchunk", 1], tmp_path)
    c = (d / "conv.c").read_text()
    assert "#define NRAW 90" in c                            # 10 x 9 input rows x cols
    assert "for (int sg = 0; sg < 3; sg++)" in c             # 3 segments of 14 + 8
    assert "beat_t b7 = buf[ad + 9];" in c                   # row p+1 starts WD = 9 words on
    assert "int ad = (rk) * 9 + s + 54;" in c                # the remainder iteration


def test_partial_drain_writes_ceil_npos_over_16_beats(tmp_path):
    d = _gen("gen_drain.py", ["--npos", 50, "--nchunk", 3, "--nmb", 2, "--nin", 2, "--w", 50, "--unswitch",
                              "--wideacc", "--accw", 2, "--adders", 8, "--skip", 1, "--partial", "--stream_last"],
             tmp_path)
    c = (d / "conv.c").read_text()
    assert "#define NBO 4" in c and "acc_w[32]" in c and "volatile obeat_t *sout" in c
    assert "sout[mb * NBO + 3] = (obeat_t)nw24;" in c       # the last beat: positions 48, 49


def test_a_narrow_link_on_linear_positions_reads_partial_beats():
    """link_bits 160 = 5 floats a word: W 50 is 10 words, the drain at W' 5 with 1-position accumulator
    words and the partial last output beat (--partial)."""
    p = stage2.plan(choice(W=50, stream=False, link_bits=160))
    d = p["generators"]["drain"]
    assert d[d.index("--w") + 1] == 5 and d[d.index("--accw") + 1] == "1" and "--partial" in d
    assert d[d.index("--skip") + 1] == "10"
    assert p["generators"]["grp"][-2:] == ["--link", 160]
