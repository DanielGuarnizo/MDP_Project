from .models import Interface


def gen_script_to_xo(iface: Interface, extra_sources=None, ip_xci=None,
                     mem_files=None) -> str:
    """Emit script_to_xo.tcl.

    `extra_sources` / `ip_xci` exist because a Bambu top is self-contained but a
    STRUCTURALLY generated one is not: the systolic accelerator is five Verilog
    files plus the floating_point FMA core it is built around. Hard-coding the
    four-file list silently dropped them, which shows up as an unresolved module
    at synthesis rather than as a packaging error.
    """
    BASE, STEP = 0x10, 0x04
    addr_map = {arg: BASE + i * STEP for i, arg in enumerate(iface.scalar_args)}

    bus_assoc = "\n".join(
        f"ipx::associate_bus_interfaces -busif {b} -clock ap_clk [ipx::current_core]"
        for b in iface.axi_bundles
    )
    reg_adds = "\n".join(
        f"ipx::add_register {arg} $ab" for arg in iface.scalar_args
    )
    reg_offsets = "\n".join(
        f"set_property address_offset 0x{addr_map[arg]:03X} "
        f"[ipx::get_registers {arg} -of_objects $ab]"
        for arg in iface.scalar_args
    )
    reg_sizes = (
        "foreach r {" + " ".join(iface.scalar_args) + "} {\n"
        "  set_property size 32 [ipx::get_registers $r -of_objects $ab]\n"
        "}"
    )
    reg_busif_blocks = []
    for arg in iface.scalar_args:
        bundle = iface.arg_to_bundle.get(arg, "")
        if bundle:
            reg_busif_blocks.append(
                f"set regobj [ipx::get_registers {arg} -of_objects $ab]\n"
                f"ipx::add_register_parameter ASSOCIATED_BUSIF $regobj\n"
                f"set_property value {bundle} "
                f"[ipx::get_register_parameters ASSOCIATED_BUSIF -of_objects $regobj]"
            )
    reg_busif = "\n\n".join(reg_busif_blocks)

    # Files are copied into src/ by the caller, so they are referenced the same
    # way as the generated ones. The IP is read by .xci and its synthesis target
    # generated here, so package_project carries it into the .xo.
    extra_files = "".join(
        f"  [file join $SRC_DIR {f}] \\\n" for f in (extra_sources or [])
    )
    # Bambu references .mem files by bare filename in $readmemh, so they must be
    # added to the project AND live beside the sources. Omitting them does not
    # fail the build -- the memory simply reads X and the kernel computes
    # nothing, which is exactly how it presented: every partial sum consumed,
    # zero AXI writes issued.
    mem_block = "".join(
        f"add_files -norecurse -fileset sources_1 [file join $SRC_DIR {m}]\n"
        f"set_property file_type {{Memory Initialization Files}} "
        f"[get_files [file join $SRC_DIR {m}]]\n"
        for m in (mem_files or [])
    )
    ip_block = ""
    if ip_xci:
        ip_block = (
            f"\n# Floating-point FMA core the systolic PE is built around.\n"
            f"# generate_target only: synth_ip is not supported in project mode\n"
            f"# (Vivado 12-5447), and the .xci travels inside the XO, so v++\n"
            f"# synthesises the core out-of-context during the link.\n"
            f"read_ip [file join $SRC_DIR {ip_xci}]\n"
            f"generate_target all [get_ips]\n"
        )

    return f"""\
# script_to_xo.tcl
# Packages the generated panda_wrapper + top_level as a Vitis XO kernel.
# Run: vivado -mode batch -source script_to_xo.tcl

set SCRIPT_DIR [file dirname [file normalize [info script]]]
set PROJ_DIR   [file normalize [file join $SCRIPT_DIR "build" "vivado"]]
set SRC_DIR    [file normalize [file join $SCRIPT_DIR "src"]]
set IP_ROOT    [file normalize [file join $SCRIPT_DIR "build" "ip"]]
set XO_DIR     [file normalize [file join $SCRIPT_DIR "xo"]]

file mkdir $PROJ_DIR
file mkdir $IP_ROOT
file mkdir $XO_DIR

create_project -force project $PROJ_DIR -part xcu55c-fsvh2892-2L-e

add_files -norecurse [list \\
  [file join $SRC_DIR top_level.v] \\
  [file join $SRC_DIR top_level_translator.v] \\
  [file join $SRC_DIR panda_wrapper.v] \\
  [file join $SRC_DIR panda_libtech.v] \\
{extra_files}]
update_compile_order -fileset sources_1
{mem_block}{ip_block}
set_property top panda [current_fileset]
update_compile_order -fileset sources_1

# Package as IP / Vitis kernel
ipx::package_project \\
  -root_dir $IP_ROOT \\
  -vendor user.org -library user -taxonomy /UserIP \\
  -import_files -force

set_property name         panda [ipx::current_core]
set_property display_name panda [ipx::current_core]
set_property description  "Bambu accelerator wrapped for Vitis" [ipx::current_core]
set_property ipi_drc {{ignore_freq_hz true}} [ipx::current_core]
set_property sdx_kernel               true   [ipx::current_core]
set_property sdx_kernel_type          rtl    [ipx::current_core]
set_property vitis_drc {{ctrl_protocol ap_ctrl_hs}} [ipx::current_core]

set core [ipx::current_core]

# Associate s_axi_control and all AXI masters to ap_clk
ipx::associate_bus_interfaces -busif s_axi_control -clock ap_clk $core
{bus_assoc}

# Remove ports that are not AXI bus interfaces
catch {{ ipx::remove_bus_interface cache_reset $core }}

# s_axi_control register map
set mm [ipx::get_memory_maps s_axi_control -of_objects $core]
set ab [ipx::get_address_blocks reg0 -of_objects $mm]

# AP_CTRL register (required for ap_ctrl_hs protocol)
ipx::add_register CTRL $ab
set_property address_offset 0x000 [ipx::get_registers CTRL -of_objects $ab]
set_property size 32              [ipx::get_registers CTRL -of_objects $ab]

# Scalar argument registers
{reg_adds}
{reg_offsets}
{reg_sizes}

# Associate each register to its AXI master bundle
{reg_busif}

# Frequency tolerance for ap_clk
ipx::add_bus_parameter FREQ_TOLERANCE_HZ [ipx::get_bus_interfaces ap_clk -of_objects $core]
set_property value -1 [ipx::get_bus_parameters FREQ_TOLERANCE_HZ \\
  -of_objects [ipx::get_bus_interfaces ap_clk -of_objects $core]]

set_property core_revision 1 $core
ipx::create_xgui_files $core
ipx::update_checksums   $core
ipx::check_integrity -kernel -xrt $core
ipx::save_core $core

# Create XO
set XO_PATH [file join $XO_DIR "panda.xo"]
package_xo -force -xo_path $XO_PATH \\
  -kernel_name panda \\
  -ip_directory $IP_ROOT \\
  -ctrl_protocol ap_ctrl_hs

puts "\\nDone: $XO_PATH"
"""


def gen_build_all_sh() -> str:
    return """\
#!/usr/bin/env bash
# build_all.sh — full build pipeline on hacc-build-01
# Run inside a tmux session: tmux new-session -d -s hacc_build 'bash build_all.sh; echo EXIT=$?; read'
set -eo pipefail

DEPLOY_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOG="$DEPLOY_DIR/build_all.log"
# Rotate previous log so each run starts clean
[ -f "$LOG" ] && mv "$LOG" "$LOG.prev"
exec &> >(tee "$LOG")
echo "=== BUILD START $(date) ==="

# Unset vars that Xilinx scripts expect to exist
export PYTHONPATH="${PYTHONPATH:-}"
export PYTHONHOME="${PYTHONHOME:-}"

# Vivado + Vitis environment
source /tools/Xilinx/Vivado/2024.2/settings64.sh
source /tools/Xilinx/Vitis/2024.2/settings64.sh

# XRT: setup.sh rejects paths not ending in /xrt, so set manually
export XILINX_XRT=/opt/xilinx/xrt_2024.2
export LD_LIBRARY_PATH=$XILINX_XRT/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}
export PATH=$XILINX_XRT/bin${PATH:+:$PATH}
export PYTHONPATH=$XILINX_XRT/python${PYTHONPATH:+:$PYTHONPATH}

echo "=== [1/3] Vivado: .v -> .xo (~10 min) ==="
cd "$DEPLOY_DIR"
vivado -mode batch -source script_to_xo.tcl
echo "=== .xo: $(ls -lh xo/panda.xo) ==="

echo "=== [2/3] v++: .xo -> .xclbin (edit -t flag for hw vs hw_emu, hw takes 4-8h) ==="
bash xo_to_xclbin.sh
echo "=== .xclbin: $(ls -lh xo/panda.xclbin) ==="

echo "=== [3/3] Host application ==="
cmake -S "$DEPLOY_DIR/host" -B "$DEPLOY_DIR/build/host"
cmake --build "$DEPLOY_DIR/build/host" -j$(nproc)
echo "=== Done: $(ls -lh $DEPLOY_DIR/build/host/bambu_application) ==="

touch "${DEPLOY_DIR}/.build_done"
echo "=== BUILD COMPLETE $(date) ==="
"""


def gen_xo_to_xclbin(iface: Interface, platform: str, target: str, hbm_bank: str,
                     routing_directive: str = "AggressiveExplore",
                     placement_directive: str = None,
                     kernel_mhz: int = None) -> str:
    import re as _re
    # Spread each AXI master across sequential even HBM banks to reduce routing congestion.
    # e.g. HBM[0] base → gmem_0:HBM[0], gmem_1:HBM[2], gmem_2:HBM[4], ...
    _HBM_MAX = 8  # U55C: HBM[8+] sits at 0x1_0000_0000+ (outside 4GB kernel aperture)
    _m = _re.match(r'HBM\[(\d+)\]', hbm_bank)
    if _m and len(iface.axi_bundles) > 1:
        _base = int(_m.group(1))
        # Sort bundles numerically so gmem_2 < gmem_10, then assign round-robin within valid range
        _sorted = sorted(iface.axi_bundles, key=lambda b: int(_re.search(r'\d+', b).group()))
        _banks_map = {b: f"HBM[{_base + (i % _HBM_MAX)}]" for i, b in enumerate(_sorted)}
        _banks = [_banks_map[b] for b in iface.axi_bundles]
    else:
        _banks = [hbm_bank] * len(iface.axi_bundles)
    # Sort SP lines numerically for readability
    _sp_pairs = sorted(
        [(b, _banks[i]) for i, b in enumerate(iface.axi_bundles)],
        key=lambda x: int(_re.search(r'\d+', x[0]).group())
    )
    sp_lines = " \\\n".join(
        f"  --connectivity.sp panda_1.{b}:{bank}"
        for b, bank in _sp_pairs
    )
    # For hw: routing directives + post-route power report hook.
    # NOTE: --profile_kernel (old API) is DEPRECATED in Vitis 2024.2 and fails to parse even
    # with correct args, silently corrupting impl constraints and causing routing failure at
    # exactly 22,720 stuck overlaps. Removed. The new API is --profile.kernel.port but requires
    # the xo to be built with profiling support at compile time, not just link time.
    # Hardware profiling via APM is not supported in this flow — use xrt.ini software profiling.
    import os as _os
    _use_pblock = _os.environ.get("HACC_USE_PBLOCK", "0") == "1"
    hw_opts_lines = []
    if target == "hw":
        hw_opts_lines = [
            f"  --vivado.prop run.impl_1.STEPS.ROUTE_DESIGN.ARGS.DIRECTIVE={routing_directive} \\",
            "  --vivado.prop run.impl_1.STEPS.PHYS_OPT_DESIGN.IS_ENABLED=true \\",
            "  --vivado.prop run.impl_1.STEPS.POST_ROUTE_PHYS_OPT_DESIGN.IS_ENABLED=true \\",
            "  --vivado.prop run.impl_1.STEPS.POST_ROUTE_PHYS_OPT_DESIGN.ARGS.DIRECTIVE=AggressiveExplore \\",
            # pre_place_pblock.tcl DISABLED 2026-09-11 -- it confines the kernel to
            # pblock_dynamic_SLR0 and then splits it into left (Controller_i) / right
            # (Datapath_i) halves. That was written for ex6-scale designs (~16 PE). On
            # eyeriss ex12 (168 PE, 229,431 LUTs) it caused:
            #   WARNING: [Place 46-14] ... design is highly congested
            #   ERROR:   [Route 35-2] Design is not legally routed. 328624 node overlaps
            # after a 6 h build, with SLR0 CLB at 59.15% while SLR1/SLR2 sat at
            # 17.22%/11.39% and the device overall was only 17.6% LUTs. The constraint,
            # not the device, was the limit. Set HACC_USE_PBLOCK=1 to restore it.
            #
            # Trade-off to watch: HBM is attached to SLR0 on the U55C, so logic placed in
            # SLR1/SLR2 pays SLR-crossing latency and may lower the achieved clock.
            '  --vivado.prop run.impl_1.STEPS.ROUTE_DESIGN.TCL.POST="${SCRIPT_DIR}/post_route.tcl" \\',
            # Post-placement diagnostics: congestion map, per-SLR utilisation and
            # post-place timing, written BEFORE the ~4-5 h routing step. Routing is
            # where every large build has failed (100k-330k node overlaps on an 84%
            # empty device) and Vivado's own error message asks for exactly this
            # report. Export HACC_STOP_AFTER_PLACE=1 to abort once they are written,
            # turning a ~5 h build into a ~1-2 h diagnostic probe.
            '  --vivado.prop run.impl_1.STEPS.PLACE_DESIGN.TCL.PRE="${SCRIPT_DIR}/pre_place_pblock.tcl" \\',
            '  --vivado.prop run.impl_1.STEPS.PLACE_DESIGN.TCL.POST="${SCRIPT_DIR}/post_place.tcl" \\',
        ]
        if _use_pblock:
            hw_opts_lines.append(
                '  "--vivado.prop=run.impl_1.STEPS.PLACE_DESIGN.TCL.PRE='
                '${SCRIPT_DIR}/pre_place_pblock.tcl" \\'
            )
        if placement_directive:
            hw_opts_lines.insert(0,
                f"  --vivado.prop run.impl_1.STEPS.PLACE_DESIGN.ARGS.DIRECTIVE={placement_directive} \\"
            )
    # The platform default is 250 MHz (4 ns). Lowering it is often the
    # difference between a router that converges and one that grinds for a day
    # on paths it cannot close -- 20% of peak throughput is a cheap price for a
    # bitstream that exists (BOTTLENECK_LOG #51).
    if kernel_mhz:
        hw_opts_lines.append(f'  --kernel_frequency {kernel_mhz} \\')
    hw_opts = ("\n" + "\n".join(hw_opts_lines)) if hw_opts_lines else ""
    profile_line = ""  # Hardware APM profiling removed (see note above)
    return f"""\
#!/usr/bin/env bash
# xo_to_xclbin.sh — links panda.xo into a .xclbin
# Run: bash xo_to_xclbin.sh
set -eo pipefail

SCRIPT_DIR="$(cd "$(dirname "${{BASH_SOURCE[0]}}")" && pwd)"

# Keep the build tree OFF the home filesystem. The home NFS quota is invisible
# to df (df reports terabytes free while writes fail with "Disk quota
# exceeded"), and a single link produces a multi-GB tree plus a ~1 GB Vitis IP
# cache. Exceeding it does not just fail the build -- it breaks VS Code Remote
# SSH, which cannot write its server files either.
SCRATCH_ROOT="${{HACC_SCRATCH_ROOT:-/scratch/$(whoami)}}"
BUILD_DIR="${{SCRATCH_ROOT}}/$(basename "${{SCRIPT_DIR}}")_build"
if [ ! -e "${{SCRIPT_DIR}}/build" ]; then
    mkdir -p "${{BUILD_DIR}}"
    ln -sfn "${{BUILD_DIR}}" "${{SCRIPT_DIR}}/build"
    echo "build tree -> ${{BUILD_DIR}}"
fi

mkdir -p "${{SCRIPT_DIR}}/build/vpp/logs" \
         "${{SCRIPT_DIR}}/build/vpp/tmp" \
         "${{SCRIPT_DIR}}/build/vpp/reports" \
         "${{SCRIPT_DIR}}/build/.ipcache"

v++ -t {target} \\
  --platform {platform} \\
  --link "${{SCRIPT_DIR}}/xo/panda.xo" \\
  --log_dir    "${{SCRIPT_DIR}}/build/vpp/logs" \\
  --temp_dir   "${{SCRIPT_DIR}}/build/vpp/tmp" \\
  --report_dir "${{SCRIPT_DIR}}/build/vpp/reports" \\
  --remote_ip_cache "${{SCRIPT_DIR}}/build/.ipcache" \\{hw_opts}
{sp_lines} \\{profile_line}
  -o "${{SCRIPT_DIR}}/xo/panda.xclbin"

echo "Generated: ${{SCRIPT_DIR}}/xo/panda.xclbin"

# NOTE for whoever tees this script's output: send the log to ${{SCRIPT_DIR}}/build
# (i.e. scratch), NOT into the deploy directory on home. When the home quota
# filled mid-run, tee could no longer write and the log froze at that instant
# while Vivado -- writing to scratch -- carried on for another day. The build
# looked dead in every log-based check and was not (BOTTLENECK_LOG #49).
"""
