"""Stage 1, template legality: only shapes the generator can emit, each exclusion named."""
from .common import WORKLOADS, config_for


def test_every_config_obeys_the_generator_rules(template, board):
    for name, wl in WORKLOADS.items():
        for prec in ("fp32", "int8"):
            configs, _ = template.legal_configs(wl, prec, board)
            v = template.variants[prec]
            crs, n_pos = wl["C"] * wl["R"] * wl["S"], wl["P"] * wl["Q"]
            assert configs, f"{name}/{prec}: no configuration"
            for c in configs:
                assert crs % c.rows == 0 and wl["M"] % c.cols == 0      # rows | CRS, cols | M
                assert c.cols % c.stages == 0                            # stages | cols
                assert n_pos % c.wpack == 0 and n_pos % c.owpack == 0    # packed beats tile P*Q
                assert c.beat_bits & (c.beat_bits - 1) == 0              # AXI width: a power of two
                assert 8 <= c.beat_bits <= board.max_beat_bits
                beats = (wl["M"] // c.cols) * (crs // c.rows) * n_pos // c.positions_per_beat
                assert beats % c.masters == 0 and c.masters <= board.hbm_banks
                assert c.line in v.feeder_cycles_per_beat


def test_fp32_rows_are_limited_by_the_bus(template, board):
    """One fp32 position per beat: rows x 32 bits <= 512, so rows <= 16."""
    configs, excluded = template.legal_configs(WORKLOADS["medium"], "fp32", board)
    assert max(c.rows for c in configs) == 16
    assert any("AXI width" in reason for reason in excluded)


def test_int8_packs_positions_into_full_beats(template, board):
    c = config_for(template, board, WORKLOADS["medium"], "int8", 16, 32, 1)
    assert c.positions_per_beat == 4 and c.beat_bits == 512


def test_column_beat_packs_the_widest_power_of_two(template, board):
    medium = config_for(template, board, WORKLOADS["medium"], "fp32", 16, 32, 8)
    large = config_for(template, board, WORKLOADS["large"], "fp32", 16, 32, 8)
    assert medium.wpack == 16                  # 3,136 = 16 x 196: a 512-bit beat
    assert large.wpack == 1                    # 49 is odd: one position per beat ...
    assert any("cosim-verified at 128 and 512" in e for e in large.extrapolations)  # ... flagged


def test_measured_shape_has_no_extrapolations(template, board):
    c = config_for(template, board, WORKLOADS["medium"], "fp32", 16, 32, 16)
    assert c.extrapolations == []
