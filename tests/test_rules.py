"""The rules of the repository that a program can check (the project notes)."""
import ast
import re
import sys

import pytest

from tests.common import SRC, TESTS

FILES = [f for f in sorted([*SRC.rglob("*.*"), *TESTS.rglob("*.*")])
         if f.suffix in (".py", ".v", ".cpp", ".tcl", ".sh", ".cmake", ".txt", ".ini", ".md")
         and not {"graphify-out", "factorflow"} & set(f.parts)]     # factorflow/: its tests name the reports they check
OURS = {"steps", "machine", "generator", "bambu", "vitis", "card", "compare"}


@pytest.mark.parametrize("path", [f for f in FILES if f.suffix == ".py" and SRC in f.parents], ids=lambda f: str(f.relative_to(SRC)))
def test_a_step_imports_no_other_part(path):
    """FactorFlow's decisions travel only in its output file, and only src/compare knows the comparison."""
    names = {a.name if isinstance(n, ast.Import) else n.module for n in ast.walk(ast.parse(path.read_text()))
             if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names}
    parts = {n.split(".")[0] for n in names}
    if path.parent.name == "compare":                   # it judges a design by FactorFlow's own objective, on FactorFlow's board
        parts -= {"boards", "design_space"}
    assert parts <= OURS | {"numpy"} | set(sys.stdlib_module_names)
    if path.parent.name != "compare":
        assert "compare" not in parts and "autosa" not in path.read_text().lower()


@pytest.mark.parametrize("path", FILES, ids=lambda f: str(f.relative_to(SRC.parent)))
def test_no_file_holds_a_path_of_this_machine(path):
    found = re.findall(r"(?<![\w$}.@*/])/(?:home|scratch|tools|opt|pub|local|usr/local)/[\w./-]+", path.read_text())
    assert not found, "tool paths belong in machine.json"
