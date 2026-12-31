"""The generated C's ports against the specification: every FIFO port is linked once and as wide as its link, and the
AXI masters come in the order, with the names and caches, that the specification numbers."""
import re

from steps import need

_TYPE = re.compile(r"typedef\s+unsigned\s+_BitInt\((\d+)\)\s+(\w+)\s*(?:__attribute__\(\(aligned\(\d+\)\)\))?\s*;")
_PORT = re.compile(r"#pragma HLS interface port = (\w+) mode = (\w+)(?: offset = \w+ bundle = (\w+))?")
_CACHE = re.compile(r"#pragma HLS cache bundle = (\w+) (.*)")
_TOP = re.compile(r"void top_level\(([^)]*)\)\s*\{")


def read(c) -> tuple:
    """A module's C -> ([(name, mode, bits, bundle)] in parameter order, {bundle: cache settings})."""
    bits = {name: int(n) for n, name in _TYPE.findall(c)}
    mode = {name: (m, bundle) for name, m, bundle in _PORT.findall(c)}
    ports = []
    for p in _TOP.search(c).group(1).split(","):
        words = [w for w in p.replace("*", " ").split() if w not in ("restrict", "volatile")]
        ports.append((words[1], mode[words[1]][0], bits[words[0]], mode[words[1]][1]))
    return ports, {bundle: _settings(text) for bundle, text in _CACHE.findall(c)}


def _settings(text) -> dict:
    return dict(re.findall(r"(\w+)\s*=\s*(\w+)", text or ""))


def check(modules, topology):
    ports = {name: read(m["c"]) for name, m in modules.items()}
    module = dict(topology["instances"])
    linked = set()
    for f in topology["links"]:
        for end in (f["from"], f["to"]):
            instance, port = end.split(".")
            bits = {p[0]: p[2] for p in ports[module[instance]][0] if p[1] == "fifo"}.get(port)
            need(bits == f["width_bits"], f"link {f['from']} -> {f['to']}: {end} is {bits} bits wide in the C, "
                                          f"{f['width_bits']} in the specification")
            need(end not in linked, f"{end} is linked twice")
            linked.add(end)
    loose = [f"{i}.{p[0]}" for i, m in topology["instances"] for p in ports[m][0] if p[1] == "fifo" and f"{i}.{p[0]}" not in linked]
    need(not loose, f"no link reaches the FIFO ports {loose[:6]}")
    built = [(i, p[0], p[3]) for i, m in topology["instances"] for p in ports[m][0] if p[1] == "m_axi"]
    want = [(x["instance"], x["port"], x["bundle_name"]) for x in topology["axi"]]
    need(built == want, f"the AXI masters are {built[:4]}... in the C, {want[:4]}... in the specification")
    for x in topology["axi"]:
        cache = ports[module[x["instance"]]][1].get(x["bundle_name"], {})
        need(cache == _settings(x["cache"]), f"AXI bundle {x['bundle']}: cache {cache} in the C, {x['cache']!r} in the specification")
