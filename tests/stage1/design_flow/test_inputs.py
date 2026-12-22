"""Stage 1, inputs: exactly three entries, and every refusal names its reason."""
import json

import pytest

from .common import S1, WORKLOADS, request


def test_three_entries_accepted():
    wl, prec, board, templates = S1.load_request(request(WORKLOADS["medium"]))
    assert wl == WORKLOADS["medium"] and prec == "fp32" and board.name == "alveo-u55c"
    assert [t.name for t in templates] == ["dataflow-bambu", "row-split-pipe"]


def test_a_precision_keeps_only_the_templates_that_build_it():
    *_, templates = S1.load_request(request(WORKLOADS["medium"], precision="int8"))
    assert [t.name for t in templates] == ["dataflow-bambu"]


def test_templates_can_be_restricted_and_unknown_ones_are_refused():
    *_, templates = S1.load_request(request(WORKLOADS["medium"]), ["row-split-pipe"])
    assert [t.name for t in templates] == ["row-split-pipe"]
    with pytest.raises(S1.Refusal, match="unknown template"):
        S1.load_request(request(WORKLOADS["medium"]), ["systolic"])


@pytest.mark.parametrize("cfg, words", [
    ({"workload": WORKLOADS["medium"], "precision": "fp32"}, "exactly"),
    ({**request(WORKLOADS["medium"]), "template": "x"}, "exactly"),
    (request({"M": 64, "C": 64, "P": 56, "Q": 56, "R": 3}), "missing"),
    (request({**WORKLOADS["medium"], "K": 3}), "unknown workload entries"),
    (request({**WORKLOADS["medium"], "M": 0}), "positive integer"),
    (request({**WORKLOADS["medium"], "M": 64.0}), "positive integer"),
    (request(WORKLOADS["medium"], precision="fp16"), "no generator"),
    (request(WORKLOADS["medium"], board="alveo-u280"), "unknown board"),
])
def test_malformed_requests_are_refused(cfg, words):
    with pytest.raises(S1.Refusal, match=words):
        S1.load_request(cfg)


@pytest.mark.parametrize("extra, what", [
    ({"N": 4}, "batch"),
    ({"Pstride": 2, "Qstride": 2}, "stride"),
    ({"Rdilation": 2}, "dilation"),
])
def test_features_the_generator_lacks_are_refused(extra, what):
    """Never build a strided, dilated or batched layer as if it were not."""
    with pytest.raises(S1.Refusal, match=what):
        S1.load_request(request({**WORKLOADS["medium"], **extra}))


@pytest.mark.parametrize("extra", [{"N": 1}, {"Pstride": 1, "Sdilation": 1}])
def test_unit_values_of_optional_entries_are_accepted(extra):
    wl, *_ = S1.load_request(request({**WORKLOADS["medium"], **extra}))
    assert wl == WORKLOADS["medium"]


def test_refusal_writes_failure_json_and_exits_2(tmp_path):
    rc = S1.run(request({**WORKLOADS["medium"], "N": 2}), str(tmp_path))
    assert rc == S1.EXIT_REFUSED
    failure = json.loads((tmp_path / "failure.json").read_text())
    assert "batch" in failure["refused"]
    assert not (tmp_path / "mapping.json").exists()
