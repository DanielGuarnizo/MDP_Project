"""The correction of Bambu's one-line AXI cache, on Bambu's output for a weight feeder with one. Without it the kernel
hung in xsim and passed in Verilator."""
import re
import subprocess

import pytest

from tests.bambu.common import bambu

import machine
from bambu import one_line_cache
from steps import Refused

FEEDER = bambu("weight_feeder_one_line")


def _warnings(folder, text) -> str:
    try:
        verilator = machine.fact("verilator")
    except Refused as e:
        pytest.skip(str(e))
    (folder / "w.v").write_text(text)
    return subprocess.run([verilator, "--lint-only", "-Wall", "-Wno-fatal", "-Wno-TIMESCALEMOD", "--top-module", "top_level", "w.v"],
                          cwd=folder, capture_output=True, text=True).stderr


def test_bambu_leaves_the_index_undriven_and_the_correction_drives_it(tmp_path):
    before = _warnings(tmp_path, FEEDER)
    assert re.search(r"UNDRIVEN: .*'index'", before) and "'addr' expects 2 bits" in before
    out, caches = one_line_cache.correct(FEEDER)
    after = _warnings(tmp_path, out)
    assert caches == ["IOB_cache_memory"] and "UNDRIVEN" not in after and "'addr' expects 2 bits" not in after


def test_only_the_index_branch_and_the_tag_address_change():
    out, _ = one_line_cache.correct(FEEDER)
    out = re.sub(r"\n[ \t]*else   /\* line_count 1:.*?\n[ \t]*end(?=[ \t]*\n[ \t]*endgenerate)", "", out, count=1, flags=re.S)
    assert out.replace(".BITSIZE_addr(INDEX_W),   /* one_line_cache.py */", ".BITSIZE_addr(LINE_OFF_W),") == FEEDER


def test_a_kernel_without_such_a_cache_is_unchanged():
    larger = FEEDER.replace(".LINE_OFF_W(0),", ".LINE_OFF_W(2),")
    assert one_line_cache.correct(larger) == (larger, [])


def test_the_assemblys_prefix_is_recognised():
    assert one_line_cache.correct(re.sub(r"(?<![\w$])(IOB_\w+)", r"wfeed0_\1", FEEDER))[1] == ["wfeed0_IOB_cache_memory"]


@pytest.mark.parametrize("change, why", [
    (lambda t: t.replace(".WRITE_POL(0)", ".WRITE_POL(1)", 1), "write-through"),
    (lambda t: t.replace(".LINE_OFF_W(0)", ".LINE_OFF_W(L)", 1), "not a literal"),
    (lambda t: re.sub(r"\n[ \t]*assign index_reg = addr_reg[^\n]*", "", t, count=1), "expected ONE")])
def test_a_cache_it_does_not_know_is_refused(change, why):
    with pytest.raises(Refused, match=why):
        one_line_cache.correct(change(FEEDER))
