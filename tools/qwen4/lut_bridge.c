// Copyright © 2026 Joshua Warren / omarchy-ane contributors.
// SPDX-License-Identifier: MIT
//
// Fused silu-LUT * up bridge for the envelope MLP block paths.
// xp[r,i] = fp16(lut[bits(gu[r,i])] * gu[r,512+i]) in a single pass
// over the gu output with no fp temporaries -- the bit-identical
// replacement for the np.take(lut) + np.multiply + strided-store
// ufunc chain in session_wide_block.py (fp64 LUT) and
// verify_batch_k.py (fp32 LUT). The LUT contents stay the caller's
// problem: each caller tables silu over all 65536 fp16 patterns with
// the same ufunc chain it always used, so NaN/inf patterns and the
// fp32/fp64 product rounding are unchanged.
//
// _Float16 converts compile to single-step fcvt on aarch64
// (round-to-nearest-even, matching numpy's fp64->fp16 and fp32->fp16
// casts) -- except NaN, where fcvt emits the canonical qNaN and numpy
// narrows the wide NaN's payload instead. numpy's multiply also
// propagates the first NaN operand's payload where hardware fmul
// canonicalizes, so NaN lanes are narrowed from the operand that
// numpy's product would carry, keeping every lane bit-identical.
//
// Build: cc -O3 -mcpu=native -shared -fPIC -o lut_bridge.so lut_bridge.c

#include <stdint.h>
#include <string.h>

static inline uint16_t narrow_nan64(double v) {
    uint64_t b;
    memcpy(&b, &v, 8);
    uint16_t m = (uint16_t)((b >> 42) & 0x3ff);
    return (uint16_t)((b >> 48) & 0x8000) | 0x7c00 | (m ? m : 1);
}

static inline uint16_t narrow_nan32(float v) {
    uint32_t b;
    memcpy(&b, &v, 4);
    uint16_t m = (uint16_t)((b >> 13) & 0x3ff);
    return (uint16_t)((b >> 16) & 0x8000) | 0x7c00 | (m ? m : 1);
}

void lut_swiglu_bridge_f64(const uint16_t* gu, const double* lut,
                           uint16_t* xp, long rows, long xp_stride) {
    for (long r = 0; r < rows; ++r) {
        const uint16_t* g = gu + r * 1024;
        const uint16_t* u = g + 512;
        uint16_t* o = xp + r * xp_stride;
        for (int i = 0; i < 512; ++i) {
            _Float16 uh;
            memcpy(&uh, u + i, 2);
            double a = lut[g[i]], ud = (double)uh;
            if (a != a) {
                o[i] = narrow_nan64(a);
                continue;
            }
            if (ud != ud) {
                o[i] = narrow_nan64(ud);
                continue;
            }
            double p = a * ud;
            if (p == p) {
                _Float16 v = (_Float16)p;
                memcpy(o + i, &v, 2);
            } else {
                o[i] = narrow_nan64(p);
            }
        }
    }
}

void lut_swiglu_bridge_f32(const uint16_t* gu, const float* lut,
                           uint16_t* xp, long rows, long xp_stride) {
    for (long r = 0; r < rows; ++r) {
        const uint16_t* g = gu + r * 1024;
        const uint16_t* u = g + 512;
        uint16_t* o = xp + r * xp_stride;
        for (int i = 0; i < 512; ++i) {
            _Float16 uh;
            memcpy(&uh, u + i, 2);
            float a = lut[g[i]], ud = (float)uh;
            if (a != a) {
                o[i] = narrow_nan32(a);
                continue;
            }
            if (ud != ud) {
                o[i] = narrow_nan32(ud);
                continue;
            }
            float p = a * ud;
            if (p == p) {
                _Float16 v = (_Float16)p;
                memcpy(o + i, &v, 2);
            } else {
                o[i] = narrow_nan32(p);
            }
        }
    }
}
