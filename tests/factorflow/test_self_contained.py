"""FactorFlow is self-contained: a copy of FactorFlow/ alone, with nothing of src/ importable, reads a config.json and
writes the whole output; it imports nothing from outside itself, and it names no other framework's design.
"""
import ast
import json
import os
import pathlib
import shutil
import subprocess
import sys

import pytest

from .common import FF_DIR, REPO
from targets.rowsplit import target as T

FF = pathlib.Path(FF_DIR)
SKIP = {"__pycache__", ".git", "graphify-out", ".github"}
SRC_MODULES = {p.stem for p in (pathlib.Path(REPO) / "src").iterdir()
               if (p.suffix == ".py" or p.is_dir()) and p.name not in SKIP and p.stem != "main"}


def _files(*suffixes):
    return [p for p in FF.rglob("*") if p.is_file() and p.suffix in suffixes and not SKIP & set(p.relative_to(FF).parts)]


def _copy(tmp_path):
    shutil.copytree(FF, tmp_path / "FactorFlow", ignore=shutil.ignore_patterns(*SKIP))
    return tmp_path


# Run FactorFlow's command line, then list every module it loaded from outside its own folder and the interpreter's.
PROBE = """
import os, runpy, sys
root = os.getcwd()
sys.argv = sys.argv[1:]
sys.path[0] = os.path.join(root, "FactorFlow")
try:
    runpy.run_path(sys.argv[0], run_name="__main__")
except SystemExit as e:
    code = e.code or 0
ok = (root + os.sep, sys.prefix + os.sep, sys.base_prefix + os.sep, os.path.dirname(os.__file__) + os.sep)
files = {n: os.path.abspath(m.__file__) for n, m in list(sys.modules.items()) if getattr(m, "__file__", None)}
print("OUTSIDE", sorted(n for n, f in files.items() if not f.startswith(ok)))
sys.exit(code)
"""


def _alone(root, script, *args):
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONSTARTUP")}
    r = subprocess.run([sys.executable, "-B", "-c", PROBE, f"FactorFlow/{script}", *map(str, args)],
                       cwd=root, env=env, capture_output=True, text=True, timeout=1800)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    assert r.stdout.rstrip().endswith("OUTSIDE []"), r.stdout[-500:]


def test_a_copy_of_factorflow_alone_writes_the_whole_output(tmp_path):
    """main_cli.py on a small layer, the whole space: the four files, marked as FactorFlow's choice; the two ff_arch.json
    are the same accelerator, each the description of its own point and layer."""
    root = _copy(tmp_path)
    assert sorted(p.name for p in root.iterdir()) == ["FactorFlow"]
    d = root / "designs" / "small"
    d.mkdir(parents=True)
    (d / "config.json").write_text(json.dumps({"workload": {"M": 32, "C": 32, "P": 8, "Q": 8, "R": 3, "S": 3},
                                               "precision": "fp32", "board": "alveo-u55c"}))
    _alone(root, "main_cli.py", "designs/small/config.json")
    out = d / "1_factorflow"
    assert {str(p.relative_to(out)) for p in out.rglob("*") if p.is_file()} == {"ff_arch.json", "check/ff_arch.json",
                                                                                "SUMMARY.txt", "search.json"}
    spec, check = (json.loads((out / f).read_text()) for f in ("ff_arch.json", "check/ff_arch.json"))
    assert spec["provenance"]["kind"] == check["provenance"]["kind"] == "choice" and "imposed" not in spec["provenance"]
    assert spec["point"] == check["point"] and check["provenance"]["check"]["of"] == "M=32 C=32 P=8 Q=8 R=3 S=3"
    prov = spec.pop("provenance")
    assert spec == json.loads(json.dumps(T.spec(spec["point"]["params"], spec["workload"], T.board("alveo-u55c"))))
    assert not (root / "FactorFlow" / "1_factorflow").exists() and str(root) not in json.dumps(prov)
    assert "not FactorFlow's choice" not in (out / "SUMMARY.txt").read_text()


def test_factorflow_imports_nothing_from_src_or_tests():
    """What the tests know, such as which designs were built, is no input of a decision."""
    assert SRC_MODULES
    for f in _files(".py"):
        for node in ast.walk(ast.parse(f.read_text())):
            names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                     else [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
            assert not {n.split(".")[0] for n in names} & (SRC_MODULES | {"tests"}), (f, names)


def test_factorflow_names_no_other_framework():
    for f in _files(".py", ".md"):
        assert "autosa" not in f.read_text(errors="replace").lower(), f


@pytest.mark.parametrize("name, ok", [("rowsplit", True), (str(FF / "targets" / "rowsplit" / "target.py"), True), ("nope", False)])
def test_a_target_is_found_by_name_or_by_path(name, ok):
    import design_space
    assert design_space.target_names() == ["rowsplit"]
    if ok:
        assert design_space.load_target(name).NAME == "row-split-pipe"
    else:
        with pytest.raises(design_space.TargetError, match="rowsplit"):
            design_space.load_target(name)
