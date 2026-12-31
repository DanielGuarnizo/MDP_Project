# Packages the kernel (src/) as a Vitis kernel object, build/panda.xo.
# Run in this folder by src/vitis/run.py: vivado -mode batch -source package_kernel.tcl -tclargs <part> <AXI masters>

lassign $argv PART MASTERS
set HERE [file dirname [file normalize [info script]]]
set SRC  [file join $HERE src]
set IP   [file join $HERE build ip]
file mkdir $IP
create_project -force project [file join $HERE build package] -part $PART

# AMD's cores that the kernel instantiates: floating-point units, registers of the memory ports
if {[file exists [file join $SRC cores.tcl]]} {
  source [file join $SRC cores.tcl]
  foreach core [get_ips] { generate_target {synthesis} [get_ips $core] }
  synth_ip [get_ips]
}

add_files -norecurse [list [file join $SRC top_level.v] [file join $SRC control_slave.v] [file join $SRC panda.v]]
update_compile_order -fileset sources_1
# the kernel's memories read these files by name: without them they start undefined
foreach mem [lsort [glob -nocomplain -directory $SRC *.mem]] {
  add_files -norecurse -fileset sources_1 $mem
  set_property file_type {Memory Initialization Files} [get_files $mem]
}
set_property top panda [current_fileset]
update_compile_order -fileset sources_1

ipx::package_project -root_dir $IP -vendor user.org -library user -taxonomy /UserIP -import_files -force
set core [ipx::current_core]
set_property name         panda $core
set_property display_name panda $core
set_property description  "Bambu accelerator wrapped for Vitis" $core
set_property ipi_drc {ignore_freq_hz true} $core
set_property sdx_kernel               true $core
set_property sdx_kernel_type          rtl  $core
set_property vitis_drc {ctrl_protocol ap_ctrl_hs} $core

# every AXI interface runs on ap_clk
ipx::associate_bus_interfaces -busif s_axi_control -clock ap_clk $core
for {set i 0} {$i < $MASTERS} {incr i} {
  ipx::associate_bus_interfaces -busif m_axi_gmem$i -clock ap_clk $core
}
catch { ipx::remove_bus_interface cache_reset $core }

# the registers of the control slave: the control register, and the address of every buffer
set ab [ipx::get_address_blocks reg0 -of_objects [ipx::get_memory_maps s_axi_control -of_objects $core]]
proc add_register {name offset} {
  global ab
  ipx::add_register $name $ab
  set r [ipx::get_registers $name -of_objects $ab]
  set_property address_offset [format 0x%03X $offset] $r
  set_property size 32 $r
  return $r
}
add_register CTRL 0
for {set i 0} {$i < $MASTERS} {incr i} {
  set r [add_register dram_$i [expr {0x10 + 4 * $i}]]
  ipx::add_register_parameter ASSOCIATED_BUSIF $r
  set_property value m_axi_gmem$i [ipx::get_register_parameters ASSOCIATED_BUSIF -of_objects $r]
}

ipx::add_bus_parameter FREQ_TOLERANCE_HZ [ipx::get_bus_interfaces ap_clk -of_objects $core]
set_property value -1 [ipx::get_bus_parameters FREQ_TOLERANCE_HZ -of_objects [ipx::get_bus_interfaces ap_clk -of_objects $core]]
set_property core_revision 1 $core
ipx::create_xgui_files $core
ipx::update_checksums $core
ipx::check_integrity -kernel -xrt $core
ipx::save_core $core
package_xo -force -xo_path [file join $HERE build panda.xo] -kernel_name panda -ip_directory $IP -ctrl_protocol ap_ctrl_hs
