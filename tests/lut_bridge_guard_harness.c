// Copyright © 2026 Joshua Warren / omarchy-ane contributors.
// SPDX-License-Identifier: MIT
//
// PROT_NONE guard-page harness for lut_bridge.c, built for aarch64 and
// run under qemu-aarch64. The gu surface is mmap'd so its last byte sits
// immediately before a PROT_NONE page: the NEON pair loader must never
// read past the final u16 of the final 1024-u16 row (the old vld1_u16
// read 4 bytes into the guard). Output is compared bit-exact against
// the per-lane scalar lane_f64 reference for S=128 and S=144.
//
// Build (from repo root):
//   aarch64-linux-gnu-gcc -O2 -I tools/qwen4 \
//       -o guard_neon  tests/lut_bridge_guard_harness.c -lm
//   aarch64-linux-gnu-gcc -O2 -DQWEN4_BRIDGE_SCALAR -I tools/qwen4 \
//       -o guard_scalar tests/lut_bridge_guard_harness.c -lm
//   qemu-aarch64 -L /usr/aarch64-linux-gnu ./guard_neon 128 out128.bin
//   qemu-aarch64 -L /usr/aarch64-linux-gnu ./guard_neon 144 out144.bin
// (scalar build likewise; "OK" on stdout + exit 0 = no SIGSEGV,
// bit-exact vs lane_f64.)

#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <math.h>

#include "lut_bridge.c"

#define ROW_U16 1024
#define PAGE 4096

static uint64_t rng_state = 0x9e3779b97f4a7c15ULL;
static uint64_t rng_next(void) {
    uint64_t z = (rng_state += 0x9e3779b97f4a7c15ULL);
    z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9ULL;
    z = (z ^ (z >> 27)) * 0x94d049bb133111ebULL;
    return z ^ (z >> 31);
}

/* RW region of `bytes`, followed by one PROT_NONE page. Returns the RW
   base; the guard page starts at base + bytes_rounded... we map
   bytes + PAGE and mprotect the tail page so the usable surface ends
   exactly on a page boundary only when bytes % PAGE == 0 -- so round
   the request up and hand back a base such that base+bytes is the
   last readable byte before PROT_NONE. Simplest: allocate bytes+PAGE,
   mprotect [base+bytes, base+bytes+PAGE) PROT_NONE requires bytes
   page-aligned; S*ROW_U16*2 is always a multiple of 4096 for
   S in {128,144}? 128*2048=256KiB yes; 144*2048=288KiB yes. */
static uint16_t *map_guarded(size_t bytes) {
    if (bytes % PAGE != 0) {
        fprintf(stderr, "guard harness needs page-multiple size\n");
        exit(2);
    }
    size_t total = bytes + PAGE;
    char *p = mmap(NULL, total, PROT_READ | PROT_WRITE,
                   MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (p == MAP_FAILED) { perror("mmap"); exit(2); }
    if (mprotect(p + bytes, PAGE, PROT_NONE) != 0) {
        perror("mprotect"); exit(2);
    }
    return (uint16_t *)p;
}

static void fill_gu(uint16_t *gu, long rows) {
    for (long i = 0; i < rows * ROW_U16; ++i) {
        uint16_t b = (uint16_t)rng_next();
        /* sprinkle non-finite / denormal patterns like the numpy tests */
        switch (i % 977) {
        case 0: b = 0x7c00; break;  /* +inf */
        case 1: b = 0xfc00; break;  /* -inf */
        case 2: b = 0x7e00; break;  /* NaN */
        case 3: b = 0x0001; break;  /* denormal */
        default: break;
        }
        gu[i] = b;
    }
}

static double *make_lut(void) {
    double *lut = malloc(65536 * sizeof(double));
    if (!lut) { perror("malloc"); exit(2); }
    for (long i = 0; i < 65536; ++i) {
        _Float16 h;
        uint16_t b = (uint16_t)i;
        memcpy(&h, &b, 2);
        double g = (double)h;
        lut[i] = g / (1.0 + exp(-g));
    }
    return lut;
}

int main(int argc, char **argv) {
    if (argc != 3) {
        fprintf(stderr, "usage: %s ROWS OUTFILE\n", argv[0]);
        return 2;
    }
    long S = atol(argv[1]);
    if (S != 128 && S != 144) {
        fprintf(stderr, "ROWS must be 128 or 144\n");
        return 2;
    }

    size_t gu_bytes = (size_t)S * ROW_U16 * sizeof(uint16_t);
    uint16_t *gu = map_guarded(gu_bytes);
    uint16_t *xp = map_guarded(gu_bytes);
    double *lut = make_lut();

    fill_gu(gu, S);
    memset(xp, 0xAA, gu_bytes);

    /* scalar reference over the first 512 lanes of every row */
    uint16_t *ref = malloc((size_t)S * 512 * sizeof(uint16_t));
    if (!ref) { perror("malloc"); exit(2); }
    for (long r = 0; r < S; ++r) {
        const uint16_t *g = gu + r * ROW_U16;
        const uint16_t *u = g + 512;
        for (long i = 0; i < 512; ++i)
            ref[r * 512 + i] = lane_f64(g, u, lut, i);
    }

    lut_swiglu_bridge_f64(gu, lut, xp, S, ROW_U16);
    /* also cover the strided entry point on the same guarded layout */
    lut_swiglu_bridge_f64s(gu, lut, xp, S, ROW_U16, ROW_U16);

    long mism = 0;
    for (long r = 0; r < S; ++r)
        for (long i = 0; i < 512; ++i)
            if (xp[r * ROW_U16 + i] != ref[r * 512 + i])
                ++mism;

    FILE *f = fopen(argv[2], "wb");
    if (!f) { perror("fopen"); return 2; }
    for (long r = 0; r < S; ++r)
        fwrite(xp + r * ROW_U16, sizeof(uint16_t), 512, f);
    fclose(f);

    printf("S=%ld mism=%ld\n", S, mism);
    return mism == 0 ? 0 : 1;
}
