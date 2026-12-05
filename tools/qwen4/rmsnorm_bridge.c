// Copyright © 2026 Joshua Warren / omarchy-ane contributors.
// SPDX-License-Identifier: MIT
//
// NEON rms-norm for the envelope prefill feedback edge:
// src[S,2048] fp16 -> dst[S,2048] fp16 with
// dst = src / sqrt(mean(src^2) + eps) computed in fp32 (load-widening
// vcvt, RNE narrowing store). Not bit-identical to the numpy fp32
// renorm it replaces: the lane-wise accumulation orders adds
// differently than numpy's pairwise sum, so outputs agree within
// 1 fp16 ulp (measured 0.001953 max at |x| ~ 2 on M1 Max). Two
// passes per row.
//
// Build: cc -O3 -mcpu=native -shared -fPIC -o rmsnorm_bridge.so rmsnorm_bridge.c

#include <arm_neon.h>
#include <math.h>
#include <stdint.h>

void rmsnorm_bridge_fp16(const uint16_t* src, uint16_t* dst, long rows) {
    for (long r = 0; r < rows; ++r) {
        const uint16_t* x = src + r * 2048;
        uint16_t* o = dst + r * 2048;
        float32x4_t acc0 = vdupq_n_f32(0.0f), acc1 = vdupq_n_f32(0.0f);
        for (int i = 0; i < 2048; i += 8) {
            float16x8_t xh = vreinterpretq_f16_u16(vld1q_u16(x + i));
            float32x4_t x0 = vcvt_f32_f16(vget_low_f16(xh));
            float32x4_t x1 = vcvt_f32_f16(vget_high_f16(xh));
            acc0 = vfmaq_f32(acc0, x0, x0);
            acc1 = vfmaq_f32(acc1, x1, x1);
        }
        acc0 = vaddq_f32(acc0, acc1);
        float ms = vaddvq_f32(acc0) * (1.0f / 2048.0f);
        float32x4_t sc = vdupq_n_f32(1.0f / sqrtf(ms + 1e-6f));
        for (int i = 0; i < 2048; i += 8) {
            float16x8_t xh = vreinterpretq_f16_u16(vld1q_u16(x + i));
            float32x4_t x0 = vmulq_f32(vcvt_f32_f16(vget_low_f16(xh)), sc);
            float32x4_t x1 = vmulq_f32(vcvt_f32_f16(vget_high_f16(xh)), sc);
            vst1q_u16(o + i, vreinterpretq_u16_f16(
                vcombine_f16(vcvt_f16_f32(x0), vcvt_f16_f32(x1))));
        }
    }
}
