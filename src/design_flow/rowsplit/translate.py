"""Stage 2 as a TRANSLATOR: FactorFlow's full specification (ff_arch.json, schema ff-arch/1)
-> the generators' arguments, the Bambu runs and the assembled topology.

    python src/design_flow/rowsplit/stage2.py --arch ff_arch.json --out D

FactorFlow decides the accelerator; this file decides nothing. Every module instance, FIFO
link, AXI bundle, generator argument, Bambu flag and loop bound is READ from the
specification (src/design_flow/targets/README.md documents every field). What stage 2 owns
is one code template per module kind (TEMPLATES: the generator script that emits that
module's C), and a spec it has no template for is refused by name (Refused, exit 2):

  plan(spec)            before generation: the spec's fields -> every generator's argv, the
                        Bambu command of every module file, the topology in the form
                        assemble_rowsplit.sh / fixture.py / mk_deploy.sh read. It refuses a
                        module kind, PE kind, Bambu release, accumulation order or padding no
                        template builds, and a spec whose own fields disagree.
  check_built(spec, D)  after generation: reads the C each template emitted and checks it IS
                        the spec: every FIFO port linked once with the spec's width (from the
                        C types), every AXI master numbered, named and cached as the spec says
                        (the wrapper numbers them in instance order, C parameter order), and
                        every loop nest's bounds, steps and last-pass extras equal the spec's
                        `loops`. A template that would emit something else is refused.
  check_host(spec, D)   the host buffers host_data.py wrote have the spec's names and sizes.
  check_spec(spec, P)   before generation (stage2.run): EVERY field of the file is the ff-arch/1
                        description of the point plan P builds -- so an edit to any field either
                        changes the build or is refused, by field name. plan() itself checks the
                        mapping against the modules (check_mapping) and the clock's grid.

For a spec FactorFlow writes, plan() returns what stage2.plan() returns for the same point's
ff_choice.json (tests/stage2/rowsplit).

reduce chain (modules[grp].params.reduce = "chain", 2026-12-18): the grp module lists two variants,
'grp' (group 0) and 'grpc' (groups 1..G-1, gen_grp --chain, CHAIN_ADDERS_PER_COL adder units a column),
the hops grp{g-1}.o{c} -> grp{g}.ci{c} are FIFOs like any other, the drains take one input, and the
accumulation is ACCUMULATION_CHAIN (host_data --reduce chain).
"""
from __future__ import annotations

import json
import math
import os
import re

import bambu_target
import flow

SCHEMA = "ff-arch/1"
FAMILY = "row-split-pipe"


class Refused(ValueError):
    """A spec stage 2 has no template for, or one that contradicts itself (exit 2)."""


# ----------------------------------------------------------------------------- the templates
# One code template per module kind: the generator that emits its C, and the directory each
# module file is written to. The C is the template's; every number in it is the spec's.
TEMPLATES = {
    "afeed":  {"generator": "gen_afeed.py", "dir": lambda inst: "v_" + inst["module"]},
    # reduce chain: group 0 is module "grp", the chained groups 1..G-1 module "grpc" (gen_grp --chain)
    "grp":    {"generator": "gen_grp.py", "dir": lambda inst: "v_" + inst.get("module", "grp")},
    "drain":  {"generator": "gen_drain.py", "dir": lambda inst: "v_drain"},
    "wfeed":  {"generator": "gen_small.py", "dir": lambda inst: "v_wfeed"},
    # grp control flow only: one weight pacer a row group (gen_small --wpace)
    "wpace":  {"generator": "gen_small.py", "dir": lambda inst: "v_wpace"},
    "merge":  {"generator": "gen_small.py", "dir": lambda inst: "v_merge"},
    "writer": {"generator": "gen_small.py", "dir": lambda inst: "v_writer"},
}
OPTIONAL = {"wpace"}               # kinds a spec may leave out (wpace: exactly the specs with grp control flow)
PE_KINDS = ("vendor", "bambu")     # vendor: fp leaves spliced after HLS; bambu: shipped as is
GRP_CTRLS = ("nested", "nd", "flow")       # gen_grp --ctrl (modules[grp].params.control; absent = nested)
WLINE_COUNTS = (4, 1)              # gen_small --wline-count (modules[wfeed].params.line_count; absent = 4)
# gen_drain --body (modules[drain].params.body; absent = shipped). lean (2026-12-20): the tree pipelined
# across iterations, PP positions an iteration (positions_per_iteration), --late_store, --slice
DRAIN_BODIES = ("shipped", "lean", "flow")
DRAIN_SLICES = ("shift", "select")
# (positions_per_iteration, slice, late_store) bit-exact in a COMPOSED fixture (Verilator, every module, FIFOs
# that run empty and full): 4/select at W 8 and 16 (f28ls, s28ls: 128,128,28,28, 100,352 outputs), 2/shift at
# W 10 (l7lp2 64-ch, l512l 512-ch linear). 4/shift FAILED composed (c128ld with the late store, s16l16 without:
# every output wrong) while its module tests at the SAME arguments pass (exp/xc128ld, exp/xs16l16: Bambu's
# testbench never lets a FIFO run empty), so a module test does not admit a form.
LEAN_COMPOSED = ((4, "select", False), (2, "shift", False))
# The orders the templates implement (the drain's tree, the grp's tree) and the golden
# (host_data.reference) reproduces. A spec stating another order has no template.
ACCUMULATION = {
    "group_partial": "balanced 16-way tree of the lane products (the grp's adder tree)",
    "pass_value": "balanced pairwise tree over the G group partials IN GROUP ORDER, an odd "
                  "element at the end of a level carried up (the drain)",
    "output": "the pass values accumulated in pass order, the first pass initialising",
}
# reduce chain (gen_grp --chain, host_data --reduce chain): the pass value is the chain's left fold
ACCUMULATION_CHAIN = dict(ACCUMULATION, pass_value=(
    "left fold over the G group partials IN GROUP ORDER along the chain of groups: group g adds its "
    "partial to the running sum of groups 0..g-1 it receives from group g-1; the drain has one input"))
REDUCES = ("drain", "chain")       # modules[grp].params.reduce (absent = drain)
CHAIN_ADDERS_PER_COL = 17          # gen_grp --chain (its CHAIN_ADDERS_PER_COL; the target's)
NO_PADDING = ("blocks", "afeed_raw_beats")   # no template pads these
# The output grid IS padded (host_data.hw_layer): Q to even, then whole rows to a multiple of
# 16 positions; every module computes the padded grid, the host zero-pads the input and crops
# the output. The spec's padding.P / .Q / .output_positions must be exactly that rule's.


def _need(cond, msg):
    if not cond:
        raise Refused(msg)


def _modules(spec):
    mods = {}
    for m in spec["modules"]:
        k = m["kind"]
        _need(k in TEMPLATES, f"module kind {k!r}: stage 2 has no template for it "
                              f"(templates: {sorted(TEMPLATES)})")
        _need(k not in mods, f"module kind {k!r} listed twice")
        _need(m.get("generator") == TEMPLATES[k]["generator"],
              f"module {k!r} names generator {m.get('generator')!r}; its template is "
              f"{TEMPLATES[k]['generator']}")
        _need(m["count"] == len(m["instances"]),
              f"module {k!r}: count {m['count']} but {len(m['instances'])} instances")
        mods[k] = m
    missing = sorted(set(TEMPLATES) - OPTIONAL - set(mods))
    _need(not missing, f"the spec has no {missing} module: this family's kernel needs every "
                       f"one of {sorted(set(TEMPLATES) - OPTIONAL)}")
    _need(("wpace" in mods) == (mods["grp"]["params"].get("control") == "flow"),
          "modules[wpace]: exactly the flow grp's weights go through a pacer")
    return mods


def _flag(flags, name):
    m = re.search(rf"--{name}=(\S+)", flags)
    return m.group(1) if m else None


# ----------------------------------------------------------------------------- plan
def plan(spec: dict) -> dict:
    """The spec -> stage 2's plan (the stage2.plan() form). Raises Refused."""
    _need(spec.get("schema") == SCHEMA, f"schema {spec.get('schema')!r}: this translator reads {SCHEMA!r}")
    _need(spec.get("family") == FAMILY, f"family {spec.get('family')!r}: the templates build {FAMILY!r}")
    _need(spec.get("precision") == "fp32", f"precision {spec.get('precision')!r}: the templates emit fp32 only")
    board = spec["board"]
    _need(board.get("name") == "alveo-u55c", f"board {board.get('name')!r}: the templates target the U55C")
    wl = spec["workload"]
    for k in ("N", "Pstride", "Qstride", "Rdilation", "Sdilation"):
        _need(wl.get(k, 1) == 1, f"workload {k} = {wl.get(k)}: no template implements {k} != 1")
    mods = _modules(spec)
    af, gr, dr = mods["afeed"], mods["grp"], mods["drain"]
    wf, mg, wr = mods["wfeed"], mods["merge"], mods["writer"]
    a, g, d = af["params"], gr["params"], dr["params"]

    # ---- the toolchain the spec asks for must be the one installed
    b = spec["clock"]["bambu"]
    _need(b["release"] in bambu_target.RELEASES,
          f"Bambu release {b['release']!r}: the installed releases are "
          f"{sorted(bambu_target.RELEASES)} (bambu_target.py)")
    _need(b["device"] == bambu_target.device(b["release"]),
          f"Bambu device {b['device']!r}: the {b['release']} device name is "
          f"{bambu_target.device(b['release'])}")
    _need(_flag(b["flags"], "device-name") == b["device"],
          f"clock.bambu.flags name device {_flag(b['flags'], 'device-name')!r}, clock.bambu.device {b['device']!r}")
    _need(_flag(b["flags"], "clock-period") == str(b["hls_clock_period_ns"]),
          f"clock.bambu.flags give --clock-period={_flag(b['flags'], 'clock-period')}, "
          f"hls_clock_period_ns is {b['hls_clock_period_ns']}")

    # ---- the PE, the accumulation order and the padding must be ones a template builds
    pe = spec["pe"]
    _need(pe["kind"] in PE_KINDS, f"pe kind {pe['kind']!r}: the templates build {PE_KINDS}")
    splice = dict(pe.get("splice") or {})
    _need(set(splice) <= {"grp", "grpc", "drain"},
          f"pe.splice names {sorted(splice)}: only the grp (grpc) and drain hold fp leaves")
    _need(bool(splice) == (pe["kind"] == "vendor"),
          f"pe kind {pe['kind']!r} with splice {splice}: vendor splices, bambu ships its own units")
    red = g.get("reduce", "drain")
    _need(red in REDUCES, f"grp reduce {red!r}: the templates build {REDUCES} (gen_grp --chain)")
    CHAIN = red == "chain"
    for k, v in (ACCUMULATION_CHAIN if CHAIN else ACCUMULATION).items():
        _need(spec["accumulation"].get(k) == v,
              f"accumulation.{k} = {spec['accumulation'].get(k)!r}: the templates (and the "
              f"golden) implement {v!r}")
    pad = spec["padding"]
    for k in NO_PADDING:
        _need(pad.get(k) == 0, f"padding.{k} = {pad.get(k)}: no template pads it")
    from host_data import hw_channels, hw_layer, lin_nbo, lin_npos, lin_rows
    FLOW = g.get("control") == "flow"
    Mh = hw_channels(wl["M"], g["cols"])
    _need(pad.get("output_channels", 0) == Mh - wl["M"],
          f"padding.output_channels = {pad.get('output_channels', 0)}: {wl['M']} channels on {g['cols']} columns run as "
          f"{Mh} (host_data.hw_channels)")
    Ph, Qh = hw_layer(wl["P"], wl["Q"])
    lin = pad.get("linear")
    if lin:     # linear positions (gen_afeed --linear, gen_drain --partial, host_data --linear)
        npos = lin_npos(wl["P"], wl["Q"], g["W"])
        want = {"positions": npos, "input_rows": lin_rows(wl["Q"], npos) + wl["R"] - 1,
                "output_beats_per_group": lin_nbo(npos),
                "rule": "P*Q rounded up to even, then to whole W blocks (host_data.lin_npos)"}
        _need(lin == want, f"padding.linear = {lin}: the templates' linear layout of the {wl['P']} x "
                           f"{wl['Q']} grid at W {g['W']} is {want}")
        for k, v in (("P", 0), ("Q", 0), ("output_positions", npos - wl["P"] * wl["Q"])):
            _need(pad.get(k) == v, f"padding.{k} = {pad.get(k)}: linear positions pad no grid, {v}")
        _need((a["P"], a["Q"], a.get("linear_positions")) == (wl["P"], wl["Q"], npos),
              f"afeed P x Q = {a['P']} x {a['Q']}, linear_positions {a.get('linear_positions')}: the "
              f"linear afeed streams {npos} positions of the {wl['P']} x {wl['Q']} grid")
        _need(d.get("partial") is True, "drain: linear positions need the partial last output beat (--partial)")
    else:
        for k, v in (("P", Ph - wl["P"]), ("Q", Qh - wl["Q"]), ("output_positions", Ph * Qh - wl["P"] * wl["Q"])):
            _need(pad.get(k) == v, f"padding.{k} = {pad.get(k)}: the templates pad the {wl['P']} x "
                                   f"{wl['Q']} grid to {Ph} x {Qh} (host_data.hw_layer), i.e. {v}")
        _need((a["P"], a["Q"]) == (Ph, Qh),
              f"afeed P x Q = {a['P']} x {a['Q']}: the padded grid of the {wl['P']} x {wl['Q']} layer "
              f"is {Ph} x {Qh} (host_data.hw_layer)")
        _need("linear_positions" not in a and not d.get("partial"),
              "afeed linear_positions / drain partial without padding.linear: one layout")
    _need(pad["afeed_stream_tail_positions"] == a["tail_positions"],
          f"padding.afeed_stream_tail_positions = {pad['afeed_stream_tail_positions']}, "
          f"the afeed's tail_positions {a['tail_positions']}")
    if FLOW:    # the stream's word counts are rowsplit/flow.py's, the same in every module
        n_, G_ = g["n_pos"], af["count"]
        for what, v, want in (("afeed lead_words", a.get("lead_words"), n_ // 2),
                              ("afeed pairs_per_iteration", a.get("pairs_per_iteration"), 2),
                              ("afeed buffer_copies", a.get("buffer_copies"), 2),
                              ("afeed tail_positions", a["tail_positions"], 2 * flow.tail_words(n_, G_, g["n_pass"])),
                              ("wpace tail_words", mods["wpace"]["params"]["tail_words"], flow.tail_words(n_, G_, g["n_pass"])),
                              ("wpace words_per_pass", mods["wpace"]["params"]["words_per_pass"], n_ // 2),
                              ("wpace cols", mods["wpace"]["params"]["cols"], g["cols"]),
                              ("wpace n_pass", mods["wpace"]["params"]["n_pass"], g["n_pass"]),
                              ("wpace count", mods["wpace"]["count"], G_),
                              ("grp leading_words", g["leading_words"], flow.lead(n_)),
                              ("grp flush_pairs", g["flush_pairs"], flow.flush(n_, G_, g["n_pass"])),
                              ("drain skip_beats", d["skip_beats"], flow.lead(n_)),
                              ("drain flush_words", d["flush_words"], flow.words_after(n_, G_)),
                              ("grp W", g["W"], 2)):
            _need(v == want, f"{what} = {v}: the flow stream of {n_} positions and {G_} groups has {want} (flow.py)")
        _need(lin and d["stream_last"] and d.get("body") == "flow",
              "grp control flow: linear positions, a flow drain, stream_last")
    _need(pad["grp_leading_zero_blocks"] == g["leading_zero_blocks"] == (0 if FLOW else 1)
          and (FLOW or d["skip_beats"] == g["output_beats_per_block"]),
          f"grp leading zero blocks {g['leading_zero_blocks']} / drain skip {d['skip_beats']}: "
          f"the grp template emits exactly one leading zero block ({g['output_beats_per_block']} "
          f"beat(s) on its links) and the drain skips it")
    _need(g["positions_per_iteration"] == 2 and a["pack"] == 2,
          f"grp positions_per_iteration {g['positions_per_iteration']}, afeed pack {a['pack']}: "
          f"the grp template reads two positions per 1024-bit word (--u2)")
    # the grp->drain link: one 32W-bit beat a block, or 32W/L words of L bits (gen_grp --link);
    # both ends must agree, a word holds whole floats, and the drain reads a word as one beat of
    # L/32 positions (gen_drain at --w L/32: its docstring)
    ob, ib, cb = g["output_beat_bits"], d["input_beat_bits"], 32 * g["W"]
    _need(ob == ib, f"grp output_beat_bits {ob} but drain input_beat_bits {ib}: one link width")
    _need(ob % 32 == 0 and 0 < ob <= cb and cb % ob == 0,
          f"grp output_beat_bits {ob}: 32 x W = {cb}, or a multiple of 32 dividing it (--link)")
    _need(g["output_beats_per_block"] == d["input_beats_per_block"] == cb // ob,
          f"grp output_beats_per_block {g['output_beats_per_block']}, drain input_beats_per_block "
          f"{d['input_beats_per_block']}: a {cb}-bit block in {ob}-bit words is {cb // ob}")
    link = 0 if ob == cb else ob
    _need(32 * d["W"] == ib, f"drain W {d['W']}: it reads {ib}-bit beats, i.e. {ib // 32} positions a beat")
    _need(not (link and d["stream_last"]), f"drain stream_last with {ib}-bit beats: it needs 16 positions a "
                                           "beat (one output beat per input beat)")
    _need(g["lanes"] == 16 == spec["array"]["lanes"],
          f"lanes {g['lanes']}: the grp template has 16 lanes (one 512-bit fp32 word)")

    # ---- the afeed variants: one module file each, generated from its first instance's pairs
    insts = sorted(af["instances"], key=lambda i: i["group"])
    _need([i["group"] for i in insts] == list(range(len(insts))),
          f"afeed groups {[i['group'] for i in insts]}: one afeed per group 0..G-1")
    from host_data import slots
    afeeds = {}
    for v in af["variants"]:
        users = [i for i in insts if i["module"] == v["module"]]
        _need(users, f"afeed variant {v['module']!r} has no instance")
        for u in users:
            sl = {c: k for k, c in enumerate(slots(u["pairs"]))}
            loc = [[sl[c], r, s] for c, r, s in u["pairs"]]
            _need(loc == v["local_pairs"],
                  f"{u['name']}: its pairs give the local table {loc[:3]}..., variant "
                  f"{v['module']!r} says {v['local_pairs'][:3]}...")
        args = ["--P", a["P"], "--Q", a["Q"], "--R", a["R"], "--S", a["S"], "--nmb", a["n_mb"],
                "--k", a["K"], "--pack", a["pack"], "--tail", a["tail_positions"]] \
            + (["--linear", a["linear_positions"]] if lin else [])
        if FLOW:
            args += ["--flow"]
        if a["masters"] != 2:                    # 2 is gen_afeed's default (argv as stage2.plan)
            args += ["--masters", a["masters"]]
        if a["line"] > 1:
            args += ["--line", a["line"]]
        afeeds[v["module"]] = args + ["--pairs", json.dumps(users[0]["pairs"], separators=(",", ":"))]
    _need({i["module"] for i in insts} <= set(afeeds),
          f"afeed instances use modules {sorted({i['module'] for i in insts})}, variants {sorted(afeeds)}")

    # ---- every other generator's arguments, field for field
    grp = ["--cg", g["cols"], "--npos", g["n_pos"], "--npass", g["n_pass"], "--wpack", g["W"],
           "--vread", "--u2"]
    if g["multipliers"] != g["cols"] * g["lanes"]:
        grp += ["--nmul", g["multipliers"]]
    if link:
        grp += ["--link", link]
    ctrl = g.get("control", "nested")
    _need(ctrl in GRP_CTRLS, f"grp control {ctrl!r}: the grp template builds {GRP_CTRLS} (gen_grp --ctrl)")
    if ctrl != "nested":
        grp += ["--ctrl", ctrl]
    if FLOW:
        grp += ["--flush", g["flush_pairs"]]
    # the post-HLS register-pair merge (coalesce_regs.py via post_hls.sh, grp1 2026-12-20): proven on the nd grp
    coal = g.get("coalesce", False)
    _need(coal in (False, True), f"grp coalesce {coal!r}: true or false (coalesce_regs.py after HLS)")
    _need(not coal or ctrl in ("nd", "flow"), f"grp coalesce with control {ctrl!r}: coalesce_regs.py is proven on the nd grp")
    # the post-HLS beat-write fusion (fuse_write.py via post_hls.sh, grp1 2026-12-20): the nd grp, one beat a block
    fw = g.get("fuse_write", False)
    _need(fw in (False, True), f"grp fuse_write {fw!r}: true or false (fuse_write.py after HLS)")
    _need(not fw or (ctrl == "nd" and red == "drain" and not link),
          f"grp fuse_write with control {ctrl!r}, reduce {red!r}, link {link}: fuse_write.py is proven on the nd "
          f"grp with one beat a block and no chain")
    # the post-HLS zero-leg -> synchronous reset rewrite (zero_reset.py via post_hls.sh, grp1 2026-12-20)
    zr = g.get("zero_reset", False)
    _need(zr in (False, True), f"grp zero_reset {zr!r}: true or false (zero_reset.py after HLS)")
    _need(not zr or ctrl in ("nd", "flow"), f"grp zero_reset with control {ctrl!r}: zero_reset.py is measured on the nd grp")
    # the hold legs of a flow grp's weight registers as enables (hold_enable.py), and its drain's and afeeds' zero legs: with zero_reset
    _need(g.get("hold_enable", False) == d.get("zero_reset", False) == a.get("zero_reset", False) == (FLOW and zr),
          f"grp hold_enable {g.get('hold_enable')}, drain zero_reset {d.get('zero_reset')}, afeed zero_reset "
          f"{a.get('zero_reset')}: all exactly when the flow grp has zero_reset")
    # adders spliced as the LUT-only core (add_mix.py): whole numbers a column of the vendor grp
    la = g.get("lut_adders", 0)
    _need(isinstance(la, int) and la % g["cols"] == 0 and 0 <= la <= 15 * g["cols"] and not (la and pe["kind"] != "vendor"),
          f"grp lut_adders {la!r}: a multiple of the {g['cols']} columns, at most 15 each, pe vendor (add_mix.py)")
    grp_mods = {}                 # module file -> its instances' variant (reduce chain: grp and grpc)
    for i in gr["instances"]:
        grp_mods.setdefault(i.get("module", "grp"), []).append(i["group"])
    if CHAIN:   # group 0 is the plain grp, groups 1..G-1 the chained one; the spec's variants say so
        _need(ctrl == "nd", f"grp reduce chain with control {ctrl!r}: gen_grp --chain needs nd")
        _need(grp_mods == {"grp": [0], "grpc": list(range(1, gr["count"]))},
              f"grp instances by module {grp_mods}: reduce chain builds group 0 as 'grp' and groups "
              f"1..{gr['count'] - 1} as 'grpc' (gen_grp --chain)")
        _need([(v["module"], v["chain_input"]) for v in gr.get("variants", [])] == [("grp", False), ("grpc", True)],
              f"grp variants {gr.get('variants')}: reduce chain has 'grp' (no chain input) and 'grpc' (chain input)")
        _need(gr["variants"][0]["adders"] == g["adders"],
              f"grp variant 'grp' adders {gr['variants'][0]['adders']}, the grp's {g['adders']}")
        _need(gr["variants"][1]["adders"] == g["cols"] * CHAIN_ADDERS_PER_COL,
              f"grp variant 'grpc' adders {gr['variants'][1]['adders']}: gen_grp --chain needs "
              f"{CHAIN_ADDERS_PER_COL} a column ({g['cols'] * CHAIN_ADDERS_PER_COL})")
        _need(d["inputs"] == 1, f"drain inputs {d['inputs']}: with reduce chain only the last group reaches "
                                f"a drain (one input)")
    else:
        _need(set(grp_mods) == {"grp"} and "variants" not in gr,
              f"grp modules {sorted(grp_mods)}: one grp module without reduce chain")
    drain = (["--npos", d["n_pos"], "--nchunk", d["passes_per_group"], "--nmb", d["n_mb"],
              "--nin", d["inputs"], "--w", d["W"]]
             + (["--unswitch"] if d["unswitch"] else []) + (["--wideacc"] if d["wide_accumulator"] else [])
             + ["--accw", str(d["accumulator_word"])] + (["--partial"] if lin else [])
             + ["--adders", str(d["adders"]), "--skip", str(d["skip_beats"])]
             + (["--stream_last"] if d["stream_last"] else []))
    body = d.get("body", "shipped")
    _need(body in DRAIN_BODIES, f"drain body {body!r}: the template builds {DRAIN_BODIES} (gen_drain --body)")
    lean_keys = ("positions_per_iteration", "late_store", "slice")
    _need((body == "flow") == FLOW, f"drain body {body!r} with grp control {ctrl!r}: the flow grp and drain go together")
    if FLOW:
        _need(d["positions_per_iteration"] == 2 and not d["unswitch"] and not d["wide_accumulator"]
              and d["accumulator_word"] == 2 and d["accumulator_words"] == d["n_pos"] // 2 - 1,
              "drain body flow: 2 positions an iteration, a delay line of N/2 - 1 two-position words")
        drain = ["--npos", d["n_pos"], "--nchunk", d["passes_per_group"], "--nmb", d["n_mb"], "--nin", d["inputs"],
                 "--w", d["W"], "--partial", "--adders", str(d["adders"]), "--skip", str(d["skip_beats"]),
                 "--stream_last", "--body", "flow"]
    if body == "lean":
        pp, ls, sl = (d.get(k) for k in lean_keys)
        _need(isinstance(pp, int) and pp >= 1 and d["W"] % pp == 0 and 16 % pp == 0,
              f"drain positions_per_iteration {pp!r}: must divide the drain's beat ({d['W']}) and 16")
        _need(isinstance(ls, bool) and sl in DRAIN_SLICES,
              f"drain late_store {ls!r} / slice {sl!r}: a bool and one of {DRAIN_SLICES}")
        _need((pp, sl, ls) in LEAN_COMPOSED,
              f"drain lean form (positions_per_iteration, slice, late_store) = {(pp, sl, ls)}: never bit-exact "
              f"in a composed fixture (LEAN_COMPOSED: {LEAN_COMPOSED})")
        _need(not CHAIN and not link, "drain body lean: built for the drain's tree on 32W-bit beats only "
                                      "(reduce drain, link_bits 0)")
        drain += ["--body", "lean", "--pp", str(pp), "--slice", sl] + (["--late_store"] if ls else [])
    elif not FLOW:
        _need(not any(k in d for k in lean_keys), f"drain {[k for k in lean_keys if k in d]}: only with body lean")
    # gen_small emits wfeed, merge and writer from one command line: its --cols is the
    # columns of BOTH the wfeed's per-group beats and the merge's inputs, its --nmb/--npos
    # the merge's beats; the spec must give one value for each.
    w_, m_ = wf["params"], mg["params"]
    feeders = wfeed_groups(spec, wf, gr, af["count"], a["masters"])
    _need(m_["inputs"] == g["cols"] == dr["count"],
          f"merge inputs {m_['inputs']}, grp cols {g['cols']}, drains {dr['count']}: gen_small "
          f"emits one merge input per column")
    _need(w_["beats_per_pass"] == w_["outputs"] * g["cols"],
          f"wfeed beats_per_pass {w_['beats_per_pass']} != outputs {w_['outputs']} x cols {g['cols']}")
    lc = w_.get("line_count", 4)
    _need(lc in WLINE_COUNTS and (lc == 4 or "line_count" in w_ and w_["wline"] > 1),
          f"wfeed line_count {lc!r}: the template builds {WLINE_COUNTS} (gen_small --wline-count), 1 only "
          f"with a line cache (wline > 1)")
    out_pos = 16 * d["output_beats_per_group"] if lin else d["n_pos"]   # the merge's slots a column
    small = ["--npass", w_["n_pass"], "--stages", w_["outputs"], "--cols", m_["inputs"],
             "--nmb", d["n_mb"], "--npos", out_pos, "--nout", wr["params"]["beats"],
             "--wline", w_["wline"]] + (["--feeders", wf["count"]] if wf["count"] > 1 else []) \
        + (["--wline-count", lc] if lc != 4 else []) \
        + (["--wpace", g["n_pos"], "--wpace-tail", mods["wpace"]["params"]["tail_words"]] if FLOW else [])
    gp = [i["pairs"] for i in insts]
    host = ["--M", wl["M"], "--C", wl["C"], "--P", wl["P"], "--Q", wl["Q"], "--R", wl["R"],
            "--S", wl["S"], "--cols", g["cols"],
            "--group-pairs", json.dumps(gp, separators=(",", ":")), "--masters", a["masters"]] \
        + (["--p_w", wf["count"]] if wf["count"] > 1 else []) + ["--seed", 1] \
        + (["--linear", a["linear_positions"]] if lin else []) + (["--reduce", "chain"] if CHAIN else []) + (["--flow"] if FLOW else [])
    F = b["flags"]
    bambu = {**{v: F for v in afeeds}, "wfeed": F, "merge": F, "writer": F,
             "grp": F + " " + b["grp_units"].format(nmul=g["multipliers"], nadd=g["adders"]),
             "drain": F + " " + b["drain_units"].format(adders=d["adders"]), **({"wpace": F} if FLOW else {})}
    if CHAIN:   # the chained grp: one more add a column a position, 17 adder units a column
        bambu["grpc"] = F + " " + b["grp_units"].format(nmul=g["multipliers"], nadd=gr["variants"][1]["adders"])

    # ---- the spec's summaries must be its modules' numbers (one value per quantity)
    sch, arr = spec["schedule"], spec["array"]
    for what, vals in (("n_pass", (sch["n_pass"], g["n_pass"], w_["n_pass"], d["n_mb"] * d["passes_per_group"])),
                       ("n_pos", (sch["n_pos"], g["n_pos"], d["n_pos"], a.get("linear_positions", a["P"] * a["Q"]))),
                       ("n_mb", (sch["n_mb"], d["n_mb"], a["n_mb"])),
                       ("groups", (arr["groups"], af["count"], gr["count"], d["inputs"] if not CHAIN else gr["count"],
                                   w_["outputs"] * wf["count"], sum(len(x) for x in feeders))),
                       ("cols", (arr["cols"], g["cols"], dr["count"])),
                       ("macs", (arr["macs"], af["count"] * g["cols"] * g["lanes"]))):
        _need(len(set(vals)) == 1, f"{what}: the spec gives {vals} (schedule/array, then the modules)")

    topo = topology(spec, mods)
    p_w = sum(1 for x in spec["axi"] if x["instance"] in {i["name"] for i in wf["instances"]})
    params = {"cols": g["cols"], "groups": af["count"], "group_pairs": gp, "block_W": g["W"],
              "line": a["line"], "wline": w_["wline"], "masters_per_afeed": a["masters"],
              "p_w": p_w, "stream_last": bool(d["stream_last"]), "pe": pe["kind"],
              "link_bits": link}
    if b["release"] != bambu_target.FLOW_RELEASE:     # as the target's choice() names it
        params["release"] = b["release"]
    for k, v, dflt in (("grp_ctrl", ctrl, "nested"), ("linear", bool(lin), False), ("wline_count", lc, 4),
                       ("reduce", red, "drain"), ("drain_body", body, "shipped"), ("grp_coalesce", coal, False),
                       ("grp_fuse_write", fw, False), ("grp_zero_reset", zr, False),
                       ("grp_lut_adders", la // g["cols"], 0)):
        if v != dflt:                                 # as choice() names them: only when not the default
            params[k] = v
    sch = spec["schedule"]
    tables = [v["module"] for v in af["variants"]]
    mhz = spec["clock"]["kernel_mhz"]
    _need(isinstance(mhz, (int, float)) and mhz > 0 and float(mhz) == int(mhz) and int(mhz) % 5 == 0,
          f"clock.kernel_mhz = {mhz!r}: the deploy sets the kernel clock on XRT's 5 MHz grid "
          f"(patch_clock.sh); another value would run at a clock nobody chose")
    check_mapping(spec, params, g, d)
    return {
        "params": params,
        "derived": {"n_pos": sch["n_pos"], "n_mb": sch["n_mb"], "pairs_per_group": sch["pairs_per_group"],
                    "n_pass": sch["n_pass"], "bundles": len(spec["axi"]),
                    **({"out_pos": out_pos} if lin else {}), "P_hw": Ph, "Q_hw": Qh,
                    "groups": af["count"],
                    "cols": g["cols"], "block": g["W"], "masters_per_afeed": a["masters"],
                    "weight_feeders": wf["count"],
                    "loader_line": a["line"], "weight_line": w_["wline"], "nout_beats": wr["params"]["beats"],
                    "afeed_variants": len(tables),
                    "afeed_variant_of_group": [tables.index(i["module"]) for i in insts],
                    "afeed_chunks_of_group": [i["chunks"] for i in insts],
                    "grp_multipliers": g["multipliers"], "drain_adders": d["adders"],
                    "drain_stream_last": bool(d["stream_last"]), "pe": pe["kind"],
                    "grp_drain_link_bits": ob, "kernel_mhz": spec["clock"]["kernel_mhz"]},
        "generators": {**afeeds, "grp": grp, **({"grpc": grp + ["--chain"]} if CHAIN else {}),
                       "drain": drain, "small": small, "host": host},
        "modules": sorted(bambu, key=lambda n: (not n.startswith("afeed"), n)),
        "bambu": bambu,
        "bambu_release": b["release"],
        "bambu_settings": bambu_target.settings(b["release"]),
        "splice": splice,
        "topology": topo,
        # module -> post-HLS passes (post_hls.sh); absent when none, so every other record is unchanged
        **({"post_hls": {**({m: ["zero_reset"] for m in ["drain", *afeeds]} if FLOW and zr else {}),
                         **{m: (["coalesce_regs"] if coal else []) + (["fuse_write"] if fw else [])
                            + (["zero_reset"] if zr else []) + (["hold_enable"] if FLOW and zr else [])
                            for m in sorted(grp_mods)}}} if (coal or fw or zr) else {}),
        # adders of a module spliced as the LUT-only core (add_mix.py, mk_deploy.sh); absent when none
        **({"lut_adders": {"grp": la}} if la else {}),
    }


def wfeed_groups(spec: dict, wf: dict, gr: dict, G: int, masters: int) -> list:
    """The row groups each weight feeder feeds, read from the spec's FIFO links, checked to be
    the layout the template and host_data.py build: p_w feeders (modules[wfeed].count, every one
    the same module, G/p_w outputs), feeder f (in modules[wfeed].instances order) feeding groups
    f*Gf + k from its port o{k}, holding them in host buffer dram_{masters*G + f} on AXI bundle
    masters*G + f. An instance's optional `groups` list must say the same. -> [[g, ...] per feeder]."""
    n, gf = wf["count"], wf["params"]["outputs"]
    _need(n >= 1 and n * gf == G, f"modules[wfeed]: {n} feeders x {gf} outputs, the array has {G} groups")
    src = {x["from"]: x["to"] for x in spec["fifos"]}
    gname = {i["group"]: i["name"] for i in gr["instances"]}
    # grp control flow: group g's weights reach grp g through its pacer wpace g
    pname = {i["group"]: i["name"] for m in spec["modules"] if m["kind"] == "wpace" for i in m["instances"]}
    for g, n_ in pname.items():
        _need(src.get(f"{n_}.o") == f"{gname.get(g)}.w", f"{n_}: its output reaches {src.get(f'{n_}.o')}, group {g}'s grp "
                                                         f"is {gname.get(g)}")
    out = []
    for f, i in enumerate(wf["instances"]):
        got = [src.get(f"{i['name']}.o{k}") for k in range(gf)]
        want = [f"{pname.get(f * gf + k, gname.get(f * gf + k))}.w" for k in range(gf)]
        _need(got == want, f"{i['name']}: its outputs reach {got}; the template's feeder {f} of {n} "
                           f"feeds {want} (host_data lays its buffer out for groups f*{gf} + k)")
        grp = [f * gf + k for k in range(gf)]
        _need(i.get("groups", grp) == grp, f"{i['name']}: groups {i.get('groups')}, its links feed {grp}")
        bun = sorted(x["bundle"] for x in spec["axi"] if x["instance"] == i["name"])
        _need(bun == [masters * G + f],
              f"{i['name']}: AXI bundles {bun}; feeder {f} reads host buffer dram_{masters * G + f} "
              f"on bundle {masters * G + f} (host_data.py)")
        out.append(grp)
    return out


# ----------------------------------------------------------------------------- the whole file
LEVELS = ("DRAM", "ABuf", "Acc", "SACols", "SARows", "InRegister", "WRegister", "OutRegister", "Compute")
LEVEL_DIMS = {"DRAM": ("M",), "ABuf": ("C", "R", "S"), "Acc": ("P", "Q"), "SACols": ("M",),
              "SARows": ("C", "R", "S")}       # every other level: no loop (factors of 1)


def check_mapping(spec: dict, params: dict, g: dict, d: dict):
    """FactorFlow's mapping (mapping.levels) against what the modules build: the levels are the
    template's, each loop is one the template has, in its order, and the factors ARE the build --
    SACols M = the columns (drains), DRAM M = the output-channel groups, Acc P x Q = the layer's
    grid, and SARows (C/16, R, S) x ABuf (C, R, S) give, by index_map's rule, exactly the (chunk,
    r, s) pairs every afeed was generated with. Raises Refused naming the level."""
    wl = spec["workload"]
    lv = spec["mapping"]["levels"]
    _need([x["name"] for x in lv] == list(LEVELS),
          f"mapping.levels {[x['name'] for x in lv]}: the template's levels are {list(LEVELS)}")
    F = {}
    for x in lv:
        dims = LEVEL_DIMS.get(x["name"], ())
        fx = {k: int(v) for k, v in x["factors"].items()}
        _need(set(fx) <= set(dims) and all(v >= 1 for v in fx.values()),
              f"mapping.levels {x['name']} factors {x['factors']}: the template iterates only {list(dims)} there")
        _need(list(x["order"]) == [k for k in dims if fx.get(k, 1) > 1],
              f"mapping.levels {x['name']} order {x['order']}: the template's loop order is "
              f"{[k for k in dims if fx.get(k, 1) > 1]} (outermost first, factors of 1 omitted)")
        F[x["name"]] = fx
    f = lambda n, k: F[n].get(k, 1)
    cols, n_mb = f("SACols", "M"), f("DRAM", "M")
    _need(cols == g["cols"], f"mapping.levels SACols M:{cols}, the modules build {g['cols']} columns")
    _need(n_mb == d["n_mb"], f"mapping.levels DRAM M:{n_mb}, the drains run {d['n_mb']} output-channel groups")
    _need((f("Acc", "P"), f("Acc", "Q")) == (wl["P"], wl["Q"]),
          f"mapping.levels Acc P:{f('Acc', 'P')}, Q:{f('Acc', 'Q')}: the layer is {wl['P']} x {wl['Q']}")
    c16, rg, sg = f("SARows", "C"), f("SARows", "R"), f("SARows", "S")
    ct, rt, st = f("ABuf", "C"), f("ABuf", "R"), f("ABuf", "S")
    _need(c16 % 16 == 0, f"mapping.levels SARows C:{c16}: a row group is 16 lanes")
    cg = c16 // 16
    from host_data import hw_channels
    for k, a, b in (("M", cols * n_mb, hw_channels(wl["M"], cols)), ("C", c16 * ct, wl["C"]), ("R", rg * rt, wl["R"]),
                    ("S", sg * st, wl["S"])):
        _need(a == b, f"mapping.levels: the factors of {k} multiply to {a}, the layer has {b}")
    pairs = [[[t_c * cg + ci, t_r * rg + ri, t_s * sg + si]
              for t_c in range(ct) for t_r in range(rt) for t_s in range(st)]
             for ci in range(cg) for ri in range(rg) for si in range(sg)]
    _need(pairs == params["group_pairs"],
          f"mapping.levels SARows C:{c16}, R:{rg}, S:{sg} x ABuf C:{ct}, R:{rt}, S:{st} give the "
          f"group pairs {pairs[0][:2]}..., the afeeds are built with {params['group_pairs'][0][:2]}...")


def _target():
    """FactorFlow's description of this family (src/design_flow/targets/rowsplit.py): the
    ff-arch/1 writer, which check_spec runs on the point the plan builds."""
    import sys
    src = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    if src not in sys.path:
        sys.path.insert(0, src)
    from design_flow.targets import rowsplit
    return rowsplit


def _diff(a, b, path):
    if isinstance(a, dict) and isinstance(b, dict):
        for k in list(a) + [k for k in b if k not in a]:
            if k not in b:
                return f"{path}.{k}: ff-arch/1 has no such field for this build"
            if k not in a:
                return f"{path}.{k}: missing (the build's is {json.dumps(b[k])[:120]})"
            r = _diff(a[k], b[k], f"{path}.{k}")
            if r:
                return r
        return None
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            return f"{path}: {len(a)} entries, the build has {len(b)}"
        for i, (x, y) in enumerate(zip(a, b)):
            r = _diff(x, y, f"{path}[{i}]")
            if r:
                return r
        return None
    if a != b or isinstance(a, bool) != isinstance(b, bool):
        return f"{path} = {json.dumps(a)[:120]}: the build makes it {json.dumps(b)[:120]}"
    return None


# the field of the file each point parameter is BUILT from (translate.plan)
POINT_SOURCE = {"precision": "precision", "groups": "modules[afeed].count",
                "cols": "modules[grp].params.cols", "block_W": "modules[grp].params.W",
                "line": "modules[afeed].params.line", "wline": "modules[wfeed].params.wline",
                "masters_per_afeed": "modules[afeed].params.masters",
                "p_w": "the wfeed instances' axi[] masters",
                "stream_last": "modules[drain].params.stream_last", "pe": "pe.kind",
                "link_bits": "modules[grp].params.output_beat_bits",
                "grp_ctrl": "modules[grp].params.control",
                "linear": "padding.linear",
                "wline_count": "modules[wfeed].params.line_count",
                "reduce": "modules[grp].params.reduce",
                "drain_body": "modules[drain].params.body",
                "grp_lut_adders": "modules[grp].params.lut_adders",
                "clock_mhz": "clock.kernel_mhz",
                "release": "clock.bambu.release"}


def check_spec(spec: dict, params: dict):
    """EVERY field of the file against the build: the point the plan builds (its params, the
    clock, the precision) is legal for the layer, its groups' pairs are the mapping's split, and
    the ff-arch/1 writer, run on that point, reproduces the file field for field. A field that
    does not drive the build is therefore checked against it: an edit either changes what is
    built or is refused, naming the field (tests/stage2/rowsplit: the single-field-edit test)."""
    T = _target()
    wl = spec["workload"]
    p = {"precision": spec["precision"], "groups": params["groups"], "cols": params["cols"],
         "block_W": params["block_W"], "line": params["line"], "wline": params["wline"],
         "masters_per_afeed": params["masters_per_afeed"], "p_w": params["p_w"],
         "stream_last": params["stream_last"], "pe": params["pe"],
         "clock_mhz": spec["clock"]["kernel_mhz"], "release": spec["clock"]["bambu"]["release"],
         "link_bits": params["link_bits"]}
    for k, dflt in (("grp_ctrl", "nested"), ("linear", False), ("wline_count", 4), ("reduce", "drain"),
                    ("drain_body", "shipped"), ("grp_coalesce", False), ("grp_fuse_write", False),
                    ("grp_zero_reset", False), ("grp_lut_adders", 0)):
        if params.get(k, dflt) != dflt:               # the target's point.params omit a default
            p[k] = params[k]
    # the point first, so an edit of a field the plan reads (e.g. clock.kernel_mhz) is refused
    # by THAT field's name, not by the first derived number it moves (predicted.cycles)
    for k, v in spec["point"]["params"].items():
        _need(k in p and p[k] == v and isinstance(v, bool) == isinstance(p[k], bool),
              f"{POINT_SOURCE.get(k, 'point.params.' + k)} builds {k} = {json.dumps(p.get(k))}, "
              f"but FactorFlow's point {spec['point'].get('key')} has {k} = {json.dumps(v)} "
              f"(point.params.{k})")
    why = T.legal(p, wl)
    _need(why is None, f"the point the modules describe ({T.key(p)}) is not one the generators "
                       f"build: {why}")
    _need(T.group_pairs(wl, p["groups"]) == params["group_pairs"],
          f"the afeeds' pairs are not the target's split of {p['groups']} groups")
    want = json.loads(json.dumps(T.build_spec(p, wl, T.board(spec["board"]["name"]))))
    r = _diff(spec, want, "ff_arch")
    _need(r is None, f"{r} (the file must be the ff-arch/1 description of what it builds)")


def topology(spec, mods) -> dict:
    """Instances, links and bundles in stage 2's topology form, from modules[].instances,
    fifos[] and axi[]. The instance ORDER is the spec's `topology.instances` (it fixes the
    wrapper's AXI numbering; check_built verifies that numbering is axi[]'s)."""
    dirs = {}
    for k, m in mods.items():
        for i in m["instances"]:
            _need(i["name"] not in dirs, f"instance name {i['name']!r} used twice")
            dirs[i["name"]] = TEMPLATES[k]["dir"](i)
    order = [n for n, _ in (spec.get("topology") or {}).get("instances", [])]
    if not order:                 # no stated order: AXI owners by bundle, then modules[] order
        own = [x["instance"] for x in sorted(spec["axi"], key=lambda x: x["bundle"])]
        order = list(dict.fromkeys(own)) + [n for n in dirs if n not in own]
    _need(sorted(order) == sorted(dirs),
          f"topology.instances {sorted(set(order) ^ set(dirs))} disagree with modules[].instances")
    st = (spec.get("topology") or {}).get("instances")
    if st:
        bad = [(n, dd, dirs[n]) for n, dd in st if dd != dirs[n]]
        _need(not bad, f"topology puts {bad[:2]} (instance, dir, template dir)")
    links, depth = [], []
    for f in spec["fifos"]:
        for end in (f["from"], f["to"]):
            _need(end.split(".", 1)[0] in dirs, f"fifo {f['from']} -> {f['to']}: no instance {end.split('.', 1)[0]!r}")
        _need(isinstance(f["depth"], int) and f["depth"] >= 2, f"fifo {f['from']} -> {f['to']}: depth {f['depth']!r}")
        links.append([f["from"], f["to"]])
        depth.append(f["depth"])
    stl = (spec.get("topology") or {}).get("links")
    _need(stl is None or stl == links, "topology.links disagree with fifos[]")
    bundles = []
    what = {b["bundle"]: b.get("what", "") for b in (spec.get("topology") or {}).get("bundles", [])}
    for k, x in enumerate(sorted(spec["axi"], key=lambda x: x["bundle"])):
        _need(x["bundle"] == k, f"axi bundles are numbered {sorted(y['bundle'] for y in spec['axi'])}: 0..n-1")
        _need(x["buffer"] == f"dram_{k}", f"axi bundle {k} uses host buffer {x['buffer']!r}: the wrapper names it dram_{k}")
        _need(x["direction"] in ("read", "write"), f"axi bundle {k}: direction {x['direction']!r}")
        bundles.append({"bundle": k, "instance": x["instance"],
                        "role": "input" if x["direction"] == "read" else "output",
                        "what": what.get(k) or next((h["layout"] for h in spec["host_buffers"]
                                                     if h["name"] == x["buffer"]), "")[:80]})
    outs = [x["bundle"] for x in spec["axi"] if x["direction"] == "write"]
    _need(len(outs) == 1, f"write bundles {outs}: the writer template is the one output")
    stb = (spec.get("topology") or {}).get("bundles")
    _need(stb is None or [(b["bundle"], b["instance"], b["role"]) for b in stb]
          == [(b["bundle"], b["instance"], b["role"]) for b in bundles],
          "topology.bundles disagree with axi[]")
    t = {"instances": [[n, dirs[n]] for n in order], "links": links, "bundles": bundles,
         "output_bundle": outs[0], "fifo_depth": depth[0] if depth else 32}
    if len(set(depth)) > 1:       # per-link depths: assemble_rowsplit.sh passes each one
        t["link_depth"] = depth
    return t


# ----------------------------------------------------------------------------- the C, read back
_TYPEDEF = re.compile(r"typedef\s+unsigned\s+_BitInt\((\d+)\)\s+(\w+)\s*;")
_IFACE = re.compile(r"#pragma HLS interface port = (\w+) mode = (\w+)(?: offset = \w+ bundle = (\w+))?")
_CACHE = re.compile(r"#pragma HLS cache bundle = (\w+) (.*)")
_DEFINE = re.compile(r"^#define (\w+) (.+)$", re.M)
_FOR = re.compile(r"for \(int (\w+) = 0; \1 < ([^;]+); \1(?:\+\+| \+= (\w+))\)")
_TOP = re.compile(r"void top_level\(([^)]*)\)\s*\{")


def cache_fields(text: str) -> dict:
    """'line_count=4 line_size = 4 ...' -> {'line_count': '4', 'line_size': '4', ...}."""
    return dict(re.findall(r"(\w+)\s*=\s*(\w+)", text or ""))


def _eval(expr: str, defs: dict, var: str = None) -> tuple:
    """A C loop bound -> (bound, extra): `NB + (ps == NPASS - 1)` gives (NB, 1)."""
    e = expr
    for _ in range(8):
        e2 = re.sub(r"\b([A-Z_][A-Z0-9_]*)\b", lambda m: f"({defs[m.group(1)]})" if m.group(1) in defs else m.group(1), e)
        if e2 == e:
            break
        e = e2
    cmp_ = re.search(r"\(\s*[a-z_]\w* == [^()]*(?:\([^()]*\)[^()]*)*\)", e)
    vals = []
    for sub in ((0, 1) if cmp_ else (0,)):
        x = e if not cmp_ else e[:cmp_.start()] + str(sub) + e[cmp_.end():]
        _need(re.fullmatch(r"[\d\s()+\-*/]+", x), f"loop bound {expr!r} is not a constant expression")
        vals.append(eval(x.replace("/", "//"), {"__builtins__": {}}))   # noqa: S307 (digits only)
    return vals[0], (vals[1] - vals[0] if cmp_ else 0)


def read_c(path: str) -> dict:
    """A generated module's C -> its ports (name -> (mode, width, bundle)), cache pragmas,
    #defines and loops [(var, bound, step, extra)] in text order."""
    t = open(path).read()
    widths = {n: int(w) for w, n in _TYPEDEF.findall(t)}
    defs = {n: v.split("/*")[0].strip() for n, v in _DEFINE.findall(t)}
    m = _TOP.search(t)
    _need(m, f"{path}: no top_level definition")
    params = []
    for p in m.group(1).split(","):
        toks = [x for x in p.replace("*", " * ").split() if x != "restrict"]
        params.append((toks[-1], widths.get(toks[-3]) if len(toks) >= 3 else None))
    mode = {n: (md, bd) for n, md, bd in _IFACE.findall(t)}
    ports = [(n, mode.get(n, (None, None))[0], w, mode.get(n, (None, None))[1]) for n, w in params]
    loops = []
    for f in _FOR.finditer(t[m.end():]):
        bound, extra = _eval(f.group(2), defs)
        loops.append((f.group(1), bound, int(_eval(f.group(3), defs)[0]) if f.group(3) else 1, extra))
    return {"ports": ports, "cache": {bd: cache_fields(c) for bd, c in _CACHE.findall(t)},
            "defs": defs, "loops": loops, "text": t[m.end():]}


# Each template's C, as the spec's loop nests: the shape is the template's, the numbers the C's.
def _nest_afeed(c, prm):
    L = list(c["loops"])
    if prm.get("lead_words"):       # gen_afeed --flow: the load, then one loop: dummy pass, stream, tail
        t = c["text"]
        u, nc = prm["pairs_per_iteration"], re.search(r"w = n >= (\d+); n = w", t)
        _need([x[0] for x in L] == ["k", "t"] and nc and "buf2[" in t, f"afeed C loops {L}: not the flow template's shape")
        _need((L[1][1] * u, int(nc.group(1)) + 2 * u, int(c["defs"]["NPG"]), int(_eval(c["defs"]["NRAW"], c["defs"])[0]))
              == (prm["stream_words"], prm["linear_positions"], len(prm["local_pairs"]), prm["buffer_words"]),
              f"afeed C: {L[1][1]} x {u} words, {nc.group(1)} + {2 * u} positions a pass, {c['defs']['NPG']} pairs, "
              f"{c['defs']['NRAW']} buffer words: the spec's afeed params say otherwise")
        return {"load": [L[0]], "stream": [L[1]]}
    _need(len(L) >= 3 and L[0][0] == "k" and L[1][0] == "mb", f"afeed C loops {L}: not the template's shape")
    taps = []
    rest = L[2:]
    while rest and rest[0][0] in ("ch", "rk", "s", "j"):
        taps.append(rest.pop(0))
    if "linear_positions" in prm:   # linear: segments (sg), positions of a segment (q), a peeled remainder
        _need([x[0] for x in rest] in (["sg", "q"], ["sg"], []), f"afeed C loops {L}: not the linear template's shape")
    else:
        _need(len(rest) == 2 and [x[0] for x in rest] == ["p", "q"], f"afeed C loops {L}: not the template's shape")
    regular = [x[0] for x in taps] != ["j"]
    _need(regular == prm["regular"],
          f"afeed variant regular={prm['regular']} but the C has the {'(slot, r, s)' if regular else 'table'} form")
    _need(int(_eval(c["defs"]["NRAW"], c["defs"])[0]) == prm["buffer_words"],
          f"afeed buffer {c['defs']['NRAW']} words in the C, the spec says {prm['buffer_words']}")
    j = ("j", math.prod(x[1] for x in taps), 1, 0)
    return {"load": [L[0]], "stream": [L[1], j] + rest}


_ND_PAIRS = re.compile(r"lq = k == (\(NB \+ \(ps == NPASS - 1\)\) \* \d+) - 1;")
_ND_BLOCK = re.compile(r"jj = \(jj == (\d+)\) \? 0 : jj \+ 1;")
_ND_PASS = re.compile(r"if \(ps == (\w+)\) break;")


_FLOW_PASS = re.compile(r"lq = k == (\d+), wz = gp == tot;")
_FLOW_TOT = re.compile(r"unsigned tot = (\d+);")


def _nest_grp(c, prm):
    L = c["loops"]
    if prm.get("control") == "flow":   # gen_grp --ctrl flow: one endless loop, the last pair in tot
        m1, m2 = _FLOW_PASS.search(c["text"]), _FLOW_TOT.search(c["text"])
        _need(not L and m1 and m2, f"grp C: not the flow template's shape (loops {L})")
        return {"pairs": [("gp", int(m2.group(1)) + 1, 1, 0)], "pass_pairs": [("k", int(m1.group(1)) + 1, 1, 0)]}
    if prm.get("control") == "nd":  # gen_grp --ctrl nd: for (;;) loops, counters k (pairs), jj, ps
        t = c["text"]
        m1, m2, m3 = _ND_PAIRS.search(t), _ND_BLOCK.search(t), _ND_PASS.search(t)
        _need(not L and m1 and m2 and m3, f"grp C: not the nd template's shape (loops {L})")
        kb, kx = _eval(m1.group(1), c["defs"])
        return {"pass": [("ps", int(_eval(m3.group(1), c["defs"])[0]), 1, 0)],
                "pairs": [("k", kb, 1, kx)], "block_pairs": [("jj", int(m2.group(1)) + 1, 1, 0)]}
    _need([x[0] for x in L] == ["ps", "blk", "j"], f"grp C loops {L}: not the template's shape")
    return {"pass": L[:1], "blocks": L[1:]}


def _nest_drain(c, prm):
    if prm.get("body") == "flow":   # gen_drain --body flow: one loop, its counters in #defines and one bound
        dv = {k: int(_eval(c["defs"][k], c["defs"])[0]) for k in ("NMB", "NCHUNK", "NPOS", "NBO") if k in c["defs"]}
        m = re.search(r"lim = \(mb == NMB\) \? (\d+) : (\d+);", c["text"])
        s0 = re.search(r"lim = (\d+), ix = 1", c["text"])
        _need(len(dv) == 4 and m and s0 and not c["loops"], "drain C: not the flow template's shape")
        _need((int(s0.group(1)) + 1, int(m.group(1)) + 1, int(m.group(2)) + 1, dv["NBO"])
              == (prm["skip_beats"], prm["flush_words"], dv["NCHUNK"] * dv["NPOS"] // 2, prm["output_beats_per_group"]),
              f"drain C groups of {s0.group(1)}+1, {m.group(2)}+1, {m.group(1)}+1 entries: the spec has "
              f"{prm['skip_beats']} leading words and {prm['flush_words']} after")
        return {"main": [("mb", dv["NMB"], 1, 0), ("ps", dv["NCHUNK"], 1, 0), ("k", dv["NPOS"] // 2, 1, 0)]}
    if prm.get("body") == "lean":   # gen_drain --body lean: goto-structured, its nest is in its #defines
        dv = {k: int(_eval(c["defs"][k], c["defs"])[0]) for k in ("NMB", "NCHUNK", "NB", "NBO", "PP", "W")
              if k in c["defs"]}
        _need(set(dv) == {"NMB", "NCHUNK", "NB", "NBO", "PP", "W"},
              f"drain C #defines {sorted(c['defs'])}: not the lean template's")
        _need(dv["PP"] == prm["positions_per_iteration"] and dv["W"] == prm["W"],
              f"drain C PP {dv['PP']}, W {dv['W']}: the spec says {prm['positions_per_iteration']}, {prm['W']}")
        want_loops = [] if prm["stream_last"] else [("q", dv["NBO"], 1, 0)]
        _need(list(c["loops"]) == want_loops,
              f"drain C loops {c['loops']}: the lean template has {want_loops} (the dump{'' if want_loops else ': none, stream_last'})")
        return {"main": [("mb", dv["NMB"], 1, 0), ("ps", dv["NCHUNK"], 1, 0), ("k", dv["NB"], 1, 0)]}
    L = list(c["loops"])
    _need(len(L) >= 3 and [x[0] for x in L[:3]] == ["mb", "ps", "k"] and all(x[0] == "k" for x in L[3:]),
          f"drain C loops {L}: not the template's shape")
    mb, ps, k = L[0], L[1], L[2]
    others = L[3:]
    if prm["stream_last"]:          # the last pass writes as it computes
        if prm["passes_per_group"] != 2:      # peeled out of the ps loop
            ps = (ps[0], ps[1] + 1, ps[2], ps[3])
        # with 2 passes it is the else branch INSIDE the ps loop (gen_drain INNER_LAST: peeled,
        # Bambu fuses the two sibling k loops and interleaves the passes' FIFO pops)
        _need(others and others[-1][1] == k[1], f"drain C loops {L}: no last-pass loop")
    else:                           # the M-group's outputs are written after its passes
        _need(others and others[-1][1] == prm["output_beats_per_group"],
              f"drain C write loop {others[-1:]} != {prm['output_beats_per_group']} output beats")
        others = others[:-1]
    _need(all(x[1:] == k[1:] for x in others), f"drain C loops {L}: the unswitched k loops disagree")
    return {"main": [mb, ps, k]}


def _nest_one(name):
    return lambda c, prm: {name: list(c["loops"])}


NESTS = {"afeed": _nest_afeed, "grp": _nest_grp, "drain": _nest_drain,
         "wfeed": _nest_one("pass"), "wpace": _nest_one("main"), "merge": _nest_one("main"), "writer": _nest_one("main")}


def _spec_nest(nest):
    return [(x["var"], x["bound"], x.get("step", 1), x.get("extra_on_last_pass", 0)) for x in nest]


def check_built(spec: dict, out: str, topo: dict) -> list:
    """Read back the generated C of every module file and check it is the spec. -> notes."""
    mods = {m["kind"]: m for m in spec["modules"]}
    c_of = {}
    for n, d in topo["instances"]:
        f = os.path.join(out, d, "conv.c")
        _need(os.path.exists(f), f"{n}: the template wrote no {d}/conv.c")
        c_of.setdefault(d, read_c(f))
    inst_dir = dict(map(tuple, topo["instances"]))
    kind_of = {i["name"]: k for k, m in mods.items() for i in m["instances"]}
    notes = []
    # 1. loop nests, per module file (its first instance's module entry)
    seen = set()
    for n, d in topo["instances"]:
        if d in seen:
            continue
        seen.add(d)
        k, m = kind_of[n], mods[kind_of[n]]
        prm = dict(m["params"])
        if k == "afeed":
            prm.update(next(v for v in m["variants"] if "v_" + v["module"] == d))
        got = NESTS[k](c_of[d], prm)
        want = {nm: _spec_nest(v) for nm, v in m["loops"].items() if isinstance(v, list)}
        _need(got == want, f"{d}: the template's C has loop nests {got}, the spec says {want}")
    notes.append(f"loop nests of {len(seen)} module files equal the spec's")
    # 2. FIFO ports: each linked once, the spec's width on both ends
    used = {}
    for f in spec["fifos"]:
        for end in (f["from"], f["to"]):
            i, p = end.split(".", 1)
            port = {x[0]: x for x in c_of[inst_dir[i]]["ports"]}.get(p)
            _need(port and port[1] == "fifo", f"fifo {f['from']} -> {f['to']}: {i} ({inst_dir[i]}) has no fifo port {p!r}")
            _need(port[2] == f["width_bits"],
                  f"fifo {f['from']} -> {f['to']}: {end} is {port[2]} bits in the C, the spec says {f['width_bits']}")
            _need(end not in used, f"{end} is linked twice")
            used[end] = 1
    dangling = [f"{n}.{x[0]}" for n, d in topo["instances"] for x in c_of[d]["ports"]
                if x[1] == "fifo" and f"{n}.{x[0]}" not in used]
    _need(not dangling, f"fifo ports no link in the spec reaches: {dangling[:6]}")
    notes.append(f"{len(spec['fifos'])} FIFO links: every port linked once, widths from the C")
    # 3. AXI masters: the wrapper numbers them in instance order, then C parameter order
    built = [(n, x[0], x[3]) for n, d in topo["instances"] for x in c_of[d]["ports"] if x[1] == "m_axi"]
    want = [(x["instance"], x["port"], x["bundle_name"]) for x in sorted(spec["axi"], key=lambda x: x["bundle"])]
    _need(built == want, f"AXI masters in wrapper order {built[:4]}..., the spec numbers {want[:4]}...")
    for x in spec["axi"]:
        cache = c_of[inst_dir[x["instance"]]]["cache"].get(x["bundle_name"])
        _need(cache == (cache_fields(x["cache"]) if x["cache"] else None),
              f"AXI bundle {x['bundle']} ({x['instance']}.{x['port']}): the C caches it {cache}, "
              f"the spec {x['cache']!r}")
    notes.append(f"{len(built)} AXI masters: numbering, bundle names and cache pragmas equal the spec's")
    return notes


def check_host(spec: dict, out: str) -> str:
    """The host buffers host_data.py wrote: the spec's names and byte sizes, nothing else."""
    d = os.path.join(out, "input_data")
    have = {f[:-4]: os.path.getsize(os.path.join(d, f)) for f in os.listdir(d)
            if re.fullmatch(r"dram_\d+\.bin", f)}
    want = {h["name"]: h["bytes"] for h in spec["host_buffers"]}
    _need(have == want, f"host buffers {have} written, the spec says {want}")
    return f"{len(want)} host buffers: names and byte sizes equal the spec's"
