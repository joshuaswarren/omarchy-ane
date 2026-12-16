# jwm1 (T8103) ANE P0 speedup hunt: receipts-only falsification — post-#821 ane-session CHAIN is at the pipe floor; helper-thread pipeline overlap and single-writev reply both measured SLOWER (bit-exact) — RSI-1 #12799

Lane: vibe-jwm1-ane-next3 (P0 APPLE M1 jwm1 ANE next bit-exact speedup).
Date: 2026-12-16. Host: jwm1 = MacBook Pro 13" M1 2020 (T8103, 16 GB),
Asahi Arch 7.3.0-6-1-ARCH, in-tree `ane` driver, live `/dev/accel0`
(ABI 1). Worktree off origin/main (85c641b2, post-#821 1 MiB pipe
capacity), deployed to jwm1 as a scratch tree and built there
(`make`, `make -C tools ane-session`, `make -C libane`, aarch64,
-Werror clean). No outer `flock /var/tmp/ane-run.lock` anywhere
(ane-session flocks it internally). Scratch under `~/tmp-prof3` on
jwm1 removed after the run; disk left >= 15 G free.

Per the shipping gate, no code PR is opened: no candidate reached
>= +1.5% end-to-end wall-clock at 0-ULP bit-exact parity. This PR
carries the receipts only.

## Profiling first: where the host time goes on T8103 accel0 post-#821

Phase-instrumented ane-session build (ANE_PROF=1, CLOCK_MONOTONIC per
phase, medians of 60 CHAINs, jwm1 under its usual load), work =
`CHAIN gu dn` (envpack_guN144 + envpack_downK144; 737280 B in,
884736 B out). Full log: `jwm1-phase-profile.log`.

    getline  med 109 us | wire_in med 81 us | exec med 344 us |
    read (BO->outbuf) med 31 us | reply med 78 us  ->  wall med 657 us
    host med = 657-344 = ~313 us, of which the two payload crossings
    (wire_in 81 + reply 78) are pure pipe bandwidth (~9-11 GB/s on jwm1).

strace of one CHAIN (`jwm1-strace-chain.log`) shows the input already
crosses pipe->BO map in glibc direct reads (581632 + 139264 B reads
into the maps; only 8192 B stdio refills interleave) and the reply in
one 876544 B direct write plus an 8192 B header flush and a 20 B tail.
Note: on this glibc the `setvbuf(..., 1<<20)` stdio buffers behave as
8192 B for pipes (micro-tested), so #821's real win was the
F_SETPIPE_SZ 1 MiB pipe capacity, not the stdio buffer size; large
fread/fwrite already bypass the stdio buffer with direct syscalls.

Burst-vs-lockstep probe: sending 2 CHAINs back-to-back measures
0.577 ms per CHAIN vs 0.900 ms lockstep — ~0.32 ms of the lockstep
wall is driver<->session scheduler round-trip latency, not session
CPU. Session-side floor: max(exec 344 us, copies ~190 us) + reply.

Conclusion: the remaining host cost is pipe bandwidth + one mandatory
BO->outbuf staging copy (the zero-copy BO->pipe reply was already
falsified at -5.2% in the #821 receipt). The only structural lever
left is overlapping the copies with the blocking exec ioctls.

## Falsified candidate A: pipelined CHAIN (helper thread overlaps wire copies with exec ioctls)

Prototype (scratch build, removed after the run): a persistent
helper thread prefetches all wire inputs pipe->BO maps and drains wire
outputs BO map->outbuf while the main thread is blocked in the
exec ioctl. Armed only for zero-copy chains whose programs all have
distinct keys (shared-key chains like `CHAIN gu gu` keep the serial
order), with an `ANE_SESSION_NO_PIPE` kill-switch. Bit-exact by
construction: same bytes, same order, exec_us sum unchanged.

TRUE interleaved 12-leg ABBA x2 (A B B A | B A A B | A B B A, N=100
rounds/leg), A = stock ane-session (origin/main 85c641b2 build),
B = pipelined prototype, work = `CHAIN gu dn` + `CALL gu` regression +
shared-key `CHAIN gu gu` fallback probe. Logs:
`jwm1-abba12-pipeline-run1.log`, `jwm1-abba12-pipeline-run2.log`.

- Run 1: A mean 0.926 / min-of-mins 0.488 ms vs B mean 1.121 /
  min 0.513 ms -> **+21.0% mean wall (B slower), +5.2% min**.
- Run 2: A mean 0.914 / min 0.488 ms vs B mean 1.055 / min 0.493 ms
  -> **+15.4% mean, +1.2% min**.
- Bit-exact: CHAIN reply md5 identical across all 24 legs and both
  arms (`c81fcdc3a94961a3e8a8b4566fbee560`, matching the #821 receipt's
  run-2 digest); CALL md5 `790742fa...` and gu-gu md5 `79fcad4e...`
  identical too — 0 mismatching lanes.

Rejected: on the loaded jwm1 the helper's pipe reads/memcpys steal
memory bandwidth and CPU from the exec path and the driver, so the
overlap loses more than it hides. The exec ioctl is the only
serializer that matters; the copies cannot hide behind it on this box.

## Falsified candidate B: single-writev CHAIN reply (3 writes -> 1)

Prototype: header+payload sent as one `writev()` instead of the
stdio header flush + payload write + tail flush. Bit-exact (same bytes,
same order). 12-leg ABBA x1 (`jwm1-abba12-writev-run1.log`):
A mean 0.892 / min-of-mins 0.486 ms vs B mean 0.977 / min 0.503 ms ->
**+9.6% mean, +3.5% min (B slower)**; md5s identical across all legs
(0-ULP). A pipe micro-bench had suggested ~9 us/reply (~1%); measured
end-to-end it is a loss (the kernel gather copy plus the extra
fflush costs more than the two small writes saved). Rejected.

## Verification

- pytest on the worktree (origin/main + this receipt): **554 passed,
  30 skipped** (device-gated), host x86-64.
- `python3 scripts/privacy_check.py origin/main..HEAD`: clean (no
  /home/<user>/ paths in the committed receipt).
- No code changes in this PR; no kill-switch needed because nothing
  shipped. Scratch on jwm1 (`~/tmp-prof3`, the scratch worktree)
  removed; disk >= 15 G free at exit.

## Provenance

Driver/daemon: `tools/ane-session.c` at origin/main 85c641b2, built on
jwm1 (aarch64, -O3 -Werror clean); stock A/B binaries both built from
that commit, prototypes as scratch builds. Packs: `~/qwen4-ane/
envpack_{guN144,downK144}` on jwm1. Candidate sources and scratch
scripts lived only in `~/tmp-prof3` on jwm1 and were removed after
the runs.
