"""Stage 1, resources: the model reproduces every built design's placed/routed report."""
import pytest

from .common import WORKLOADS, config_for

# (precision, rows, cols, line) -> (LUT, DSP, BRAM) from the designs' own reports.
BUILT = {
    "D": (("fp32", 16, 32, 1), (641_566, 2_052, 326)),     # dD/c32w16tree, placed
    "B": (("fp32", 16, 32, 8), (652_110, 2_052, 870)),     # dE6/b8, placed
    "A": (("fp32", 16, 32, 16), (671_350, 2_052, 1_382)),  # dE6/a16, routed
    "i8c32ww8": (("int8", 16, 32, 1), (386_500, 4, 326)),  # deploy_i8c32ww8, placed
}


@pytest.mark.parametrize("design", sorted(BUILT))
def test_reproduces_built_design(template, board, design):
    (prec, rows, cols, line), (lut, dsp, bram) = BUILT[design]
    c = config_for(template, board, WORKLOADS["medium"], prec, rows, cols, line)
    need = template.resources(c, WORKLOADS["medium"], board)["need"]
    assert need == {"lut": lut, "dsp": dsp, "bram": bram}


def test_the_largest_routed_design_fits_and_nothing_bigger(template, board):
    a = config_for(template, board, WORKLOADS["medium"], "fp32", 16, 32, 16)
    assert template.resources(a, WORKLOADS["medium"], board)["fits"]
    configs, _ = template.legal_configs(WORKLOADS["medium"], "fp32", board)
    for c in configs:
        if c.macs > 512:
            r = template.resources(c, WORKLOADS["medium"], board)
            assert not r["fits"] and "lut" in r["over"]


def test_drain_bram_follows_positions(template, board):
    """acc[n_pos] per column, 1,024 32-bit words per RAMB36."""
    for name, per_col in (("medium", 4), ("small", 1), ("large", 1)):
        c = config_for(template, board, WORKLOADS[name], "fp32", 16, 32, 1)
        assert template.resources(c, WORKLOADS[name], board)["drain_bram"] == 32 * per_col
