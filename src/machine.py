"""The facts of this machine: where the tools are, how many jobs may run, and the host of the card.

They live in machine.json at the root of the repository (git ignores it; machine.example.json shows the fields), and
nowhere else: no other file of src/ or tests/ holds an absolute path."""
import json
import os
import pathlib
import signal
import subprocess
import time

from steps import need

FILE = pathlib.Path(__file__).resolve().parents[1] / "machine.json"


def fact(*keys):
    """machine.json's value at these keys, e.g. fact('jobs', 'make')."""
    need(FILE.is_file(), f"{FILE} is missing: copy machine.example.json and fill it in")
    value = json.loads(FILE.read_text())
    for k in keys:
        need(k in value, f"machine.json has no {'.'.join(keys)} (see machine.example.json)")
        value = value[k]
    return value


_running = set()                                    # the tools at work, so that none outlives its step
_stopped = False


def run(command, folder, log, *, settings=(), path=(), timeout=None, stalled=None) -> int:
    """Run a shell command in a folder at low priority, its output in the file log; -> its exit code (124: timeout, 125: stalled).
    settings: tool settings files to source first; path: folders to put first on PATH;
    stalled(log): asked every minute, true ends the command."""
    script = "".join(f"source '{s}' >/dev/null 2>&1\n" for s in settings) + "".join(f"export PATH='{p}':$PATH\n" for p in path)
    need(not _stopped, "the step was stopped")
    with open(log, "w") as out:
        p = subprocess.Popen(["nice", "-n", str(fact("jobs", "nice")), "bash", "-c", script + command], cwd=folder,
                             stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
        _running.add(p)
        try:
            end = None if timeout is None else time.monotonic() + timeout
            while True:
                left = 60 if end is None else min(60, end - time.monotonic())
                try:
                    return p.wait(max(left, 0))
                except subprocess.TimeoutExpired:
                    if end is not None and time.monotonic() >= end:
                        return 124
                    if stalled and stalled(log):
                        return 125
        finally:
            _end(p)


def _end(p):
    """End a tool and everything it started."""
    _running.discard(p)
    if p.poll() is None:
        os.killpg(p.pid, signal.SIGTERM)
        p.wait()


def end_all():
    """End every tool of this step, and start no other."""
    global _stopped
    _stopped = True
    for p in list(_running):
        _end(p)


def tail(log, lines=5) -> str:
    return "\n".join(pathlib.Path(log).read_text(errors="replace").splitlines()[-lines:])
