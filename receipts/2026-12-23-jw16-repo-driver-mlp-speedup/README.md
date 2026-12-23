# jw16: the merged main driver cuts the 20-member MLP chain from 2.59 to 1.39 ms (-46%), bit-exact - measured under a reversible module swap

Receipt + deployment tool. Host: jw16 (16-inch M1 Max / T6001, H13, boot
0c66412c). The loaded in-tree `ane` module (kernel 7.3.0-6-2-egpu-ARCH, an
egpu-tree copy predating #870) was swapped for the repo driver built clean
from origin/main, measured, and swapped back - the exact protocol of the
2026-12-18 #870 A/B on this box ("only the loaded ane.ko differs"), executed
under a pre-registered lab entry with rollback verified at the end (module
back at /lib/modules/.../ane.ko, "Initialized ane 1.0.0", dmesg clean,
refcount 0).

Both sides ran at clock level 0 (this boot's DT names no DVFS windows, so the
repo driver's perf_state reads level-0): the comparison is the submit path
only, with the clock held constant.

## Results

20-member qwen4 MLP chain (blocks=1, 40 rounds per leg, 4+4 ABBA legs, arms:
repo-driver default vs repo-driver serial-forced; busy_ns/jobs deltas; sha256
of every saved output):

| driver | wall mean per pass | busy per job | jobs/pass | output digest |
|---|---|---|---|---|
| in-tree (this morning's 24-leg baseline) | 2.432-2.810 ms (median ~2.59) | 0.049-0.058 ms | 800/leg | 715b3244... |
| **repo driver, origin/main** | **1.317-1.473 ms (median ~1.39)** | 0.047-0.050 ms | 800/leg | **715b3244...** |

- **-46%** on the lean-chain workload, at the same clock level, with outputs
  bit-identical across drivers (the submit path does not touch the bytes).
- The win is the repo driver itself (persistent-IOVA submits, ~55-58
  us/member floor) replacing the in-tree per-submit machinery (~70 us engine
  idle per job); the pass goes from ~40% engine-busy to ~72%.
- SUBMIT_BATCH adds ~nothing on top of the repo driver for this shape
  (default vs serial-forced indistinguishable, as the 12-18 receipt predicted
  at ~3% for n=2): with persistent IOVA the serial path is no longer the
  bottleneck.
- The fixture chain (2-member add->matvec): 110.0 vs 110.5 us - matches the
  12-18 repo-driver row (116 us) and jwm1's in-tree serial floor measured
  today (170.5 us there).

## Deployment

The speedup ships by building and loading the repo driver instead of the
stale in-tree copy: `tools/refresh-ane-module.sh` (added by this branch)
does exactly what this receipt did, guarded: preflight (ANE idle, refcount
0, no guard ticket live, build clean from origin/main, vermagic match),
swap, sanity call, and automatic rollback to the original module on any
failure. Sudo required; no reboot; the ANE lock is taken by the sanity call.
On the two wired boxes the same stale in-tree modules are loaded (jwm1's
predates LOADIDX entirely), so the same -46% class of win on lean chains
applies there once the same swap runs (jwm1's number will differ; its
serial floor is already lower).

## Commands

```
# on jw16, in ~/src/omarchy-ane-g3d (clean origin/main):
sudo tools/refresh-ane-module.sh --verify-only   # preflight without swapping
sudo tools/refresh-ane-module.sh                 # build, swap, sanity, keep
sudo tools/refresh-ane-module.sh --rollback /lib/modules/$(uname -r)/kernel/drivers/accel/ane/ane.ko
```

Artifacts: the lab entry
`entries/g3-ane-profile/20261223T1215Z-jw16-repo-driver-load-abba.md`
(jw16 and the studio twin) holds the registered method, the swap log and
both results tables; raw legs under the run's lab artifacts with SHA256SUMS.
