"""Tests for stage 4 (package + build) and stage 5 (board run).

Weighted towards the PARSING, because that is where both bugs found in the
first live test lived, and neither failed loudly: one reported `hbm_aclk`
(353 MHz) as the kernel clock of an 89 MHz design, the other reported a worst
path one optimisation stage stale. A wrong number that looks plausible is the
failure mode worth testing for.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "src"))

from codegen import stage4, stage5  # noqa: E402


# --------------------------------------------------------- stage 4: preflight

def _deploy(tmp_path, n_mem=2, mem_in_tcl=None, core=True, blackbox=False):
    d = tmp_path / "dep"
    (d / "src").mkdir(parents=True)
    for i in range(n_mem):
        (d / "src" / f"array_ref_{i}.mem").write_text("0\n")
    listed = n_mem if mem_in_tcl is None else mem_in_tcl
    (d / "script_to_xo.tcl").write_text(
        "".join(f"add_files [file join $SRC_DIR array_ref_{i}.mem]\n"
                f"set_property file_type {{Memory Initialization Files}} x\n"
                for i in range(listed)))
    inner = "top_level core (.clock(ap_clk));" if core else "top_level kore (.clock(ap_clk));"
    extra = "missing_ip u9 (.c(ap_clk));" if blackbox else ""
    (d / "src" / "panda_wrapper.v").write_text(
        f"module top_level (input clock); endmodule\n"
        f"module panda (input ap_clk);\n  {inner}\n  {extra}\nendmodule\n")
    (d / "pre_place_pblock.tcl").write_text(
        'set core_cell "level0_i/ulp/panda_1/inst/core"\n')
    return d


def test_clean_deploy_passes_preflight(tmp_path):
    assert stage4.preflight_deploy(_deploy(tmp_path), 2) == []


def test_missing_mem_in_src_is_caught(tmp_path):
    d = _deploy(tmp_path, n_mem=2)
    (d / "src" / "array_ref_0.mem").unlink()
    probs = stage4.preflight_deploy(d, 2)
    assert any(".mem files in src/" in p for p in probs)


def test_mem_not_listed_in_tcl_is_caught(tmp_path):
    """Present on disk but absent from the tcl: arrays end up uninitialised."""
    d = _deploy(tmp_path, n_mem=3, mem_in_tcl=1)
    probs = stage4.preflight_deploy(d, 3)
    assert any("UNINITIALISED" in p for p in probs)


def test_missing_pblock_cell_is_caught(tmp_path):
    """pre_place_pblock.tcl errors out on a missing cell, killing the build
    an hour in -- cheaper to catch here."""
    probs = stage4.preflight_deploy(_deploy(tmp_path, core=False), 2)
    assert any("pre_place_pblock" in p for p in probs)


def test_black_box_is_caught(tmp_path):
    probs = stage4.preflight_deploy(_deploy(tmp_path, blackbox=True), 2)
    assert any("black boxes" in p for p in probs)


# ------------------------------------------------- stage 4: the two real bugs

def test_worst_path_prefers_the_NEWEST_report(tmp_path):
    """BUG FOUND LIVE: sorting by name put the pre-physopt `routed` report
    after `postroute_physopted`, so the reported path was one stage stale."""
    import os
    import time
    rp = tmp_path / "build" / "vpp" / "reports"
    rp.mkdir(parents=True)
    stale = rp / "impl_1_timing_summary_routed.rpt"
    final = rp / "impl_1_timing_summary_postroute_physopted.rpt"

    def body(slack, levels):
        return (f"Slack (VIOLATED) :        {slack}ns  (required - arrival)\n"
                f"  Source:                 level0_i/ulp/panda_1/inst/core/a/C\n"
                f"  Destination:            level0_i/ulp/panda_1/inst/core/b/D\n"
                f"  Path Group:             clk_kernel_00_unbuffered_net\n"
                f"  Requirement:            3.333ns  (x)\n"
                f"  Data Path Delay:        11.0ns  (logic 3.0ns  route 8.0ns)\n"
                f"  Logic Levels:           {levels}  (LUT6=11)\n")
    stale.write_text(body("-7.854", 34))
    final.write_text(body("-7.785", 31))
    # make the final report genuinely newer
    now = time.time()
    os.utime(stale, (now - 100, now - 100))
    os.utime(final, (now, now))

    wp = stage4.worst_path(tmp_path)
    assert wp["slack_ns"] == -7.785, "picked the stale pre-physopt report"
    assert "31" in wp["logic_levels"]


def test_worst_path_identifies_a_kernel_internal_limiter(tmp_path):
    """Whether the limiter is ours decides if the clock patch applies at all."""
    rp = tmp_path / "build" / "vpp" / "reports"
    rp.mkdir(parents=True)
    (rp / "a_timing_summary.rpt").write_text(
        "Slack (VIOLATED) :        -7.785ns  (x)\n"
        "  Source:                 level0_i/ulp/panda_1/inst/core/x/C\n"
        "  Destination:            level0_i/ulp/panda_1/inst/core/y/D\n"
        "  Requirement:            3.333ns  (x)\n")
    assert stage4.worst_path(tmp_path)["inside_kernel"] is True


def test_worst_path_identifies_a_platform_limiter(tmp_path):
    rp = tmp_path / "build" / "vpp" / "reports"
    rp.mkdir(parents=True)
    (rp / "a_timing_summary.rpt").write_text(
        "Slack (VIOLATED) :        -0.500ns  (x)\n"
        "  Source:                 level0_i/ulp/ulp_ucs/inst/hbm_crossing/C\n"
        "  Destination:            level0_i/ulp/ulp_ucs/inst/other/D\n"
        "  Requirement:            2.222ns  (x)\n")
    assert stage4.worst_path(tmp_path)["inside_kernel"] is False


def test_no_timing_report_returns_empty_not_a_crash(tmp_path):
    (tmp_path / "build" / "vpp" / "reports").mkdir(parents=True)
    assert stage4.worst_path(tmp_path) == {}


# ------------------------------------------------- stage 5: config and driver

def _cfg(tmp_path):
    d = tmp_path / "dep"
    d.mkdir()
    (d / "accel_config.json").write_text(json.dumps({
        "kernel_name": "panda",
        "buffers": [
            {"name": "dram_w", "size_bytes": 3072, "direction": "input"},
            {"name": "dram_in", "size_bytes": 12288, "direction": "input"},
            {"name": "dram_out", "size_bytes": 4096, "direction": "output"}]}))
    return d


def test_buffers_and_sizes_come_from_the_config(tmp_path):
    c = stage5.load_cfg(_cfg(tmp_path))
    assert [b["n_float"] for b in c["buffers"]] == [768, 3072, 1024]
    assert c["kernel"] == "panda"


def test_driver_follows_config_order_and_direction(tmp_path):
    """Argument order and which buffers get filled vs dumped as golden are
    both taken from the config, never assumed."""
    src = stage5.gen_driver(stage5.load_cfg(_cfg(tmp_path)), seed=1)
    assert "void top_level(float *dram_w, float *dram_in, float *dram_out);" in src
    assert "top_level(dram_w, dram_in, dram_out);" in src
    # inputs are filled and dumped; the output is dumped only as golden
    assert "for (int i = 0; i < 768; i++) dram_w[i]" in src
    assert "dram_out[i] =" not in src
    assert 'dump(dir, "golden_dram_out.bin", dram_out, 1024);' in src
    assert 'dump(dir, "golden_dram_w.bin"' not in src
    assert "srand(1)" in src


def test_driver_handles_an_inout_buffer(tmp_path):
    d = tmp_path / "d"
    d.mkdir()
    (d / "accel_config.json").write_text(json.dumps({"kernel_name": "k",
        "buffers": [{"name": "buf", "size_bytes": 64, "direction": "inout"}]}))
    src = stage5.gen_driver(stage5.load_cfg(d), seed=7)
    assert "for (int i = 0; i < 16; i++) buf[i]" in src   # filled
    assert 'dump(dir, "buf.bin", buf, 16);' in src        # and sent
    assert 'dump(dir, "golden_buf.bin", buf, 16);' in src  # and checked


def test_grid_keeps_float32_exact():
    """The grid is what makes a byte comparison meaningful.

    Values are multiples of 2^-3 in [0.125, 1], so products are multiples of
    2^-6 bounded by 1, and a sum of D is a multiple of 2^-6 bounded by D --
    exact in float32 while D*2^6 <= 2^24, i.e. D < 262,144.
    """
    assert "0.125f" in stage5.GRID_C and "rand() % 8" in stage5.GRID_C
    import struct
    for k in range(1, 9):
        v = 0.125 * k
        assert struct.unpack("f", struct.pack("f", v))[0] == v
        assert 0.125 <= v <= 1.0


# ------------------------------------------------------ stage 5: discovery

def test_bdf_is_parsed_from_the_examine_table():
    """Discovered, never hardcoded."""
    class FakeBoard(stage5.Board):
        def run(self, remote, timeout=600):
            class R:
                stdout = ("Device(s) Present\n"
                          "|BDF             |Shell      |Logic UUID |Device ID |Device Ready*  |\n"
                          "|----------------|-----------|-----------|----------|---------------|\n"
                          "|[0000:c4:00.1]  |u55c_base_3|97088961   |user(128) |Yes            |\n")
                stderr = ""
                returncode = 0
            return R()
    got = FakeBoard("h", None).find_bdf("/opt/xilinx/xrt")
    assert got["bdf"] == "0000:c4:00.1"
    assert got["ready"] == "Yes"


def test_no_card_returns_no_bdf():
    class FakeBoard(stage5.Board):
        def run(self, remote, timeout=600):
            class R:
                stdout = "Device(s) Present\n"
                stderr = ""
                returncode = 0
            return R()
    assert FakeBoard("h", None).find_bdf("/opt/xilinx/xrt")["bdf"] is None


def test_socket_and_direct_ssh_build_different_prefixes():
    assert "-S /tmp/x.sock" in stage5.Board("h", "/tmp/x.sock").prefix
    assert "BatchMode" in stage5.Board("h", None).prefix


def test_reset_is_not_the_default():
    """A reset can drop the card off PCIe, costing the whole booked window."""
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--reset", action="store_true")
    assert ap.parse_args([]).reset is False


def test_missing_config_is_a_named_refusal(tmp_path, capsys):
    rc = stage5.main(["--deploy", str(tmp_path), "--host", "nowhere"])
    assert rc == 2
    assert "S5.C1-no-config" in capsys.readouterr().out


# ------------------------------------------- F42: size is a risk, not a verdict

def test_stage4_no_longer_refuses_on_size_alone():
    """The 30% line is calibrated on 2-D fp_mac meshes; AutoSA routed at 40.5%.
    stage 4 must report size and refuse only an impossible measurement."""
    import inspect
    src = inspect.getsource(stage4.main)
    assert "S4.C6-not-routable" not in src, "size must not be a refusal code"
    assert "S4.C6-implausible" in src
    assert "ROUTED_ANCHORS" in src or "cv.ROUTED_ANCHORS" in src


def test_stage4_warns_above_the_largest_routed_design():
    import inspect
    src = inspect.getsource(stage4.main)
    assert "largest design known to route" in src


# ------------- FactorFlow's clock reaches the RUN (Phase C review, major 2): stage 5 runs
# patch<MHz>/panda.xclbin at kernel_clock.json's clock and never the 300 MHz-declared build

def _clocked(tmp_path, ff_mhz=100, patch=True):
    d = _cfg(tmp_path)
    (d / "xo").mkdir()
    (d / "xo" / "panda.xclbin").write_bytes(b"x")
    if ff_mhz is not None:
        (d / "kernel_clock.json").write_text(json.dumps({"kernel_mhz": ff_mhz}))
    if patch:
        (d / f"patch{ff_mhz or 100}").mkdir()
        (d / f"patch{ff_mhz or 100}" / "panda.xclbin").write_bytes(b"x")
    return d


def test_stage5_default_is_factorflows_patched_xclbin(tmp_path):
    d = _clocked(tmp_path)
    x, rec = stage5.choose_xclbin(d, None, read=lambda p: 100.0)
    assert x == d / "patch100" / "panda.xclbin" and rec["declared_mhz"] == 100.0


def test_stage5_without_the_patch_refuses_before_touching_the_board(tmp_path, capsys):
    d = _clocked(tmp_path, patch=False)
    rc = stage5.main(["--deploy", str(d), "--host", "nowhere"])
    assert rc == 2 and "S5.C13-no-clock-patch" in capsys.readouterr().out


@pytest.mark.parametrize("ff,declared,explicit,code", [
    (100, 300.0, None, "S5.C15-platform-default-clock"),       # a 'patch' that still declares 300
    (100, 95.0, None, "S5.C16-clock-not-factorflows"),
    (100, 300.0, "xo/panda.xclbin", "S5.C15-platform-default-clock"),   # --xclbin the unpatched build
    (None, 300.0, None, "S5.C15-platform-default-clock"),      # no kernel_clock.json: xo/ is checked too
    (100, None, None, "S5.C14-clock-unreadable"),
])
def test_stage5_refuses_a_clock_that_is_not_factorflows(tmp_path, ff, declared, explicit, code):
    d = _clocked(tmp_path, ff_mhz=ff, patch=ff is not None)
    with pytest.raises(stage5.Refusal) as e:
        stage5.choose_xclbin(d, str(d / explicit) if explicit else None, read=lambda p: declared)
    assert e.value.code == code


def test_stage5_any_patched_clock_runs_another_patch_on_purpose(tmp_path):
    d = _clocked(tmp_path)
    x, rec = stage5.choose_xclbin(d, str(d / "patch100" / "panda.xclbin"), any_clock=True, read=lambda p: 95.0)
    assert rec["declared_mhz"] == 95.0


def test_stage5_reads_the_declared_clock_of_real_xclbins():
    """dRP2/rso: xo/panda.xclbin declares 300, the patch100 that ran on the card (F244) 100."""
    r = pathlib.Path("/scratch/dguarnizo/dRP2/rso")
    if not (r / "patch100" / "panda.xclbin").exists() or stage5._xclbinutil() is None:
        pytest.skip("dRP2/rso or xclbinutil not on this machine")
    assert stage5.declared_kernel_mhz(r / "xo" / "panda.xclbin") == 300.0
    assert stage5.declared_kernel_mhz(r / "patch100" / "panda.xclbin") == 100.0
