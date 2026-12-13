# RSI-1 ANE speedup cycle: batch-K verify win + TQ slot-2 falsified

Lane: w70. Date: 2026-12-13. Host: 16-inch M1 Max MacBook Pro (T6001,
kernel 7.3.0-6-2-egpu-ARCH, upstream-style ane.ko — ABI-1 TQ/TM submit
path, not ane_h18).

## Result 1 — batch-K multi-token verify: verified win (4.6x @ K=4, ~9x @ K=8)

The batch-K claim from the h18 row-batch and M6 verify receipts holds on
the T6001 ABI-1 path. K candidate continuations ride one S=16 envelope
block (3 CALLs: gate16 -> silu_mul host-side -> down16) on the real-weight
Qwen4 shared-expert MLP packs (`~/qwen4-ane/envpack_{gate,up,down}16`).

- Serial control (strided chained block per candidate, `session_mlp.py`
  on `wbtest_mm_{gate,up,down}` + `wbtest_silu_mul`): ~2.5 ms wall /
  ~2.4 ms device per block.
- Batched `tools/qwen4/verify_batch_k.py` (24 rounds, median):
  - K=1: 2.32 ms/block (sanity: batched degenerates to serial cost)
  - K=4: 2.13-2.18 ms min block -> ~530-545 us/candidate (**~4.6x**)
  - K=8: 2.05-2.25 ms/block -> 273-291 us/candidate (**~8.6-9.2x**)
- Parity: PARITY-OK, maxdiff 0.00119 vs the fp64 oracle
  (gate.npy/up.npy/down.npy) — fp16 accumulate floor, matches the
  serial arm's own maxdiff.
- Wall medians inflate under host load (a resident llama-server pushed
  load to ~5 during one K=4 pass: median 3.70 ms while min stayed
  2.13 ms); device_sum per block is the stable figure (~2.0-2.1 ms
  regardless of K — the envelope program costs the same whether it
  carries 1 or 8 real rows).

So for a K=8 speculative-verify step on this host: ~281 us/candidate
vs ~2500 us serial — the whole verify arm of an MTP draft costs one
layer pass, matching the mechanism that produced 7.2x/10.6x/13.9x on M6
(execution amortization inside one call, not submit amortization).

## Result 2 — TQ slot-2 "depth-2" pipelining: falsified on ABI-1

The TQ register window defines a second descriptor slot per queue
(`TQ_BAR2 0x0ac..`, `TQ_NID2 0x12c`, `TQ_SIZE2 0x0a4`, `TQ_ADDR2 0x0a8`)
that `ane_tm_enqueue` never writes. Test: rebuilt ane.ko against the
running kernel (vermagic match, `7.3.0-6-2-egpu-ARCH`) with a
param-gated probe (`tq_slot2`, default 0) that (a) mirrors each request
into slot-2 with nid|0x80 and (b) issues a second `TM_PUSH` carrying the
slot-2 descriptor immediately after the first.

Outcome on T6001:

- Slot-2 armed (NID2 write accepted, no fault, no wedge) but produced
  zero completion events: `ane_slot2_events` stayed 0 across runs, and
  the total-event counter was identical with the second push on vs off
  (24 events per 4-call run both ways) — the TM drops a push issued
  while it is busy. No queueing, no error, no event.
- Wall time moved by the cost of the extra MMIO writes only
  (~5-16 us/submit), all overhead, no execution.

Consistent with receipts #756 and #774: the ABI-1 submit protocol is a
one-shot synchronous transaction — one descriptor per push, one push
per ioctl, the engine never pre-stages the next program. There is no
driver-visible path to overlap submit N+1 with execution N on this
firmware interface; the second descriptor slot is unreachable through
TM_PUSH. The submitting-while-executing overlap that pays on M6 lives
in the ane_h18 PROCEDURE_CALL path only.

Probe patch (param-gated, default-off) retained in
`~/scratch/w70-rsi1/` on the bench host for re-use on other SoCs; not
merged — it is a diagnostic, not a feature.

## Result 3 — prefill wavefront pipelining: not re-run (scope note)

Submit-amortization via launch front-loading was already falsified on
this host/ABI twice (#756 SUBMIT_BATCH is a fixed ~40-90 us/submit tax
across 0.041-1.187 ms programs; #774 serial ack already overlaps submit
with execution on the H18 path). No new mechanism surfaced that would
change that verdict.

## Kernel build note (reusable)

`/usr/src/linux-aurora` on this host is a partial build tree (generated
headers + scripts only, no full source). To build modules matching the
running kernel: stub each `can't open file` Kconfig (one-line files),
run `syncconfig`, then hand-write `include/generated/utsrelease.h` to
`#define UTS_RELEASE "7.3.0-6-2-egpu-ARCH"`. `scripts/basic/fixdep` and
`scripts/mod/modpost` are prebuilt; MODVERSIONS is off, so the vermagic
string is the only load gate. `modules_prepare` itself fails on missing
tools sources — skip it.

## Commands

```
# batched arm (this commit)
python3 tools/qwen4/verify_batch_k.py 8 ~/qwen4-ane ~/qwen4-ane
# serial control
python3 tools/qwen4/session_mlp.py   # wbtest_* strided chained packs
# module probe (scratch, not merged)
insmod ane.ko tq_slot2=1   # counter: /sys/module/ane/parameters/ane_slot2_events
```

## Provenance

Bench driver: `tools/qwen4/verify_batch_k.py` (this commit). Serial
numbers: strided chained arm of the same session harness on
`wbtest_mm_{gate,up,down}`/`wbtest_silu_mul` (post-fix rebuild).
Envelope packs: `~/qwen4-ane/envpack_{gate,up,down}16` (real Qwen4
shared-expert weights). Module probe tree: `~/scratch/w70-rsi1/src/ane`
on the bench host, built against `/usr/src/linux-aurora`.
