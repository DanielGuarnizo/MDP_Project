"""A finished design beside AutoSA's."""
import subprocess

import pytest

import tests.common  # noqa: F401

import machine
import steps
from compare import autosa, run

LAYER = {"M": 128, "C": 128, "P": 28, "Q": 28, "R": 3, "S": 3}
WIRES = {"boundary wires": 0.41}
ROUTED = {"lut": 421057, "ff": 430875, "bram": 454, "dsp": 2116}
AUTOSA = autosa.design_for(LAYER)


def _record(kind="choice", layer=LAYER, **resources):
    return {"design": "4g8c", "kind": kind, "layer": layer, "kernel_mhz": 100, "buffers": {"dram_0": 1}, "time_ms": 3.085,
            "board": {"name": "alveo-u55c"}, "topology": {"axi": [{}] * 10}, "routed": {"runs_at_mhz": 100, "resources": {**ROUTED, **resources}, "wires": WIRES}}


def test_faster_with_no_more_of_anything_reaches_the_aim():
    better, text = run.compare(_record(), AUTOSA, (3.085, 3.260))
    assert better and "Better overall: yes. 1.057x the speed" in text and "DSP: reached." in text
    assert all(x in text for x in ("421,057", "526,922", "41.0%", "46.1%", "71.9%", "channels"))


def test_a_design_slower_than_its_clock_shows_both_clocks():
    assert "4g8c, 100 MHz\n" in run.compare(_record(), AUTOSA, (3.085, 3.260))[1]
    assert "4g8c, 100 MHz (FactorFlow chose 105)\n" in run.compare({**_record(), "kernel_mhz": 105}, AUTOSA, (3.085, 3.260))[1]


def test_faster_with_more_of_one_resource_is_better_overall_but_not_the_aim():
    better, text = run.compare(_record(lut=584778, ff=602282, bram=758, dsp=3172), AUTOSA, (1.872, 3.260))
    assert better and "2.224x better in time / free board" in text and "not reached: more LUT." in text


@pytest.mark.parametrize("times, resources", [((3.3, 3.26), {}),                       # slower, on a smaller share
                                              ((3.2, 3.26), dict(lut=900_000))])       # faster, on much more of the board
def test_better_overall_needs_both_the_speed_and_the_objective(times, resources):
    assert not run.compare(_record(**resources), AUTOSA, times)[0]


def test_the_current_is_shown_and_counts_in_the_objective_but_not_in_the_aim():
    better, text = run.compare(_record(milliamps=29_000), AUTOSA, (3.085, 3.260))
    assert better and "core mA, est.       29,000      27,478" in text and "DSP: reached." in text
    better, text = run.compare(_record(milliamps=95_000), AUTOSA, (3.085, 3.260))
    assert not better and "set by" in text and "core mA" in text.split("set by")[1].splitlines()[0] and "DSP: reached." in text
    assert "core mA" not in run.compare(_record(), AUTOSA, (3.085, 3.260))[1], "a design built before the Vitis step kept it"


def test_a_diagnostic_is_never_factorflows_result():
    assert "It is not FactorFlow's result" in run.compare(_record(kind="diagnostic"), AUTOSA, (3.085, 3.260))[1]


@pytest.fixture
def results(tmp_path, monkeypatch):
    for f in ("4_bitstream/panda.xclbin", "4_bitstream/xrt.ini", "autosa/L128/kernel0.xclbin"):
        (tmp_path / f).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / f).write_text("")
    (tmp_path / "5_results").mkdir()
    steps.write(tmp_path / "5_results/design.json", _record())
    monkeypatch.setattr(machine, "fact", lambda *k: str(tmp_path / "autosa") if k == ("autosa",) else "x")
    monkeypatch.setattr(run, "autosa_host", lambda folder: folder / "autosa_host")
    return tmp_path / "5_results"


def _card(monkeypatch, wrong=None, rounds=6):
    out = "".join(f"RUN|{i}|exact|0|{9.9 if i == 0 else 3.0}|100|2.9\nAUTOSA|{i}|{'wrong' if i == wrong else 'exact'}|{9.9 if i == 0 else 3.3}|3.25\n"
                  for i in range(rounds))
    monkeypatch.setattr(run.card, "ssh", lambda command, timeout=0: (0, out))


def test_both_designs_are_timed_in_one_session_without_the_warm_up(results, monkeypatch, capsys):
    _card(monkeypatch)
    assert run.step(results) == 0
    text = (results / "comparison.txt").read_text()
    assert text == capsys.readouterr().out and "1.100x the speed" in text and "repeated          2.9000      3.2500" in text


@pytest.mark.parametrize("change, why", [(dict(wrong=2), "AutoSA: a run gave a wrong output"), (dict(rounds=4), "4 of 6 runs ended")])
def test_a_wrong_or_missing_run_gives_no_comparison(results, monkeypatch, change, why):
    _card(monkeypatch, **change)
    with pytest.raises(steps.Refused, match=why):
        run.step(results)
    assert not (results / "comparison.txt").exists()


def test_a_layer_without_a_baseline_is_refused(results):
    steps.write(results / "design.json", _record(layer=dict(LAYER, M=7)))
    with pytest.raises(steps.Refused, match="no design for the layer"):
        run.step(results)


def test_the_lines_of_autosas_program_are_read(tmp_path):
    """The shell script of one turn, with a program that prints what autosa_host.cpp prints."""
    program = tmp_path / "autosa_host"
    program.write_text('#!/bin/sh\necho "RESULT: EXACT 40/40"; echo "first run = 1.2300 ms"; echo "repeated = 1.1000 ms (mean of 9, shortest 1.0900)"; echo "$@" > args\n')
    program.chmod(0o755)
    out = subprocess.run(["bash", "-c", "i=3\n" + run.autosa_run(program, tmp_path, LAYER)], cwd=tmp_path, capture_output=True, text=True).stdout
    assert out == "AUTOSA|3|exact|1.2300|1.1000\n"
    assert (tmp_path / "args").read_text().split() == [f"{tmp_path}/kernel0.xclbin", "128", "128", "28", "28", "3", "9"]
