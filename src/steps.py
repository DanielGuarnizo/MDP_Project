"""What every step of the flow shares: one argument (the folder the step before wrote), one folder written beside it,
and a refusal that names its reason.

A step writes its record, design.json, last. A folder without it is unfinished, and the next step refuses it.
"""
import json
import os
import pathlib
import shutil
import signal
import sys
import traceback

RECORD = "design.json"


class Refused(Exception):
    """The step cannot go on; the message says why."""


def need(condition, message):
    if not condition:
        raise Refused(message)


def read(path):
    path = pathlib.Path(path)
    need(path.is_file(), f"{path} is missing: the step before did not finish")
    return json.loads(path.read_text())


def write(path, data):
    pathlib.Path(path).write_text(json.dumps(data, indent=1) + "\n")


def new_folder(path) -> pathlib.Path:
    """An empty folder; an earlier one of that name is removed."""
    path = pathlib.Path(path)
    if path.exists():
        shutil.rmtree(path)
    path.mkdir(parents=True)
    return path


def _stopped(number, _):
    """A stopped step ends the tools it started, then says so."""
    import machine                                  # here, because machine.py uses this file
    machine.end_all()
    raise Refused(f"stopped by {signal.Signals(number).name}")


def main(step, reads, writes, doc):
    """The command line of a step: step(folder read, folder to write). reads: the name of the folder it takes, e.g.
    '2_c'; writes: the name of the one beside it, or None."""
    if len(sys.argv) != 2 or sys.argv[1].startswith("-"):
        sys.exit(doc)
    given = pathlib.Path(os.path.abspath(sys.argv[1]))
    for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(s, _stopped)
    try:
        need(given.is_dir(), f"{given} is not a folder")
        need(given.name == reads, f"this step reads a design's {reads} folder, not {given.name}")
        code = step(given, given.parent / writes) if writes else step(given)
    except Refused as e:
        print(f"REFUSED: {e}")
        sys.exit(2)
    except Exception:
        traceback.print_exc()
        sys.exit(1)
    sys.exit(code or 0)
