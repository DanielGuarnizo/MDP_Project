"""Join Bambu's modules into one kernel, top_level.

All logic is Bambu's: the modules, and its own FIFO on every link between them. This only instantiates and wires, and
reads every port from the generated Verilog. A FIFO port of a module is three signals (<p>_din, <p>_full_n, <p>_write
on the producer's side, <p>_dout, <p>_empty_n, <p>_read on the consumer's), which are the FIFO's own.

A memory port that FactorFlow uses as the streams it is made of has no module of its own: it is the end of links. To read, they are
"memory<k>.requests" and "memory<k>.data". AXI's handshake is the FIFO's: the port takes a request when it is ready (ARREADY is the
FIFO's read) and one is there (empty_n is ARVALID), and it writes a beat (RVALID) while the FIFO has room (full_n is RREADY). To
write, they are the requests, the data, which the port reads, and "memory<k>.confirmations", which it writes. A beat of these data has
a mark above it, WLAST; if a word holds two beats, the port reads it after its second.

A module that writes a FIFO in every iteration of its loop is twice as fast as one that asks first. The words that count then have
the bit above them set ("valid_bit" of the link), and only they enter the FIFO.

Where FactorFlow asks for registers on the links, one that passes from region to region gets a register in each of them, both
ways, and a FIFO that counts the words on their way (far_link.v). The start and the reset, which would else reach the whole chip
in one cycle, then come to each module through registers of its own.

A module whose loop is one state (src/generator/one_state.py) has the FIFOs' signals as ports of its C: the same names, a strobe beside each signal
that has an effect (<p>_read_vld, <p>_write_vld), and a port `zero`. It still writes some words after a FIFO says it is full: "ahead" of the link. It takes a word
or gives it in the pieces in which it goes over the link, where the link's "in_pieces" names its end. The weights it uses wait in registers beside it, all to be read at once
(kept_words.v): the link from its port `next` to its ports kept<k>, "shown" of them. The pixels of an activation feeder wait in a memory beside it, "stored"
of them, which it reads at any place (pixel_store.v): the link from its port `store`, which names the place of each, to `look`, which names that of the pixel it wants.

Every Bambu run writes its own copy of the helper modules, so the modules of each file get a prefix: the name of the
file's first instance. The initial contents of its memories (*.mem) get the same prefix.
"""
import pathlib
import re

from steps import need

CONTROL = ("clock", "reset", "start_port", "done_port")
FIFO = pathlib.Path(__file__).with_name("dataflow_fifo.v")
FAR = pathlib.Path(__file__).with_name("far_link.v")
ON_DEMAND = pathlib.Path(__file__).with_name("read_on_demand.v")
HELD = pathlib.Path(__file__).with_name("held_fifo.v")
KEPT = pathlib.Path(__file__).with_name("kept_words.v")
STORE = pathlib.Path(__file__).with_name("pixel_store.v")
MEMORY = re.compile(r"memory(\d+)$")
BEAT = 513                     # the bits of a beat to write: the data and WLAST
WAITING_HALVES = 3             # that link_halves still sends when a reader's FIFO says it is full
# a memory port used as streams: its signals as Bambu's own masters have them, the outputs with the value of those that no stream gives
PORT = [("input", "", "awready"), ("input", "", "wready"), ("input", "[5:0]", "bid"), ("input", "[1:0]", "bresp"), ("input", "[0:0]", "buser"),
             ("input", "", "bvalid"), ("input", "", "arready"), ("input", "[5:0]", "rid"), ("input", "[511:0]", "rdata"), ("input", "[1:0]", "rresp"),
             ("input", "", "rlast"), ("input", "[0:0]", "ruser"), ("input", "", "rvalid"),
             ("output", "[5:0]", "awid", 0), ("output", "[31:0]", "awaddr", 0), ("output", "[7:0]", "awlen", 0), ("output", "[2:0]", "awsize", 6),
             ("output", "[1:0]", "awburst", 1), ("output", "[0:0]", "awlock", 0), ("output", "[3:0]", "awcache", 3), ("output", "[2:0]", "awprot", 0),
             ("output", "[3:0]", "awqos", 0), ("output", "[3:0]", "awregion", 0), ("output", "[0:0]", "awuser", 0), ("output", "", "awvalid", 0),
             ("output", "[511:0]", "wdata", 0), ("output", "[63:0]", "wstrb", "{64{1'b1}}"), ("output", "", "wlast", 0), ("output", "[0:0]", "wuser", 0),
             ("output", "", "wvalid", 0), ("output", "", "bready", 1), ("output", "[5:0]", "arid", 0), ("output", "[31:0]", "araddr", 0),
             ("output", "[7:0]", "arlen", 0), ("output", "[2:0]", "arsize", 6), ("output", "[1:0]", "arburst", 1), ("output", "[0:0]", "arlock", 0),
             ("output", "[3:0]", "arcache", 3), ("output", "[2:0]", "arprot", 0), ("output", "[3:0]", "arqos", 0), ("output", "[3:0]", "arregion", 0),
             ("output", "[0:0]", "aruser", 0), ("output", "", "arvalid", 0), ("output", "", "rready", 1)]
STREAMED = {"read": ("araddr", "arlen", "arvalid", "rready"), "write": ("awaddr", "awlen", "awvalid", "wdata", "wlast", "wvalid", "bready")}
MODULE = re.compile(r"^module\s+([A-Za-z_][\w$]*).*?^endmodule", re.S | re.M)


class Module:
    """A Bambu module's file and its ports by role."""

    def __init__(self, path):
        self.path, self.text = path, path.read_text(errors="ignore")
        m = re.search(r"^module\s+top_level\s*\((.*?)\)\s*;", self.text, re.S | re.M)
        need(m, f"{path} has no module top_level")
        self.ports = [p.strip() for p in m.group(1).replace("\n", " ").split(",") if p.strip()]
        body = self.text[m.end():]
        body = body[:re.search(r"^endmodule", body, re.M).start()]
        self.declared = {d.group(3): (d.group(1), d.group(2) or "") for d in
                         re.finditer(r"^\s*(input|output)\s*(\[[^\]]*\])?\s*([A-Za-z_][\w$]*)\s*;", body, re.M)}
        self.axi, self.addresses, fifo = [], [], {}
        self.has_cache_reset, self.strobes, self.shown = False, [], []
        self.one_state = "zero" in self.ports
        for p in self.ports:
            name = p.lstrip("_")
            side = re.match(r"(.*)(_din|_full_n|_write|_dout|_empty_n|_read" + "|_to|_from" * self.one_state + ")$", name)
            if name in CONTROL:
                continue
            if name == "cache_reset":
                self.has_cache_reset = True
            elif self.one_state and (name in ("zero", "kept_show") or name.endswith("_vld")):
                self.strobes += [p[:-4]] * name.endswith("_vld")
            elif self.one_state and re.match(r"kept\d+$", name):
                self.shown.append(p)
            elif name.startswith("m_axi_"):
                self.axi.append(p)
            elif side:
                fifo.setdefault(side.group(1), {})[side.group(2)] = p
            else:
                self.addresses.append(p)            # an AXI master's base address
        self.fifo = fifo
        # Bambu lists the masters and their base addresses in the order of the C's parameters: the only tie between them
        self.bundles = list(dict.fromkeys(_bundle(p) for p in self.axi))
        self.asks = not self.axi and len(self.addresses) == 1       # it writes the requests of a memory port that is used as streams
        need(len(self.bundles) == len(self.addresses) or self.asks,
             f"{path}: {len(self.bundles)} AXI masters but base addresses {self.addresses}")

    def width(self, port) -> int:
        m = re.match(r"\[\s*(\d+)\s*:\s*(\d+)\s*\]", self.declared.get(port, ("", ""))[1])
        return int(m.group(1)) - int(m.group(2)) + 1 if m else 1


def _bundle(port) -> str:
    return port.lstrip("_")[len("m_axi_"):].split("_")[0]


def assemble(modules, topology, out) -> str:
    """modules: the folder with <module>/top_level.v; out: where the renamed .mem files go. -> the kernel's Verilog."""
    prefix = {}                                     # module -> its first instance
    for instance, m in topology["instances"]:
        prefix.setdefault(m, instance)
    files = {m: Module(modules / m / "top_level.v") for m in prefix}
    parts, seen = [], set()
    sources = {p: _prefixed(files[m], p, out) for m, p in prefix.items()}
    sources["dataflow_fifo"] = FIFO.read_text()
    if any(_has_far_fifo(f) for f in topology["links"]):
        sources["far_link"] = FAR.read_text()
    if any("on_demand" in f for f in topology["links"]):
        sources["read_on_demand"] = ON_DEMAND.read_text()
    if any("held" in f for f in topology["links"]):
        sources["held_fifo"] = HELD.read_text()
    if any("shown" in f for f in topology["links"]):
        sources["kept_words"] = KEPT.read_text()
    if any("stored" in f for f in topology["links"]):
        sources["pixel_store"] = STORE.read_text()
    for name in sorted(sources, key=lambda n: n + ".v"):
        for m in MODULE.finditer(sources[name]):
            if m.group(1) not in seen:
                seen.add(m.group(1))
                parts.append(m.group(0))
    parts.append(_top({i: files[m] for i, m in topology["instances"]}, {i: prefix[m] for i, m in topology["instances"]},
                      topology["links"], topology.get("control_registers", 0)))
    return "// Bambu's modules and the FIFOs between them, joined by src/bambu/assemble.py\n\n" + "\n\n".join(parts) + "\n"


def _has_far_fifo(link) -> bool:
    return any(k in link for k in ("regions", "pieces", "ahead"))


def _prefixed(module, prefix, out) -> str:
    """The file's text with every module it defines renamed <prefix>_<name>; its .mem files are copied to out."""
    names = sorted(set(re.findall(r"^module\s+([A-Za-z_][\w$]*)", module.text, re.M)), key=len, reverse=True)
    text = re.sub(r"(?<![\w$])(" + "|".join(map(re.escape, names)) + r")(?![\w$])", lambda m: f"{prefix}_{m.group(1)}", module.text)
    for mem in sorted(module.path.parent.glob("*.mem")):
        text, n = re.subn(f'"{re.escape(mem.name)}"', f'"{prefix}_{mem.name}"', text)
        if n:
            (out / f"{prefix}_{mem.name}").write_bytes(mem.read_bytes())
    return text


def _top(instances, prefix, links, control=0) -> str:
    """The top: its AXI masters m_axi_gmem0.. and base addresses dram_0.. in the order of the instances."""
    names, n, streams = {}, 0, {}                   # (instance, port) -> the top's port; the ports used as streams, and which way
    written = {f["from"] for f in links if f["from"].endswith(".confirmations")}
    for i, m in instances.items():
        if m.asks:
            names[i, m.addresses[0]] = f"dram_{n}"
            streams[n] = "write" if f"memory{n}.confirmations" in written else "read"
            n += 1
        for bundle, address in zip(m.bundles, m.addresses):
            names[i, address] = f"dram_{n}"
            for p in m.axi:
                if _bundle(p) == bundle:
                    names[i, p] = f"m_axi_gmem{n}_" + p.lstrip("_")[len(f"m_axi_{bundle}_"):]
            n += 1
    masters = {n: [(f"m_axi_gmem{n}_{name}", way, width) for way, width, name, *_ in PORT] for n in streams}
    for i, m in instances.items():
        for p in m.axi:
            masters.setdefault(int(re.match(r"m_axi_gmem(\d+)_", names[i, p]).group(1)), []).append((names[i, p], *m.declared[p]))
    ports = [p for k in sorted(masters) for p, _, _ in masters[k]] + [names[i, p] for i, m in instances.items() for p in m.addresses]
    V = ["`timescale 1ns/1ps", "", "module top_level(" + ", ".join(list(CONTROL) + ["cache_reset"] + ports) + ");",
         "  input clock;", "  input reset;", "  input start_port;", "  output done_port;", "  input cache_reset;"]
    V += [f"  {direction} {width + ' ' if width else ''}{p};" for k in sorted(masters) for p, direction, width in masters[k]]
    V += [f"  input {m.declared[p][1]} {names[i, p]};" for i, m in instances.items() for p in m.addresses]
    V += [f"  assign m_axi_gmem{k}_{name} = {value[0]};" for k, way in streams.items() for _, _, name, *value in PORT if value and name not in STREAMED[way]]
    V.append("")

    def through_registers(name, signal):            # which no region holds: they lie on the way
        return [f'  (* keep = "true", shreg_extract = "no" *) reg [{control - 1}:0] {name};',
                f"  always @(posedge clock) {name} <= {{{name}[{control - 2}:0], {signal}}};"]
    if control:                                     # the reset and the start of each module (the FIFOs it reads take its reset) and of the top, and the reset of a region's links
        for i in (*instances, "top"):
            V += through_registers(f"{i}_reset_q", "reset") + through_registers(f"{i}_start_q", "start_port")
        for r in sorted({r for f in links for r in f.get("regions", ())}):
            V += through_registers(f"links{r}_reset_q", "reset")
        V.append("")
    # (instance, FIFO port) -> the link's wires; the bits it reads beyond the link's; the wire of the bit that says a word counts; the bits it writes beyond the link's
    wires, spare, counts, beyond = {}, {}, {}, {}
    fans, trunks = {}, set()                        # what sends the bursts of a port -> the links of its readers; its registers in the regions they pass

    def reset_of(link):
        """The reset of a link's FIFO: that of the module that reads it, or of the one that writes to a memory port."""
        writer, reader = (link[end].split(".")[0] for end in ("from", "to"))
        return f"{writer if MEMORY.match(reader) else reader}_reset_q[{control - 1}]" if control else "reset"
    for f in links:
        (pi, pp), (ci, cp) = f["from"].split("."), f["to"].split(".")
        wire = wires[pi, pp] = wires[ci, cp] = f"f_{pi}_{pp}__{ci}_{cp}"
        if "stored" in f:
            port, width = instances[pi].fifo, instances[pi].width
            for at, bits, over in (((pi, pp), width(port[pp]["_din"]) - f["width_bits"] * f.get("wide", 1), beyond), ((ci, cp), width(port[cp]["_dout"]) - f["width_bits"], spare)):
                need(bits >= 0, f"link {f['from']} -> {f['to']}: {f['width_bits']} bits a pixel are too many for its ports")
                over |= {at: bits} if bits else {}
            V += _stored(f, wire, width(port[pp]["_to"]))
            continue
        if "port_bits" in f:                        # the modules' ports are wider: the link has the low bits, and the others are zeros
            need(f["width_bits"] < f["port_bits"], f"link {f['from']} -> {f['to']}: {f['width_bits']} bits for ports of {f['port_bits']}")
            beyond[pi, pp] = spare[ci, cp] = f["port_bits"] - f["width_bits"]
        if "shown" in f:
            V += _shown(f, wire, instances[pi])
            continue
        bits, other = (f["width_bits"] if MEMORY.match(i) else instances[i].width(instances[i].fifo[p][s]) - (f.get("port_bits", f["width_bits"]) - f["width_bits"])
                       for i, p, s in ((pi, pp, "_din"), (ci, cp, "_dout")))
        if f.get("valid_bit"):
            bits -= 1
            counts[pi, pp] = f"{wire}_counts"
        given, bits, taken = _ends(f, bits)
        need(other in (taken, -(-taken // 32) * 32), f"link {f['from']} -> {f['to']}: {taken} bits into {other}")
        spare[ci, cp] = spare.get((ci, cp), 0) + other - taken               # Bambu reads whole 32-bit words, and writes the bits there are
        if "burst" in f or "together" in f:         # one end sends the words to all their readers, and only when each has room
            burst, pieces = f.get("burst", 1), f.get("pieces", 1)
            alone = pieces == 1                     # the writer itself, a word a cycle
            need("together" in f and burst == 1 and "ahead" not in f or alone and burst == 1 and "ahead" in f or burst == pieces == 2,
                 f"link {f['from']} -> {f['to']}: bursts of {burst} words in {pieces} pieces")
            wires[pi, pp] = sender = f"f_{pi}_{pp}"
            source = sender + "_p" * (not alone)
            if source not in fans:
                V += [f"  wire [{bits - 1}:0] {sender}_din;", f"  wire {sender}_write, {sender}_full_n;"] if alone else \
                    _sender(sender, bits, pieces if "together" in f else 0, f"{pi}_reset_q[{control - 1}]" if control else "reset")
            if f.get("valid_bit"):
                counts[pi, pp] = f"{sender}_counts"
                V += _counted(sender) if source not in fans else []
            fans.setdefault(source, []).append(wire)
            V += _reader(f, wire, sender, bits, {r: f"links{r}_reset_q[{control - 1}]" if control else "reset" for r in f.get("regions", ())}, reset_of(f), trunks)
            continue
        V += [f"  wire [{given - 1}:0] {wire}_din;", f"  wire [{taken - 1}:0] {wire}_dout;"] if given != taken else [f"  wire [{bits - 1}:0] {wire}_din, {wire}_dout;"]
        V += [f"  wire {wire}_write, {wire}_read, {wire}_full_n, {wire}_empty_n" + f", {wire}_soon" * ("on_demand" in f) + ";",
              *(_counted(wire) if f.get("valid_bit") else []),
              *(_far(f, wire, bits, [f"links{r}_reset_q[{control - 1}]" if control else "reset" for r in f.get("regions", ())] or [reset_of(f)])
                if _has_far_fifo(f) else _held(f, wire, bits, reset_of(f)) if "held" in f else [
              f"  dataflow_fifo #(.QUEUESIZE_LOG({max(2, (f['depth'] - 1).bit_length())}), .BITSIZE_din({bits}), .BITSIZE_dout({bits}))",
              f"    {wire}_i (.clock(clock), .reset({reset_of(f)}),",
              f"      .din({wire}_din), .write({wire}_write), .full_n({wire}_full_n),",
              f"      .dout({wire}_dout), .read({wire}_read), .empty_n({wire}_empty_n){_soon(f, wire)});"])]
        if "on_demand" in f:
            wires[ci, cp], wires[ci, f["on_demand"]] = f"{wire}_given", f"f_{ci}_{f['on_demand']}"
            V += _on_demand(wire, wires[ci, cp], wires[ci, f["on_demand"]], bits, reset_of(f))
    V += [f"  assign {source}_full_n = {' & '.join(f'{wire}_full_n' for wire in readers)};" for source, readers in fans.items()]
    for k, way in streams.items():
        need((f"memory{k}", "requests") in wires and (f"memory{k}", "data") in wires, f"memory port {k} is used as streams, and has not all its links")
        ask, data, port, a = wires[f"memory{k}", "requests"], wires[f"memory{k}", "data"], f"m_axi_gmem{k}", {"read": "ar", "write": "aw"}[way]
        V += [f"  assign {{{port}_{a}len, {port}_{a}addr}} = {ask}_dout;", f"  assign {port}_{a}valid = {ask}_empty_n;", f"  assign {ask}_read = {port}_{a}ready;"]
        if way == "read":
            low = next(f["width_bits"] for f in links if f["from"] == f"memory{k}.data")
            V += [f"  assign {data}_din = {port}_rdata{f'[{low - 1}:0]' * (low < 512)};", f"  assign {data}_write = {port}_rvalid;", f"  assign {port}_rready = {data}_full_n;"]
            continue
        link = next(f for f in links if f["to"] == f"memory{k}.data")
        beats, done = link["width_bits"] // BEAT, wires[f"memory{k}", "confirmations"]
        need(beats in (1, 2) and beats * BEAT == link["width_bits"], f"link {link['from']} -> {link['to']}: {link['width_bits']} bits are not one or two beats and their marks")
        V += [f"  assign {port}_wvalid = {data}_empty_n;", f"  assign {done}_din = 1'b1;", f"  assign {done}_write = {port}_bvalid;", f"  assign {port}_bready = {done}_full_n;"]
        V += [f"  assign {{{port}_wlast, {port}_wdata}} = {data}_dout;", f"  assign {data}_read = {port}_wready;"] if beats == 1 else [
              f"  reg {data}_second;                       // which beat of the word is next",
              f"  always @(posedge clock) if (!{reset_of(link)}) {data}_second <= 1'b0; else if ({data}_empty_n & {port}_wready) {data}_second <= ~{data}_second;",
              f"  assign {{{port}_wlast, {port}_wdata}} = {data}_second ? {data}_dout[{2 * BEAT - 1}:{BEAT}] : {data}_dout[{BEAT - 1}:0];",
              f"  assign {data}_read = {port}_wready & {data}_second;"]
    V.append("")
    # A module pulses its done for one cycle, each at another time: every pulse is held until all have come. The
    # kernel's done must be a pulse too, or Vitis takes the end of one run for the end of the next.
    hold = " ".join(f"{i}_done_q <= 1'b0;" for i in instances) + " all_done <= 1'b0; done_reported <= 1'b0;"
    V += [f"  wire {i}_done;" for i in instances]
    if control:
        for i in instances:
            V += through_registers(f"{i}_done_r", f"{i}_done")
    reset, start, done = (f"top_reset_q[{control - 1}]", f"top_start_q[{control - 1}]", f"_done_r[{control - 1}]") if control else ("reset", "start_port", "_done")
    V += ["  reg " + ", ".join(f"{i}_done_q" for i in instances) + ";", "  reg all_done, done_reported;", "  always @(posedge clock) begin",
          f"    if (!{reset}) begin {hold} end", f"    else if ({start}) begin {hold} end", "    else begin"]
    V += [f"      if ({i}{done}) {i}_done_q <= 1'b1;" for i in instances]
    V += ["      all_done <= " + " & ".join(f"{i}_done_q" for i in instances) + ";", "      if (all_done) done_reported <= 1'b1;", "    end", "  end",
          "  assign done_port = all_done & ~done_reported;", ""]
    for i, m in instances.items():
        reset, start = (f"{i}_reset_q[{control - 1}]", f"{i}_start_q[{control - 1}]") if control else ("reset", "start_port")
        pins = [".clock(clock)", f".reset({reset})", f".start_port({start})", f".done_port({i}_done)"]
        pins += [f".{p}({names[i, p]})" for p in m.axi + m.addresses]
        pins += [".cache_reset(cache_reset)"] if m.has_cache_reset else []
        for side in (("_din", "_to", "_write", "_full_n"), ("_dout", "_from", "_read", "_empty_n")):
            for port, signals in m.fifo.items():
                if side[0] in signals:
                    need((i, port) in wires, f"{i}.{port} is a FIFO port without a link")
                    need(m.one_state or len(signals) == 3, f"{i}.{port} has not the signals of a FIFO")
                    pins += [f".{signals[s]}({_pin(s, wires[i, port], spare.get((i, port)), counts.get((i, port)))})" for s in side
                             if s in signals and signals[s] not in m.strobes and not (s == "_din" and (i, port) in beyond)]
                    if side[0] == "_din" and (i, port) in beyond:
                        every, bits = f"{i}_{port}_every", m.width(signals["_din"])
                        V += [f"  wire [{bits - 1}:0] {every};", f"  assign {wires[i, port]}_din = {every}[{bits - beyond[i, port] - 1}:0];"]
                        pins += [f".{signals['_din']}({every})"]
        if m.one_state:
            low = {p: m.width(p) - spare.get((i, "kept"), 0) for p in m.shown}
            pins += [".zero(1'b0)"] + [f".{p}({{{spare[i, 'kept']}'b0, {wires[i, 'kept']}_dout[{k} * {low[p]} +: {low[p]}]}})" if spare.get((i, "kept")) else
                                       f".{p}({wires[i, 'kept']}_dout[{k} * {low[p]} +: {low[p]}])" for k, p in enumerate(m.shown)]
            for p in m.strobes:                      # a signal that has an effect counts while its strobe is there
                port, signal = re.fullmatch(r"_?(.*?)(_\w+)", p).groups()
                V += [f"  wire {i}_{p}, {i}_{p}_vld;", f"  assign {wires[i, port]}{signal} = {i}_{p} & {i}_{p}_vld;"]
                pins += [f".{p}({i}_{p})", f".{p}_vld({i}_{p}_vld)"]
        V.append(f"  {prefix[i]}_top_level {i}_i (" + ",\n      ".join(pins) + ");")
    return "\n".join(V + ["endmodule"]) + "\n"


def _ends(link, bits) -> tuple:
    """(bits that the link's writer gives at a time, bits of a word, bits that its reader takes at a time), for a writer of so many bits."""
    pieces, end = link.get("pieces", 1), link.get("in_pieces")
    need(end in (None, "from", "to") and (end is None or pieces > 1), f"link {link['from']} -> {link['to']}: {end!r} has it in {pieces} pieces")
    whole = bits * pieces if end == "from" else bits
    return bits, whole, whole // pieces if end == "to" else whole


def _counted(wire) -> list:
    """A writer that says of each word whether it counts."""
    return [f"  wire {wire}_counts, {wire}_sent;", f"  assign {wire}_write = {wire}_sent & {wire}_counts;"]


def _shown(link, wire, module) -> list:
    """A link of a module to itself whose words are all to be read at once."""
    words, bits = link["shown"], link["width_bits"]
    need(len(module.shown) == words and {module.width(p) for p in module.shown} == {link.get("port_bits", bits)}, f"link {link['from']} -> {link['to']}: {words} words of {bits} bits")
    return [f"  wire [{bits - 1}:0] {wire}_din;", f"  wire [{bits * words - 1}:0] {wire}_dout;", f"  wire {wire}_write, {wire}_show;",
            f"  kept_words #(.BITS({bits}), .WORDS({words}))",
            f"    {wire}_i (.clock(clock), .din({wire}_din), .write({wire}_write), .show({wire}_show), .dout({wire}_dout));"]


def _stored(link, wire, place) -> list:
    """A link of a module to itself whose words stay, each at the place that its writer names."""
    bits, words, wide = link["width_bits"], link["stored"], link.get("wide", 1)
    need(link["from"].split(".")[0] == link["to"].split(".")[0] and words <= 1 << place, f"link {link['from']} -> {link['to']}: {words} words at places of {place} bits")
    return [f"  wire [{bits - 1}:0] {wire}_din, {wire}_dout;" if wide == 1 else f"  wire [{bits * wide - 1}:0] {wire}_din;  wire [{bits - 1}:0] {wire}_dout;", f"  wire [{place - 1}:0] {wire}_to, {wire}_from;", f"  wire {wire}_write;",
            f"  pixel_store #(.BITS({bits}), .WORDS({words}), .PLACE({place}){f', .WIDE({wide})' * (wide > 1)})",
            f"    {wire}_i (.clock(clock), .din({wire}_din), .to({wire}_to), .write({wire}_write), .from({wire}_from), .dout({wire}_dout));"]


def _pin(signal, wire, spare, counts) -> str:
    """What a FIFO's signal of a module is connected to: Bambu reads whole 32-bit words, and a word may say whether it counts."""
    if signal == "_dout" and spare:
        return f"{{{spare}'b0, {wire}_dout}}"
    if counts and signal in ("_din", "_write", "_full_n"):          # one that doesn't count needs no room
        return {"_din": f"{{{counts}, {wire}_din}}", "_write": f"{wire}_sent", "_full_n": f"{wire}_full_n | ~{counts}"}[signal]
    return wire + signal


def _soon(link, wire) -> str:
    """The FIFO's port that says whether it has a word in the next cycle, where the link's reader takes its words on demand."""
    return f", .soon({wire}_soon)" if "on_demand" in link else ", .soon()"


def _on_demand(wire, given, asked, bits, reset) -> list:
    """The reader's end of a link that takes a word only where the bits say so that the reader writes, one for each of its reads and ahead of it."""
    return [f"  wire {asked}_din, {asked}_write, {given}_read, {given}_empty_n;", f"  wire [{bits - 1}:0] {given}_dout;",
            f"  wire {asked}_full_n = 1'b1;",                               # two wait at most
            f"  read_on_demand #(.BITS({bits}))", f"    {given}_i (.clock(clock), .reset({reset}), .ask({asked}_write), .takes({asked}_din),",
            f"      .soon({wire}_soon), .read_word({wire}_read), .word({wire}_dout),",
            f"      .read({given}_read), .empty_n({given}_empty_n), .dout({given}_dout));"]


def _sender(name, bits, pieces, reset) -> list:
    """What sends the words of a writer in pieces to all their readers, or (0) its bursts in halves."""
    return [f"  wire [{bits - 1}:0] {name}_din;", f"  wire [{bits // (pieces or 2) - 1}:0] {name}_p_din;", f"  wire {name}_write, {name}_full_n, {name}_p_write, {name}_p_full_n;",
            f"  link_pieces #(.BITS({bits}), .PIECES({pieces}))" if pieces else f"  link_halves #(.BITS({bits}))",
            f"    {name}_p_i (.clock(clock), .reset({reset}),",
            f"      .up_din({name}_din), .up_write({name}_write), .up_full_n({name}_full_n),",
            f"      .din({name}_p_din), .write({name}_p_write), .full_n({name}_p_full_n));"]


def _reader(link, wire, sender, bits, resets, reset, trunks) -> list:
    """One reader of a sender's words: its FIFO, whose words come from the sender or, in another region, from the sender's register there. The
    readers share these registers, one in every region that a link passes (`trunks`: those there are); what a FIFO says goes back on its own.
    A burst of one word is the writer's own, which still gives some words after a FIFO says it is full."""
    pieces = link.get("pieces", 1)
    alone, half, regions, V = pieces == 1, bits // pieces, link.get("regions", ()), []
    halves = "together" not in link and (alone or link.get("in_pieces") == "to")          # it takes them one by one
    need(len(regions) != 1, f"link {link['from']} -> {link['to']} stays in one region: it needs no registers")
    source = sender if alone else f"{sender}_p"
    for r in regions:
        up, source = source, f"{sender}_t{r}"
        if source not in trunks:
            trunks.add(source)
            V += [f"  wire [{half - 1}:0] {source}_din;", f"  wire {source}_write;", f"  link_ahead #(.BITS({half}))",
                  f"    {source}_i (.clock(clock), .reset({resets[r]}),",
                  f"      .up_din({up}_din), .up_write({up}_write),", f"      .din({source}_din), .write({source}_write));"]
    back = [wire, *(f"{wire}_r{k}" for k in range(1, len(regions))), f"{wire}_in"][:len(regions) + 1] if regions else [wire]
    V += [f"  wire [{(half if halves else bits) - 1}:0] {wire}_dout;", f"  wire {wire}_read, {wire}_empty_n, " + ", ".join(f"{b}_full_n" for b in back) + ";"]
    for k, r in enumerate(regions):
        V += [f"  link_back {wire}_r{k}_i (.clock(clock), .reset({resets[r]}), .up_full_n({back[k]}_full_n), .full_n({back[k + 1]}_full_n));"]
    form = f".BITS({half}), .PIECES(1), .REGISTERS({len(regions)}), .AHEAD({link['ahead'] if alone else WAITING_HALVES})" if halves else f".BITS({bits}), .PIECES({pieces}), .REGISTERS({len(regions)})"
    return V + [f"  far_fifo #(.QUEUESIZE_LOG({max(5, (link['depth'] - 1).bit_length())}), {form})",
                f"    {wire}_i (.clock(clock), .reset({resets[regions[-1]] if regions else reset}),",
                f"      .din({source}_din), .write({source}_write), .full_n({back[-1]}_full_n),",
                f"      .dout({wire}_dout), .read({wire}_read), .empty_n({wire}_empty_n){_soon(link, wire)});"]


def _held(link, wire, bits, reset) -> list:
    """A link of a module to itself in block RAM, which starts with link["held"] words. A module of one state writes all it reads, and only then reads it."""
    held, depth = link["held"], link["depth"]
    need(link["from"].split(".")[0] == link["to"].split(".")[0] and (held == 0 or 2 <= held < depth), f"link {link['from']} -> {link['to']}: {held} words in it from the start, of {depth}")
    return [f"  held_fifo #(.LOG({(depth - 1).bit_length()}), .BITS({bits}), .HELD({held}))",
            f"    {wire}_i (.clock(clock), .reset({reset}),",
            f"      .din({wire}_din), .write({wire}_write), .full_n({wire}_full_n),",
            f"      .dout({wire}_dout), .read({wire}_read), .empty_n({wire}_empty_n));"]


def _far(link, wire, bits, resets) -> list:
    """A link whose words go over in link["pieces"] pieces, and with a register in every region it passes: link["regions"], from its
    writer's to its reader's, with the reset of each. A writer that gives the pieces itself needs nothing to cut its words. One that is ahead writes
    after the link says it is full, too, and no word may be dropped then."""
    n, pieces, V, ahead = len(link.get("regions", ())), link.get("pieces", 1), [], link.get("ahead", 0)
    cut = pieces > 1 and "in_pieces" not in link
    need(n > 1 or "regions" not in link, f"link {link['from']} -> {link['to']} stays in one region: it needs no registers")
    need(bits % pieces == 0, f"link {link['from']} -> {link['to']}: {bits} bits in {pieces} pieces")
    at = [wire] + [f"{wire}_r{k}" for k in range(not cut, n)] + [f"{wire}_in"] * (cut or n > 0)     # the wires before each register, and the FIFO's
    if cut:
        V += [f"  wire [{bits // pieces - 1}:0] {at[1]}_din;", f"  wire {at[1]}_write, {at[1]}_full_n;",
              f"  link_pieces #(.BITS({bits}), .PIECES({pieces}))",
              f"    {wire}_p_i (.clock(clock), .reset({resets[0]}),",
              f"      .up_din({wire}_din), .up_write({wire}_write), .up_full_n({wire}_full_n),",
              f"      .din({at[1]}_din), .write({at[1]}_write), .full_n({at[1]}_full_n));"]
        at = at[1:]
    for k in range(n):
        up, down = at[k], at[k + 1]
        V += [f"  wire [{bits // pieces - 1}:0] {down}_din;", f"  wire {down}_write, {down}_full_n;",
              f"  link_register #(.BITS({bits // pieces}), .FIRST({int(k == 0 and pieces == 1 and not ahead)}))",
              f"    {wire}_r{k}_i (.clock(clock), .reset({resets[k]}),",
              f"      .up_din({up}_din), .up_write({up}_write), .up_full_n({up}_full_n),",
              f"      .din({down}_din), .write({down}_write), .full_n({down}_full_n));"]
    early = f", .AHEAD({-(-ahead // pieces)})" * (ahead > 0)
    return V + [f"  far_fifo #(.QUEUESIZE_LOG({max(5, (link['depth'] - 1).bit_length())}), .BITS({bits}), .PIECES({pieces}), .REGISTERS({n}){early})",
                f"    {wire}_i (.clock(clock), .reset({resets[-1]}),",
                f"      .din({at[-1]}_din), .write({at[-1]}_write), .full_n({at[-1]}_full_n),",
                f"      .dout({wire}_dout), .read({wire}_read), .empty_n({wire}_empty_n){_soon(link, wire)});"]
