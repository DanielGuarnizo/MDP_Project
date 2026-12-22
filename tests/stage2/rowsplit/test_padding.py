"""Output padding: a layer whose P x Q is not a multiple of 16, or whose Q is odd, is computed on
the padded grid (host_data.hw_layer) and its P x Q corner is bit-exact the unpadded layer's.

    python -m pytest tests/stage2/rowsplit/test_padding.py

Every module computes the padded layer (M, C, P_hw, Q_hw, R, S) on the zero-padded input; the
host drops the padded positions (host_data.crop). A valid output position (p < P, q < Q) reads
rows p..p+R-1 <= P+R-2 and columns q..q+S-1 <= Q+S-2 only, so it never touches a padded pixel
and its accumulation (THE CONTRACT's order) is the unpadded one, bit for bit. The composed
fixture of 32,64,7,7,3,3 (/scratch/dguarnizo/polar_c/pad, Bambu 2026.11, 2026-11-14) is
bit-exact against the padded golden: p1 4g2c/W16/stream, p2 4g8c/W8/1 master/dump; on Bambu
2024.10 too (2026-11-18, /scratch/dguarnizo/polar_e/fx/p1, p2: 2048/2048, 29,209 and 29,062 cycles).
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


@pytest.mark.parametrize("M,C,P,Q,R,S,G,cols", [(32, 64, 7, 7, 3, 3, 4, 2), (16, 32, 5, 3, 1, 1, 2, 8),
                                                (16, 16, 6, 10, 3, 3, 3, 4)])
def test_the_valid_corner_is_bit_exact_the_unpadded_layers(M, C, P, Q, R, S, G, cols):
    rng = np.random.default_rng(7)
    x = rng.uniform(-1, 1, (C, P + R - 1, Q + S - 1)).astype(np.float32)
    w = rng.uniform(-1, 1, (M, C, R, S)).astype(np.float32)
    nch = C // 16
    pairs = [(c, r, s) for c in range(nch) for r in range(R) for s in range(S)]
    gp = [pairs[g::G] for g in range(G)]
    want = host_data.reference(x, w, cols, group_pairs=gp)
    _, gold, o = host_data.buffers(host_data.pad_input(x, P, Q, R, S), w, cols, group_pairs=gp)
    Ph, Qh = host_data.hw_layer(P, Q)
    assert o.shape == (M, Ph, Qh) and (Ph * Qh) % 16 == 0 and Qh % 2 == 0
    assert np.array_equal(host_data.crop(gold, M, P, Q, cols).view(np.uint32), want.view(np.uint32))


def test_stage_2_plans_the_padded_grid_and_the_host_files_crop(tmp_path):
    """The 7x7 layer: every generator gets 8 x 8 = 64 positions, the host writes the padded
    buffers, and streams.json records the grid and the valid corner."""
    sys.path.insert(0, str(ROOT / "src"))
    from design_flow.targets import rowsplit as T
    p = dict(precision="fp32", groups=4, cols=2, block_W=16, line=1, wline=1, masters_per_afeed=2,
             p_w=1, stream_last=True, pe="vendor", clock_mhz=100)
    spec = json.loads(json.dumps(T.build_spec(p, dict(M=32, C=64, P=7, Q=7, R=3, S=3), T.board("alveo-u55c"))))
    f = tmp_path / "a.json"
    f.write_text(json.dumps(spec))
    out = tmp_path / "out"
    r = subprocess.run([sys.executable, str(RS / "stage2.py"), "--arch", str(f), "--out", str(out)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    rec = json.loads((out / "stage2.json").read_text())
    assert (rec["derived"]["P_hw"], rec["derived"]["Q_hw"], rec["derived"]["n_pos"]) == (8, 8, 64)
    g = rec["generators"]
    assert [str(v) for v in g["afeed"][:4]] == ["--P", "8", "--Q", "8"]
    meta = json.loads((out / "input_data" / "streams.json").read_text())
    assert meta["hw_layer"] == {"P": 8, "Q": 8, "valid": {"P": 7, "Q": 7}}
    assert meta["max_abs_err_vs_fp64"] < 1e-4
