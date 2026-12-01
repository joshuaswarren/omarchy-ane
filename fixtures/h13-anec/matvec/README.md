# H13 matvec fixture

`program-0.anec` is a 529,024-byte H13 fp16 matvec program (K = N = 512, one task
descriptor) compiled by the MIT-licensed `mil-hwx-compiler` (`h13-source-qualified`
encoder, source `matmul(x[1,512], w[512,512], transpose_y)`). These are the exact
bytes device-verified on an M1 Max (T6001) on 2026-10-12:
512 of 512 output lanes inside the 2 ulp / 4 condition-unit band, padding zero,
largest absolute difference from the float64 reference 0.00755. Receipt:
mil-hwx-compiler `receipts/2026-10-13-h13-matvec-k512-m1max/README.md`.
The same bytes recompile deterministically from the pinned weights seed
(`K * 100003 + N` via `receipts/2026-10-11-h14-matvec-m2/make_matvec.py`).

Layout follows the H13 channel convention (like `../add`): each fp16 value sits in
its own 64-byte plane; input on channel 5 and output on channel 4 are nchw
`[1, 512, 1, 1, 64, 64]` (32,768-byte surfaces). The 512x512 fp16 weights are
embedded in the 524,288-byte constant section (offset 640 into the package), so no
separate weights file is shipped. Do NOT use `ane-run --check matvec` (H14 dense
layout); use the channel-layout gate `mil-hwx-compiler/tests/hardware/gate_h13_matvec.py`.

SHA-256 (see `SHA256SUMS`): program `3128f95559d3b758c416e34728aa534fc93d2b3d9e6c9875d64d75718daabd9a`.

## compiler-manifest.json

Verbatim mil-hwxc output manifest for this program (`schema mil-hwxc.h13-anec-package.v2`).
