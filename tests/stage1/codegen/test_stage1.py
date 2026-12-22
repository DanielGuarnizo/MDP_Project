"""Stage 1: any Conv workload gives a feasible mapping, or a NAMED refusal.

The acceptance bar: **never a silent wrong answer**. Each case ends in exactly
one of a mapping that passes every check, or an exit code 2 with a
`failure.json` naming the violated predicate. A feature FactorFlow can express
but this generator cannot build is a refusal with a reason, never a substitution.
"""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from codegen import stage1                                   # noqa: E402
from codegen.stage1 import Refusal, validate_request, write_comp_file  # noqa: E402
from codegen import plan                                     # noqa: E402

EX12 = {"M": 64, "C": 64, "P": 56, "Q": 56, "R": 3, "S": 3}


# ── F1: validation, without running anything ───────────────────────────────

def test_stride_dilation_and_batch_are_accepted_as_request_fields():
    """They were refused as "unknown workload dimension 'Pstride'" because
    validation used `ff_arch_build.DIMS` -- the six CONV dims needed to size a
    mesh -- instead of the parser's canonical set. One definition of what a
    workload may contain."""
    spec = validate_request(dict(EX12, N=4, Pstride=2, Rdilation=3), "fp32")
    assert spec["workload"]["Pstride"] == 2
    assert spec["workload"]["N"] == 4


def test_every_measured_precision_validates_and_an_unknown_one_is_refused():
    """All three per-PE costs were measured on 2026-10-16, so S1.P3 no longer
    fires for int8 or fp16 -- the refusal moved downstream, to the RTL generator's lack of a
    datapath generator (see test_a_measured_cost_is_not_a_licence_to_build)."""
    for prec in ("fp32", "fp16", "int8"):
        assert validate_request(EX12, prec)["precision"] == prec
    with pytest.raises(Refusal) as e:
        validate_request(EX12, "bf16")
    assert e.value.predicate == "S1.P3"


def test_a_nonsense_request_is_refused_not_coerced():
    for bad in ({**EX12, "M": 0}, {**EX12, "Zed": 4}, {k: v for k, v in EX12.items()
                                                       if k != "C"}):
        with pytest.raises(Refusal):
            validate_request(bad, "fp32")


# ── F2: candidates, and the choice rule ────────────────────────────────────

def test_every_conv_has_at_least_one_legal_mesh():
    """A 1x1 mesh divides every workload and costs one PE, so **no convolution
    can be refused for lack of a feasible mesh**. Worth stating because
    the specification R-IN2 allows exactly two refusals -- no legal mesh, or an
    undeclared precision -- and only the second is reachable for conv.

    The prime shapes are the hard case: C*R*S = 11 and M = 5 are both prime, so
    the only legal meshes are 1x1, 1x5, 11x1 and 11x5.
    """
    from codegen.ff_arch_build import legal_meshes, max_pes
    budget = max_pes("fp32")
    for wl in (EX12,
               {"M": 5, "C": 11, "P": 8, "Q": 8, "R": 1, "S": 1},
               {"M": 1, "C": 1, "P": 1, "Q": 1, "R": 1, "S": 1}):
        meshes = legal_meshes(wl, budget)
        assert (1, 1) in meshes, wl
        c = stage1.derive_candidates(wl, "fp32")
        assert c["candidates"], wl
    # and the prime case really is that constrained
    assert set(legal_meshes({"M": 5, "C": 11, "P": 8, "Q": 8, "R": 1, "S": 1},
                            budget)) == {(1, 1), (1, 5), (11, 1), (11, 5)}


def test_the_choice_rule_is_a_function_not_a_print():
    """It lived inside `plan.report()`, a STRING FORMATTER, so every
    programmatic caller bypassed it: `derive_candidates` took `feasible[0]`, the
    raw model ranking. Measured consequence on the E5 sweep -- ResNet-VI was
    given 3x64 and MobileNet-XI 1x192, meshes with 3 and 1 rows, chosen by
    terms extrapolated from the only row count ever measured (12).
    """
    assert callable(getattr(plan, "choose", None)), \
        "the rule must be reachable from code, not only from the report"
    feasible, _ = plan.rank(EX12, "fp32")
    chosen, why, provisional = plan.choose(feasible)
    # For ex12 the measured shape is also the best predicted.
    assert (chosen["rows"], chosen["cols"]) == (12, 16)
    assert provisional is False, why
    assert "measured" in why


def test_a_mesh_outside_the_measured_rows_marks_the_result_provisional():
    """the specification S1.Q5: an extrapolated candidate marks the bundle
    provisional. Every board coefficient was measured at rows=12, and the
    west-edge FIFO cost that scales with rows is not in the resource model at
    all, so a 3-row or 49-row choice is an extrapolation on both models."""
    small = {"M": 256, "C": 256, "P": 14, "Q": 14, "R": 3, "S": 3}
    feasible, _ = plan.rank(small, "fp32")
    chosen, why, provisional = plan.choose(feasible)
    assert chosen["rows"] != 12, "this workload is the interesting case"
    assert provisional is True
    assert "PROVISIONAL" in why and "measured at rows=12" in why


def test_candidates_record_why_and_whether_it_is_provisional():
    c = stage1.derive_candidates(EX12, "fp32")
    assert c["chosen"] == {"rows": 12, "cols": 16}
    assert c["provisional"] is False
    assert "why" in c and "model_caveat" in c
    assert all(x["feasible"] for x in c["candidates"])


# ── F3: how FactorFlow is invoked ──────────────────────────────────────────

def test_the_computation_is_passed_as_a_file_not_as_positional_arguments(tmp_path):
    """TWO reasons, both found by the E5 sweep.

    1. FactorFlow's CLI CANNOT EXPRESS A BATCH: its forms are 3 numbers (GEMM),
       6 (conv) and 10 (conv with strides) -- there is no N. Batched convs exist
       only as named Shapes in `benchmark_convs_batched`.
    2. The positional order is `M P Q C R S` while our convention is
       `M,C,P,Q,R,S`. The deleted `from_config` transposed them and computed
       Crs = 504 instead of 576 for ex12.
    """
    p = tmp_path / "comp.py"
    shape = write_comp_file(str(p), dict(EX12, N=4, Pstride=2))
    assert shape["N"] == 4 and shape["Pstride"] == 2 and shape["C"] == 64
    src = p.read_text()
    assert "Shape(**" in src and "conv_coupling_with_stride_and_batches" in src
    # it must be loadable by FactorFlow's own importer
    import importlib.util
    spec = importlib.util.spec_from_file_location("c", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.comp["N"] == 4 and mod.comp["C"] == 64


# ── the whole stage ────────────────────────────────────────────────────────

@pytest.mark.slow
def test_ex12_reproduces_the_deployed_design_end_to_end(tmp_path):
    mapping = stage1.run(EX12, "fp32", str(tmp_path))
    assert (mapping["rows"], mapping["cols"]) == (12, 16)
    assert mapping["geometry"]["col_dims"] == {"M": 16}
    assert set(mapping["geometry"]["row_dims"]) <= {"C", "R", "S"}
    assert mapping["mac_floor"] == 602_112
    assert mapping["macs"] == 115_605_504
    assert mapping["input_extent"] == {"H": 58, "W": 58}
    assert mapping["n_chunk"] == 48 and mapping["n_mb"] == 4
    assert mapping["rtl_buildable"] is True
    assert mapping["provisional"] is False
    # every artefact the stage promises
    for f in ("spec.json", "candidates.json", "arch.py", "arch_meta.json",
              "comp.py", "FF_output.txt", "ff_run.json", "mapping.json"):
        assert (tmp_path / f).is_file(), f
    # and the run record says the search is not reproducible in the printed block
    rec = json.loads((tmp_path / "ff_run.json").read_text())
    assert rec["deterministic"] is False and rec["returncode"] == 0
    assert rec["computation"]["C"] == 64


@pytest.mark.slow
@pytest.mark.parametrize("name,wl,needle", [
    ("stride2", dict(M=64, C=3, P=112, Q=112, R=7, S=7, Pstride=2, Qstride=2),
     "stride along P"),
    ("batch4", dict(M=256, C=256, P=14, Q=14, R=3, S=3, N=4), "batch N = 4"),
])
def test_a_feature_with_no_generator_maps_then_refuses_by_name(name, wl, needle,
                                                                tmp_path):
    """It must MAP -- FactorFlow handles all of these -- and then the RTL generator must
    refuse with a reason. Building a strided layer as if stride were 1 would
    have been quietly wrong, because the kernel reads whatever it is handed."""
    mapping = stage1.run(wl, "fp32", str(tmp_path))
    assert mapping["rtl_buildable"] is False
    assert any(needle in r for r in mapping["unbuildable_features"]), \
        mapping["unbuildable_features"]
    # the mapping itself is valid and feasible; only the generator is missing
    assert mapping["macs"] > 0 and mapping["pes"] > 0


@pytest.mark.slow
def test_int8_maps_at_a_fillable_mesh_and_is_then_refused_for_the_build(tmp_path):
    """int8's cost is measured, so it MAPS -- and the RTL generator must still refuse it by
    name rather than building it as fp32.

    The mesh is given explicitly because at int8's 1,292-PE budget the derived
    mesh is 72x16 and FactorFlow fills only 12 of the 72 rows; that under-fill
    is a separate refusal, covered below.
    """
    mapping = stage1.run(EX12, "int8", str(tmp_path), rows=12, cols=16)
    assert mapping["precision"] == "int8"
    assert mapping["rtl_buildable"] is False
    assert any("precision int8" in r for r in mapping["unbuildable_features"]), \
        mapping["unbuildable_features"]


@pytest.mark.slow
def test_a_mesh_factorflow_cannot_fill_is_refused_with_the_utilisation(tmp_path):
    """MEASURED, and it is not an artefact of one shape.

    First observed 2026-10-16: asked for 72 rows with `SARows dims=['S','C','R']`
    FactorFlow allocated `C:4, R:3` = 12 rows -- 16.7% -- although
    `S:3 x R:3 x C:8 = 72` is legal and available. Its own spatialUtilization
    reported 0.1667 and `Wart` multiplies by it, so it penalised itself 6x and
    still did not fill; `ONLY_MAXIMIZE_ONE_FANOUT_DIM = False` changes nothing.

    RE-MEASURED 2026-10-17 at a different geometry, because two things moved:
    int8's budget fell 1,292 -> 1,017 when `max_pes` started charging the drain
    (E4), and `mesh_shapes` now caps rows at `feeder_max_rows()` = 16. The
    derived mesh is therefore **12x64 = 768** and FactorFlow fills **3x64 = 192,
    25.0%**. So the defect tracks the budget rather than any particular shape:
    FF under-fills a multi-dimension fanout whenever the budget exceeds what it
    chooses to allocate. The assertions below are deliberately written against
    the MECHANISM (under-fill, with the utilisation reported) rather than the
    exact mesh, so a future budget change does not make this test lie.

    Invisible at the shipped 12-row mesh, which FF fills exactly, so it only
    appears once the budget grows -- i.e. at a narrower precision. We refuse
    rather than quietly shrinking the design to what FF filled.
    """
    r = subprocess.run(
        [sys.executable, "-m", "codegen.stage1", "--workload", "64,64,56,56,3,3",
         "--precision", "int8", "--out", str(tmp_path)],
        cwd=str(ROOT), capture_output=True, text=True,
        env=dict(os.environ, PYTHONPATH=str(ROOT / "src")), timeout=1800)
    assert r.returncode == 2, r.stdout + r.stderr
    f = json.loads((tmp_path / "failure.json").read_text())
    assert f["predicate"] == "S1.Q5"
    derived = f["detail"]["derived_mesh"]
    filled = f["detail"]["filled_mesh"]
    # the mechanism: FF filled strictly fewer PEs than the mesh it was given
    assert filled[0] * filled[1] < derived[0] * derived[1], (derived, filled)
    assert f["detail"]["spatial_utilisation"] < 0.5
    # and the refusal must carry the number and a remedy, not just a verdict
    assert "utilisation" in f["message"]
    assert "--rows" in f["detail"]["remedy"]
    assert not (tmp_path / "mapping.json").exists(), \
        "a refusal must not leave a mapping behind"


# ── the generator's own geometry limit ─────────────────────────────────────

def test_a_mesh_the_feeder_cannot_build_is_refused_by_name():
    """MEASURED 2026-10-17, and it was a silent wrong answer.

    `gen_feeder_struct` fetches a column's weights as ONE 512-bit AXI beat, so
    it raises above `dw/width` = 16 rows. `plan.choose` ranks meshes by
    predicted cycles with no knowledge of the generator and picks row counts
    above that limit on ORDINARY stride-1 workloads -- VGG conv1_1 gets 27x8, a
    stride-1 ResNet stem 49x4. `unbuildable_features` checked precision,
    stride, dilation, batch and tiling but not geometry, so stage 1 reported
    both `RTL BUILDABLE` and the build would then have raised.

    It escaped the E5 sweep only because every >16-row case there was ALSO
    strided or dilated and refused for that instead.
    """
    from codegen.systolic.mesh import feeder_max_rows, gen_feeder_struct
    from codegen.mapping_check import unbuildable_features
    from codegen.ff_mapping import parse

    assert feeder_max_rows() == 16
    # the limit is the GENERATOR's, not a second copy of the rule
    with pytest.raises(ValueError, match="exceeds 16 words"):
        gen_feeder_struct(27, 8, K=8)

    # 27 rows: S:3 x C:3 x R:3, legal for VGG conv1_1 (C=3, R=S=3)
    m = parse("""
DRAM ----------> M: 8
SACols --------> M: 8
SARows --------> S: 3, C: 3, R: 3
""", {"M": 64, "C": 3, "P": 224, "Q": 224, "R": 3, "S": 3})
    assert m.rows == 27
    reasons = unbuildable_features(m, "fp32")
    assert any("27 rows" in r and "limit of 16" in r for r in reasons), reasons

    # and the shipped geometry is still accepted
    ok = parse(
        "DRAM ----------> R: 3, C: 16, M: 4, Q: 56, P: 56\n"
        "SACols --------> M: 16\nSARows --------> S: 3, C: 4\n", dict(EX12))
    assert unbuildable_features(ok, "fp32") == []


def test_the_planner_no_longer_offers_a_mesh_the_feeder_cannot_build():
    """REPLACES a test that pinned the opposite.

    Until 2026-10-17 `plan.mesh_shapes` enumerated every (rows, cols) with
    `rows | C*R*S` and `cols | M`, with no row ceiling, so `plan.choose` picked
    shapes the generator raises on -- 27x8 for VGG conv1_1, 49x4 for a stride-1
    ResNet stem, 24x8 for VGG-I -- and the downstream gate turned each into a
    refusal. A named refusal beats a crash, but refusing a workload because the
    RANKING preferred an impossible shape is still the wrong answer when a
    buildable mesh exists. `mesh_shapes` now enforces `rows <=
    feeder_max_rows()`, and those workloads get 9x8, 7x16 and 16x8 instead.

    The gate in `mapping_check.unbuildable_features` stays and is tested
    separately: a mapping can reach stage 2 WITHOUT passing through the
    planner -- FactorFlow run directly, an explicit --rows/--cols, or a
    hand-written block -- and it must still be refused by name there.
    """
    from codegen.systolic.mesh import feeder_max_rows
    limit = feeder_max_rows()
    for name, wl in (("vgg_conv1_1", dict(M=64, C=3, P=224, Q=224, R=3, S=3)),
                     ("resnet_stem_s1", dict(M=64, C=3, P=112, Q=112, R=7, S=7)),
                     ("vgg_I", dict(M=64, C=64, P=224, Q=224, R=3, S=3)),
                     ("ex12", dict(EX12))):
        shapes = plan.mesh_shapes(wl, "fp32")
        assert shapes, name
        assert all(r <= limit for r, _c, _v in shapes), \
            f"{name}: mesh_shapes offered rows > {limit}"
        feasible, _ = plan.rank(wl, "fp32")
        chosen, _why, _prov = plan.choose(feasible)
        assert chosen["rows"] <= limit, (name, chosen)


def test_the_gate_still_refuses_an_unbuildable_mesh_that_bypasses_the_planner():
    """The planner is no longer a source of >16-row meshes, but it is not the
    only source, so the gate must not be relaxed along with it."""
    from codegen.mapping_check import unbuildable_features
    from codegen.ff_mapping import parse
    m = parse("""
DRAM ----------> M: 8
SACols --------> M: 8
SARows --------> S: 3, C: 3, R: 3
""", {"M": 64, "C": 3, "P": 224, "Q": 224, "R": 3, "S": 3})
    assert m.rows == 27
    assert any("27 rows" in r for r in unbuildable_features(m, "fp32"))


def test_a_level_the_architecture_does_not_declare_is_refused_as_S1Q4():
    """the specification S1.Q4 -- "Only levels declared by the device profile are
    used" -- had nothing implementing it.

    This is the same class as the defect that cost most, inverted.
    `ff_mapping`'s whitelist did not contain `BRAM`, so a level the architecture
    DID declare could not be read. The mirror case -- FactorFlow emitting a
    level the architecture does NOT declare -- had nothing watching it, and
    would have produced a mapping describing memory the device does not have.
    That is precisely the #68/#69 fictional-BRAM failure, which cost two
    bitstreams.

    Checked in BOTH directions on purpose: a declared level ABSENT from the
    mapping is also a refusal, because the architecture builder put it there and
    a search that ignored it did not answer the question that was asked.
    """
    bundle = pathlib.Path("/scratch/dguarnizo/stage1/q4check")
    if not (bundle / "FF_output.txt").exists():
        pytest.skip("no bundle to read a real FactorFlow block from")
    blk = (bundle / "FF_output.txt").read_text()
    wl = dict(EX12)
    declared = ["DRAM", "BRAM", "SACols", "SARows",
                "InRegister", "WRegister", "OutRegister", "Compute"]

    # the real mapping against the real architecture is accepted
    m, _mapping = stage1.intake(blk, wl, 12, 16, "fp32", declared_levels=declared)
    assert m.rows == 12 and m.cols == 16

    # an architecture WITHOUT BRAM must refuse the mapping that uses it
    with pytest.raises(Refusal) as e:
        stage1.intake(blk, wl, 12, 16, "fp32",
                      declared_levels=[l for l in declared if l != "BRAM"])
    assert e.value.predicate == "S1.Q4"
    assert e.value.detail["undeclared_levels_in_mapping"] == ["BRAM"]

    # and an architecture declaring a level FactorFlow never emitted
    with pytest.raises(Refusal) as e2:
        stage1.intake(blk, wl, 12, 16, "fp32",
                      declared_levels=declared + ["GlobalBuffer"])
    assert e2.value.predicate == "S1.Q4"
    assert e2.value.detail["declared_levels_absent_from_mapping"] == ["GlobalBuffer"]


def test_the_factorflow_bundle_records_enough_to_reproduce_it_S1P5():
    """S1.P5 asks for the commit AND, when the tree is dirty, "the hash of its
    diff is recorded and the bundle is marked dirty". Only the boolean was
    recorded -- and FactorFlow's tree here is PERMANENTLY dirty (it carries the
    `Wart` hook, `resource_model.py` and the settings flag), so `dirty: true`
    alone conveyed nothing at all."""
    from codegen.stage1 import _git_describe, FF_DIR
    commit, dirty, sha = _git_describe(FF_DIR)
    assert len(commit) == 40, commit
    if dirty:
        assert sha and len(sha) == 16, sha
    else:
        assert sha is None
