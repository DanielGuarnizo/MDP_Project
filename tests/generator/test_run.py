"""The step: 1_factorflow -> 2_c."""
import json

import pytest

from tests.common import spec

import steps
from generator import run


def _folder(tmp_path, design, check):
    d = tmp_path / "L" / "1_factorflow"
    (d / "check").mkdir(parents=True)
    (d / "ff_arch.json").write_text(json.dumps(design))
    if check:
        (d / "check" / "ff_arch.json").write_text(json.dumps(check))
    return d


def test_it_writes_the_design_and_its_check(tmp_path):
    s = spec("flow_small")
    d = _folder(tmp_path, s, s)
    run.step(d, d.parent / "2_c")
    for f in (d.parent / "2_c", d.parent / "2_c" / "check"):
        record = json.loads((f / "design.json").read_text())
        assert record["kind"] == s["provenance"]["kind"] and record["kernel_mhz"] == s["clock"]["kernel_mhz"]
        assert all((f / m / "conv.c").is_file() for m in record["modules"])
        assert sorted(x.stem for x in (f / "input_data").glob("dram_*.bin")) == sorted(record["buffers"])


def test_a_check_of_another_architecture_is_refused(tmp_path):
    d = _folder(tmp_path, spec("flow_small"), spec("one_group_padded_beats"))
    with pytest.raises(steps.Refused, match="another architecture"):
        run.step(d, d.parent / "2_c")
    assert not (d.parent / "2_c" / "design.json").exists()


def test_a_missing_check_or_field_is_refused(tmp_path):
    with pytest.raises(steps.Refused, match="missing"):
        d = _folder(tmp_path / "a", spec("flow_small"), None)
        run.step(d, d.parent / "2_c")
    s = spec("flow_small")
    del s["clock"]["bambu"]
    with pytest.raises(steps.Refused, match="no field 'bambu'"):
        d = _folder(tmp_path / "b", s, s)
        run.step(d, d.parent / "2_c")

