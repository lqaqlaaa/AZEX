/* Portable equivalents of the 32-bit Windows intrinsics used by jspzyhl. */
#ifndef AZEX_COMPAT_H
#define AZEX_COMPAT_H
#include <stdint.h>
static inline uint32_t _byteswap_ulong(uint32_t x) { return __builtin_bswap32(x); }
static inline uint32_t _rotl(uint32_t x, int count) {
  unsigned int n = (unsigned int)count & 31;
  return (x << n) | (x >> ((0u - n) & 31));
}
static inline uint32_t _rotr(uint32_t x, int count) {
  unsigned int n = (unsigned int)count & 31;
  return (x >> n) | (x << ((0u - n) & 31));
}
static inline unsigned char _BitScanReverse(unsigned int *index, uint32_t mask) {
  if (!mask) return 0;
  *index = 31u - (unsigned int)__builtin_clz(mask);
  return 1;
}
#endif
