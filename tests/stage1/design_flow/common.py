"""Helpers shared by the stage-1 design-flow tests.

Stage 1 lives in src/design_flow and runs FactorFlow through its command line,
so most tests call `S1.run(...)` exactly as a user would. The model-level tests
(calibration) map one configuration with FactorFlow's own API instead, in this
process; `factorflow_settings()` sets FactorFlow up the way stage 1's command
line does and restores it afterwards, so no other test sees the change.
"""
import contextlib
import io
import json
import os
import sys

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
SRC = os.path.join(REPO, "src")
FF_DIR = os.path.join(REPO, "FactorFlow")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from design_flow import stage1 as S1          # noqa: E402,F401
from design_flow.boards import get_board      # noqa: E402,F401
from design_flow.templates import TEMPLATES   # noqa: E402,F401

# The paper's three workloads: every one is exactly 115,605,504 MACs. Named by the
# ResNet-18 residual stage they come from (stage1/2/4); small/medium/large are the
# older names of the same layers.
WORKLOADS = {
    "small":  {"M": 128, "C": 128, "P": 28, "Q": 28, "R": 3, "S": 3},
    "medium": {"M": 64,  "C": 64,  "P": 56, "Q": 56, "R": 3, "S": 3},
    "large":  {"M": 512, "C": 512, "P": 7,  "Q": 7,  "R": 3, "S": 3},
}
LAYERS = {"stage1": WORKLOADS["medium"], "stage2": WORKLOADS["small"],
          "stage4": WORKLOADS["large"]}
DATAFLOW = ["dataflow-bambu"]


def request(workload, precision="fp32", board="alveo-u55c"):
    """A stage-1 configuration: exactly the three inputs."""
    return {"workload": dict(workload), "precision": precision, "board": board}


def config_for(template, board, workload, precision, rows, cols, line):
    """The legal configuration with this shape and feeder cache line."""
    configs, _ = template.legal_configs(workload, precision, board)
    return next(c for c in configs if (c.rows, c.cols, c.line) == (rows, cols, line))


def run_stage1(tmp_path, workload, precision="fp32", only=None, templates=None):
    """Stage 1 as a user runs it; returns (exit code, mapping, candidates by key).
    `templates` restricts the hardware templates (default: every one)."""
    out = tmp_path / ((only or "all").replace("/", "_") + "_" + precision
                      + ("_" + "_".join(templates) if templates else ""))
    rc = S1.run(request(workload, precision), str(out), only, templates=templates)
    m = json.loads((out / "mapping.json").read_text()) if rc == S1.EXIT_OK else None
    cands = {}
    if (out / "candidates.json").exists():
        cands = {e["key"]: e for e in
                 json.loads((out / "candidates.json").read_text())["candidates"]}
    return rc, m, cands


@contextlib.contextmanager
def factorflow_settings():
    """FactorFlow configured as stage 1's command line configures it, then restored."""
    if FF_DIR not in sys.path:
        sys.path.insert(0, FF_DIR)
    from settings import Settings
    wanted = {"MULTITHREADED": False, "OBJECTIVE": "latency", "VERBOSE": False}
    saved = {k: getattr(Settings, k) for k in wanted}
    with contextlib.redirect_stdout(io.StringIO()):   # FactorFlow announces each change
        for k, v in wanted.items():
            setattr(Settings, k, v)
    try:
        yield
    finally:
        with contextlib.redirect_stdout(io.StringIO()):
            for k, v in saved.items():
                setattr(Settings, k, v)


def ff_map(template, board, workload, config):
    """Map one configuration with FactorFlow's API; returns (mapped arch, record)."""
    with factorflow_settings():
        from computations import Shape, conv_coupling_with_stride_and_batches
        from engine import run_engine_on_space
        comp = Shape(**workload, N=1, Pstride=1, Qstride=1, Rdilation=1, Sdilation=1)
        space = [template.candidate(config, workload, board)]
        best, results = run_engine_on_space(space, comp, conv_coupling_with_stride_and_batches,
                                            False)
        assert best == 0, results
        return space[0], results[0]
