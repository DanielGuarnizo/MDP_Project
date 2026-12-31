"""The two host programs, compiled against a fake XRT (fake_xrt.hpp) whose card simulates the control registers of both kernels."""
import json
import os
import pathlib
import re
import struct
import subprocess

import pytest

from tests import common  # noqa: F401  (puts src on sys.path)

SRC = pathlib.Path(__file__).resolve().parents[2] / "src"
HEADERS = ("xrt/xrt_bo.h", "xrt/xrt_device.h", "xrt/xrt_kernel.h", "experimental/xrt_ip.h", "experimental/xrt_xclbin.h")


@pytest.fixture(scope="module")
def programs(tmp_path_factory):
    d = tmp_path_factory.mktemp("host")
    for h in HEADERS:
        (d / h).parent.mkdir(exist_ok=True)
        (d / h).write_text(f'#include "{pathlib.Path(__file__).with_name("fake_xrt.hpp")}"\n')
    for name, source in (("host_program", "vitis/project/host/src/harness.cpp"), ("autosa_host", "compare/autosa_host.cpp")):
        text = (SRC / source).read_text().replace("LIMIT_S = 50", "LIMIT_S = 1").replace('"kernel.hpp"', f'"{SRC}/vitis/project/host/src/kernel.hpp"') \
            .replace("../vitis", f"{SRC}/vitis")
        (d / f"{name}.cpp").write_text(text)
        subprocess.run(["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", f"-I{d}", "-o", d / name, d / f"{name}.cpp"], check=True)
    return d


def _run(programs, folder, *command, fake=""):
    return subprocess.run([str(programs / command[0]), *map(str, command[1:])], cwd=folder, capture_output=True, text=True, env={**os.environ, "FAKE": fake})


@pytest.fixture
def design(tmp_path):
    (tmp_path / "panda.xclbin").write_bytes(b"\0\1" * 50 + b'<clock port="DATA_CLK" frequency="200.0MHz"/>' + b"\0")
    (tmp_path / "accel_config.json").write_text(json.dumps({"kernel_name": "panda", "buffers": [
        {"name": f"dram_{i}", "size_bytes": 8, "direction": "inout", "group_id": i} for i in range(2)]}, indent=2))
    (tmp_path / "in").mkdir()
    for i in range(2):
        (tmp_path / f"in/dram_{i}.bin").write_bytes(struct.pack("<2f", 3 + i, 4))
    return tmp_path


def test_our_program_writes_the_memory_after_the_first_run_and_the_times(programs, design):
    r = _run(programs, design, "host_program", "panda.xclbin", "accel_config.json", "in", "out")
    assert r.returncode == 0, r.stderr
    assert (design / "out/dram_0.bin").read_bytes() == struct.pack("<2f", 4, 4)
    assert (design / "out/dram_1.bin").read_bytes() == struct.pack("<2f", 4, 4)
    for line in (r"Kernel execution   : +[\d.]+ ms", r"Kernel repeated    : +[\d.]+ ms \(mean of 9", r"DATA_CLK achieved  : 200 MHz"):
        assert re.search(line, r.stdout), r.stdout


def test_a_layer_in_strips_is_a_start_for_each_with_its_part_of_every_buffer(programs, design):
    config = json.loads((design / "accel_config.json").read_text())
    (design / "accel_config.json").write_text(json.dumps({**config, "starts": 3, "buffers": [
        {"name": b["name"], "size_bytes": 48, "start_bytes": 16, "direction": "inout", "group_id": b["group_id"]} for b in config["buffers"]]}, indent=2))
    for i in range(2):
        (design / f"in/dram_{i}.bin").write_bytes(struct.pack("<12f", *range(12)))
    r = _run(programs, design, "host_program", "panda.xclbin", "accel_config.json", "in", "out")
    assert r.returncode == 0, r.stderr
    assert struct.unpack("<12f", (design / "out/dram_0.bin").read_bytes()) == (1, 1, 2, 3, 5, 5, 6, 7, 9, 9, 10, 11)
    assert struct.unpack("<12f", (design / "out/dram_1.bin").read_bytes()) == tuple(range(12))


@pytest.mark.parametrize("fake, why", [("late", "has not ended within 1 s"), ("wrong", "dram_0 differs after the repeated runs")])
def test_our_program_fails_when_the_kernel_hangs_or_changes_its_answer(programs, design, fake, why):
    r = _run(programs, design, "host_program", "panda.xclbin", "accel_config.json", "in", "out", fake=fake)
    assert r.returncode == 1 and why in r.stderr


def test_autosas_kernel_is_started_the_same_way_and_checked(programs, design):
    r = _run(programs, design, "autosa_host", "panda.xclbin", 2, 3, 4, 5, 3, 4)
    assert r.returncode == 0 and "RESULT: EXACT 40/40" in r.stdout and re.search(r"^first run = [\d.]+ ms\nrepeated = [\d.]+ ms \(mean of 4", r.stdout, re.M), r.stdout + r.stderr
    r = _run(programs, design, "autosa_host", "panda.xclbin", 2, 3, 4, 5, 3, 4, fake="wrong")
    assert r.returncode == 1 and "RESULT: WRONG" in r.stdout
