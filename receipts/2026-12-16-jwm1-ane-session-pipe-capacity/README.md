# jwm1 (T8103) post-#818/#819 profile: 1 MiB pipe capacity for the ane-session wire (default-ON, bit-exact) — RSI-1 #12799 next

Lane: vibe-jwm1-ane-next2 (P0 APPLE M1 jwm1 ANE next bit-exact speedup).
Date: 2026-12-16. Host: jwm1 = MacBook Pro 13" M1 2020 (T8103, 16 GB),
Asahi Arch 7.3.0-6-1-ARCH, in-tree `ane` driver, live `/dev/accel0`
(ABI 1). Worktree off origin/main (a25cd0ad, post-#818), built on jwm1
(`make`, `make -C tools`, `make -C libane`, aarch64, -Werror clean).
No outer `flock /var/tmp/ane-run.lock` anywhere (ane-session flocks it
internally). Scratch under `~/tmp-prof2` and `/tmp/prof-*.log` removed
after the run; disk left >= 15 G free. CHAINR (#819) not touched.

## Profiling first: where the remaining host time goes on T8103 accel0 post-#818

Phase-instrumented ane-session build (ANE_PROF=1, CLOCK_MONOTONIC per
phase, medians of 80 CHAINs, load ~3 from the darkhorse daemon):

    CHAIN gu dn (envpack_guN144 + envpack_downK144; 737 KiB in, 885 KiB out):
    wall med 0.605 ms, exec med 0.378 ms -> host med ~0.23 ms
    phases: getline ~13 us | wire_in (pipe->BO maps) ~62 us |
            body (exec + send/read/carry) ~468 us | reply (BO maps->pipe+flush) ~120 us
    CALL gu (576 KiB in / 288 KiB out): wall med 0.268 ms, exec med 0.158 ms,
    wire_in 41 us, reply 51 us.
    Linked 20-program chain scaling (envpack_gate16, LINKed edges, 64 KiB wire):
    host med 0.064 ms at K=20 (~3.2 us/program) — per-program daemon work is
    already at the floor post-#818.

Conclusion: the pipe payload transfer is the #1 remaining host cost
(wire_in + reply = ~180 us of ~230 us host on the CHAIN), matching the
#818 receipt's "the pipe transfer itself is the floor". The pipe was
nevertheless left at the kernel default 64 KiB capacity: every
payload crosses in 64 KiB chunks, one wakeup/context switch per
chunk. Micro-bench on jwm1 (885 KiB one-way pipe, best of 3):
default 64 KiB pipe ~398 us (2.3 GB/s) vs F_SETPIPE_SZ 1 MiB ~89-98 us
(9-10 GB/s). pipe-max-size on jwm1 = 1 MiB, so the whole payload fits
in one read()/write().

Falsified candidate (kept out of the PR): zero-copy CHAIN output
(writing each program's reply straight from its BO map instead of
BO->staging memcpy->pipe). 12-leg ABBA vs stock: means -5.2% (B slower),
min-of-mins unchanged — the reply phase is reader/kernel-bound, so
the staging memcpy is not on the critical path. Receipts-only.

## What changed (tools/ane-session.c, +10 lines)

- `main()`: after the 1 MiB stdio buffers, `fcntl(F_SETPIPE_SZ, 1 MiB)`
  on STDIN_FILENO and STDOUT_FILENO. A whole tile payload then crosses
  the pipe in one read()/write() instead of 64 KiB chunked round-trips.
  Pipe capacity changes no byte on the wire — bit-exact by
  construction; on failure (non-pipe stdio in tests, rlimits) the
  fcntl is ignored and the session runs at the default capacity.
  No C memory loop touched, so the PROT_NONE guard-page harness does
  not apply; the existing guard harness still passes in pytest.

## Measured on jwm1 accel0 (live)

TRUE interleaved 12-leg ABBA x2 (A B B A | B A A B | A B B A, N=100
rounds/leg), A = stock ane-session (origin/main a25cd0ad build), B =
patched, work = `CHAIN gu dn` (737 KiB in, 885 KiB out) plus a
`CALL gu` regression and a shared-key `CHAIN gu gu` fallback probe:

- Run 1: A mean 1.101 / med 1.002 / min-of-mins 0.555 ms vs
  B mean 0.913 / med 0.800 / min 0.483 ms -> **-17.0% mean wall
  (+20.5% throughput), -20.1% median, -13.0% min-of-mins**.
- Run 2 (final binary): A mean 1.133 / med 1.094 / min 0.508 ms vs
  B mean 1.023 / med 1.025 / min 0.479 ms -> **-9.7% mean wall
  (+10.7% throughput), -6.3% median, -5.7% min-of-mins**; B wins 5/6
  legs on mean and 5/6 on min.
- Bit-exact: CHAIN reply payload md5 IDENTICAL across all 12 legs of
  both runs (run1 25d06f2a…, run2 c81fcdc3a…) — 0 mismatching lanes;
  the shared-key fallback chain payload is identical A vs B in both
  runs. CALL regression: no regression in any leg.

pytest on jwm1 (aarch64, patched tree): **551 passed, 21 skipped**
(device-gated), incl. all session/chain/state tests and the
lut_bridge guard-page harness.

## Commands

```
git -C ~/src/omarchy-ane-qualified-6fa243a worktree add \
    ~/src/omarchy-ane-wt-next2 origin/main   # a25cd0ad
make -C ~/src/omarchy-ane-wt-next2 -j4 && make -C .../tools && make -C .../libane
# phase-instrumented profile (ANE_PROF=1 scratch build, removed after)
python3 ~/tmp-prof2/prof_drive.py <prof-bin> 60 both
python3 ~/tmp-prof2/chain_scale.py <bin> 20 40 link   # per-program scaling
# pipe micro-bench + 12-leg ABBA x2 (scripts in ~/tmp-prof2, removed after)
gcc -O2 -o /tmp/pipesz /tmp/pipesz.c; /tmp/pipesz 885 64; /tmp/pipesz 885 1024
python3 ~/tmp-prof2/abba12.py 100 <stock|patched> <log>
python3 -m pytest tests/ -q    # 551 passed, 21 skipped
```

## Provenance

Driver/daemon: `tools/ane-session.c` at this commit, built on jwm1
(aarch64, -O3 -Werror clean). Packs: `~/qwen4-ane/envpack_{guN144,
downK144,gate16}` on jwm1. A/B stock binary built from
`git show a25cd0ad:tools/ane-session.c`. Scratch scripts in
`~/tmp-prof2` on jwm1 removed after the run; worktree removed after
the PR.
