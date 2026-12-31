"""Remove the multiplexer at the output of Bambu's FIFO.

Bambu's dataflow_fifo drives zeros while it is empty. Every reader pops only when the FIFO is not empty, so it never
keeps that value, and the multiplexer (about 540 LUTs on a 512-bit FIFO) can go.
"""
from steps import Refused

ZEROS = "assign dout = (write_idx == read_idx) ? 'd0 : circ_fifo[read_idx];"
PLAIN = "assign dout = circ_fifo[read_idx];  // fifo_output: readers keep dout only when empty_n = 1"


def rewrite(text) -> str:
    if text.count(ZEROS) != 1:
        raise Refused(f"fifo_output: the FIFO's output line appears {text.count(ZEROS)} times, expected once")
    return text.replace(ZEROS, PLAIN)
