"""Bambu 2024.10's own output for two modules, unmodified."""
import gzip
import pathlib

import tests.common  # noqa: F401  (src/ on the import path)

from bambu.bambu_verilog import parse_controller, parse_datapath


def bambu(name) -> str:
    return gzip.decompress((pathlib.Path(__file__).parent / "data" / f"{name}.v.gz").read_bytes()).decode()


def datapath(verilog):
    t = verilog[verilog.index("module datapath_top_level("):]
    return parse_datapath(t[:t.index("endmodule")])


def controller(verilog) -> str:
    t = verilog[verilog.index("module controller_top_level("):]
    return t[:t.index("endmodule")]


def states(verilog):
    return parse_controller(controller(verilog))[2]
