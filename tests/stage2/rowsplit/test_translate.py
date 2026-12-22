"""Stage 2 as a TRANSLATOR of FactorFlow's full specification (ff_arch.json, schema ff-arch/1).

    python -m pytest tests/stage2/rowsplit/test_translate.py

The specs in data/ are FactorFlow's own output, regenerated 2026-11-18 for Bambu 2024.10 (the
flow's release; /scratch/dguarnizo/polar_e/regen_data.sh: FactorFlow/main_cli.py --target
src/design_flow/targets/rowsplit.py), each with the ff_choice.json FF wrote beside it:

  r1, r2, r3  the composed-fixture layers (R2 pinned at 85 MHz: pe=bambu is 'failed' above
              87.2 MHz on 2024.10, F250)
  s128        FF's most efficient point (--objective efficiency) for 128,128,8,8,3,3; since p_w is
              searched (2026-11-21, /scratch/dguarnizo/polar_pw/regen_data.sh) 8g8c/W16/l2/lw4/m2 with
              8 weight feeders, 25 bundles (r2, r3 regenerated then too: their price only)
              (s128 regenerated 2026-12-16 with the measured weight-feeder law, wpath: same point,
              only predicted.by_path.weights moves, 49,172 -> 49,809; /scratch/dguarnizo/polar_512/wpath/data)
  s2n1, rso   the measured 128- and 64-channel designs (pinned to their built parameters)

What is pinned: the translation decides nothing (it equals stage2.plan() of the same point's
ff_choice.json); R1's spec regenerates the 2024.10 regression byte for byte; every spec field a
template cannot build is a NAMED refusal, before generation (translate.plan) or after it, when
the emitted C is read back (translate.check_built / check_host); per-link FIFO depths reach the
wrapper; stage 4's deploy fits any bundle count (deploy_bundles.py).
"""
import copy
import importlib.util
import json
import pathlib
import re
import shutil
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[3]
RS = ROOT / "src" / "design_flow" / "rowsplit"
DATA = pathlib.Path(__file__).resolve().parent / "data"
REF_R17S = pathlib.Path("/scratch/dguarnizo/ffsim64/r17s")     # the 2024.10 regression's stage 2 (57,934 cyc)
PHASE_A = pathlib.Path("/scratch/dguarnizo/polar_a/s2")          # R1-R3 Bambu outputs (2026-11-13)
SKELETON = pathlib.Path("/scratch/dguarnizo/dD/c32w16tree")      # mk_deploy.sh's 10-bundle skeleton
GEN_WRAPPER = pathlib.Path("/scratch/dguarnizo/gen_wrapper.py")
NAMES = ("r1", "r2", "r3", "s128", "s2n1", "rso")

sys.path.insert(0, str(RS))
import stage2  # noqa: E402
import translate  # noqa: E402


def spec(name):
    return json.loads((DATA / f"{name}_ff_arch.json").read_text())


def choice(name):
    return json.loads((DATA / f"{name}_ff_choice.json").read_text())


def run_arch(tmp_path, s, name="a"):
    f = tmp_path / f"{name}.json"
    f.write_text(json.dumps(s))
    out = tmp_path / name
    r = subprocess.run([sys.executable, str(RS / "stage2.py"), "--arch", str(f), "--out", str(out)],
                       capture_output=True, text=True)
    return r, out


def built_files(out):
    return sorted(p.relative_to(out) for p in out.glob("v_*/conv.c")) + \
        sorted(p.relative_to(out) for p in (out / "input_data").iterdir())


# ------------------------------------------------------------------ 1. no decision is made
@pytest.mark.parametrize("name", NAMES)
def test_the_translation_is_the_plan_of_the_same_points_choice(name):
    a = translate.plan(spec(name))
    c = choice(name)
    stage2.validate(c)
    b = stage2.plan(c)
    for k in ("generators", "bambu", "topology", "splice", "modules", "bambu_release", "derived"):
        got = {x: y for x, y in a[k].items() if x != "kernel_mhz"} if k == "derived" else a[k]
        assert got == b[k], k
    assert a["params"] == {k: v for k, v in c["params"].items()}


def test_r1_spec_regenerates_the_2410_regression_byte_for_byte(tmp_path):
    if not (REF_R17S / "s2" / "v_grp" / "conv.c").exists():
        pytest.skip("r17s reference not on this machine")
    r, out = run_arch(tmp_path, spec("r1"))
    assert r.returncode == 0, r.stdout + r.stderr
    ref = REF_R17S / "s2"
    files = built_files(ref)
    assert len(files) >= 27 and all((out / f).read_bytes() == (ref / f).read_bytes() for f in files)
    rec = json.loads((out / "stage2.json").read_text())
    assert rec["source_kind"] == "ff-arch" and (out / "ff_arch.json").exists()
    checks = " | ".join(rec["notes"])
    for what in ("loop nests of 6 module files", "49 FIFO links", "10 AXI masters", "10 host buffers"):
        assert what in checks


@pytest.mark.parametrize("name", ["r3", "s128"])
def test_spec_and_choice_build_the_same_files(tmp_path, name):
    r1, out_a = run_arch(tmp_path, spec(name))
    f = tmp_path / "c.json"
    f.write_text(json.dumps(choice(name)))
    r2 = subprocess.run([sys.executable, str(RS / "stage2.py"), "--choice", str(f), "--out",
                         str(tmp_path / "c")], capture_output=True, text=True)
    assert r1.returncode == r2.returncode == 0, r1.stdout + r2.stdout
    files = built_files(out_a)
    assert files and all((out_a / p).read_bytes() == (tmp_path / "c" / p).read_bytes() for p in files)


def test_a_2611_spec_builds_with_2611():
    """Bambu 2026.11 is kept, not offered (the flow's release is 2024.10): a spec FactorFlow
    writes for release=2026.11 names 2026.11's device, translates to 2026.11 flags and settings,
    names its release in the params, and passes the whole-file check; its C is R1's."""
    T = translate._target()
    s = spec("r1")
    p = dict(s["point"]["params"], release="2026.11")
    s11 = json.loads(json.dumps(T.build_spec(p, s["workload"], T.board("alveo-u55c"))))
    pl = translate.plan(s11)
    assert pl["bambu_release"] == "2026.11" and pl["params"]["release"] == "2026.11"
    assert pl["bambu_settings"].endswith("bambu-2026.11/squashfs-root/usr/settings.sh")
    assert all("--device-name=xcu55c-2Lfsvh2892 " in f for f in pl["bambu"].values())
    translate.check_spec(s11, pl["params"])
    p10 = translate.plan(s)
    assert p10["bambu_release"] == "2024.10" and "release" not in p10["params"]
    assert p10["generators"] == pl["generators"] and p10["topology"] == pl["topology"]


def test_a_spec_without_a_topology_block_orders_the_axi_owners_by_bundle():
    s = spec("r2")
    full = translate.plan(s)["topology"]
    del s["topology"]
    t = translate.plan(s)["topology"]
    assert t["links"] == full["links"] and t["bundles"][0]["instance"] == "afeed0"
    assert [b["instance"] for b in t["bundles"]] == [b["instance"] for b in full["bundles"]]
    assert sorted(t["instances"]) == sorted(full["instances"])
    owners = list(dict.fromkeys(b["instance"] for b in t["bundles"]))
    assert [i for i, _ in t["instances"][:len(owners)]] == owners      # the wrapper's AXI numbering


def test_a_stage1_bundle_is_read_as_its_full_spec(tmp_path):
    s1 = tmp_path / "s1"
    s1.mkdir()
    (s1 / "ff_choice.json").write_text(json.dumps(choice("r1")))
    assert stage2.load(stage1_dir=str(s1))[2] == "ff-choice"
    (s1 / "ff_arch.json").write_text(json.dumps(spec("r1")))
    assert stage2.load(stage1_dir=str(s1))[2] == "ff-arch"
    assert stage2.load(choice_path=str(s1 / "ff_choice.json"), stage1_dir=str(s1))[2] == "ff-choice"


FF_CLI = ROOT / "FactorFlow" / "targets.py"


@pytest.mark.skipif(not FF_CLI.exists(), reason="FactorFlow not here")
def test_every_point_factorflow_maps_translates_with_no_decision():
    """Every point of the whole space FactorFlow maps on R2's and the 128x8x8 layer: its spec
    translates, and to exactly stage2.plan() of its ff_choice.json (checked 2026-11-14 on
    R2 716, R3 840, 128x8x8 888, 64-ch 876, 128-ch 718 points: all of them)."""
    r = subprocess.run([sys.executable, str(pathlib.Path(__file__).parent / "ff_every_point.py"), "R2", "s128"],
                       capture_output=True, text=True, cwd=ROOT)
    assert r.returncode == 0 and r.stdout.count("0 refused") == 2, r.stdout[-1500:] + r.stderr[-1500:]


# ------------------------------------------------------------------ 2. named refusals, before generation
def _mod(s, kind):
    return next(m for m in s["modules"] if m["kind"] == kind)


BEFORE = {
    "schema": (lambda s: s.update(schema="ff-arch/2"), "schema"),
    "module kind": (lambda s: s["modules"].append({**copy.deepcopy(_mod(s, "merge")), "kind": "pool"}),
                    "no template"),
    "missing module": (lambda s: s["modules"].remove(_mod(s, "writer")), "no ['writer'] module"),
    "generator": (lambda s: _mod(s, "afeed").update(generator="gen_afeed2.py"), "its template is"),
    "bambu release": (lambda s: s["clock"]["bambu"].update(release="2023.1"), "installed releases"),
    "release, other device": (lambda s: s["clock"]["bambu"].update(release="2026.11"),
                              "the 2026.11 device name is"),
    "pe kind": (lambda s: s["pe"].update(kind="dsp48"), "pe kind"),
    "accumulation": (lambda s: s["accumulation"].update(pass_value="sequential over groups"),
                     "accumulation.pass_value"),
    "padding": (lambda s: s["padding"].update(Q=1), "the templates pad the 8 x 8 grid to 8 x 8"),
    "padded blocks": (lambda s: s["padding"].update(blocks=1), "no template pads"),
    "stride": (lambda s: s["workload"].update(Pstride=2), "Pstride"),
    "positions per word": (lambda s: _mod(s, "grp")["params"].update(positions_per_iteration=1),
                           "two positions"),
    "afeed table": (lambda s: _mod(s, "afeed")["variants"][0]["local_pairs"].reverse(), "local table"),
    "merge width": (lambda s: _mod(s, "merge")["params"].update(inputs=4), "merge inputs"),
    "topology dir": (lambda s: s["topology"]["instances"][0].__setitem__(1, "v_grp"), "topology puts"),
    "axi buffer": (lambda s: s["axi"][0].update(buffer="dram_7"), "host buffer"),
    "fifo depth": (lambda s: s["fifos"][0].update(depth=1), "depth"),
    "two writers": (lambda s: s["axi"][0].update(direction="write"), "write bundles"),
    "schedule": (lambda s: s["schedule"].update(n_pass=71), "n_pass: the spec gives"),
    "array": (lambda s: s["array"].update(cols=16), "cols: the spec gives"),
}


@pytest.mark.parametrize("why", sorted(BEFORE))
def test_a_spec_no_template_builds_is_refused_by_name(why):
    s = spec("r1")
    mutate, msg = BEFORE[why]
    mutate(s)
    with pytest.raises(translate.Refused, match=re.escape(msg)):
        translate.plan(s)


# ------------------------------------------------------------------ 3. named refusals, the C read back
def _drop_last_link(s):
    s["fifos"].pop()
    s["topology"]["links"].pop()


AFTER = {
    "loop bound": (lambda s: _mod(s, "drain")["loops"]["main"][1].update(bound=10), "loop nests"),
    "loop step": (lambda s: _mod(s, "afeed")["loops"]["stream"][3].update(step=4), "loop nests"),
    "last-pass extra": (lambda s: _mod(s, "grp")["loops"]["blocks"][0].update(extra_on_last_pass=0), "loop nests"),
    "fifo width": (lambda s: s["fifos"][0].update(width_bits=512), "bits in the C"),
    "dangling port": (_drop_last_link, "no link in the spec reaches"),
    "axi order": (lambda s: (s["axi"][0].update(port="d1"), s["axi"][1].update(port="d0")), "AXI masters"),
    "cache": (lambda s: next(x for x in s["axi"] if x["instance"] == "writer").update(
        cache="line_count=8 line_size=4 bus_size=512 ways=1"), "caches it"),
    "host bytes": (lambda s: s["host_buffers"][0].update(bytes=s["host_buffers"][0]["bytes"] + 64), "host buffers"),
}


@pytest.fixture(scope="module")
def r1_built(tmp_path_factory):
    out = tmp_path_factory.mktemp("r1_built")
    r, out = run_arch(out, spec("r1"))
    assert r.returncode == 0, r.stdout + r.stderr
    return out


@pytest.mark.parametrize("why", sorted(AFTER))
def test_a_template_output_that_is_not_the_spec_is_refused(tmp_path, r1_built, why):
    """The C read back (check_built / check_host) refuses a spec the emitted files are not; the
    whole-file check (check_spec) already refuses the same edit before anything is generated."""
    s = spec("r1")
    mutate, msg = AFTER[why]
    mutate(s)
    p = translate.plan(s)                      # the plan alone does not see it
    with pytest.raises(translate.Refused, match=re.escape(msg)):
        translate.check_built(s, str(r1_built), p["topology"])
        translate.check_host(s, str(r1_built))
    r, out = run_arch(tmp_path, s)
    assert r.returncode == stage2.EXIT_REFUSED and "REFUSED" in r.stdout, r.stdout + r.stderr
    assert not (out / "stage2.json").exists()  # no record a later stage could build from
    assert not any(out.glob("v_*"))            # refused before generation


def test_the_c_reader_reads_the_templates_shapes():
    c = translate.read_c(str(PHASE_A / "r3" / "v_drain" / "conv.c")) if (PHASE_A / "r3").exists() else None
    if c is None:
        pytest.skip("Phase A outputs not on this machine")
    assert c["loops"][:2] == [("mb", 2, 1, 0), ("ps", 11, 1, 0)]          # stream_last peels a pass
    assert translate._eval("NB + (ps == NPASS - 1)", {"NB": "4", "NPASS": "72"}) == (4, 1)
    assert translate.cache_fields("line_count=4 line_size = 4 bus_size = 512") == \
        {"line_count": "4", "line_size": "4", "bus_size": "512"}


# ------------------------------------------------------------------ 4. per-link FIFO depths
def test_per_link_fifo_depths_reach_the_wrapper(tmp_path):
    s = spec("r1")
    s["fifos"][0]["depth"] = 64
    t = translate.plan(s)["topology"]
    assert t["link_depth"][0] == 64 and set(t["link_depth"][1:]) == {32} and len(t["link_depth"]) == len(t["links"])
    assert "link_depth" not in translate.plan(spec("r1"))["topology"]
    if not ((PHASE_A / "r1" / "v_grp" / "top_level.v").exists() and GEN_WRAPPER.exists()):
        pytest.skip("Phase A Bambu outputs or gen_wrapper.py not on this machine")
    mods = [a for i, d in t["instances"] for a in ("--mod", f"{i}={PHASE_A / 'r1' / d / 'top_level.v'}")]
    links = [a for k, (x, y) in enumerate(t["links"]) for a in ("--link", f"{x}={y}" + (f"@{t['link_depth'][k]}" if k == 0 else ""))]
    r = subprocess.run([sys.executable, str(GEN_WRAPPER), "--out", str(tmp_path / "w.v"), *mods, *links,
                        "--depth", "32"], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout[-800:] + r.stderr[-800:]
    q = re.findall(r"QUEUESIZE_LOG\((\d+)\)", (tmp_path / "w.v").read_text())
    assert q.count("6") == 1 and q.count("5") == len(t["links"]) - 1


# ------------------------------------------------------------------ 5. stage 4: any bundle count
def _deploy(tmp_path, top, inputs):
    d = tmp_path / "dep"
    (d / "src").mkdir(parents=True)
    (d / "input_data").mkdir()
    for f in ("script_to_xo.tcl", "xo_to_xclbin.sh", "accel_config.json"):
        shutil.copy(SKELETON / f, d / f)
    shutil.copy(top, d / "src" / "top_level.v")
    for f in inputs:
        shutil.copy(f, d / "input_data" / f.name)
    return d


def _bundles():
    spec_ = importlib.util.spec_from_file_location("deploy_bundles", RS / "deploy_bundles.py")
    m = importlib.util.module_from_spec(spec_)
    spec_.loader.exec_module(m)
    return m


@pytest.mark.skipif(not (SKELETON / "src" / "top_level.v").exists(), reason="deploy skeleton not here")
def test_the_skeletons_own_top_regenerates_its_deploy_files_byte_for_byte(tmp_path):
    d = _deploy(tmp_path, SKELETON / "src" / "top_level.v", sorted(SKELETON.glob("input_data/dram_?.bin")))
    _bundles().fit(d, expect=10)
    for f in ("script_to_xo.tcl", "xo_to_xclbin.sh", "accel_config.json", "src/panda_wrapper.v",
              "src/top_level_translator.v"):
        assert (d / f).read_bytes() == (SKELETON / f).read_bytes(), f


@pytest.mark.skipif(not ((SKELETON / "script_to_xo.tcl").exists() and (PHASE_A / "r2" / "verilog1" / "top_level.v").exists()),
                    reason="deploy skeleton or R2's assembled kernel not here")
def test_a_14_bundle_kernel_gets_14_bundles_everywhere(tmp_path):
    d = _deploy(tmp_path, PHASE_A / "r2" / "verilog1" / "top_level.v", sorted((PHASE_A / "r2" / "input_data").glob("dram_*.bin")))
    db = _bundles()
    got = db.fit(d, expect=14)
    assert got["banks"] == [f"HBM[{i % 8}]" for i in range(14)]
    sp = re.findall(r"--connectivity\.sp panda_1\.m_axi_gmem(\d+):HBM\[(\d+)\]", (d / "xo_to_xclbin.sh").read_text())
    assert sp == [(str(i), str(i % 8)) for i in range(14)]
    tcl = (d / "script_to_xo.tcl").read_text()
    assert len(re.findall(r"-busif m_axi_gmem\d+ -clock", tcl)) == 14
    assert "address_offset 0x044 [ipx::get_registers dram_13" in tcl and "dram_14" not in tcl
    assert "fp_add_l0" in tcl                   # the skeleton's own edits outside the block are kept
    cfg = json.loads((d / "accel_config.json").read_text())
    assert [b["name"] for b in cfg["buffers"]] == [f"dram_{i}" for i in range(14)]
    assert "m_axi_gmem13_" in (d / "src" / "panda_wrapper.v").read_text()
    with pytest.raises(SystemExit) as e:
        db.fit(d, expect=10)
    assert e.value.code == 2
    (d / "input_data" / "dram_13.bin").unlink()
    with pytest.raises(SystemExit):
        db.fit(d, expect=14)
