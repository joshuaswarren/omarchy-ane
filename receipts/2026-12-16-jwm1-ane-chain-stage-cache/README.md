# jwm1 (T8103) ane-session daemon host-overhead cut: cached CHAIN staging + single-copy STATE carry (default-ON, bit-exact) — RSI-1 #12799 next

Lane: vibe-jwm1-ane-next (P0 APPLE M1 jwm1 ANE multi-layer / host-overhead
speedup). Date: 2026-12-16. Host: jwm1 = MacBook Pro 13" M1 2020 (T8103,
16 GB), Asahi Arch 7.3.0-6-1-ARCH, in-tree `ane` driver, live
`/dev/accel0` (ABI 1). Worktree off origin/main f8cb267d (post-#816),
built on jwm1 (`make`, `make -C tools`, aarch64). PR #817 (LINK+CHAIN
default in session_mlp/session_block) was in final review and is NOT
duplicated here — this PR is the daemon-side complement: it cuts the
per-CHAIN / per-CALL host work inside `ane-session` itself, which is
what the #817 default path now exercises once per pass.

No outer `flock /var/tmp/ane-run.lock` anywhere (ane-session flocks it
internally; an outer flock deadlocks). Scratch under `~/tmp-prof` and
`/tmp/chainabba-*` removed after the run; disk left at >= 20 G free.

## Profiling first: where the remaining host time goes on T8103 accel0

Phase-instrumented ane-session build (CLOCK_MONOTONIC around each phase,
median of 120 CALLs, load ~3 from the darkhorse daemon):

    getline+parse ~4 us (PING round-trip floor 0.004-0.006 ms)
    wire_in_read (576 KiB pipe -> BO map) 39-42 us
    exec ioctl (device span, reported as exec_us) 153-155 us
    wire_out_write + flush (288 KiB BO map -> pipe) 50-51 us
    sends / wire reads / carry ~0 us (zero-copy direct path)
    -> CALL wall 0.277-0.292 ms, host (wall - exec) ~0.12-0.13 ms

Micro-benchmarks: memcpy 576 KiB ~80 us; pipe round-trip 576 KiB
0.067-0.227 ms (load-dependent). Raw-fd A/B (unbuffered stdio + direct
read()/write() of payloads, and a chunked line reader variant):
bit-identical output, wall min unchanged (0.273 vs 0.275 ms) — the pipe
transfer itself (kernel copies + 2 context switches) is the floor, the
stdio copies are not on the critical path. PING rtt 4 us says
framing/JSON is already free. So the pipe payload is NOT the lever.

What IS still avoidable inside the daemon, found by reading
cmd_chain/cmd_call against the profile:

1. `cmd_chain` malloc'd + freed the WHOLE in/out staging buffers on
   EVERY CHAIN command (fresh alloc of ~0.7-1.6 MB per pass costs
   first-touch page faults each pass; measured 8-22 us per 700 KiB
   alloc+touch on jwm1, more under load). Post-#817 the multi-layer
   pass IS one CHAIN, so this is per-token host tax.
2. `cmd_chain` computed each program's output offset with an O(n^2)
   re-walk of the name list (sum of wire_bytes over all previous
   programs) — up to ~250*250/2 wire_bytes calls per CHAIN at
   ANE_SESSION_MAX_PROGS.
3. The STATE carry in `call_one` did a full-tile device read into a
   scratch buffer, a full-tile memset of the state buffer, then a
   per-run memcpy — two full-tile host copies per state-carried port
   per CALL (the resident-state decode loop).

Wide-block / verify_batch_k re-profiled live and unchanged at their
floor: session_wide_block S=128 pipelined 0.46 ms median block
(device-sum ~0.41), serial 0.47, PARITY-OK maxdiff 0.007935;
verify_batch_k K=128 batched median block 0.58 ms PARITY-OK
(load-noisy box; matches #814/#816 receipts).

## What changed (tools/ane-session.c only)

- `cmd_chain`: CHAIN staging buffers are now session-cached grow-only
  (`s->chain_in/chain_out` via the existing `cache_buf`, freed in
  `session_free`) — steady-state CHAIN allocates nothing. Same bytes
  on the wire, same order.
- `cmd_chain`: output offsets are a prefix sum computed once per
  CHAIN (O(n) instead of O(n^2)).
- `call_one` STATE carry: the tile is read straight into the state
  buffer (`rs->buf`) and only the gaps outside the logical runs are
  zeroed. `cmd_state` now qsorts the run offsets once (runs may arrive in
  any order; carried bytes are identical either way — every run copies
  the same device tile region, so overlaps end up the same). Result is
  byte-identical to read-to-scratch + full memset + per-run copy:
  device bytes inside the runs, zeros elsewhere. The per-name `scratch`
  buffer is gone entirely.
- No SIMD load/store widths touched (only byte memsets and integer
  loops), so the PROT_NONE guard-page harness does not apply; the
  existing guard harness in tests/ still passes unchanged.

## Measured on jwm1 accel0 (live)

TRUE interleaved ABBA x3 (A B B A | B A A B | A B B A), N=100,
A = stock ane-session (origin/main f8cb267d build), B = patched,
`CHAIN gu dn` on envpack_guN144/envpack_downK144 (737 KiB in,
885 KiB out per chain):

- Reply payload md5 IDENTICAL across all 12 legs (ef53a70e...) —
  0 mismatching lanes, bit-exact vs reference.
- wall min-of-mins: A 0.574 ms vs B 0.581 ms (load 3.4-4.3 from the
  darkhorse daemon made medians swing 0.27-1.9 ms; mins are the robust
  statistic and are at parity — the removed work is ~10-25 us, under the
  load noise floor on this box). No regression in any leg.
- CALL path (sess_bench-style, guN144, N=50 x3 ABBA): host median
  A 0.466 vs B 0.450 ms under load spikes; min 0.269 vs 0.255 ms.
  No regression.

pytest on jwm1 (aarch64): 538 passed, 21 skipped (device-gated) —
incl. all 149 session/chain/state tests (test_ane_session_state*,
test_qwen_resident_states*, test_ane_session_idx, ...).

Regression runs with the patched tree: session_wide_block S=128
pipelined 0.46 ms median block PARITY-OK, serial 0.47 ms PARITY-OK;
verify_batch_k K=128 batched PARITY-OK.

## Commands

```
# worktree + build on jwm1
git -C ~/src/omarchy-ane-qualified-6fa243a worktree add \
    ~/src/omarchy-ane-wt-rsi12799 origin/main   # f8cb267d
make -C ~/src/omarchy-ane-wt-rsi12799 -j4
# phase-instrumented daemon profile (scratch, removed after)
python3 ~/tmp-prof/sess_bench_prof2.py 120   # ANE_PROF=1 build
# pipe floor probes
python3 ~/tmp-prof/ping_bench.py <bin> 100
python3 ~/tmp-prof/pipe_micro.py
# TRUE interleaved ABBA x3, CHAIN bit-exactness
python3 ~/tmp-prof/chain_abba.py 100 3
python3 ~/tmp-prof/abba_sess.py 50 3
# wide-block / vbk regression
cd ~/qwen4-ane && ANE_LIBANE=~/qwen4-ane-wt/libane/libane.so \
  python3 ~/qwen4-ane-wt/tools/qwen4/session_wide_block.py \
  ~/qwen4-ane-wt/tools/ane-session . 128 60 --weights .
python3 -m pytest tests/ -q    # 538 passed, 21 skipped
```

## Provenance

Driver/daemon: `tools/ane-session.c` at this commit, built on jwm1
(aarch64, -O3 -Werror clean). Packs: `~/qwen4-ane/envpack_{guN144,
downK144}` on jwm1. A/B stock binary built from
`git show origin/main:tools/ane-session.c`. Scratch scripts in
`~/tmp-prof` on jwm1 and `/tmp/chainabba-*`, `/tmp/abba-*` removed
after the run; worktree removed after the PR.
