#!/usr/bin/env python3
"""FactorFlow's output -> C.

    python src/generator/run.py designs/L128/1_factorflow        # writes designs/L128/2_c

Reads ff_arch.json (the design) and check/ff_arch.json (the same architecture on a small layer, for the simulation).
Writes, for the design and under check/ for the small one:

    <module>/conv.c    the C of every module
    input_data/        the layer's data as the accelerator reads it, and the output it must write
    ff_arch.json       the specification it was built from
    design.json        what the next steps need: Bambu's command line and the rewrites of every module, the links
"""
import pathlib
import shutil
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import steps  # noqa: E402
from generator import layer_data, ports, read_spec  # noqa: E402


def generate(source, folder):
    """One specification -> its folder of C and data."""
    spec = steps.read(source / "ff_arch.json")
    try:
        plan = read_spec.read(spec)
        kind = spec["provenance"]["kind"]           # FactorFlow's "choice", or a "diagnostic" with pinned parameters
    except KeyError as e:
        raise steps.Refused(f"{source / 'ff_arch.json'} has no field {e}") from e
    ports.check(plan["modules"], plan["topology"])
    for name, m in plan["modules"].items():
        (folder / name).mkdir(parents=True)
        (folder / name / "conv.c").write_text(m.pop("c"))
    sizes = layer_data.write(folder / "input_data", **plan["data"])
    want = {b["name"]: b["bytes"] for b in spec["host_buffers"]}
    steps.need(sizes == want, f"the data has buffers {sizes}, the specification {want}")
    shutil.copyfile(source / "ff_arch.json", folder / "ff_arch.json")
    steps.write(folder / steps.RECORD, {"design": spec["point"]["key"], "kind": kind, "layer": plan["data"]["layer"],
                                        "board": spec["board"], "kernel_mhz": spec["clock"]["kernel_mhz"],
                                        "modules": plan["modules"], "topology": plan["topology"], "buffers": sizes,
                                        # the kernel is started once for every strip of rows. In each buffer their data lie one after the other: so
                                        # many bytes from one to the next, and so many of them with data
                                        **({"strips": {"count": plan["data"]["strips"], "bytes": plan["data"]["strip_bytes"]}} if "strips" in plan["data"] else {})})
    print(f"{spec['point']['key']} ({kind}): {len(plan['modules'])} modules, {len(plan['topology']['instances'])} instances, "
          f"{len(sizes)} AXI bundles -> {folder}")


def step(source, folder):
    design, small = (steps.read(source / f / "ff_arch.json")["point"]["params"] for f in ("", "check"))
    steps.need(small == design, "check/ff_arch.json is another architecture: its simulation would say nothing about this design")
    steps.new_folder(folder)
    generate(source / "check", folder / "check")
    generate(source, folder)


if __name__ == "__main__":
    steps.main(step, reads="1_factorflow", writes="2_c", doc=__doc__)
