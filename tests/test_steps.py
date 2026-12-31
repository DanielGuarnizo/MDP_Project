"""What every step shares: its one argument, and that a stopped step leaves no tool running."""
import signal
import subprocess
import sys
import time

import pytest

from tests.common import SRC

import machine

STEP = """import sys; sys.path.insert(0, {src!r}); import machine, steps, concurrent.futures
machine.fact = lambda *k: 10
def step(source, folder):
    folder.mkdir()
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        for job in [pool.submit(machine.run, "echo $$ > tool" + str(i) + "; sleep 100 & sleep 100", folder, folder / f"log{{i}}") for i in range(3)]:
            job.result()
steps.main(step, reads="a", writes="b", doc="usage")
"""


def _alive(pid) -> bool:
    return subprocess.run(["ps", "-g", str(pid), "-o", "pid="], capture_output=True, text=True).stdout.strip() != ""


@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGHUP, signal.SIGINT])
def test_a_stopped_step_ends_its_tools(tmp_path, number):
    (tmp_path / "a").mkdir()
    p = subprocess.Popen([sys.executable, "-c", STEP.format(src=str(SRC)), str(tmp_path / "a")], stdout=subprocess.PIPE, text=True)
    files = [tmp_path / "b" / f"tool{i}" for i in range(2)]
    for _ in range(100):
        if all(f.is_file() and f.read_text().strip() for f in files):
            break
        time.sleep(0.05)
    tools = [int(f.read_text()) for f in files]
    assert all(_alive(t) for t in tools)
    p.send_signal(number)
    out, _ = p.communicate(timeout=20)
    assert p.returncode == 2 and f"stopped by {number.name}" in out
    time.sleep(0.2)
    assert not any(_alive(t) for t in tools) and not (tmp_path / "b" / "tool2").exists()


def test_a_tool_that_takes_too_long_is_ended(tmp_path, monkeypatch):
    monkeypatch.setattr(machine, "fact", lambda *k: 10)
    assert machine.run("echo $$ > pid; sleep 100", tmp_path, tmp_path / "log", timeout=1) == 124
    assert not _alive((tmp_path / "pid").read_text().strip())


@pytest.mark.parametrize("arguments", [[], ["a", "b"], ["--clock=150"], ["wrong_name"]])
def test_a_step_takes_one_folder_and_no_option(tmp_path, arguments):
    for d in ("a", "b", "wrong_name"):
        (tmp_path / d).mkdir()
    r = subprocess.run([sys.executable, "-c", STEP.format(src=str(SRC)), *arguments], cwd=tmp_path, capture_output=True, text=True)
    assert r.returncode in (1, 2) and ("usage" in r.stderr or "reads a design's a folder" in r.stdout)
