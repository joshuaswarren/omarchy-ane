# CHAIN dispatch made the DEFAULT in the ane-session MLP drivers (RSI-1 #12799)

Lane: vibe-jw16-ane (P0 jw16 ANE). Date: 2026-12-16. Host: jw16mbp1-linux
`accel0` (16-inch M1 Max / T6001, H13, in-tree `ane` driver, ABI-1),
worktree off origin/main c5604e1f (post-#815), `flock
/var/tmp/ane-run.lock` held by the harness (ane-session flocks
internally; no outer flock anywhere).

## Profiling first: the #1 remaining measurable bottleneck

Live profile at origin/main c5604e1f, S=128 wide block (lean rung
envpack_guN144/downK144, default pipelined direct arm):
serial 1.063 ms/block = gu 0.647 + bridge 0.050 + dn 0.369;
pipelined default median 1.027 (min 0.886). The block is ~95% device
exec, and the gu eval is per-exec constant-stream bound (flat in rows
from rung 144 to 256: gu 0.560-0.588 ms at 4.2 MB pack, ~9.5 GB/s), so
the wide-block runner is already at its device floor; bridge variants
(C vs numpy vs pair) and deeper gu buffering (x3/x4/x6) showed no
reliable wall change, and the bridge is hidden under queued execs in
the pipelined arm (numpy bridge swap moved wall only 1.06 -> 1.08 ms).

The remaining measurable host tax is in the ane-session pipe path
used by the multi-layer dependent-chain runner (session_mlp
--blocks N): each program is one CALL round-trip. Live on accel0:
mm_gate via pipe = 0.810 ms wall vs 0.707 ms exec -> 0.103 ms host
per CALL (~0.066 ms/program in a chained pass after #812's
single-flush reply). At 8 blocks that is 1.379 ms of host per pass
(measured), removed by running the pass as ONE CHAIN command with all
edges LINKed device-side.

## Change

- `tools/qwen4/session_mlp.py`, `tools/qwen4/session_block.py`: with no
  transport flag, the pass now defaults to LINK+CHAIN (one pipe
  round-trip per pass, every intermediate device-carried). New
  `transport_flags(argv)` resolves (link, chain); any explicit
  transport flag pins both so the historical arms are unchanged:
  `--no-chain`/`--link` = LINKed per-CALL (the old default, kept as
  the ABBA arm), `--no-link` = every port on the wire, `--chain` =
  LINK+CHAIN. `session_mlp_plan.py` already defaulted to chain mode.
- Same execs, same surfaces, same LINK edges -- only the number of
  pipe round-trips changes, so the arm is bit-exact by construction
  (verified below on-device).
- `tests/test_session_transport_defaults.py`: 12 CPU-only tests over
  both modules' flag resolution. No C memory loops touched, so no
  guard-page harness applies.

## Live verification (jw16 accel0, TRUE interleaved ABBA x3, R=40)

A = `--no-chain` (old default, LINK per-CALL); B = default (LINK+CHAIN).
Bit-exact check on the final block's four down tiles per leg:
identical bytes across all 12 legs at both block counts (0
mismatching lanes).

| blocks | arm | wall med (ms) | device med (ms) | host (ms) | delta |
|-------|------|------|------|------|------|
| 1 | A per-CALL | 2.650 | 2.386 | 0.264 | — |
| 1 | B CHAIN default | 2.400 | 2.260 | 0.140 | -9.4% wall, host -47% |
| 8 | A per-CALL | 21.110 | 19.731 | 1.379 | — |
| 8 | B CHAIN default | 20.250 | 19.796 | 0.454 | -4.1% wall, host -67% |

B wins 3/3 pairs at both block counts (A B B A ordering per rep x3).
Per-pass wall medians are the matched statistic; host = wall - device.
(Host load average was 7-13 from other lanes during the run; the
direction and the host-tax delta reproduced in every pair.)

session_block.py smoke under the new default on mm_gate: chain=True,
wall med 0.92 ms/pass, completes ANE-BLOCK-DONE.

## pytest

Full suite on the branch: 541 passed, 30 skipped (529 passed on
origin/main c5604e1f + 12 new transport-flag tests).

## Commands

```
# ABBA harness (scratch, not committed): interleaved A B B A x3, R=40
python3 tools/qwen4/session_mlp.py tools/ane-session ~/qwen4-ane \
    ~/qwen4-ane/x.npy [--no-chain] --rounds 40 --blocks {1,8} \
    --stamps /tmp/p0f_mlp_b{N}_{leg}{rep}.json \
    --save-out /tmp/p0f_mlp_b{N}_{leg}{rep}.out
# pipe overhead probe
python3 tools/qwen4/session_block.py tools/ane-session \
    ~/qwen4-ane/mm_gate ~/qwen4-ane/x.npy --rounds 40 --stamps /tmp/sb.json
# wide-block profile (device floor)
python3 tools/qwen4/session_wide_block.py /dev/null ~/qwen4-ane 128 100 \
    --weights ~/qwen4-ane [--no-pipeline]
```

## Provenance

Drivers: `tools/qwen4/session_mlp.py` / `session_block.py` at this
commit; `tools/ane-session` built from the same tree on the bench
host (`make -C tools ane-session`, libane.so via `make -C libane
libane.so`). Packs: `~/qwen4-ane/mm_{gate,up,down}`, `silu_mul`,
`x.npy` on jw16. Scratch probe scripts lived in
`~/scratch/vibe-jw16-p0/` on the bench host and were removed after
the run.
