/* These offsets are part of the upstream 5.1 decompiled reader's ABI. */
#ifndef AZEX_LAYOUT_H
#define AZEX_LAYOUT_H
#include <stddef.h>
#if !defined(__i386__) || __BYTE_ORDER__ != __ORDER_LITTLE_ENDIAN__
#error "AZ 5.1 decoder requires little-endian 32-bit x86 (-m32)"
#endif
#define AZEX_OFFSET(type, field, offset) \
  _Static_assert(offsetof(type, field) == (offset), #type "." #field " ABI mismatch")
_Static_assert(sizeof(void *) == 4 && sizeof(size_t) == 4 && sizeof(int) == 4,
               "AZ decoder requires the ILP32 data model");
_Static_assert(sizeof(GCproto) == 72, "AZ 5.1 GCproto size mismatch");
_Static_assert(LJ_GC64 == 0 && LJ_FR2 == 0, "AZ 5.1 requires GC32 and FR1");
AZEX_OFFSET(GCproto, framesize, 6);
AZEX_OFFSET(GCproto, numparams, 7);
AZEX_OFFSET(GCproto, sizebc, 8);
AZEX_OFFSET(GCproto, sizeuv, 16);
AZEX_OFFSET(GCproto, sizekgc, 20);
AZEX_OFFSET(GCproto, uv, 24);
AZEX_OFFSET(GCproto, flags, 28);
AZEX_OFFSET(GCproto, k, 32);
AZEX_OFFSET(GCproto, sizekn, 36);
AZEX_OFFSET(GCproto, trace, 40);
AZEX_OFFSET(GCproto, sizept, 44);
AZEX_OFFSET(GCproto, chunkname, 48);
AZEX_OFFSET(GCproto, firstline, 52);
AZEX_OFFSET(GCproto, numline, 56);
AZEX_OFFSET(GCproto, lineinfo, 60);
AZEX_OFFSET(GCproto, uvinfo, 64);
AZEX_OFFSET(GCproto, varinfo, 68);
AZEX_OFFSET(LexState, L, 4);
AZEX_OFFSET(LexState, p, 24);
AZEX_OFFSET(LexState, pe, 28);
AZEX_OFFSET(LexState, lastline, 72);
AZEX_OFFSET(LexState, chunkname, 76);
AZEX_OFFSET(LexState, chunkarg, 80);
AZEX_OFFSET(LexState, level, 108);
AZEX_OFFSET(lua_State, top, 20);
AZEX_OFFSET(lua_State, stack, 28);
AZEX_OFFSET(GCtab, array, 8);
#undef AZEX_OFFSET
#endif
