"""A finished design beside AutoSA's."""
import pytest

import tests.common  # noqa: F401

import steps
from compare import autosa, run

LAYER = {"M": 128, "C": 128, "P": 28, "Q": 28, "R": 3, "S": 3}
ROUTED = {"lut": 421057, "ff": 430875, "bram": 454, "dsp": 2116}


def _record(time_ms=3.085, kind="choice", layer=LAYER, **resources):
    return {"design": "4g8c", "kind": kind, "layer": layer, "runs": [{}] * 6, "time_ms": time_ms,
            "routed": {"resources": {**ROUTED, **resources}}}


def test_faster_with_no_more_of_anything_passes():
    passes, text = run.compare(_record(), autosa.design_for(LAYER))
    assert passes and "1.029x the speed. It passes" in text and "421,057" in text and "526,922" in text


@pytest.mark.parametrize("change, worse", [(dict(lut=526923), "LUT"), (dict(ff=937057), "registers"), (dict(bram=840.5), "BRAM"),
                                           (dict(dsp=4485), "DSP"), (dict(time_ms=3.175), "time [ms]")])
def test_more_of_any_one_or_no_speedup_does_not_pass(change, worse):
    passes, text = run.compare(_record(**change), autosa.design_for(LAYER))
    assert not passes and f"worse in {worse}." in text


def test_a_diagnostic_is_never_factorflows_result():
    assert "It is not FactorFlow's result" in run.compare(_record(kind="diagnostic"), autosa.design_for(LAYER))[1]


def test_the_step_writes_the_table_and_refuses_a_layer_without_a_baseline(tmp_path, capsys):
    steps.write(tmp_path / "design.json", _record())
    assert run.step(tmp_path) == 0 and (tmp_path / "comparison.txt").read_text() == capsys.readouterr().out
    steps.write(tmp_path / "design.json", _record(layer=dict(LAYER, M=7)))
    with pytest.raises(steps.Refused, match="no measured design"):
        run.step(tmp_path)
