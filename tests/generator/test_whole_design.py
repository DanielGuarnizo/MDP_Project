"""Whole designs run as software (software.py): the C of every module, on the layer's data, must give the expected output, and every word that a link is
given must be taken. The kernels with units of several cycles are left out: their C is written for units that src/bambu/pipeline_units.py puts in later."""
import json

import pytest

from tests.common import SPECS, spec
from tests.generator import software

from generator import read_spec, run as generator


def exact(tmp_path, s):
    (tmp_path / "spec").mkdir()
    (tmp_path / "spec" / "ff_arch.json").write_text(json.dumps({"provenance": {"kind": "test"}, **s}))
    generator.generate(tmp_path / "spec", tmp_path / "c")
    out = software.run(tmp_path / "c")
    assert out["wrong"] == 0 and out["words"] and not out["faults"], out


def _late_units(s):
    return any(r.startswith("pipeline_units") for m in read_spec.read(s)["modules"].values() for r in m["rewrites"])


@pytest.mark.parametrize("name", [n for n in SPECS if not _late_units(spec(n))])
def test_every_word_is_exact(tmp_path, name):
    exact(tmp_path, spec(name))
