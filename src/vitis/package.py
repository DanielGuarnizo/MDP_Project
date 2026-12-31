"""3_verilog -> the Vitis project: the kernel with its wrapper, the clock and floorplan FactorFlow chose, the host
program with its configuration and data, and the script that links it all."""
import json
import pathlib
import re
import shutil

import machine
from steps import need

from vitis import clock, floorplan, kernel_ports

PROJECT = pathlib.Path(__file__).with_name("project")
PLATFORMS = {"alveo-u55c": "xilinx_u55c_gen3x16_xdma_3_202210_1"}
MAX_MASTERS = 32                                    # the card's


def write(source, folder, record, spec):
    """Everything the build needs, in folder."""
    shutil.copytree(PROJECT, folder, dirs_exist_ok=True)
    src = folder / "src"
    src.mkdir()
    (folder / "reports").mkdir()
    verilog = (source / "top_level.v").read_text()
    sizes = list(record["buffers"].values())
    masters = len(sizes)
    need(masters <= MAX_MASTERS, f"{masters} AXI masters: the card takes {MAX_MASTERS}")
    signals = kernel_ports.read(verilog, masters)
    (src / "control_slave.v").write_text(kernel_ports.control_slave(masters))
    (src / "top_level.v").write_text(floorplan.whole(record["topology"], verilog))
    for f in [*source.glob("*.mem"), *source.glob("cores.tcl")]:
        shutil.copyfile(f, src / f.name)
    (folder / "kernel_clock.tcl").write_text(clock.constraints(
        record["kernel_mhz"], held_units(verilog, record["topology"]), any("regions_crossed" in a for a in record["topology"]["axi"])))
    assignment = spec["predicted"].get("floorplan", {}).get("assignment")
    need(assignment, "ff_arch.json has no floorplan (predicted.floorplan.assignment)")
    (folder / "floorplan.tcl").write_text(floorplan.tcl(assignment, record["topology"], verilog))
    ports = sorted(spec["axi"], key=lambda a: a["bundle"])
    need([a["bundle"] for a in ports] == list(range(masters)) and all("hbm_bank" in a for a in ports),
         "ff_arch.json does not give every memory port its HBM bank (axi[].hbm_bank)")
    banks = [a["hbm_bank"] for a in ports]
    (src / "panda.v").write_text(kernel_ports.wrapper(signals, masters, banks))
    for bank in sorted(set(banks)):
        held = sum(size for size, b in zip(sizes, banks) if b == bank)
        need(held <= kernel_ports.BANK_BYTES, f"HBM bank {bank} would hold {held:,} bytes of buffers, more than its {kernel_ports.BANK_BYTES:,}")
    platform = PLATFORMS.get(record["board"]["name"])
    need(platform, f"board {record['board']['name']}: no Vitis platform known (vitis/package.py)")
    (folder / "link.sh").write_text(_link(platform, banks))
    # a layer in strips takes a start of the kernel for each, whose data lie so many bytes behind those of the one before
    strips = record.get("strips")
    (folder / "accel_config.json").write_text(json.dumps({"kernel_name": "panda", **({"starts": strips["count"]} if strips else {}), "buffers": [
        {"name": f"dram_{i}", "size_bytes": s, **({"start_bytes": strips["bytes"][i][0]} if strips else {}), "direction": "inout", "group_id": i,
         "axi_bundle": f"m_axi_gmem{i}", "n_float": s // 4} for i, s in enumerate(sizes)]}, indent=2))
    shutil.copytree(source / "input_data", folder / "input_data")
    shutil.copyfile(source / "ff_arch.json", folder / "ff_arch.json")
    return platform


def held_units(verilog, topology) -> int:
    """The units of the kernel whose operands hold for two cycles (src/bambu/pipeline_units.py): in each module, times its
    instances."""
    count = {}
    for m in re.findall(r"^\s*(\w+?)___float_\w+_held\s+\w+\s*\(", verilog, re.M):
        count[m] = count.get(m, 0) + 1
    first, total = {}, 0                            # a module bears the name of its first instance
    for instance, m in topology["instances"]:
        total += count.get(first.setdefault(m, instance), 0)
    return total


def _link(platform, banks) -> str:
    """The script that links the kernel object into the bitstream."""
    hook = lambda step, file: f'--vivado.prop run.impl_1.STEPS.{step}="$HERE/{file}"'         # noqa: E731
    options = [
        "-t hw", f"--platform {platform}", '--link "$HERE/build/panda.xo"',
        '--log_dir "$HERE/build/vpp/logs"', '--temp_dir "$HERE/build/vpp/tmp"', '--report_dir "$HERE/build/vpp/reports"',
        '--remote_ip_cache "$HERE/build/.ipcache"',
        "--vivado.prop run.impl_1.STEPS.ROUTE_DESIGN.ARGS.DIRECTIVE=AggressiveExplore",
        "--vivado.prop run.impl_1.STEPS.PHYS_OPT_DESIGN.IS_ENABLED=true",
        "--vivado.prop run.impl_1.STEPS.POST_ROUTE_PHYS_OPT_DESIGN.IS_ENABLED=true",
        "--vivado.prop run.impl_1.STEPS.POST_ROUTE_PHYS_OPT_DESIGN.ARGS.DIRECTIVE=AggressiveExplore",
        hook("OPT_DESIGN.TCL.PRE", "kernel_clock.tcl"), hook("OPT_DESIGN.TCL.POST", "fold_constants.tcl"),
        hook("PLACE_DESIGN.TCL.PRE", "floorplan.tcl"), hook("PLACE_DESIGN.TCL.POST", "after_place.tcl"),
        hook("ROUTE_DESIGN.TCL.POST", "after_route.tcl")]
    options += [f"--connectivity.sp panda_1.m_axi_gmem{i}:HBM[{bank}]" for i, bank in enumerate(banks)]
    return ('#!/bin/bash\n# Written by src/vitis/package.py: links build/panda.xo into build/panda.xclbin (8 to 16 hours).\n'
            'HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"\n'
            'mkdir -p "$HERE/build/vpp/logs" "$HERE/build/vpp/tmp" "$HERE/build/vpp/reports" "$HERE/build/.ipcache"\n'
            "v++ " + " \\\n  ".join(options + ['-o "$HERE/build/panda.xclbin"']) + "\n")


def platform_file(platform) -> pathlib.Path:
    return pathlib.Path(machine.fact("vitis_platforms")) / platform / f"{platform}.xpfm"
