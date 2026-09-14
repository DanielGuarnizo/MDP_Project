//
// panda_libtech.v -- intentionally empty placeholder
//
// WHY THIS FILE IS EMPTY
//   HACC/hacc_gen/cli.py:127-136 unconditionally copies HACC/lib/panda_libtech.v
//   into every deploy's src/ and lists it in script_to_xo.tcl. That requirement
//   dates from designs built with **PandA 2025.07**, which emitted the Bambu IP
//   primitives as a separate panda_libtech.v alongside top_level.v.
//
//   The Bambu built from this repo's PandA-bambu submodule is **PandA 2024.10**,
//   which inlines those primitives directly into top_level.v. Verified on a
//   generated kernel: 76 modules defined, 76 modules instantiated, zero
//   unresolved references -- top_level.v is self-contained. The 18 modules in the
//   old 2025.07 panda_libtech.v are therefore either already present in
//   top_level.v or unused.
//
//   Copying the 2025.07 library into a 2024.10 design would be worse than an
//   empty file: it risks duplicate or subtly mismatched module definitions at
//   Vivado elaboration time.
//
// IF YOU UPGRADE BAMBU
//   Should a future PandA version go back to emitting a separate panda_libtech.v,
//   replace this file with the one that Bambu produces *for that same version*.
//   The symptom of forgetting would be Vivado reporting unresolved black-box
//   modules during synthesis -- a loud failure, not a silent one.
//
