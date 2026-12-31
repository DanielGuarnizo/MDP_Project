"""FactorFlow's specification (ff_arch.json) -> what to generate: the C of every module, Bambu's command line for it,
the rewrites its Verilog gets, the links between the modules, and the layout of the layer's data.

Nothing is decided here. Every number is read from the specification, and each module kind has one template."""
import re

from steps import need

from generator import activation_feeder, compute_group, drain, output, weight_feeder

SCHEMA, FAMILY = "ff-arch/1", "row-split-pipe"
KINDS = ("afeed", "aload", "grp", "drain", "wfeed", "wpace", "merge", "writer")
# the rewrites of a module's Verilog (src/bambu), in the order they are applied: parameter -> pass, {} being its value
REWRITES = (("coalesce", "coalesce_registers"), ("fuse_write", "fuse_write"), ("zero_reset", "zero_reset"),
            ("hold_enable", "hold_enable"), ("unit_cycles", "pipeline_units_{}"))


def read(spec) -> dict:
    """-> {"modules": {name: {"c", "bambu", "rewrites", "vendor_units", "lut_adders"}}, "topology", "data"}"""
    need(spec.get("schema") == SCHEMA, f"schema {spec.get('schema')!r}: the generator reads {SCHEMA!r}")
    need(spec.get("family") == FAMILY, f"family {spec.get('family')!r}: the templates build {FAMILY!r}")
    need(spec.get("precision") == "fp32", f"precision {spec.get('precision')!r}: the templates compute in fp32")
    layer = spec["workload"]
    for k in ("N", "Pstride", "Qstride", "Rdilation", "Sdilation"):
        need(layer.get(k, 1) == 1, f"workload {k} = {layer.get(k)}: the templates implement 1 only")
    kinds = {m["kind"]: m for m in spec["modules"]}
    unknown = sorted(set(kinds) - set(KINDS))
    need(not unknown, f"module kinds {unknown}: there is no template for them")
    code = {}
    for kind, m in kinds.items():
        code.update(_c_code(kind, m, spec, kinds))
    pe = spec["pe"]
    modules = {}
    for name, (c, params, units) in code.items():
        modules[name] = {
            "c": c, "bambu": " ".join([spec["clock"]["bambu"]["flags"]] + units),
            "rewrites": [step.format(params[key]) for key, step in REWRITES if params.get(key)],
            "vendor_units": pe.get("splice", {}).get(name, 0) if pe["kind"] == "vendor" else 0,
            "lut_adders": params.get("lut_adders", 0)}
    return {"modules": modules, "topology": _topology(spec, kinds), "data": _data(spec, kinds)}


def _c_code(kind, m, spec, kinds) -> dict:
    """The module files of one kind: {name: (C, the module's parameters, Bambu's limits on its units)}."""
    p, bambu = m["params"], spec["clock"]["bambu"]
    if kind == "afeed":
        out = {}
        for v in m["variants"]:                     # groups with the same table of (slot, r, s) share a module
            users = [i for i in m["instances"] if i["module"] == v["module"]]
            for i in users:
                need(activation_feeder.local_pairs(i["pairs"]) == [tuple(x) for x in v["local_pairs"]],
                     f"{i['name']}: its pairs are not the table of module {v['module']}")
            out[v["module"]] = (activation_feeder.c_code(
                P=p["P"], Q=p["Q"], R=p["R"], S=p["S"], n_mb=p["n_mb"], K=p["K"], tail_positions=p["tail_positions"],
                masters=p["masters"], line=p["line"], pairs=[tuple(x) for x in users[0]["pairs"]],
                linear_positions=p.get("linear_positions", 0), flow="lead_words" in p, line_count=p.get("line_count", 4),
                memory=p.get("memory", "unaligned"), outputs=p.get("outputs", 1),
                loaders=p.get("loaders", False), col_positions=p.get("col_positions", 1), row_width=p.get("row_width", 0), row_gap=p.get("row_gap", 0)), p, [])
        return out
    if kind == "grp":
        control = p.get("control", "nested")
        need(control in ("nested", "nd", "flow"), f"compute group control {control!r}: no template")
        variants = m.get("variants") or [{"module": "grp", "adders": p["adders"], "chain_input": False}]
        return {v["module"]: (compute_group.c_code(
            cols=p["cols"], n_pos=p["n_pos"], n_pass=p["n_pass"], W=p["W"], link_bits=p["output_beat_bits"],
            control=control, flush_pairs=p.get("flush_pairs", 0), chain=v["chain_input"],
            col_positions=p.get("col_positions", 1)), p,
            [bambu["grp_units"].format(nmul=p["multipliers"], nadd=v["adders"])]) for v in variants}
    if kind == "drain":
        body = p.get("body", "shipped")
        a = dict(n_pos=p["n_pos"], passes=p["passes_per_group"], n_mb=p["n_mb"], inputs=p["inputs"], skip_beats=p["skip_beats"])
        if body == "shipped":
            a.update(W=p["W"], acc_word=p["accumulator_word"], stream_last=p["stream_last"], partial=p.get("partial", False))
        elif body == "lean":
            a.update(W=p["W"], stream_last=p["stream_last"], per_iteration=p["positions_per_iteration"],
                     late_store=p["late_store"], slice_by=p["slice"])
        elif body == "flow":
            a.update(flush_words=p["flush_words"], hold_input=p["inputs"] == 1 and p.get("unit_cycles", 1) > 1,
                     **({"output_bits": p["output_bits"]} if "output_bits" in p else {}))
        else:
            need(False, f"drain body {body!r}: no template")
        return {"drain": (drain.c_code(body=body, **a), p, [bambu["drain_units"].format(adders=p["adders"])])}
    d, g = kinds["drain"]["params"], kinds["grp"]["params"]
    c = {"aload": lambda: activation_feeder.loader_c_code(beats=p["beats"], step=p["beats_per_iteration"], line=p["line"],
                                                          line_count=p["line_count"]),
         "wfeed": lambda: weight_feeder.c_code(groups=p["outputs"], cols=g["cols"], n_pass=p["n_pass"], line=p["wline"],
                                               line_count=p.get("line_count", 4), feeders=m["count"]),
         "wpace": lambda: weight_feeder.pacer_c_code(cols=p["cols"], n_pass=p["n_pass"], words_per_pass=p["words_per_pass"],
                                                     tail_words=p["tail_words"]),
         "merge": lambda: output.merge_c_code(cols=p["inputs"], n_mb=d["n_mb"], positions=16 * d["output_beats_per_group"] // p.get("drains_per_word", 1),
                                            share=p.get("drains_per_word", 1)),
         "writer": lambda: output.writer_c_code(cols=kinds["merge"]["params"]["inputs"], beats=p["beats"], step=p["beats_per_iteration"],
                                               outstanding=int(re.search(r"num_write_outstanding=(\d+)", p["cache"]).group(1)))}[kind]()
    return {kind: (c, p, [])}


def _topology(spec, kinds) -> dict:
    """Instances (in the order that numbers their AXI masters), FIFO links and AXI bundles."""
    module = {i["name"]: i.get("module", kind) for kind, m in kinds.items() for i in m["instances"]}
    order = [name for name, _ in spec["topology"]["instances"]]
    need(sorted(order) == sorted(module), "topology.instances and modules[].instances name different instances")
    axi = sorted(spec["axi"], key=lambda x: x["bundle"])
    writes = [x["bundle"] for x in axi if x["direction"] == "write"]
    need(writes and writes == list(range(len(axi) - len(writes), len(axi))) and len(writes) == kinds["writer"]["count"],
         f"AXI bundles {writes} write: they must be the last ones, one for each writer")
    return {"instances": [[n, module[n]] for n in order],
            "links": [{k: f[k] for k in ("from", "to", "width_bits", "depth", "regions") if k in f} for f in spec["fifos"]],
            **({"control_registers": spec["topology"]["control_registers"]} if "control_registers" in spec["topology"] else {}),
            "axi": [{k: x[k] for k in ("bundle", "instance", "port", "bundle_name", "cache", "buffer")} for x in axi]}


def _data(spec, kinds) -> dict:
    """The arguments of layer_data.make()."""
    a, d, layer = kinds["afeed"], kinds["drain"]["params"], spec["workload"]
    p, n = a["params"], a["params"].get("linear_positions", 0)
    feeders = kinds["wfeed"]
    fed = [g for i in feeders["instances"] for g in i.get("groups", range(feeders["params"]["outputs"]))]
    need(fed == list(range(kinds["grp"]["count"])), f"the weight feeders feed groups {fed}: the data is laid out for them in order")
    return {"layer": {k: layer[k] for k in ("M", "C", "P", "Q", "R", "S")}, "cols": kinds["grp"]["params"]["cols"],
            "n_mb": d["n_mb"], "group_pairs": [i["pairs"] for i in sorted(a["instances"], key=lambda i: i["group"])],
            "masters": p["masters"], "feeders": feeders["count"], "rows": -(-n // p["Q"]) if n else p["P"],
            "row_len": p["Q"], "linear_positions": n, "reduce": kinds["grp"]["params"].get("reduce", "drain"),
            "flow": "lead_words" in p, "writers": kinds["writer"]["count"], "m_groups": kinds["grp"]["count"] // a["count"],
            **({"share": kinds["merge"]["params"]["drains_per_word"]} if "drains_per_word" in kinds["merge"]["params"] else {}),
            **{k: p[k] for k in ("col_positions", "row_width") if k in p}}
