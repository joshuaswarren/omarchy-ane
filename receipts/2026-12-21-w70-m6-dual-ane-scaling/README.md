# M6 dual-ANE concurrent scaling: two engines at once sustain ~1.7-1.85x the single-engine call rate, bit-exact

Question: after the 2026-12-21 reboot restored both wedged engines, how much does running the same
whole-encoder program on both ANE engines concurrently buy over one engine? First dual-engine
measurement on this host.

Answer: a 20- or 40-call burst across ane0 + ane1 completes at 18.7-19.1 calls/s where one engine
sustains ~10-11.5 calls/s - a 1.7-1.85x throughput gain. Each individual call slows ~13-23%
(~81-91 ms single vs ~100-102 ms under dual contention), so the engines share memory bandwidth but
lose less than a fifth of it to contention. Every leg is bit-exact: identical per-call digest
`390a7a97700ab0e3` on both engines in every leg, so concurrency changes nothing numerically.

## The machine and the pin

| | |
|---|---|
| host | m6 (Apple Mac mini, T8152, dual ANE: accel0 + accel1) |
| kernel | 7.3.0-m6-union+ |
| boot | `0d833ec9-db28-4192-9154-cbd31d7517ef` (fresh boot; previous boot had both engines ESHUTDOWN from 14:14, restored by this clean reboot) |
| ANE0 | `419600000.ane` soc=t8152 - `RESULT stage=boot verdict=PASS reason=core-live-ready`, drm minor 0 |
| ANE1 | `481600000.ane` soc=t8152-ane1 - `RESULT stage=boot verdict=PASS reason=core-live-ready`, drm minor 1 |
| firmware | `ane_h18_prog-parakeet-whole.bin` (whole-encoder program, ~429 MiB image) |
| protocol | resident retain/call/free ASCII protocol on `/sys/kernel/debug/ane{,1}/resident` (wAX's run-m6c-ladder-res.py shape) |
| bench | `sudo python3 dual_ane_scaling.py --calls {20,40}` (in `data/`), legs: ane0 alone, ane1 alone, both on two threads |

## The numbers (40 calls/leg; the 20-call pass lands in the same band)

| leg | median ms/call | wall | calls/s |
|---|---|---|---|
| single-ane0 | 81.4 | 3.474 s | 11.5 |
| single-ane1 | 82.0 | 3.685 s | 10.9 |
| dual-ane0 (concurrent) | 100.5 | 4.274 s for 80 calls | 18.7 total |
| dual-ane1 (concurrent) | 100.7 | (same wall) | |

The 20-call pass: single 90.1/90.8 ms medians, dual 102.1/101.9 ms medians, 40 calls in 2.098 s =
19.06 calls/s. Scaling holds across both runs.

## What this closes and what it does not

Closes: both engines work concurrently on this boot and the pair is worth using - 1.7-1.85x is a
large, cheap win for any workload that can split a call stream across engines, and it agrees with
the wavefront receipt's dual/single ratio of 1.76-2.05 on a different program (spec32 matvec pairs,
`receipts/2026-12-20-w9z-m6-dual-ane-prewarm`).

Does not: measure a split *single* workload (both engines run the same program on their own handles;
data-parallel splitting is the next rung), measure power/thermal cost, or characterize where the
~15-20% contention sits (DRAM vs shared SRAM vs IOMMU - the whole-encoder program is big, so DRAM
is the likely suspect, unproven).

Reboot receipt: engines wedged ESHUTDOWN at ~14:14 UTC on boot `35cbef7c`; `systemctl reboot` under
a w70 host lease restored both at 16:31 UTC. RX 7600 (amdgpu, Navi 33 `0002:05:00.0`) came back with
them (`Initialized amdgpu 3.64.0`, rings up); `m6-rx7600-llama.service` auto-restarted.
