"""What the tests of the flow's steps share: src/ on the import path, and FactorFlow's specifications in
generator/specs/, one for every form of the modules."""
import json
import pathlib
import sys

TESTS = pathlib.Path(__file__).resolve().parent
SRC = TESTS.parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

SPECS = sorted(f.stem for f in (TESTS / "generator" / "specs").glob("*.json"))


def spec(name) -> dict:
    return json.loads((TESTS / "generator" / "specs" / f"{name}.json").read_text())


def module(s, kind) -> dict:
    return next(m for m in s["modules"] if m["kind"] == kind)
