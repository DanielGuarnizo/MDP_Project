"""The generated C's ports against the specification: every FIFO port is linked once and as wide as its link, and the
AXI masters come in the order, with the names and caches, that the specification numbers."""
import re

from steps import need

_TYPE = re.compile(r"typedef\s+unsigned\s+_BitInt\((\d+)\)\s+(\w+)\s*(?:__attribute__\(\(aligned\(\d+\)\)\))?\s*;")
_PORT = re.compile(r"#pragma HLS interface port = (\w+) mode = (\w+)(?: offset = \w+ bundle = (\w+))?")
_CACHE = re.compile(r"#pragma HLS cache bundle = (\w+) (.*)")
_TOP = re.compile(r"void top_level\(([^)]*)\)\s*\{")
_WIRES = re.compile(r"(?:(\w+)_(?:din|dout)|(kept)0)$")


def read(c) -> tuple:
    """A module's C -> ([(name, mode, bits, bundle)] in parameter order, {bundle: cache settings})."""
    bits = {name: int(n) for n, name in _TYPE.findall(c)}
    mode = {name: (m, bundle) for name, m, bundle in _PORT.findall(c)}
    ports = []
    for p in _TOP.search(c).group(1).split(","):
        words = [w for w in p.replace("*", " ").split() if w not in ("restrict", "volatile")]
        way, bundle = mode.get(words[1], ("value", None))           # without a pragma: a number, the base address of a stream's requests
        if way in ("none", "ovalid"):                               # the wires of a FIFO, or of the words kept for the module: its data stand for them
            if m := _WIRES.match(words[1]):
                ports.append((m.group(1) or m.group(2), "fifo", bits.get(words[0], 32), None))
            continue
        ports.append((words[1], way, bits.get(words[0], 32), bundle))
    return ports, {bundle: _settings(text) for bundle, text in _CACHE.findall(c)}


def _settings(text) -> dict:
    return dict(re.findall(r"(\w+)\s*=\s*(\w+)", text or ""))


MEMORY = re.compile(r"memory(\d+)\.(requests|data|confirmations)$")     # the end of a link that is a memory port used as streams
LINKS = {"read": ("requests", "data"), "write": ("requests", "data", "confirmations")}         # of such a port


def check(modules, topology):
    ports = {name: read(m["c"]) for name, m in modules.items()}
    module = dict(topology["instances"])
    streams = {x["bundle"]: x for x in topology["axi"] if x.get("streams")}
    linked, reached = set(), []
    for f in topology["links"]:
        for end in (f["from"], f["to"]):
            if m := MEMORY.match(end):
                x, what = streams.get(int(m.group(1))), m.group(2)
                need(x and what in LINKS[x["streams"]], f"link {f['from']} -> {f['to']}: not a link of a memory port that is used as streams")
                way = "to" if what == "requests" or (what, x["streams"]) == ("data", "write") else "from"
                need(f[way] == end and (what != "requests" or f["from"] == f"{x['instance']}.{x['port']}"),
                     f"link {f['from']} -> {f['to']}: AXI bundle {x['bundle']} has it another way")
                reached.append(end)
                continue
            instance, port = end.split(".")
            bits = {p[0]: p[2] for p in ports[module[instance]][0] if p[1] == "fifo"}.get(port)
            pieces = f["pieces"] if f.get("in_pieces") and end == f[f["in_pieces"]] else 1       # this end has the word in pieces
            # its writer says which words count; a port can have more bits than the link carries
            wide = f.get("port_bits", f["width_bits"]) // pieces + (end == f["from"] and f.get("valid_bit", False))
            if end == f["from"] and "wide" in f:                      # several pixels are put into a store together
                wide = max(wide, f["width_bits"] * f["wide"])
            need(bits == wide, f"link {f['from']} -> {f['to']}: {end} is {bits} bits wide in the C, {wide} in the specification")
            need(end not in linked or end == f["from"] and (f.get("burst") or f.get("together")), f"{end} is linked twice")      # one that writes to all its readers at the same time can have several
            linked.add(end)
            if end == f["to"] and "on_demand" in f:                  # the port with which it says whether a read takes a word
                need((f["on_demand"], "fifo", 1) in [p[:3] for p in ports[module[instance]][0]], f"{end} takes words on demand, and {instance} has no port {f['on_demand']} of a bit")
                linked.add(f"{instance}.{f['on_demand']}")
    loose = [f"{i}.{p[0]}" for i, m in topology["instances"] for p in ports[m][0] if p[1] == "fifo" and f"{i}.{p[0]}" not in linked]
    need(not loose, f"no link reaches the FIFO ports {loose[:6]}")
    want = sorted(f"memory{b}.{way}" for b, x in streams.items() for way in LINKS[x["streams"]])
    need(sorted(reached) == want, f"the links reach {sorted(reached)[:4]}..., the ports used as streams are {want[:4]}...")
    built = [(i, p[0], p[3]) for i, m in topology["instances"] for p in ports[m][0] if p[1] == "m_axi"]
    want = [(x["instance"], x["port"], x["bundle_name"]) for x in topology["axi"] if not x.get("streams")]
    need(built == want, f"the AXI masters are {built[:4]}... in the C, {want[:4]}... in the specification")
    for x in topology["axi"]:
        if x.get("streams"):
            fifos = {"read": 1, "write": 2}[x["streams"]]            # the requests, and the confirmations of those that write
            need([p[1] for p in ports[module[x["instance"]]][0]] == ["value"] + ["fifo"] * fifos,
                 f"{x['instance']}: the requests of AXI bundle {x['bundle']} need its base address and {fifos} FIFOs")
            continue
        cache = ports[module[x["instance"]]][1].get(x["bundle_name"], {})
        need(cache == _settings(x["cache"]), f"AXI bundle {x['bundle']}: cache {cache} in the C, {x['cache']!r} in the specification")
