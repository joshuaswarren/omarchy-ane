// Copyright © 2026 Joshua Warren / omarchy-ane contributors.
// SPDX-License-Identifier: MIT
//
// NEON silu(gate)*up bridge for the 2-eval envelope prefill path:
// gu[S,1024] fp16 (gate at cols 0..511, up at 512..1023) -> xp[S,512] fp16.
// Math runs in fp32 (load-widening vcvt, RNE narrowing store), matching the
// numpy fp32 bridge it replaces inside fp16 output rounding.
//
// Build: cc -O3 -mcpu=native -shared -fPIC -o swiglu_bridge.so swiglu_bridge.c

#include <arm_neon.h>
#include <stdint.h>

// Cephes-style expf: range-reduce x = n*ln2 + r (|r| <= ln2/2), degree-8
// Taylor on r, rescale by 2^n through the exponent field. ~1 ulp in fp32.
static inline float32x4_t vexp_f32(float32x4_t x) {
    x = vmaxq_f32(x, vdupq_n_f32(-87.3f));
    x = vminq_f32(x, vdupq_n_f32(87.3f));
    float32x4_t nf = vrndnq_f32(vmulq_f32(x, vdupq_n_f32(1.4426950408889634f)));
    float32x4_t r = vmlsq_f32(x, nf, vdupq_n_f32(0.693359375f));
    r = vmlsq_f32(r, nf, vdupq_n_f32(-2.12194440e-4f));
    float32x4_t p = vdupq_n_f32(1.9875691500e-4f);
    p = vfmaq_f32(vdupq_n_f32(1.3981999507e-3f), p, r);
    p = vfmaq_f32(vdupq_n_f32(8.3334519073e-3f), p, r);
    p = vfmaq_f32(vdupq_n_f32(4.1665795894e-2f), p, r);
    p = vfmaq_f32(vdupq_n_f32(1.6666665459e-1f), p, r);
    p = vfmaq_f32(vdupq_n_f32(5.0000001201e-1f), p, r);
    p = vfmaq_f32(vdupq_n_f32(1.0f), p, r);
    p = vfmaq_f32(vdupq_n_f32(1.0f), p, r);
    int32x4_t mm = vshlq_n_s32(vaddq_s32(vcvtq_s32_f32(nf), vdupq_n_s32(127)), 23);
    return vmulq_f32(p, vreinterpretq_f32_s32(mm));
}

static inline float32x4_t silu4(float32x4_t g, float32x4_t u) {
    float32x4_t denom = vaddq_f32(vdupq_n_f32(1.0f), vexp_f32(vnegq_f32(g)));
    return vmulq_f32(vdivq_f32(g, denom), u);
}

void swiglu_bridge_fp16(const uint16_t* gu, uint16_t* xp, long rows) {
    for (long r = 0; r < rows; ++r) {
        const uint16_t* g = gu + r * 1024;
        const uint16_t* u = g + 512;
        uint16_t* o = xp + r * 512;
        for (int i = 0; i < 512; i += 8) {
            float16x8_t gh = vreinterpretq_f16_u16(vld1q_u16(g + i));
            float16x8_t uh = vreinterpretq_f16_u16(vld1q_u16(u + i));
            float32x4_t g0 = vcvt_f32_f16(vget_low_f16(gh));
            float32x4_t g1 = vcvt_f32_f16(vget_high_f16(gh));
            float32x4_t u0 = vcvt_f32_f16(vget_low_f16(uh));
            float32x4_t u1 = vcvt_f32_f16(vget_high_f16(uh));
            float16x4_t y0 = vcvt_f16_f32(silu4(g0, u0));
            float16x4_t y1 = vcvt_f16_f32(silu4(g1, u1));
            vst1q_u16(o + i, vreinterpretq_u16_f16(vcombine_f16(y0, y1)));
        }
    }
}
