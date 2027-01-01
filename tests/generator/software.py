"""A generated design run as ordinary software: the C of every module, one module after the other, and arrays for the links between them.

It takes seconds where a simulation of the Verilog takes minutes, and it finds what is wrong with the C, not with what Bambu makes of it. A FIFO of
the hardware gives its words in their order, whatever index the C names, and so do these arrays; a link must be read as often as it is
written. The memory behind a port that is used as streams answers its requests, in order.

A module of one state (src/generator/one_state.py) has the wires of its FIFOs as ports, and an iteration of its loop is a cycle: what the wires say
takes effect at the end of each. Its FIFOs are empty or full now and then, at no foreseeable time.

A link can carry fewer bits than the ports at its ends have: what the writer says in the others is lost, and the reader finds zeros there."""
import concurrent.futures
import ctypes
import json
import pathlib
import re
import subprocess

import numpy as np

import machine

ROOM = 1 << 18                 # words of a link: memory is taken only for those that are used
CYCLES = 1 << 26               # of a module in all its starts: one that takes more waits for something that never comes
BEAT = 513                     # the bits of a beat to write: the data, and the mark of the last beat of a request
SOURCE = """#define restrict __restrict
union number { unsigned u; float f; };      // C++ has no unnamed type in an expression
template <class T> struct Fifo {            // the next word, whatever the index
    T *at; long n;
    T &operator[](unsigned long) { if (n == %(room)d) __builtin_trap(); return at[n++]; }
};
template <class T, class B> struct Asked {   // a port whose reader writes a bit for each read, one or two ahead: the next word if it is set, else 32 zeros and ones
    T *at; long n, reads; Fifo<B> &ask; T none;
    T &operator[](unsigned long) {
        if (n == %(room)d || ask.n <= reads || ask.n > reads + 2) __builtin_trap();
        none = ~(T)0 << 32;
        return ask.at[reads++] ? at[n++] : none;
    }
};
%(c)s
extern "C" void sizes(long *size) { %(sizes)s }
extern "C" void run(void **at, long *n) {
%(before)s
    top_level(%(arguments)s);
%(after)s
}
"""


WIRES = """typedef unsigned _BitInt(1) wire_t;
struct Part {                               // what changes at the end of a cycle
    static Part *last; Part *before;
    Part() : before(last) { last = this; }
    virtual void edge() {}
};
Part *Part::last;
static void check(bool right) { if (!right) __builtin_trap(); }
struct Cycle {                              // the port `zero`, read once in each
    int operator[](long) { static long n; check(++n < %(cycles)d); for (Part *p = Part::last; p; p = p->before) p->edge(); return 0; }
};
static unsigned seed;
static unsigned any(unsigned n) { seed = seed * 1103515245u + 12345u; return (seed >> 16) %% n; }
template <class T> struct Wire { T v; T &operator[](long) { return v; } };
template <class T> struct Taken : Part {    // of a FIFO that the module reads
    T *at; long all, n = 0; Wire<T> dout{}; Wire<wire_t> empty_n{}, read{};
    Taken(void *at, long all) : at((T *)at), all(all) {}
    void edge() { check(!read.v || empty_n.v); n += read.v; empty_n.v = n < all && any(8); dout.v = empty_n.v ? at[n] : ~(T)0; }
};
static unsigned many;                       // the FIFOs that it writes: the more there are, the rarer is each full, or never do all have room
template <class T> struct Given : Part {    // ... that it writes; ahead: the words it may write while the FIFO says it is full
    T *at; long ahead, n = 0, late = 0, rest = 0; Wire<T> din{}; Wire<wire_t> write{}, full_n{1};
    Given(void *at, long ahead) : at((T *)at), ahead(ahead) { many++; }
    void edge() {
        if (write.v) { check(n < %(room)d && (full_n.v || ++late <= ahead)); at[n++] = din.v; }
        if (rest == 0) { full_n.v ^= 1; late = 0; rest = any(!full_n.v ? 20 : many > 4 ? 14 * many : 60) + 1; }
        rest--;
    }
};
template <class T> struct Again : Part {    // ... that it writes and reads itself: `behind` cycles pass before it has a word again
    T *at; long n = 0, m = 0, there[3] = {}; Wire<T> din{}, dout{}; Wire<wire_t> write{}, read{};
    Again(void *at, long) : at((T *)at) {}
    void edge() {
        there[2] = there[1]; there[1] = there[0];
        if (write.v) at[m++] = din.v;
        there[0] = m; check(!read.v || n < there[2]); n += read.v; dout.v = at[n];
    }
};
template <class T, int B> T carried(T v) { if constexpr (B > 0 && B < 8 * (int)sizeof(T)) v &= ~(~(T)0 << B); return v; }      // over a link of B bits, fewer than the ports'; 0: of all
template <class T, int N, int B> struct Kept : Part {       // the words that it keeps beside it
    T coming[N]{}; Wire<T> din{}, use[N]{}; Wire<wire_t> write{}, show{};
    void edge() {
        for (int i = 0; i < N && show.v; i++) use[i].v = coming[i];
        for (int i = 0; i < N && write.v; i++) coming[i] = i < N - 1 ? coming[i + 1] : carried<T, B>(din.v);
    }
};
template <class T, class D, class A, int N, int B, int W> struct Stored : Part {      // ... of B bits, W at once, each at its place (src/bambu/pixel_store.v): a word has those of a power of two
    static long index(long place) { int low = W > 1 ? 32 - __builtin_clz(W - 1) : 0; long lane = place & ((1 << low) - 1); return lane < W ? (place >> low) * W + lane : N; }
    T *words, read{}, word{}; D coming{}; A at{}, asked{}; wire_t comes = 0; Wire<D> din{}; Wire<T> dout{}; Wire<A> to{}, from{}; Wire<wire_t> write{};
    Stored() : words((T *)__builtin_malloc(N * sizeof(T))) { for (int i = 0; i < N; i++) words[i] = ~(T)0; }
    ~Stored() { __builtin_free(words); }
    void edge() {
        check(!comes || ((long)at + 1) * W <= N);
        dout.v = W > 1 ? word : read; word = read; read = index(asked) < N ? words[index(asked)] : ~(T)0;
        for (long i = 0; i < W && comes; i++) words[(long)at * W + i] = carried<T, B>((T)(coming >> (W > 1 ? B * i : 0)));
        asked = from.v; coming = din.v; at = to.v; comes = write.v;
    }
};
"""


class Module:
    """The C of a module, compiled; links: {port: the link} of its FIFOs; asks: {one that it reads: the port with which it says if a read takes a word}."""

    def __init__(self, folder, links, asks):
        c = (folder / "conv.c").read_text().replace("(union { unsigned u; float f; })", "(number)")
        head = re.search(r"void top_level\((.*?)\)", c, re.S)
        self.ports, arguments, new, before, after, sizes = [], [], [], [], [], []
        if re.search(r"\bzero$", head.group(1)):
            return self._of_one_state(folder, links, c, head)
        words = {name: (k, kind) for k, (kind, name) in enumerate(re.findall(r"(?:^|,)\s*([\w ]+?)\s*\*\s*(?:restrict\s+)?(\w+)", head.group(1)))}
        for k, one in enumerate(head.group(1).split(",")):
            base, kind, name = re.fullmatch(r"\s*(?:(unsigned base)|(.*?)\s*\*\s*(?:restrict\s+)?(\w+))\s*", one, re.S).groups()
            self.ports.append(name or "base")
            if base:
                new.append(one), arguments.append("0")
            elif name in asks.values():
                new.append(f"Fifo<{kind}> &{name}"), arguments.append(f"x{k}")
                before.insert(0, f"    static {kind} said[{ROOM}]; Fifo<{kind}> x{k}{{said, 0}};")
            elif name in asks:
                j, bit = words[asks[name]]
                new.append(f"Asked<{kind}, {bit}> &{name}"), arguments.append(f"x{k}")
                before.append(f"    Asked<{kind}, {bit}> x{k}{{({kind} *)at[{k}], 0, 0, x{j}}};")
                after.append(f"    n[{k}] = x{k}.n;"), sizes.append(f"size[{k}] = sizeof({kind});")
            elif name in links:
                new.append(f"Fifo<{kind}> &{name}")
                before.append(f"    Fifo<{kind}> x{k}{{({kind} *)at[{k}], 0}};"), arguments.append(f"x{k}")
                after.append(f"    n[{k}] = x{k}.n;"), sizes.append(f"size[{k}] = sizeof({kind});")
            else:
                new.append(one), arguments.append(f"({kind} *)at[{k}]")
        self.bits = {name: int(b) for b, name in re.findall(r"typedef unsigned _BitInt\((\d+)\) (\w+)", c)}
        self.kind = {name: kind.replace("volatile", "").strip() for kind, name in re.findall(r"(?:^|,)\s*([\w ]+?)\s*\*\s*(?:restrict\s+)?(\w+)", head.group(1))}
        self._compile(folder, c[:head.start(1)] + ", ".join(new) + c[head.end(1):], sizes, before, arguments, after)

    def _of_one_state(self, folder, links, c, head):
        """The module whose ports are the wires of its FIFOs: <port>_<wire>, and `zero`."""
        self.bits = {name: int(b) for b, name in re.findall(r"typedef unsigned _BitInt\((\d+)\) (\w+)", c)} | {"unsigned": 32}
        kinds = {name: kind for kind, name in re.findall(r"(\w+) \*restrict (\w+)", head.group(1))}
        self.kind = {name.rsplit("_", 1)[0]: kind for name, kind in kinds.items() if name.endswith(("_din", "_dout"))}
        self.ports = [p for p in self.kind if not {"shown", "stored"} & set(links[p])]
        new, before, arguments, after, sizes = [], ["    Part::last = 0; seed = 1;"], [], ["    Cycle()[0];"], []
        for k, p in enumerate(self.ports):
            f, of = links[p], self.kind[p]
            sizes.append(f"size[{k}] = sizeof({of});")
            if "held" in f:
                if f"{p}_din" in kinds:             # one object for the two ends
                    before.append(f"    Again<{of}> x_{p}(at[{k}], 0); auto &x_{f['to'].split('.')[1]} = x_{p};")
                    after.append(f"    n[{k}] = x_{p}.m;")
                continue
            before.append(f"    Taken<{of}> x_{p}(at[{k}], n[{k}]);" if f"{p}_dout" in kinds else f"    Given<{of}> x_{p}(at[{k}], {f.get('ahead', 0)});")
            after.append(f"    n[{k}] = x_{p}.n;")
        for p, f in links.items():
            carried = f["width_bits"] if "port_bits" in f else 0
            if "shown" in f and f["from"].endswith(f".{p}"):
                before.append(f"    Kept<{self.kind[p]}, {f['shown']}, {carried}> x_{p};")
            if "stored" in f and f["from"].endswith(f".{p}"):       # one object for the two ends
                look = f["to"].split(".")[1]
                before.append(f"    Stored<{self.kind[look]}, {self.kind[p]}, {kinds[p + '_to']}, {f['stored']}, {f['width_bits']}, {f.get('wide', 1)}> x_{p}; auto &x_{look} = x_{p};")
        for name, kind in kinds.items():
            shown = re.fullmatch(r"kept(\d+)", name)
            port, wire = ("next", f"use[{shown[1]}]") if shown else ("next", "show") if name == "kept_show" else name.split("_", 1) if name != "zero" else ("", "")
            new.append(f"Wire<{kind}> &{name}" if port else "Cycle zero"), arguments.append(f"x_{port}.{wire}" if port else "Cycle()")
        self._compile(folder, WIRES % {"room": ROOM, "cycles": CYCLES} + c[:head.start(1)] + ", ".join(new) + c[head.end(1):], sizes, before, arguments, after)

    def _compile(self, folder, c, sizes, before, arguments, after):
        text = SOURCE % {"room": ROOM, "c": c, "sizes": " ".join(sizes), "before": "\n".join(before), "arguments": ", ".join(arguments), "after": "\n".join(after)}
        (folder / "software.cpp").write_text(text)
        subprocess.run([machine.fact("clang"), "-x", "c++", "-std=c++17", "-O1", "-w", "-fno-rtti", "-fno-exceptions", "-ferror-limit=5", "-shared", "-fPIC", "-Xclang",
                        "-fexperimental-max-bitint-width=8388608", "-o", folder / "software.so", folder / "software.cpp"], check=True)
        self.library = ctypes.CDLL(str(folder / "software.so"))
        size = (ctypes.c_long * len(self.ports))()
        self.library.sizes(size)
        self.size = dict(zip(self.ports, size))

    def width(self, port) -> int:
        """The bits of a word of this port."""
        return self.bits[self.kind[port]]

    def run(self, at, count) -> dict:
        """at: {port: the address of its words}; count: {port: how many there are to read} -> {port: how many it read or wrote} of its FIFOs."""
        n = (ctypes.c_long * len(self.ports))(*[count.get(p, -1) for p in self.ports])
        self.library.run((ctypes.c_void_p * len(self.ports))(*[at.get(p) for p in self.ports]), n)
        return {p: k for p, k in zip(self.ports, n) if k >= 0}


def run(folder) -> dict:
    """The design in `folder`, as generator/run.py wrote it -> {"wrong": the words of the output that are not the expected ones, "words": of the output,
    "faults": what a FIFO of the hardware would not have done}."""
    folder = pathlib.Path(folder)
    record = json.loads((folder / "design.json").read_text())
    links, module_of = record["topology"]["links"], dict(record["topology"]["instances"])
    ends = {tuple(f[e].split(".")): f for f in links for e in ("from", "to")}
    ports = {m: {p: f for (i, p), f in ends.items() if module_of.get(i) == m} for m in set(module_of.values())}
    asks = {m: {p: f["on_demand"] for (i, p), f in ends.items() if module_of.get(i) == m and f["to"] == f"{i}.{p}" and "on_demand" in f} for m in ports}
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        modules = dict(zip(ports, pool.map(lambda m: Module(folder / m, ports[m], asks[m]), ports)))
    memory = {}
    for a in record["topology"]["axi"]:
        source, golden = (folder / "input_data" / f"{kind}dram_{a['bundle']}.bin" for kind in ("", "golden_"))
        memory[a["bundle"]] = np.frombuffer(source.read_bytes(), np.uint8).copy() if source.is_file() else np.zeros(golden.stat().st_size, np.uint8)
    # a layer in strips: a start for each, with its part of every buffer
    strips, faults = record.get("strips", {"count": 1}), []
    for n in range(strips["count"]):
        part = {k: m[n * size:(n + 1) * size] for (k, m), (size, _) in zip(memory.items(), strips["bytes"])} if "bytes" in strips else memory
        faults += _start(record, modules, module_of, ends, part)
    wrong = total = 0
    for k, m in memory.items():
        golden = folder / "input_data" / f"golden_dram_{k}.bin"
        if golden.is_file():
            want, got = np.frombuffer(golden.read_bytes(), "<u4"), m.view("<u4")
            wrong, total = wrong + int((want != got).sum()), total + len(want)
    return {"wrong": wrong, "words": total, "faults": faults}


def _start(record, modules, module_of, ends, memory) -> list:
    """One start of the kernel, which reads and writes memory {port: bytes} -> what a FIFO of the hardware would not have done."""
    words, count, faults = {}, {}, []                   # by the name of a link's writer

    def give(link, data):
        """The words of a link that no module writes."""
        reader, port = link["to"].split(".")
        room = np.zeros((ROOM, modules[module_of[reader]].size[port]), np.uint8)
        room[:len(data), :data.shape[1]] = data
        _beyond(link, room, len(data))
        words[link["from"]], count[link["from"]] = room, len(data)
    waiting = [i for i, _ in record["topology"]["instances"]]
    while waiting:
        for i in waiting:
            here = {p: f for (j, p), f in ends.items() if j == i and not {"shown", "stored"} & set(f)}
            reads = {p: f for p, f in here.items() if f["to"] == f"{i}.{p}" and "held" not in f}
            for f in reads.values():
                source, kind = f["from"].split(".")
                bundle = int(source[6:]) if re.fullmatch(r"memory\d+", source) else None
                asked = f"memory{bundle}.requests"
                if bundle is not None and kind == "confirmations":      # as many as it waits for: one for each request
                    give(f, np.ones((ROOM - 1, 1), np.uint8)), count.update({f["from"]: None})
                elif bundle is not None and f["from"] not in words and asked in words:
                    beats = [memory[bundle].reshape(-1, 64)[a // 64:a // 64 + n] for a, n in _requests(words[asked], count[asked])]
                    give(f, np.concatenate(beats))
            if all(f["from"] in words for f in reads.values()):
                break
        else:
            raise AssertionError(f"no module of {waiting} has all its inputs")
        waiting.remove(i)
        m, at, held = modules[module_of[i]], {}, []
        for a in record["topology"]["axi"]:
            if a["instance"] == i and "streams" not in a:
                at[a["port"]] = memory[a["bundle"]].ctypes.data
        for p, f in here.items():
            if f["to"] == f"{i}.{p}" and "held" not in f:
                at[p] = words[f["from"]].ctypes.data
            elif f["from"] == f"{i}.{p}":
                room = words[f["from"]] = np.zeros((ROOM, m.size[p]), np.uint8)
                at[p] = room.ctypes.data
                if "held" in f:                        # the words that it starts with are any: here none that a sum could be
                    room[:f["held"]] = 0xA5
                    at[f["to"].split(".")[1]], at[p] = room.ctypes.data, room[f["held"]:].ctypes.data
        for p, n in m.run(at, {p: count[f["from"]] or ROOM for p, f in here.items() if f["to"] == f"{i}.{p}" and "held" not in f}).items():
            f = here[p]
            if f["from"] == f"{i}.{p}":
                if f.get("valid_bit"):
                    words[f["from"]], n = _that_count(words[f["from"]], n, m.width(p), *_word(f, modules, module_of))
                if f.get("in_pieces") == "from":
                    words[f["from"]], n = _of_pieces(words[f["from"]], n, f["pieces"], modules[module_of[f["to"].split(".")[0]]].size[f["to"].split(".")[1]])
                _beyond(f, words[f["from"]], n)
                count[f["from"]] = n
                if f["to"].startswith("memory") and f["to"].endswith(".requests"):
                    words[f["to"]], count[f["to"]] = words[f["from"]], n
            elif "held" not in f and count[f["from"]] not in (n, None):
                faults.append(f"{f['from']} -> {f['to']}: {count[f['from']]} words are written, {n} are read")
    for f in record["topology"]["links"]:
        if re.fullmatch(r"memory\d+\.data", f["to"]):
            faults += _write(memory[int(f["to"][6:].split(".")[0])], words[f["to"].replace("data", "requests")], count[f["to"].replace("data", "requests")],
                             words[f["from"]], count[f["from"]])
    return faults


def _beyond(link, words, n):
    """Zeros above the bits of a link whose ports have more."""
    if "port_bits" in link:
        assert link["width_bits"] % 8 == 0
        words[:n, link["width_bits"] // 8:] = 0


def _word(link, modules, module_of) -> tuple:
    """The bits of the words that the link's end takes one by one, and the bytes that hold one: a memory port takes beats, each with its mark, and
    some readers the pieces of a word."""
    reader, port = link["to"].split(".")
    bits = link["width_bits"] // (link["pieces"] if link.get("in_pieces") == "to" else 1)
    return (BEAT, 72) if reader.startswith("memory") else (bits, modules[module_of[reader]].size[port])


def _of_pieces(words, n, pieces, size) -> tuple:
    """The words of a link whose writer gives them in pieces."""
    assert n % pieces == 0, f"{n} pieces of words of {pieces}"
    each = size // pieces
    out = np.zeros((ROOM, size), np.uint8)
    out[:n // pieces] = words[:n, :each].reshape(n // pieces, -1)
    return out, n // pieces


def _requests(words, n) -> list:
    """[(address, beats)]"""
    v = words[:n, :8].copy().view("<u8")[:, 0]
    return [(int(x) & 0xFFFFFFFF, (int(x) >> 32 & 255) + 1) for x in v]


def _that_count(words, n, width, bits, size) -> tuple:
    """Of n words with the bit above them that says whether they count, and one or more words of the link in each: those of the link."""
    out = np.zeros((ROOM, size), np.uint8)
    k, parts = 0, (width - 1) // bits
    for row in words[:n]:
        v = int.from_bytes(row.tobytes(), "little")
        if v >> (width - 1) & 1:
            for j in range(parts):
                out[k] = np.frombuffer((v >> (j * bits) & ((1 << bits) - 1)).to_bytes(size, "little"), np.uint8)
                k += 1
    return out, k


def _write(memory, requests, n, data, beats) -> list:
    """The beats to where the requests say; the last beat of each request, and no other, bears its mark."""
    k, faults = 0, []
    for address, length in _requests(requests, n):
        part = data[k:k + length]
        if list(part[:, 64] & 1) != [0] * (length - 1) + [1]:
            faults.append(f"the request at {address} has its last beat elsewhere")
        memory[address:address + 64 * length] = part[:, :64].reshape(-1)
        k += length
    return faults + ([f"{beats} beats are written, {k} are asked for"] if k != beats else [])
