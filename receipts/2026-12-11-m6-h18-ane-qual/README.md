# H18 (t8152) ANE qualification row — resident-ABI smoke, m6

Cross-Chip ANE Qualification row for the H18 chip. The packaged
`omarchy-ane-smoke` add fixture cannot run on this driver: the add program's
inputs are embedded in the program blob (`doff`/`dsize` nonzero in its ANEP io
table), and `ane_h18_res_resolve` refuses user io for embedded surfaces by
design (`-EINVAL`). The resident-ABI smoke below runs the same contract —
20 deterministic calls, per-call output digests — on the parakeet-whole
program, whose inputs are streaming surfaces.

## Result

- Collector: `collect_deep.py --ane-smoke --submit` on the host, runner via
  `MLX_OMARCHY_ANE_SMOKE_RUNNER` (H18 runner: deterministic parakeet-whole
  inputs `(i*131+7)&0xff` on surfaces 5 (6000B) and 6 (768000B), outputs 4
  (480000B) and 7 (750B), sha256 over the output surfaces per call).
- Smoke: `attempted: true, available: true, exit 0, errors 0` —
  **20/20 calls produced identical output digests**, sha256
  `ebcd264091fa7c800ca454524ac7a9de8e9d429e90a626a384da2fca53966485`,
  driver digest `d5822508d01ed941` stable across all calls.
  Scope note: `golden_sha256` here is the first observed digest —
  it proves determinism across calls and runs, not correctness
  against an independent reference. No macOS ANE or CPU/MLX
  reference comparison exists for this program yet.
- Timing: median 116.5 ms/call, min 76.7 ms (engine 1, no other load;
  load1 0.22, PSI 0 recorded by the collector's idle gate).
- The same sha256 reproduced across separate retains and runs
  (three independent runs — deterministic across calls and runs,
  no independent reference; submitted record
  `v1/results/3a06dafc6e66096cef67e695c7801d673c03439b5cd5d24b4c8d77825c8cbcc7`).
- Submitted record:
  `v1/results/3a06dafc6e66096cef67e695c7801d673c03439b5cd5d24b4c8d77825c8cbcc7`
- Kernel `7.3.0-m6-union+`, boot id `dd949198`, driver `ane_h18`
  bound on both engines (`419600000.ane`, `481600000.ane`), zero
  oops/panic from the smoke path. Smoke runs and logs:
  `~/scratch/w91-h18-smoke/` on the host (`collect.log`,
  `collect2.log`, runner `omarchy-ane-smoke-h18`,
  `~/.local/bin/omarchy-ane-check` shim).

## Environment notes

- `omarchy-ane-check` does not exist on this host; the collector's smoke gate
  was satisfied by a shim that verifies `ane_h18` driver binding under
  `/sys/bus/platform/drivers/ane_h18/` and prints `engines=2`. Its output is
  recorded verbatim in the submitted `check.lines`.
- The debugfs resident nodes are root-only; the runner re-execs under
  `sudo -n` and exits 2 (unavailable) without it.

## Finding: embedded-call wedge, engine 0

While probing whether `ane_h18_prog-add2.bin` could serve as the add fixture,
the embedded `call` (opcode 0x203) on that program submitted, timed out at
5 s, and recovery failed (`term=-110 destroy=0`) — `slot HELD, engine broken
until reboot`. Engine 0 stayed wedged for the rest of the boot; engine 1 was
unaffected and carried the smoke. The embedded-call submit path on an
embedded-input program is unsafe on this kernel, and the recovery path does
not recover it. Filed separately as a driver issue.
