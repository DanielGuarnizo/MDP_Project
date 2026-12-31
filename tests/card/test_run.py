"""The card's step, without a card."""
import subprocess

import pytest

import tests.common  # noqa: F401

import machine
import steps
from card import run
from vitis import clock

RECORD = {"design": "x", "kind": "choice", "kernel_mhz": 100, "layer": {}, "buffers": {"dram_0": 4, "dram_1": 4}, "routed": {"runs_at_mhz": 100}}


def test_the_card_is_found_in_xbutils_table():
    assert run.find_card("|BDF             |Shell |\n|[0000:c4:00.1]  |xilinx_u55c_gen3x16_xdma_base_3 |Yes |") == "0000:c4:00.1"
    assert run.find_card("0 devices found") is None


@pytest.fixture
def card(tmp_path, monkeypatch):
    """A 4_bitstream folder with a host program that copies the expected memory, run by the local shell."""
    source = tmp_path / "L" / "4_bitstream"
    (source / "input_data").mkdir(parents=True)
    for b in RECORD["buffers"]:
        (source / "input_data" / f"golden_{b}.bin").write_bytes(b.encode())
    (source / "host_program").write_text('#!/bin/bash\nfor f in "$3"/golden_*.bin; do cp "$f" "$4/$(basename "$f" | sed s/golden_//)"; done\n'
                                         'echo "[perf] Kernel execution   :    3.085 ms"\necho "[perf] DATA_CLK achieved  :  100.000 MHz"\n')
    (source / "host_program").chmod(0o755)
    for f in ("panda.xclbin", "xrt.ini", "accel_config.json"):
        (source / f).write_text("x")
    steps.write(source / "design.json", RECORD)

    def ssh(command, timeout=0):
        r = subprocess.run(["bash", "-c", command], capture_output=True, text=True)
        return r.returncode, r.stdout + r.stderr + ("[0000:c4:00.1]" if "xbutil" in command else "")
    monkeypatch.setattr(run, "ssh", ssh)
    monkeypatch.setattr(machine, "fact", lambda *k: "somewhere")
    monkeypatch.setattr(clock, "declared_mhz", lambda x: 100.0)
    return source


def test_the_warm_up_run_is_checked_but_not_counted(card):
    out = card.parent / "5_results"
    run.step(card, out)
    got = steps.read(out / "design.json")
    assert [r["run"] for r in got["runs"]] == list(range(run.RUNS + 1)) and got["time_ms"] == 3.085 and got["kind"] == "choice"
    run.step(card, out)                                     # a second session keeps the first one's results
    assert (card.parent / "5_results_1" / "design.json").is_file()


def test_one_wrong_byte_fails(card):
    with open(card / "host_program", "a") as f:
        f.write('printf X >> "$4/dram_1.bin"\n')
    with pytest.raises(steps.Refused, match="differs from the expected output"):
        run.step(card, card.parent / "5_results")
    assert not (card.parent / "5_results" / "design.json").exists()


@pytest.mark.parametrize("mhz", [300.0, 95.0])
def test_a_bitstream_at_another_clock_is_not_run(card, monkeypatch, mhz):
    monkeypatch.setattr(clock, "declared_mhz", lambda x: mhz)
    with pytest.raises(steps.Refused, match="record says 100 MHz"):
        run.step(card, card.parent / "5_results")


def test_an_unreachable_host_is_named(card, monkeypatch):
    monkeypatch.setattr(run, "ssh", lambda command, timeout=0: (255, "Permission denied (publickey)"))
    with pytest.raises(steps.Refused, match="Permission denied"):
        run.step(card, card.parent / "5_results")
