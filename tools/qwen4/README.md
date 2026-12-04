# Qwen4-35B-A3B hybrid ANE acceleration: runtime harness + probe battery (w7M)

What this tree contains: the runtime scripts, the persistent runner, the
binding patch and the probe battery behind the first verified Apple-Neural-
Engine numbers for real Qwen4-35B-A3B weights on Apple-silicon Linux
(16-inch M1 Max, T6001, in-tree ane.ko, /dev/accel/accel0), compiled with
the mil-hwx-compiler build-4515672 (Nov 28) H13 target.

## Verified headline (2026-12-04, 16-inch M1 Max MacBook Pro)

- The shared-expert MLP of layers.0 (gate/up 512x2048, down 2048x512, bf16
  weights fetched from the HF safetensors shards) compiled to 12 single-
  program H13 packages (4 K-chunks each for gate and up, 4 N-split programs
  for down) verifies numerically against a float64 reference at the fp16
  rounding floor: max abs diff gate 0.000716, up 0.000745, down 0.001424.
- Warmed steady-state device time (ane-run --repeat 40, 40-sample means):
  gate 0.336 ms + up 0.321 ms + down 0.323 ms = 0.98 ms per MLP on the ANE.
- The GPU comparison on the same host (mlx, same shapes): 1.52 ms/iter.
  The ANE is ~1.55x faster than the GPU on the decode-shape dense MLP.
- The concurrent GPU+ANE overlap (matched 4-arm interleaved ABBA, both
  streams warmed, matched work): sequential 734.5 ms vs concurrent 436.2 ms
  = 40.6 percent wall-time saving, the GPU at 84-97 percent of its
  alone-speed under the concurrency (reported as measured).
- The persistent in-process runner (no ane-run spawns; 12 programs resident
  through the libane Python binding with the sparse 64-byte-channel packing
  patch): 1.803 ms per MLP pass wall = 10.6x over the spawn-bound path.

## Files

- run_chunks.py / run_w7.py: compile-stage helpers and the verified
  12-program MLP walk (the fp16-floor numerics gate).
- persistent2.py: the in-process persistent runner (PR 2 core).
- binding_patched.py: the sparse 64-byte-channel packing patch for the
  upstream Python binding (the upstream dense packing under-allocates the
  H13 surfaces 16x).
- gpu_abba.py / ane_loop.py / overlap2.py: the 4-arm interleaved ABBA
  overlap measurement.
- hybrid40.py: the 40-layer hybrid decode structure (the GPU routed
  experts + the ANE shared expert per layer, concurrent).
- probe4.py / probe11.py: the unit-vector matrix-recovery probes used to
  characterize the H13 constant-region/relocation numeric mismatch at the
  2048/8192-output shapes (the open issue behind the mil-hwx-compiler PR).

## The open issue (the mil-hwx-compiler side)

The current mil-hwxc tip rejects the October blob-header format outright
and emits H13 packages whose constants the device computes differently
than the embedded bytes at the 2048/8192-output shapes (probe4.py recovers
the program's effective matrix M by unit-vector probing: M is
deterministic, linear within fp16 noise, exact on zero input, and matches
no window of the supplied weights). The build-4515672 compiler (Nov 28)
produces loadable, numerically-correct packages and is the working path
used here. The blob-header compatibility restore plus the
constant-region/relocation investigation (encodeMatvec's relocations at
0x74 + i*4, bindTasks, and the ane-run upload path) is the compiler-side
PR.

## The single-engine baseline for the M6 dual-ANE A/B

w73's dual-ANE M6 bring-up will A/B the gate/up engine split against the
single-engine numbers above, both arms through the build-4515672 compiler.
