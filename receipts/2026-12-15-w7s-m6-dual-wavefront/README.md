# M6 dual-ANE deep-burst wavefront: 2.13x + callm partial-burst digest fix

Lane: w7S. Date: 2026-12-15. Host: [LIVE] M6 dual-ANE (t8152,
7.3.0-m6-union+, ane_h18 w91 callm build sha256 70705ad3…,
`pmc_floor=0`, RX 7600 eGPU under `amdgpu dc=0`).

## What this adds

- `ane/h18/ane_h18_main.c`: `ane_h18_res_callm_exec`'s output-sync +
  digest loop iterated `n` slots, but a mid-burst submit refusal
  breaks with `submitted < n` - the digest then hashed stale surfaces
  of programs that never ran, while the verb's reply still claimed
  `n=submitted`. The loop now iterates `submitted`. Reaches userspace
  as: `wavefront_calls` reads `n` and runs the refused suffix
  serially, so a partial burst used to return a wrong xor digest for
  work that executed correctly.
- `tools/ane_wavefront_bench.py`: spec-driven ABBA harness (serial
  call vs callm burst per engine, then single- vs dual-engine
  `parallel_wavefront`). Takes the w82 shexp manifest shape, asserts
  `xor(serial digests) == callm digest` before timing, refuses to
  report numbers on divergence.

## Measured (M6, 16-program bursts, 6-pair ABBA)

Workload: `~/scratch/w82-shexp-m64-fixture/blk0-gate-A` on the bench
host, 64 distinct ~1MB programs (addN0-15 slice per engine).

| arm | median wall | ratio |
|---|---|---|
| eng0 serial call ×16 | 5453 us | 1.000 |
| eng0 callm burst ×16 | 5284 us | 1.032 |
| dual parallel_wavefront (16+16) | 4964 us | **2.131** vs same 32-program work serial on eng0 |

- Parity: `serial_dgxor == callm_digest == 21680b7297cefd21`, n=16 -
  bit-identical burst.
- Dual arm won all 6 pairs (4.82-5.34ms vs 10.03-10.85ms).
- Raw: `/tmp/w7s-callm-abba.json` on the bench host.

## vs the w91 falsification (receipt 2026-12-12-w82-ane-wavefront-verify)

Consistent, not contradictory. w91 measured shallow arms (one ~341us
program per engine) where the host-poll-bound finish drain dominates:
near-parity idle, 29x collapse under a 2-thread CPU load. This run
pushes 16-program bursts (~5.3ms of exec each) - the drain cost is
amortized and the win approaches the 2x hardware ceiling. The
operating rule stands: dual-ANE wavefront pays when bursts are deep
and the host is not contended; the IRQ/waker finish path (#777,
reverted) is still the fix for CPU-loaded operation.

## Environment notes for future lanes

- The running .ko is the w91 callm build compiled against
  `7.3.0-11-1-ARCH` headers (NR_CPUS=64 vs union's 4096): its
  `pmc_work_end` passes `WORK_CPU_UNBOUND=64` to `add_timer_on`,
  OOB on a 4096-cpu kernel (identical signature to receipt
  2026-12-06-m6-nrcpus-oops). `pmc_floor=0` keeps `pmc_attach` from
  running, so `work_begin/end` return before `pmc_lock` and the
  corrupt site is dead code. A rebuild or immediate-patch is needed
  before `pmc_floor`/`pmc_hold_ms` can move off 0/N.
- `amdgpu dc=0` (modprobe.d, applied post-rootfs by the union bind
  unit) cleared the dc_fpu_begin OOPS that was hard-resetting the
  box 5-15 min into every union boot.
- Union boot drops uncommitted btrfs writes on VDM hard reset:
  `sync` and wait ~60s after every rootfs change before `reboot`.
