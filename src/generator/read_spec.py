"""FactorFlow's specification (ff_arch.json) -> what to generate: the C of every module, Bambu's command line for it,
the rewrites its Verilog gets, the links between the modules, and the layout of the layer's data.

Nothing is decided here. Every number is read from the specification, and each module kind has one template."""
import re

from steps import need

from generator import activation_feeder, compute_group, drain, fused_sum, layer_data, memory_requests, one_state, output, rows_feeder, weight_feeder

SCHEMA, FAMILY = "ff-arch/1", "row-split-pipe"
KINDS = ("afeed", "aload", "wload", "load", "feed", "grp", "drain", "wfeed", "wpace", "merge", "writer")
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
        out, users_of = {}, {v["module"]: [i for i in m["instances"] if i["module"] == v["module"]] for v in m["variants"]}
        for v in m["variants"]:                     # groups with the same table of (slot, r, s) share a module
            for i in users_of[v["module"]]:
                need(activation_feeder.local_pairs(i["pairs"]) == [tuple(x) for x in v["local_pairs"]],
                     f"{i['name']}: its pairs are not the table of module {v['module']}")
        for v in m["variants"] if not p.get("one_state") else []:
            users = users_of[v["module"]]
            out[v["module"]] = (activation_feeder.c_code(
                P=p["P"], Q=p["Q"], R=p["R"], S=p["S"], n_mb=p["n_mb"], K=p["K"], tail_positions=p["tail_positions"],
                masters=p["masters"], line=p["line"], pairs=[tuple(x) for x in users[0]["pairs"]],
                linear_positions=p.get("linear_positions", 0), lead_words=p.get("lead_words", 0), line_count=p.get("line_count", 4), load_beats=p.get("load_beats", 0),
                memory=p.get("memory", "unaligned"), outputs=p.get("outputs", 1),
                loaders=p.get("loaders", False), col_positions=p.get("col_positions", 1), row_width=p.get("row_width", 0), row_gap=p.get("row_gap", 0),
                valid_bit=p.get("valid_bit", False)), p, [])
        if out:
            return out
    if p.get("one_state"):
        return {name: (c, p, [*units, bambu["one_state"]]) for name, c, units in _of_one_state(kind, m, kinds)}
    if kind == "grp":
        control = p.get("control", "nested")
        need(control in ("nested", "nd", "flow"), f"compute group control {control!r}: no template")
        variants = m.get("variants") or [{"module": "grp", "adders": p["adders"], "chain_input": False}]
        return {v["module"]: (compute_group.c_code(
            cols=p["cols"], n_pos=p["n_pos"], n_pass=p["n_pass"], W=p["W"], link_bits=p["output_beat_bits"],
            control=control, first_pairs=p.get("first_pairs", 0), flush_pairs=p.get("flush_pairs", 0), chain=v["chain_input"],
            col_positions=p.get("col_positions", 1), fused=p.get("fused_sum", False), lut_lanes=p.get("lut_lanes", 0), on_demand=p.get("weights_on_demand", False)), p,
            [fused_sum.group_options(p["cols"], p.get("col_positions", 1), p.get("lut_lanes", 0)) if p.get("fused_sum") else
             bambu["grp_units"].format(nmul=p["multipliers"], nadd=v["adders"])]) for v in variants}
    if kind == "drain":
        body = p.get("body", "shipped")
        a = dict(n_pos=p["n_pos"], passes=p["passes_per_group"], n_mb=p["n_mb"], inputs=p["inputs"], skip_beats=p["skip_beats"])
        if body == "shipped":
            a.update(W=p["W"], acc_word=p["accumulator_word"], stream_last=p["stream_last"], partial=p.get("partial", False))
        elif body == "lean":
            a.update(W=p["W"], stream_last=p["stream_last"], per_iteration=p["positions_per_iteration"],
                     late_store=p["late_store"], slice_by=p["slice"])
        elif body == "flow":
            a.update(flush_words=p["flush_words"], hold_input=p["inputs"] == 1 and p.get("unit_cycles", 1) > 1, fused=p.get("fused_sum", False),
                     valid_bit=p.get("valid_bit", False), held_sums=p.get("held_sums", 0), **({"output_bits": p["output_bits"]} if "output_bits" in p else {}))
        else:
            need(False, f"drain body {body!r}: no template")
        units = fused_sum.drain_options(p["inputs"]) if p.get("fused_sum") else bambu["drain_units"].format(adders=p["adders"])
        return {"drain": (drain.c_code(body=body, **a), p, [units])}
    d, g = kinds["drain"]["params"], kinds["grp"]["params"]
    requests = lambda: memory_requests.read_c_code(beats=p["beats"], burst=p["burst"])              # noqa: E731
    weights = lambda: weight_feeder.c_code(                                                         # noqa: E731
        groups=p["outputs"], cols=g["cols"], n_pass=p["n_pass"], line=p.get("wline", 1), line_count=p.get("line_count", 4), feeders=m["count"],
        stream=p.get("stream", False), flow=g.get("control") == "flow" or g.get("one_state", False), pixels=p.get("pixel_beats", 0))
    c = {"aload": lambda: requests() if "burst" in p else activation_feeder.loader_c_code(
            beats=p["beats"], step=p["beats_per_iteration"], line=p["line"], line_count=p["line_count"]),
         "wload": requests, "load": requests, "wfeed": weights, "feed": weights,
         "wpace": lambda: weight_feeder.pacer_c_code(cols=p["cols"], n_pass=p["n_pass"], words_per_pass=p["words_per_pass"],
                                                     first_words=p["first_words"], tail_words=p["tail_words"]),
         "merge": lambda: output.merge_c_code(cols=p["inputs"], n_mb=d["n_mb"], positions=16 * d["output_beats_per_group"] // p.get("drains_per_word", 1),
                                            share=p.get("drains_per_word", 1), burst=p.get("burst", 0)),
         "writer": lambda: memory_requests.write_c_code(beats=p["beats"], burst=p["burst"]) if "burst" in p else output.writer_c_code(cols=kinds["merge"]["params"]["inputs"], beats=p["beats"], step=p["beats_per_iteration"],
                                               outstanding=int(re.search(r"num_write_outstanding=(\d+)", p["cache"]).group(1)))}[kind]()
    return {kind: (c, p, [])}


def _of_one_state(kind, m, kinds) -> list:
    """[(module, its C, Bambu's limits on its units)] of a kind whose loops have one state."""
    p = m["params"]
    if kind == "grp":
        # the groups of a feeder can get their pixels over different links: they are modules of their own then
        return [(v["module"], one_state.group_c_code(cols=p["cols"], n_pos=p["n_pos"], n_pass=p["n_pass"], lut_lanes=p.get("lut_lanes", 0), sized=p.get("sized_counters", False),
                                                     lanes=p["lanes"], links=v["pixel_links"]),
                 [one_state.group_options(p["cols"], p.get("lut_lanes", 0), p["lanes"])]) for v in m.get("variants") or [{"module": "grp", "pixel_links": ()}]]
    if kind == "drain":
        return [("drain", one_state.drain_c_code(n_pos=p["n_pos"], passes=p["passes_per_group"], n_mb=p["n_mb"], inputs=p["inputs"],
                                                 word=p["positions_per_word"] * p.get("closing_word", True), sized=p.get("sized_counters", False)), [one_state.drain_options(p["inputs"])])]
    if kind == "afeed" and "rows_in_banks" in p:
        banked = p["rows_in_banks"]
        # with the blocks of output channels inside the reductions a pass comes once for each of them, one behind the other, and where the chunks are the tiles, the passes are those over one
        passes = {v["module"]: [tuple(x) for x in v["local_pairs"] if x[0] < p["chunks_per_group"] for _ in range(banked.get("passes_again", 1))] for v in m["variants"]}
        code = {v["module"]: rows_feeder.c_code(
            Q=p["Q"], row=p["WD"], n_pos=p["n_pos"], tiles=banked["tiles"], n_mb=p["n_mb"] // banked["tiles"], chunks=p["chunks_per_group"], passes=passes[v["module"]],
            taps_r=banked["taps"][0], taps_s=banked["taps"][1], first_rows=p["H"], next_rows=banked["new_rows"], channels=p.get("channels", one_state.LANES), sources=_sources(p, banked.get("rows_at_once", 1), banked.get("columns_at_once", 1)),
            out_rows=banked.get("rows_at_once", 1), out_columns=banked.get("columns_at_once", 1), wide=p.get("pixels_at_once", 1), masters=p["masters"]) for v in m["variants"]}
        return [(name, c, rows_feeder.options(c)) for name, c in code.items()]
    if kind == "afeed":
        chunk = p["H"] * p["WD"]
        return [(v["module"], one_state.feeder_c_code(n_pos=p["n_pos"], n_pass=p["n_pass"], Q=p["Q"], row=p["WD"], words=p["chunks_per_group"] * chunk,
                                                      bases=[c * chunk + r * p["WD"] + s for c, r, s in v["local_pairs"]], channels=p.get("channels", one_state.LANES), chunk=chunk), [fused_sum.options({"base": 1})]) for v in m["variants"]]
    if kind in ("feed", "wfeed"):
        brings = p.get("pixels_behind", ())
        if "tiles" in p:
            code = one_state.deal_c_code(groups=p["outputs"], cols=kinds["grp"]["params"]["cols"], n_pass=p["n_pass"], tiles=p["tiles"], blocks=brings)
            return [(kind, code, [fused_sum.options({f: 1 for f in ("first", "then") if f" f_{f}(" in code})])]
        return [(kind, one_state.deal_c_code(groups=p["outputs"], cols=kinds["grp"]["params"]["cols"], n_pass=p["n_pass"],
                                             pixels=p["pixel_beats"] // len(brings) if brings else 0, brings=brings),
                 [fused_sum.options({"brings": 1})] * bool(brings))]
    need(kind == "merge", f"{kind}: no template for a loop of one state")
    d = kinds["drain"]["params"]
    return [(kind, one_state.merge_c_code(cols=p["inputs"], words=d["n_mb"] * d["output_beats_per_group"], share=p.get("drains_per_word", 1), burst=p["burst"]), [])]


def _sources(p, rows_at_once=1, columns_at_once=1) -> list:
    """For each group that an activation feeder serves the (row, column, first channel, channels) of its lanes: as the specification says, or a group for each tap. With several rows
    of the output at once those of the groups of every row, which lie a row lower than those of the row before: tap r of the second is where tap r + 1 of the first is. So do those of several
    positions side by side, a column further."""
    channels, (rows, columns) = p.get("channels", layer_data.LANES), p.get("rows_in_banks", {}).get("taps", (1, 1))
    return [[(r + o, s + i, *x) for r, s, *x in own] for own in p.get("lane_sources", ()) for o in range(rows_at_once) for i in range(columns_at_once)] \
        or rows_feeder.a_group_for_each_tap(rows + rows_at_once - 1, columns + columns_at_once - 1, channels)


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
            "links": [{k: f[k] for k in ("from", "to", "width_bits", "depth", "valid_bit", "port_bits", "held", "shown", "stored", "wide", "pieces", "in_pieces", "ahead", "burst", "together", "on_demand", "regions") if k in f} for f in spec["fifos"]],
            **({"control_registers": spec["topology"]["control_registers"]} if "control_registers" in spec["topology"] else {}),
            "axi": [{k: x[k] for k in ("bundle", "instance", "port", "bundle_name", "cache", "buffer", "streams") if k in x} for x in axi]}


def _data(spec, kinds) -> dict:
    """The arguments of layer_data.make()."""
    a, d, layer = kinds["afeed"], kinds["drain"]["params"], spec["workload"]
    p, n = a["params"], a["params"].get("linear_positions", 0)
    # the weights' ports, first those that bring the pixels of an activation feeder's port before them
    both, groups = kinds.get("load", {"instances": []})["instances"], range(kinds["grp"]["count"])
    feeders = both + (kinds.get("wload") or (not both and kinds["wfeed"]) or {"instances": []})["instances"]
    fed = [g for i in feeders for g in i.get("groups", groups)]
    need(fed == list(groups), f"the weight feeders feed groups {fed}: the data is laid out for them in order")
    # an activation feeder's pairs are those of the first of the taps that it serves: the others lie so many rows and columns of the filter further
    inside = spec["schedule"].get("blocks_inside", 0)           # the blocks of output channels, if they are inside the reductions: the feeders' tiles can be their chunks then
    tiles, sources, rows = spec["schedule"].get("tiles", {"count": 1})["count"] if inside else p.get("rows_in_banks", {}).get("tiles", 1), _sources(p), p.get("rows_in_banks", {}).get("rows_at_once", 1)
    beside = p.get("rows_in_banks", {}).get("columns_at_once", 1)
    pairs, lanes = [x["pairs"] for x in sorted(a["instances"], key=lambda x: x["group"])], kinds["grp"]["params"]["lanes"]
    strips = {"strips": spec["strips"]["count"], "strip_bytes": [(b["strip_bytes"], b["strip_data_bytes"]) for b in spec["host_buffers"]]} if "strips" in spec else {}
    return {"layer": {k: layer[k] for k in ("M", "C", "P", "Q", "R", "S")}, **strips, "cols": kinds["grp"]["params"]["cols"],
            "n_mb": inside or d["n_mb"] // tiles, **({"inside": True} if inside else {}), **({"tiles": tiles} if tiles > 1 else {}), "group_pairs": pairs, **({"sources": sources} if sources != [[(0, 0, 0, p.get("channels", layer_data.LANES))]] else {}),
            **{k: n for k, n in (("channels", p.get("channels", lanes)), ("lanes", lanes)) if n != layer_data.LANES},
            "masters": p["masters"], "feeders": len(feeders), "rows": -(-n * beside // p["Q"]) * rows if n else p["P"], **({"rows_at_once": rows} if rows > 1 else {}), **({"columns_at_once": beside} if beside > 1 else {}),
            **({"held": p["pixels_at_once"] // p["masters"], "row_width": p["WD"]} if "pixels_at_once" in p else {}),
            "row_len": p["Q"], "linear_positions": n, "reduce": kinds["grp"]["params"].get("reduce", "drain"),
            "flow": "lead_words" in p or p.get("one_state", False), "writers": kinds["writer"]["count"], "m_groups": kinds["grp"]["count"] // len(pairs) // len(sources) // rows // beside,
            **({"shared": len(both), **({"behind": kinds["feed"]["params"]["pixels_behind"]} if "pixels_behind" in kinds["feed"]["params"] else {})} if both else {}), **({"fused": True} if kinds["grp"]["params"].get("fused_sum") else {}),
            **({"share": kinds["merge"]["params"]["drains_per_word"]} if "drains_per_word" in kinds["merge"]["params"] else {}),
            **({"zeros": True} if kinds["grp"]["params"].get("weights_on_demand") else {}), **{k: p[k] for k in ("col_positions", "row_width") if k in p}}
