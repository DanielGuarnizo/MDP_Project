"""Join Bambu's modules into one kernel, top_level.

All logic is Bambu's: the modules, and its own FIFO on every link between them. This only instantiates and wires, and
reads every port from the generated Verilog. A FIFO port of a module is three signals (<p>_din, <p>_full_n, <p>_write
on the producer's side, <p>_dout, <p>_empty_n, <p>_read on the consumer's), which are the FIFO's own.

Where FactorFlow asks for registers on the links, one that passes from region to region gets a register in each of them, both
ways, and a FIFO that counts the words on their way (far_link.v). The start and the reset, which would else reach the whole chip
in one cycle, then come to each module through registers of its own.

Every Bambu run writes its own copy of the helper modules, so the modules of each file get a prefix: the name of the
file's first instance. The initial contents of its memories (*.mem) get the same prefix.
"""
import pathlib
import re

from steps import need

CONTROL = ("clock", "reset", "start_port", "done_port")
FIFO = pathlib.Path(__file__).with_name("dataflow_fifo.v")
FAR = pathlib.Path(__file__).with_name("far_link.v")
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
        self.has_cache_reset = False
        for p in self.ports:
            name = p.lstrip("_")
            side = re.match(r"(.*)(_din|_full_n|_write|_dout|_empty_n|_read)$", name)
            if name in CONTROL:
                continue
            if name == "cache_reset":
                self.has_cache_reset = True
            elif name.startswith("m_axi_"):
                self.axi.append(p)
            elif side:
                fifo.setdefault(side.group(1), {})[side.group(2)] = p
            else:
                self.addresses.append(p)            # an AXI master's base address
        self.fifo = fifo
        # Bambu lists the masters and their base addresses in the order of the C's parameters: the only tie between them
        self.bundles = list(dict.fromkeys(_bundle(p) for p in self.axi))
        need(len(self.bundles) == len(self.addresses),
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
    if any("regions" in f for f in topology["links"]):
        sources["far_link"] = FAR.read_text()
    for name in sorted(sources, key=lambda n: n + ".v"):
        for m in MODULE.finditer(sources[name]):
            if m.group(1) not in seen:
                seen.add(m.group(1))
                parts.append(m.group(0))
    parts.append(_top({i: files[m] for i, m in topology["instances"]}, {i: prefix[m] for i, m in topology["instances"]},
                      topology["links"], topology.get("control_registers", 0)))
    return "// Bambu's modules and the FIFOs between them, joined by src/bambu/assemble.py\n\n" + "\n\n".join(parts) + "\n"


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
    names, n = {}, 0                                # (instance, port) -> the top's port
    for i, m in instances.items():
        for bundle, address in zip(m.bundles, m.addresses):
            names[i, address] = f"dram_{n}"
            for p in m.axi:
                if _bundle(p) == bundle:
                    names[i, p] = f"m_axi_gmem{n}_" + p.lstrip("_")[len(f"m_axi_{bundle}_"):]
            n += 1
    ports = [names[i, p] for i, m in instances.items() for p in m.axi] \
        + [names[i, p] for i, m in instances.items() for p in m.addresses]
    V = ["`timescale 1ns/1ps", "", "module top_level(" + ", ".join(list(CONTROL) + ["cache_reset"] + ports) + ");",
         "  input clock;", "  input reset;", "  input start_port;", "  output done_port;", "  input cache_reset;"]
    for i, m in instances.items():
        for p in m.axi + m.addresses:
            direction, width = m.declared[p]
            V.append(f"  {direction} {width + ' ' if width else ''}{names[i, p]};")
    V.append("")
    if control:                                     # the reset and the start of each module, through registers of its own: the FIFOs it reads take its reset
        for i in instances:
            V += [f'  (* keep = "true", shreg_extract = "no" *) reg [{control - 1}:0] {i}_reset_q, {i}_start_q;',
                  f"  always @(posedge clock) begin {i}_reset_q <= {{{i}_reset_q[{control - 2}:0], reset}}; "
                  f"{i}_start_q <= {{{i}_start_q[{control - 2}:0], start_port}}; end"]
        V.append("")
    wires = {}                                      # (instance, FIFO port) -> the link's wires
    for f in links:
        (pi, pp), (ci, cp) = f["from"].split("."), f["to"].split(".")
        wire = wires[pi, pp] = wires[ci, cp] = f"f_{pi}_{pp}__{ci}_{cp}"
        bits, other = instances[pi].width(instances[pi].fifo[pp]["_din"]), instances[ci].width(instances[ci].fifo[cp]["_dout"])
        need(bits == other, f"link {f['from']} -> {f['to']}: {bits} bits into {other}")
        V += [f"  wire [{bits - 1}:0] {wire}_din, {wire}_dout;",
              f"  wire {wire}_write, {wire}_read, {wire}_full_n, {wire}_empty_n;",
              *(_far(f, wire, bits) if "regions" in f else [
              f"  dataflow_fifo #(.QUEUESIZE_LOG({max(2, (f['depth'] - 1).bit_length())}), .BITSIZE_din({bits}), .BITSIZE_dout({bits}))",
              f"    {wire}_i (.clock(clock), .reset({f'{ci}_reset_q[{control - 1}]' if control else 'reset'}),",
              f"      .din({wire}_din), .write({wire}_write), .full_n({wire}_full_n),",
              f"      .dout({wire}_dout), .read({wire}_read), .empty_n({wire}_empty_n));"])]
    V.append("")
    # A module pulses its done for one cycle, each at another time: every pulse is held until all have come. The
    # kernel's done must be a pulse too, or Vitis takes the end of one run for the end of the next.
    hold = " ".join(f"{i}_done_q <= 1'b0;" for i in instances) + " done_reported <= 1'b0;"
    V += [f"  wire {i}_done;" for i in instances]
    V += ["  reg " + ", ".join(f"{i}_done_q" for i in instances) + ";", "  reg done_reported;",
          "  wire all_done = " + " & ".join(f"{i}_done_q" for i in instances) + ";", "  always @(posedge clock) begin",
          f"    if (!reset) begin {hold} end", f"    else if (start_port) begin {hold} end", "    else begin"]
    V += [f"      if ({i}_done) {i}_done_q <= 1'b1;" for i in instances]
    V += ["      if (all_done) done_reported <= 1'b1;", "    end", "  end", "  assign done_port = all_done & ~done_reported;", ""]
    for i, m in instances.items():
        reset, start = (f"{i}_reset_q[{control - 1}]", f"{i}_start_q[{control - 1}]") if control else ("reset", "start_port")
        pins = [".clock(clock)", f".reset({reset})", f".start_port({start})", f".done_port({i}_done)"]
        pins += [f".{p}({names[i, p]})" for p in m.axi + m.addresses]
        pins += [".cache_reset(cache_reset)"] if m.has_cache_reset else []
        for side in (("_din", "_write", "_full_n"), ("_dout", "_read", "_empty_n")):
            for port, signals in m.fifo.items():
                if side[0] in signals:
                    need((i, port) in wires, f"{i}.{port} is a FIFO port without a link")
                    pins += [f".{signals[s]}({wires[i, port]}{s})" for s in side]
        V.append(f"  {prefix[i]}_top_level {i}_i (" + ",\n      ".join(pins) + ");")
    return "\n".join(V + ["endmodule"]) + "\n"


def _far(link, wire, bits) -> list:
    """A link with a register in every region it passes: link["regions"], from its writer's to its reader's."""
    n = len(link["regions"])
    need(n > 1, f"link {link['from']} -> {link['to']} stays in one region: it needs no registers")
    at = [wire] + [f"{wire}_r{k}" for k in range(1, n)] + [f"{wire}_in"]        # the wires before each register, and the FIFO's
    V = []
    for k in range(n):
        up, down = at[k], at[k + 1]
        V += [f"  wire [{bits - 1}:0] {down}_din;", f"  wire {down}_write, {down}_full_n;",
              f"  link_register #(.BITS({bits}), .FIRST({int(k == 0)}))",
              f"    {wire}_r{k}_i (.clock(clock), .reset(reset),",
              f"      .up_din({up}_din), .up_write({up}_write), .up_full_n({up}_full_n),",
              f"      .din({down}_din), .write({down}_write), .full_n({down}_full_n));"]
    return V + [f"  far_fifo #(.QUEUESIZE_LOG({max(5, (link['depth'] - 1).bit_length())}), .BITS({bits}), .REGISTERS({n}))",
                f"    {wire}_i (.clock(clock), .reset(reset),",
                f"      .din({at[-1]}_din), .write({at[-1]}_write), .full_n({at[-1]}_full_n),",
                f"      .dout({wire}_dout), .read({wire}_read), .empty_n({wire}_empty_n));"]
