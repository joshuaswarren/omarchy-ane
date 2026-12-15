// Bit-exactness test: NEON lut_swiglu_bridge_f32 vs the scalar oracle
// it replaced. Covers every f16 bit pattern as a LUT index plus NaN,
// inf, denormal and sign variants in the up half.
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

void lut_swiglu_bridge_f32(const uint16_t*, const float*, uint16_t*, long, long);

static inline uint16_t narrow_nan32(float v) {
    uint32_t b; memcpy(&b, &v, 4);
    uint16_t m = (uint16_t)((b >> 13) & 0x3ff);
    return (uint16_t)(((b >> 16) & 0x8000) | 0x7c00 | (m ? m : 1));
}
static void oracle(const uint16_t* gu, const float* lut, uint16_t* xp,
                   long rows, long xp_stride) {
    for (long r = 0; r < rows; ++r) {
        const uint16_t* g = gu + r * 1024;
        const uint16_t* u = g + 512;
        uint16_t* o = xp + r * xp_stride;
        for (int i = 0; i < 512; ++i) {
            _Float16 uh; memcpy(&uh, u + i, 2);
            float a = lut[g[i]], ud = (float)uh;
            if (a != a) { o[i] = narrow_nan32(a); continue; }
            if (ud != ud) { o[i] = narrow_nan32(ud); continue; }
            float p = a * ud;
            if (p == p) { _Float16 v = (_Float16)p; memcpy(o + i, &v, 2); }
            else o[i] = narrow_nan32(p);
        }
    }
}

int main(void) {
    enum { ROWS = 128 };
    static float lut[65536];
    static uint16_t gu[ROWS * 1024], xp_a[ROWS * 1024], xp_b[ROWS * 1024];
    uint32_t st = 0x12345678u;
    // LUT: realistic silu values + injected NaN/inf payloads
    for (int i = 0; i < 65536; ++i) {
        st = st * 1664525u + 1013904223u;
        uint32_t pick = st >> 29;
        if (pick == 0) { uint32_t b = 0x7f800001u | (st & 0x3fffff); memcpy(lut + i, &b, 4); } // NaN payloads
        else if (pick == 1) { uint32_t b = 0x7f800000u | (st & 0x80000000u); memcpy(lut + i, &b, 4); } // inf
        else { lut[i] = ((float)(int)(st & 0xffff) - 32768.f) * 0.0001f; }
    }
    // Deterministic sweep: every gate lane is a distinct f16 pattern
    // (128 rows x 512 written lanes = all 65,536 patterns, no draws).
    for (long r = 0; r < ROWS; ++r)
        for (int i = 0; i < 512; ++i) {
            st = st * 1664525u + 1013904223u;
            gu[r * 1024 + i] = (uint16_t)(r * 512 + i);       // gate: LUT index, 0..65535 once each
            gu[r * 1024 + 512 + i] = (uint16_t)(st & 0xffff); // up: any f16 bits
        }
    oracle(gu, lut, xp_a, ROWS, 1024);
    lut_swiglu_bridge_f32(gu, lut, xp_b, ROWS, 1024);
    // Bridge writes only the first half of each row (gate half is input).
    long bad = 0;
    for (long r = 0; r < ROWS; ++r)
        for (int i = 0; i < 512; ++i) {
            long k = r * 1024 + i;
            if (xp_a[k] != xp_b[k]) {
                if (bad < 8) printf("mismatch @%ld: oracle=%04x neon=%04x\n", k, xp_a[k], xp_b[k]);
                ++bad;
            }
        }
    printf("%s: %ld mismatches over %ld written lanes (all 65536 f16 gate patterns)\n",
           bad ? "FAIL" : "PASS", bad, (long)ROWS * 512);
    return bad ? 1 : 0;
}
