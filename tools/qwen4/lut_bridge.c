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

static inline uint16_t lane_f64(const uint16_t* g, const uint16_t* u,
                                const double* lut, long i) {
    /* The scalar per-lane op, shared by the fallback and the NEON
       fixup path so NaN payloads stay narrowed the numpy way. */
    _Float16 uh;
    memcpy(&uh, u + i, 2);
    double a = lut[g[i]], ud = (double)uh;
    if (a != a) return narrow_nan64(a);
    if (ud != ud) return narrow_nan64(ud);
    double p = a * ud;
    if (p == p) {
        _Float16 v = (_Float16)p;
        uint16_t b;
        memcpy(&b, &v, 2);
        return b;
    }
    return narrow_nan64(p);
}

#if defined(__aarch64__) && !defined(QWEN4_BRIDGE_SCALAR)
#include <arm_neon.h>

/* 2 lanes at a time: gather lut[] scalar (data-dependent indices --
   no way around it), convert up f16->f64 with one vcvt (exact, and
   identical to the scalar (double)_Float16 widen), multiply
   vectorized (IEEE fp64, same as scalar), narrow f64->f16 with one
   vcvt (round-to-nearest-even, same as the scalar cast). NaN lanes are
   rare; any pair containing one falls back to the per-lane scalar op
   so NaN payload narrowing matches the original bit-for-bit. */
/* GCC's arm_neon.h does not declare the f16<->f64 converts, so emit
   the same FCVT the scalar casts compile to (round-to-nearest-even)
   through 64-bit containers. f16->f64 is exact either way, so the
   widen is bit-identical; f64->f16 must be a single-step RNE cast. */
/* FCVTL widens f16->f32->f64 in two exact steps (f16 and f32 are both
   exactly representable in f64), so the vector widen is bit-identical
   to the scalar (double)_Float16 cast. AArch64 has no vector f64->f16
   narrowing, so the store stays a per-lane scalar FCVT
   (round-to-nearest-even, as before). */
static inline float64x2_t f16_pair_to_f64(const uint16_t* u) {
    /* Exact 32-bit load: vld1_u16 reads 8 bytes, which runs 4 bytes
       past the end of a tightly page-aligned 1024-u16 row at i=510
       (u16 lanes 510-513 cross the row boundary). The pair only
       needs lanes 510-511, so load exactly those 4 bytes. */
    uint32_t w;
    memcpy(&w, u, 4);
    uint16x4_t uv = vreinterpret_u16_u32(vdup_n_u32(w));
    float32x4_t uf;
    __asm__("fcvtl %0.4s, %1.4h" : "=w"(uf) : "w"(uv));
    float64x2_t r;
    __asm__("fcvtl %0.2d, %1.2s" : "=w"(r) : "w"(vget_low_f32(uf)));
    return r;
}

static inline uint16_t f64_to_f16_bits(double p) {
    _Float16 v = (_Float16)p;
    uint16_t b;
    memcpy(&b, &v, 2);
    return b;
}

static inline void pair_f64(const uint16_t* g, const uint16_t* u,
                            const double* lut, uint16_t* o, long i) {
    float64x2_t a = {lut[g[i]], lut[g[i + 1]]};
    float64x2_t ud = f16_pair_to_f64(u + i);
    float64x2_t p = vmulq_f64(a, ud);
    uint64x2_t ok = vandq_u64(vceqq_f64(a, a),
                    vandq_u64(vceqq_f64(ud, ud), vceqq_f64(p, p)));
    if (__builtin_expect(vgetq_lane_u64(ok, 0) == 0
                          || vgetq_lane_u64(ok, 1) == 0, 0)) {
        o[i] = lane_f64(g, u, lut, i);
        o[i + 1] = lane_f64(g, u, lut, i + 1);
        return;
    }
    o[i] = f64_to_f16_bits(vgetq_lane_f64(p, 0));
    o[i + 1] = f64_to_f16_bits(vgetq_lane_f64(p, 1));
}
#endif

void lut_swiglu_bridge_f64(const uint16_t* gu, const double* lut,
                           uint16_t* xp, long rows, long xp_stride) {
    for (long r = 0; r < rows; ++r) {
        const uint16_t* g = gu + r * 1024;
        const uint16_t* u = g + 512;
        uint16_t* o = xp + r * xp_stride;
#if defined(__aarch64__) && !defined(QWEN4_BRIDGE_SCALAR)
        long i = 0;
#if !defined(QWEN4_BRIDGE_PAIR) && !defined(QWEN4_BRIDGE_X8)
        /* 16 lanes per iteration: eight independent pair_f64 calls give
           the LUT gathers (scalar, data-dependent, the throughput
           bound) sixteen loads of ILP. Every lane runs the identical
           per-lane op as the 2-lane loop below -- only the scheduling
           interleaves, so the output is bit-identical. -DQWEN4_BRIDGE_
           X8 keeps the 8-lane loop and -DQWEN4_BRIDGE_PAIR the 2-lane
           loop as ABBA arms. Each pair still loads exactly 4 bytes at
           u+i (the last pair of an iteration reads u+i+14..u+i+15,
           inside the 512-lane up half), so no over-wide access at row
           ends (guard-page tested). */
        for (; i + 16 <= 512; i += 16) {
            pair_f64(g, u, lut, o, i);
            pair_f64(g, u, lut, o, i + 2);
            pair_f64(g, u, lut, o, i + 4);
            pair_f64(g, u, lut, o, i + 6);
            pair_f64(g, u, lut, o, i + 8);
            pair_f64(g, u, lut, o, i + 10);
            pair_f64(g, u, lut, o, i + 12);
            pair_f64(g, u, lut, o, i + 14);
        }
#elif !defined(QWEN4_BRIDGE_PAIR)
        /* 8 lanes per iteration (the -DQWEN4_BRIDGE_X8 ABBA arm): four
           independent pair_f64 calls. Same per-lane op, bit-identical. */
        for (; i + 8 <= 512; i += 8) {
            pair_f64(g, u, lut, o, i);
            pair_f64(g, u, lut, o, i + 2);
            pair_f64(g, u, lut, o, i + 4);
            pair_f64(g, u, lut, o, i + 6);
        }
#endif
        for (; i < 512; i += 2)
            pair_f64(g, u, lut, o, i);
#else
        for (int i = 0; i < 512; ++i)
            o[i] = lane_f64(g, u, lut, i);
#endif
    }
}

/* Strided variant: same per-lane op as lut_swiglu_bridge_f64, but the gu
   rows are gu_stride f16 elements apart, for packs whose output surface
   is padded wider than the logical 1024-lane row (e.g. envpack_gu128's
   2048-wide dst). Bit-identical to the numpy fallback on every lane. */
void lut_swiglu_bridge_f64s(const uint16_t* gu, const double* lut,
                            uint16_t* xp, long rows, long gu_stride,
                            long xp_stride) {
    for (long r = 0; r < rows; ++r) {
        const uint16_t* g = gu + r * gu_stride;
        const uint16_t* u = g + 512;
        uint16_t* o = xp + r * xp_stride;
#if defined(__aarch64__) && !defined(QWEN4_BRIDGE_SCALAR)
        long i = 0;
#if !defined(QWEN4_BRIDGE_PAIR) && !defined(QWEN4_BRIDGE_X8)
        /* 16 lanes per iteration: eight independent pair_f64 calls, same
           per-lane op as the 2-lane loop -- only the scheduling
           interleaves, so the output is bit-identical. Each pair loads
           exactly 4 bytes at u+i, so no over-wide access at row ends
           (guard-page tested). */
        for (; i + 16 <= 512; i += 16) {
            pair_f64(g, u, lut, o, i);
            pair_f64(g, u, lut, o, i + 2);
            pair_f64(g, u, lut, o, i + 4);
            pair_f64(g, u, lut, o, i + 6);
            pair_f64(g, u, lut, o, i + 8);
            pair_f64(g, u, lut, o, i + 10);
            pair_f64(g, u, lut, o, i + 12);
            pair_f64(g, u, lut, o, i + 14);
        }
#elif !defined(QWEN4_BRIDGE_PAIR)
        for (; i + 8 <= 512; i += 8) {
            pair_f64(g, u, lut, o, i);
            pair_f64(g, u, lut, o, i + 2);
            pair_f64(g, u, lut, o, i + 4);
            pair_f64(g, u, lut, o, i + 6);
        }
#endif
        for (; i < 512; i += 2)
            pair_f64(g, u, lut, o, i);
#else
        for (int i = 0; i < 512; ++i)
            o[i] = lane_f64(g, u, lut, i);
#endif
    }
}

static inline uint16_t lane_f32(const uint16_t* g, const uint16_t* u,
                                const float* lut, long i) {
    /* The scalar per-lane op, shared by the fallback and the NEON
       fixup path so NaN payloads stay narrowed the numpy way. */
    _Float16 uh;
    memcpy(&uh, u + i, 2);
    float a = lut[g[i]], ud = (float)uh;
    if (a != a) return narrow_nan32(a);
    if (ud != ud) return narrow_nan32(ud);
    float p = a * ud;
    if (p == p) {
        _Float16 v = (_Float16)p;
        uint16_t b;
        memcpy(&b, &v, 2);
        return b;
    }
    return narrow_nan32(p);
}

#if defined(__aarch64__)
#include <arm_neon.h>

/* 4 lanes at a time: gather lut[] scalar (data-dependent indices --
   no way around it), convert up f16->f32 and back in one vcvt pair,
   multiply vectorized. NaN lanes are rare; any quad containing one
   falls back to the per-lane scalar op so NaN payload narrowing
   matches the original bit-for-bit. */
static inline void quad_f32(const uint16_t* g, const uint16_t* u,
                            const float* lut, uint16_t* o, long i) {
    float32x4_t a = {lut[g[i]], lut[g[i + 1]], lut[g[i + 2]], lut[g[i + 3]]};
    float32x4_t ud = vcvt_f32_f16(vld1_f16((const float16_t*)(u + i)));
    float32x4_t p = vmulq_f32(a, ud);
    uint32x4_t ok = vandq_u32(vceqq_f32(a, a),
                    vandq_u32(vceqq_f32(ud, ud), vceqq_f32(p, p)));
    if (__builtin_expect(vminvq_u32(ok) == 0, 0)) {
        for (int j = 0; j < 4; ++j)
            o[i + j] = lane_f32(g, u, lut, i + j);
        return;
    }
    vst1_f16((float16_t*)(o + i), vcvt_f16_f32(p));
}
#endif

void lut_swiglu_bridge_f32(const uint16_t* gu, const float* lut,
                           uint16_t* xp, long rows, long xp_stride) {
    for (long r = 0; r < rows; ++r) {
        const uint16_t* g = gu + r * 1024;
        const uint16_t* u = g + 512;
        uint16_t* o = xp + r * xp_stride;
#if defined(__aarch64__)
        for (int i = 0; i < 512; i += 4)
            quad_f32(g, u, lut, o, i);
#else
        for (int i = 0; i < 512; ++i)
            o[i] = lane_f32(g, u, lut, i);
#endif
    }
}
