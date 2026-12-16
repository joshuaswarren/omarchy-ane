# Falsification: the post-#817/#818 jw16 ABI-1 per-submit tax is kernel-internal and unreachable from userspace (RSI-1 #12799 next)

Lane: vibe-jw16-ane-next3 (P0 jw16 ANE). Date: 2026-12-16. Host: jw16mbp1-linux
`accel0` (16-inch M1 Max / T6001, H13, in-tree `ane` driver 7.3.0-6-2-egpu-ARCH,
ABI-1), worktree off origin/main a25cd0ad (post-#818), `flock
/var/tmp/ane-run.lock` held internally by the tools (no outer flock).
Receipts-only PR: the shipping gate found no matched-ABBA-provable bit-exact
speedup, so this documents the profile and why every candidate mechanism is
closed on this surface.

## Profile first (the #1 remaining untouched bottleneck)

`session_mlp --blocks N --rounds 40` stamps (wall/device ms medians, data/*.json):

| run | wall med | device med | host med |
|-----|----------|------------|----------|
| blocks=1 CHAIN (default) | 2.400 | 2.258 | 0.142 |
| blocks=1 per-CALL (`--no-chain`) | 2.640 | 2.393 | 0.248 |
| blocks=8 CHAIN (default) | 20.075 | 19.611 | 0.464 |
| blocks=8 per-CALL (`--no-chain`) | 21.145 | 19.858 | 1.287 |
| session_block mm_gate (7 programs) | 0.940 | 0.834 | 0.106 |

Kernel-side split via the driver's own sysfs counter
(`/sys/devices/platform/soc/285c04000.ane/ane_stats`, data/ane_stats_busy.txt),
sampled around a 40-round blocks=8 CHAIN run:

- jobs delta 6400 = 40 rounds x 160 submits (20 programs x 8 blocks)
- busy delta 374.17 ms -> **58.5 us/submit kernel busy** (doorbell push to
  completion detected)
- userspace ioctl span = 19.611 ms / 160 = **122.6 us/submit**
- => **~64 us/submit of kernel submit/complete machinery inside each blocking
  ioctl = ~10.4 ms of the 19.6 ms device span per 8-block pass** (the
  "~73 us/submit = ~10.7 ms/pass" the #819 profile saw in the ane_timeline
  ring; debugfs reads are lane-guarded on jw16, so this uses the sysfs
  busy/jobs contract instead).

So the pass wall decomposes as ~9.4 ms device busy + ~10.4 ms kernel per-submit
tax + ~0.5 ms host. The host/daemon part is already at its floor post-#812/#817/#818
(CHAIN default: one pipe round-trip per pass).

## Candidate mechanisms, falsified one by one

1. **Collapse submit count via DRM_ANE_SUBMIT_BATCH (uapi 0x0c).** Absent from
   the loaded in-tree `ane.ko`: `ane-run --repeat 16 --batch 8` under strace
   emitted 16x `DRM_IOCTL_ANE_SUBMIT` (nr 0x43) and zero nr-0x4c calls
   (data/strace_batch_fallback.txt; libane's fallback ran per-call submits).
   Direct probes of 0x4c return EINVAL (data/ioctl_probe.txt). Using it would
   require a kernel driver change, which this lane's rules exclude.
2. **Async submit via SUBMIT_SYNC out-fence + in-fence chaining.** Useless on
   ABI-1: the driver's terminal-completion contract completes every task
   before the ioctl returns, and the out-fence is an already-signaled stub
   (`ane/src/ane_drv.c` ane_submit_sync), so there is no async submit to
   overlap.
3. **Overlap submits on threads.** The w7s receipt
   (receipts/2026-12-15-w7s-pipelined-dispatch) probed concurrent exec ioctls:
   `engine_lock` is held across the whole blocking `ane_tm_execute`, so wall =
   sum of full ioctl spans — no overlap gain.
4. **Graph fusion / multi-layer single-program MIL fusion.** mil-hwxc
   build-4515672 `--schedule chain` on target H13 rejects every edge in the
   20-program MLP block: "only a final relu has a decoded single-kernel
   fusion" (matmul+add fails; matmul+relu compiles but relu is not in the
   qwen4 MLP graph, which is matmul/add-tree/silu*mul). data/compiler_fusion.txt.
   The block is structurally 20 programs on H13.
5. **Weight-packing to cut device busy.** Each S=1 matmul streams its full
   512 KiB constant (12 matmuls x 512 KiB = 6 MB/block at the measured ~9.5
   GB/s constant-stream rate, #817): the bytes are all semantically required,
   and the H13 K-split -32-channel window (tools/qwen4/README.md) makes a
   single K=2048 matmul numerically wrong, not just re-rounded — so no
   bit-exact packing exists that changes the byte count.
6. **State-buffer elimination.** Already landed in #818 (single-copy STATE
   carry, cached CHAIN staging); session_mlp's CHAIN pass carries everything
   device-side and allocates nothing steady-state. Remaining host is 0.46 ms
   per 20 ms pass (~2%), all pipe/clock overhead.

## Conclusion

On jw16 M1 Max ABI-1 the 8-block MLP pass (~20.1 ms wall) is at the userspace
floor: ~10.4 ms of it is per-submit kernel machinery inside the blocking
SUBMIT ioctl (engine_lock + enqueue + terminal-completion poll), which no
userspace-only, no-kernel-ABI-change, bit-exact optimization can remove. The
next real speedup requires a kernel driver change (SUBMIT_BATCH-style
single-lock multi-submit, or poll/boost-path work in `ane_tm_execute`), which
is outside this lane's rules. No code PR opened; this receipt is the
deliverable.

## Commands

```
# stamps (jw16, worktree synced to /home/joshuawarren/src/omarchy-ane-p0n3)
python3 tools/qwen4/session_mlp.py tools/ane-session ~/qwen4-ane \
    ~/qwen4-ane/x.npy [--no-chain] --rounds 40 --blocks {1,8} \
    --stamps /tmp/n3_*.json --save-out /tmp/n3_*.out
python3 tools/qwen4/session_block.py tools/ane-session ~/qwen4-ane/mm_gate \
    ~/qwen4-ane/x.npy --rounds 40 --stamps /tmp/n3_sb_gate.json
# kernel busy: cat /sys/devices/platform/soc/285c04000.ane/ane_stats before/after
# batch probe: make -C tools ane-run; strace -f -e trace=ioctl ./tools/ane-run \
#   --anec ~/qwen4-ane/mm_gate/out/program-0.anec --in 0=/tmp/x_packed.f16 \
#   --repeat 16 --batch 8 --time
# fusion probe: mil-hwxc build-4515672 --mil fused.mil --model-root model/ \
#   --target H13 --schedule chain --output out/
```

## Provenance

Drivers at origin/main a25cd0ad, built on jw16 (`make -C tools ane-session
ane-run`). Packs `~/qwen4-ane/mm_{gate,up,down}`, `silu_mul`, `x.npy` on jw16.
Compiler: `/home/joshuawarren/src/mil-hwx-compiler/build-4515672/mil-hwxc`
(x86-64, run on the lane host; artifacts are target bytes). Scratch on jw16
(`/tmp/n3_*`, `/tmp/bp`, `/tmp/x_packed.f16`, the p0n3 sync dir) removed after
the run; disk left at >=15G free.
