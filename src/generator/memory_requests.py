"""The requests of a memory port that is used as the streams it is made of.

An AXI port reads through two streams: the requests, each an address and a number of beats, and the data. A module writes the
requests into a FIFO, one after the other, and the data go straight into the FIFO of the module that uses them
(src/bambu/assemble.py joins the FIFOs to the port). So no request waits for the data of the one before, and nothing keeps a
request's data but that FIFO: while it is full, the port waits.

It writes through three: the requests, the data, whose last beat of each request carries a mark (output.py), and a confirmation of
each request. The module that writes the requests counts the confirmations: it ends when the memory has everything.

A request is as long as AXI allows, 4 KB, and the last one asks for what is left: every beat is used.
"""

ADDRESS_BITS, LENGTH_BITS = 32, 8                   # of a request: the address, and above it the beats less one
UNCONFIRMED = 8                                     # requests: one takes 64 cycles, and the memory confirms it after about as many


def _request(beats, burst) -> tuple:
    """(how many requests, the C of request k, its type and the comment on both)."""
    n = -(-beats // burst)
    last = beats - (n - 1) * burst
    length = f"{burst - 1}" if last == burst else f"k == {n - 1} ? {last - 1} : {burst - 1}" if n > 1 else f"{last - 1}"
    return n, f"(request_t)({length}) << {ADDRESS_BITS} | (base + k * {64 * burst})", [
        f"/* the requests of a memory port: {beats} beats, {burst} a request" + (f", {last} in the last" if last != burst else "") + " */",
        f"typedef unsigned _BitInt({ADDRESS_BITS + LENGTH_BITS}) request_t;      /* the address, and above it the beats less one */"]


def read_c_code(*, beats, burst) -> str:
    """The C of the module that asks for `beats` beats, `burst` at a time, from the address `base` on."""
    n, request, head = _request(beats, burst)
    return "\n".join([*head,
        "#pragma HLS interface port = a mode = fifo depth = 32", "void top_level(unsigned base, request_t *a)", "{",
        "    #pragma GCC nounroll", f"    for (unsigned k = 0; k < {n}; k++)", f"        a[k] = {request};", "}"]) + "\n"


def write_c_code(*, beats, burst) -> str:
    """The same for a port that is written: at most UNCONFIRMED requests are waiting for their confirmation, a one in the FIFO b. It is
    volatile: the compiler would drop a loop that only reads."""
    n, request, head = _request(beats, burst)
    return "\n".join([*head, "typedef unsigned _BitInt(1) confirmed_t;",
        "#pragma HLS interface port = a mode = fifo depth = 32", "#pragma HLS interface port = b mode = fifo depth = 32",
        "void top_level(unsigned base, request_t *a, volatile confirmed_t *b)", "{", f"    unsigned left = {n}, i = 0;",
        "    #pragma GCC nounroll", f"    for (unsigned k = 0; k < {n}; k++) {{",
        *([f"        if (k >= {UNCONFIRMED}) left -= b[i++];"] if n > UNCONFIRMED else []), f"        a[k] = {request};", "    }",
        "    #pragma GCC nounroll", "    while (left) left -= b[i++];", "}"]) + "\n"
