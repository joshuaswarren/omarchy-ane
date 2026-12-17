# M6 dual-ANE with plain calls: 2.06x on an ane_h18 module that has no callm, and the wavefront bench now falls back instead of failing

An M6 Mac mini (T8152, two ANE engines), kernel 7.3.0-m6-union+, boot 64fcdda3, the amdgpu modules blacklisted on the command line.

**Result.** Dual-engine against single-engine wavefront, 16 programs per engine, six alternating pairs, plain `call` on both sides:
dual 5193 us (median) against the same 32 calls serial on engine 0 at 10681 us, a ratio of **2.057x** as the bench prints it (ratio
of medians). The six per-pair ratios are 2.00, 1.96, 2.16, 2.11, 2.12 and 2.05 (median 2.08, range 1.96 to 2.16). In every pair each
engine's xor digest equals its own solo serial run; the bench refuses to report otherwise. The run exited 0 and the kernel log did not
change while it ran (`data/serial-mode/dmesg-delta.txt` is empty).

The filed prediction, written into the queue row before the run, was a ratio of 1.8x to 2.1x with every digest equal, rc 0 and a quiet
kernel log, and a falsifier of a ratio under 1.4x. It held. It came from the earlier 12-15 receipt on this machine (16 serial calls on one
engine took 5453 us, only 3% above the burst time, so the per-call cost of serial submission is small at this depth).

## Why the bench needed a change

The first attempt on this boot, with the bench as it stood, failed after printing `eng0: retained 16 handles`: the `callm` write to
the debugfs `resident` file returned `OSError: [Errno 22] Invalid argument` (`data/first-attempt-callm/bench.log`). The 16 serial calls that
run before it had succeeded, and the kernel log did not change, so this was a refused verb, not a driver event. The module loaded
on this boot (`/lib/modules/7.3.0-m6-union+/updates/ane_h18.ko`, sha256 prefix `95c5f3bd`, vermagic `7.3.0-m6-union+ SMP preempt
mod_unload aarch64`, `pmc_floor=0`) contains no `callm` string at all, although `ane/h18/ane_h18_main.c` on main implements the verb. It
is a different build from the one the 12-15 receipt measured.

`tools/ane_wavefront.py` already falls back to plain calls and reports `mode="serial"` when the kernel lacks `callm`. The bench did not:
its parity gate, its serial-against-burst ABBA and the single-engine baseline of its dual arm all called `callm` directly. Now:

- `callm_supported(res, hs)` sends a one-handle burst and reads EINVAL, ENOTTY and ENOSYS (the errnos `ane_wavefront` already treats as an
  old kernel) as "no callm"; any other failure propagates.
- With callm the bench is unchanged (the burst arms moved into `burst_arms()` verbatim) and the JSON gains `"mode": "callm"`.
- Without it the burst arms are skipped, both sides of the dual arm use plain calls, and before timing each engine's dual-arm xor digest
  is checked against that engine's own solo serial xor in every pair. A mismatch raises, and the handles are released. The JSON carries
  `"mode": "serial"` and `"dual_parity"`.

`tests/test_ane_wavefront_bench.py` runs the whole bench against fake engines: a callm-capable pair (the existing behaviour), a pair
that refuses callm with EINVAL (the failure above), a pair whose digest disagrees in one call (the bench must raise), and the probe's
errno handling. The first version of the disagreeing-digest fake flipped one bit on every call, and an even number of identical
flips cancels in an xor, so the test passed for the wrong reason; it now corrupts exactly one call. Removing the digest comparison from
the bench fails that test, and nothing else.

## What this does not show

- One boot, six pairs, 16 programs per engine, an otherwise idle host. The 2026-12-12 wavefront-verify receipt found the host-polled
  finish collapses under a two-thread CPU load; this receipt has no such arm.
- `callm_supported()` cannot tell a missing verb from a refused burst: EINVAL is also what a malformed burst returns, so a callm-capable
  kernel rejecting a valid one-handle burst would be reported as serial mode (the JSON says `"mode": "serial"`, so the receipt is not
  mislabelled, but a real fault would be masked). `ane_wavefront` already reads the same errnos this way. When the probe succeeds it
  also executes one program once before the parity gate.
- Plain calls reached about the same ratio as the burst did on 12-15 (2.033x and 2.131x), on a different module build. That does not say
  bursts are unnecessary: this depth hides the per-call cost, and the burst's advantage elsewhere is not tested here.
- The kernel heap corruption seen on an earlier boot in the multi-IO call path (`receipts/2026-12-17-m6-ane-h18-slab-oops`) is
  unresolved. This run touched only the resident `call` path for a fraction of a second and showed nothing, but the boot had no
  `slub_debug`, so a silent corruption would not have been reported. The loaded module (`95c5f3bd`) is not the 12-15 build (`70705ad3`)
  that the 12-15 receipt measured; I did not check which build was loaded when the oops happened.

## Reproduce

```
python3 tools/ane_wavefront_bench.py --spec <spec with 32 programs> --engines 0,1 --n 16 --pairs 6 --json out.json
python3 -m pytest tests/test_ane_wavefront_bench.py tests/test_ane_wavefront.py
```

Data: `data/serial-mode` (bench log, result JSON, run summary, kernel-log diff) and `data/first-attempt-callm`. A Python traceback's tree
path was replaced by `<tree>`; nothing else is edited. No kernel module was loaded or changed and the host was not rebooted.
