# Decoder provenance and third-party notices

The bytecode decoder is built from jspzyhl/AzurLane5.1-bcDec, commit
ffb4794a653ed6ff6ccb395a7e9d218c71667b3f. Its 5.1 reader, opcode map,
constant order, and GCproto layout are retained.

The outer-envelope decoder is built from jspzyhl/AzurLane5.0-uabDec, commit
ec4cb44bd0a5ed28f2b212406c207b396cc5bc92. This is the original outer decoder,
not a claim that the 5.0 bytecode algorithm supports 5.1.

Traneptora/AzurLaneDecTools, commit
2aae34b1ef5fc7bbc62fd68c133f50f1c6ee1bce, was read as the Linux porting
reference. None of its old 5.0 bytecode decoder is substituted for 5.1.

LuaJIT and DynASM carry their own MIT copyright/license notices. Preserve the
full notices in src/luajit.h and dynasm/dynasm.lua, included with build output.
The decompiler convenience definitions retain Copyright (c) 2007-2017
Hex-Rays. No standalone project-wide LICENSE was present in any of the
three pinned project archives. The LuaJIT MIT license does not establish
a blanket license for the custom reverse-engineered decoder code. Original
README files, embedded copyright notices, and this attribution are included
with the output. No new upstream licensing terms are asserted here.
