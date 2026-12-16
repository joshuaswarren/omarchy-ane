# CHAINR: chained passes after the first reuse the input BOs (no payload re-send) — RSI-1 #12799 next (#818)

Lane: vibe-jw16-ane (P0 jw16 ANE). Date: 2026-12-16. Host: jw16mbp1-linux
`accel0` (16-inch M1 Max / T6001, H13, in-tree `ane` driver, ABI-1),
worktree off origin/main 0f7d9f92 (post-#817, LINK+CHAIN default-ON),
`flock /var/tmp/ane-run.lock` held by the harness only (ane-session flocks
internally; no outer flock anywhere).

## Profiling first: where the post-#817 wall actually goes

Live on accel0 at 0f7d9f92, `session_mlp --blocks 8` (160 chained programs
per pass), scratch-instrumented daemon + libane + the kernel `ane_timeline`
debugfs ring:

- Per-pass wall ~18.5-20.8 ms, of which the summed per-program exec
  (ioctl) time is ~18.2 ms; host gap (wall - device) only ~0.37-0.45 ms.
- Inside each exec, the ioctl itself is 18.10 of 18.2 ms — userspace
  arg-building is nil. Against the kernel ring, the driver's own busy
  window (submit_ns -> end_ns) sums to just 7.6 ms for the same 160
  submits (median 52.7 us); the ioctl adds a median 73 us/submit
  (min 41.9, max 85.2, total 10.7 ms/pass) of kernel entry + synchronous
  completion wait + wakeup. **The #1 remaining measurable bottleneck is the
  ABI-1 per-submit sync/wait path inside the ioctl (~58% of the pass wall);
  it is kernel-side and not userspace-addressable.**
- Concurrency was re-falsified live: a level-parallel pipelined CHAIN
  (up to 8 concurrent submit threads, dependency levels from the LINK
  graph) ran 25-84 ms/pass vs ~19-20 serial — the engine lock convoys,
  matching #756/#774. Not pursued.
- Remaining host-side tax in the C CHAIN loop: daemon non-exec time
  0.35-0.42 ms/pass (of which the 256 KiB wire-input pipe read into the BO
  maps), reply write 15-193 us, the O(n^2) reply-offset recompute
  measured negligible (0-7 us), Python payload build ~0.07 ms.

## Change (default-ON, bit-exact)

- `tools/ane-session.c`: new `CHAINR <names>` command = CHAIN with no input
  payload. A zero-copy CHAIN "arms" the session (stores its raw name list +
  in_wire total); CHAINR re-executes the same name list reusing the
  wire-input bytes already in the BO maps — no exec ever writes a wire-input
  port (linked/state ports are excluded from the wire), so the re-run is
  bit-identical. Anything else answers `ERR CHAINR not-armed` and leaves
  the session alive. Buffered (non-zero-copy) chains cannot arm.
- `tools/qwen4/session_mlp.py`, `tools/qwen4/session_block.py`: with CHAIN
  on, every pass after the first issues CHAINR (one pipe round-trip, reply
  only). `--no-reuse` pins the historical always-send-payload arm.
  `reuse_input(argv, chain)` resolves the flag; the `--no-chain` per-CALL
  arm never reuses.
- `tests/test_session_transport_defaults.py`: 7 new CPU-only tests over
  both modules' reuse resolution.
- No C SIMD/memory loops were touched (control flow around existing
  read/exec calls only), so no PROT_NONE guard-page harness applies.

## Live verification (jw16 accel0, TRUE interleaved ABBA x3 = A B B A per rep, R=40)

A = `--no-reuse` (payload every pass), B = default (CHAINR after pass 0).
Output hashes (final down tiles, sha256) identical across all 12 legs at
both block counts AND equal to the `--no-chain` arm — 0 mismatching lanes.

| blocks | arm | wall med (ms) | device med (ms) | host (ms) | delta |
|-------|------|------|------|------|------|
| 1 | A --no-reuse | 2.415 | 2.255 | 0.160 | — |
| 1 | B CHAINR default | 2.360 | 2.260 | 0.100 | -2.3% wall, host -37% |
| 8 | A --no-reuse | 20.215 | 19.841 | 0.374 | — |
| 8 | B CHAINR default | 20.175 | 19.830 | 0.345 | -0.2% wall, host -0.03 ms |

B is lower in every one of the 6 legs at both block counts. The saving is
the per-pass input transfer (Python build + 256 KiB pipe write + daemon
256 KiB pipe read into the BOs), which dominates the remaining host tax
at blocks=1 and is a small slice of the kernel-bound blocks=8 wall.

`session_block.py` smoke on mm_gate (R=20): default CHAINR wall med
0.850 ms vs 0.880 for both `--no-reuse` and `--no-chain`; all three arms'
output sha256 identical (e939139022db28fe...).

## pytest

Full suite on the branch: 548 passed, 30 skipped (541 on origin/main
0f7d9f92 + 7 new reuse-flag tests).

## Commands

```
python3 tools/qwen4/session_mlp.py tools/ane-session ~/qwen4-ane \
    ~/qwen4-ane/x.npy --rounds 40 --blocks {1,8} [--no-reuse] \
    --stamps /tmp/r2_b{N}_{leg}{rep}.json --save-out /tmp/r2_b{N}_{leg}{rep}.out
python3 tools/qwen4/session_block.py tools/ane-session ~/qwen4-ane/mm_gate \
    ~/qwen4-ane/x.npy --rounds 20 [--no-reuse|--no-chain] --stamps /tmp/sb.json
# profiling scratch (not committed): CHAINPROG/CALLPART/CHAINLOOP-instrumented
# ane-session, EXECS-instrumented libane, sudo debugfs ane_timeline ring
```

## Provenance

Drivers at this commit; `tools/ane-session` built on the bench host
(`make -C libane libane && make -C tools ane-session`). Packs
`~/qwen4-ane/mm_{gate,up,down}`, `silu_mul`, `x.npy` on jw16. Scratch
probes lived in `~/scratch/p0n2/` on the bench host and were removed
after the run.
