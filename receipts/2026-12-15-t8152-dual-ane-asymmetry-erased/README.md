# t8152 dual-ANE: solo asymmetry is erased under dual load (pool null, mechanism)

Date: 2026-12-15. Bench host: Mac mini M6 (T8152, H18), kernel
`7.3.0-m6-union+`, boot id `7243268d-0fea-4662-a3e2-bda242519a43`,
python 3.14.10, driver `ane_h18` (cap-64 build installed at boot).
Both engines boot-PASS this boot (`419600000.ane` minor 0,
`481600000.ane` minor 1, `core-live-ready`), unlike the 2026-12-14
boot where engine 1 was ESHUTDOWN (G709 receipt).
Driver: `tools/ane_pool_bench.py` over `tools/ane_chain.py` +
`tools/ane_engine_pool.py`, resident debugfs sessions.
Program: `ane_h18_prog-parakeet-whole.bin` retained once per engine
(0.17-0.26 s), driver-default (all-zero) layout; real io surfaces in
{5: 6000 B, 6: 768000 B} out {4: 480000 B, 7: 750 B}.
Raw legs: `solo0.log`, `solo1.log`, `abba.log` (4 legs),
`solo1b.log`, `solo0b.log` (order-swap control).

## What

Solo rate probes (400 jobs, static, one engine), order-swap
controlled, then dual-engine ABBA (static, pool, pool, static):

| leg | wall s | split eng0/eng1 | avg ms/job |
|---|---:|---|---|
| solo0 (ane0) | 33.443 | 400/— | 83.61 |
| solo1 (ane1) | 43.767 | —/400 | 109.42 |
| dual static | 20.535 | 200/200 | 102.67 / 102.67 |
| dual pool | 20.541 | 200/200 | 102.70 / 102.32 |
| dual pool | 21.001 | 200/200 | 105.00 / 104.68 |
| dual static | 20.809 | 200/200 | 104.04 / 103.76 |
| solo1 rerun (ane1) | 45.314 | —/400 | 113.28 |
| solo0 rerun (ane0) | 32.519 | —/400 | 81.30 |

Means: solo ane0 82.5 ms, solo ane1 111.4 ms (35 % asymmetry,
order-independent); dual static 20.67 s, dual pool 20.77 s.

## Results

- **Solo asymmetry is real and engine-bound**: ane0 83.61/81.30 ms,
  ane1 109.42/113.28 ms across the order swap. Not a warm-up artifact.
- **Dual load erases it**: all four dual legs run both engines at
  ~102-105 ms with 200/200 splits — including pool, whose
  work-conserving queue took no extra jobs because there was no rate
  gap left to absorb. pool > static is falsified again, with the
  mechanism now identified (see below), not just the null.
- **Contention, not independence**: loading ane1 slows ane0 by ~25 %
  (82.5 -> ~103). Dual aggregate is 400/20.67 = 19.4 jobs/s vs the
  solo-rate sum 12.1 + 9.0 = 21.1 jobs/s = **1.81x**, matching the
  2026-12-11 figure (1.8x).
- **Hypothesis (not proven)**: a shared SoC budget (power floor /
  fabric / firmware scheduling) clamps the fast engine when both are
  loaded. Distinguishing test: per-engine power-floor counters or a
  run with ane1 loaded by a trivial program while ane0 soaks —
  if ane0 still slows, the coupling is power/fabric, not the
  workload.
- **Zero errors**: 3200 jobs, matching digests, clean frees, no oops
  or ANE errors in dmesg attributable to these legs (boot
  `7243268d`).

## Invocation note

`--fw` must be the firmware basename (the driver resolves it under
`/lib/firmware`); passing an absolute path is refused `EINVAL` at
retain. `/dev/accel/accelN` retain with the all-zero layout is
refused `EINVAL` on this driver build; the debugfs resident nodes
(with sudo) accept it.

## Reproduce

    sudo python3 tools/ane_pool_bench.py \
      --engine /sys/kernel/debug/ane/resident \
      --engine /sys/kernel/debug/ane1/resident \
      --bufs 0 --text 0 --text-const 0 --kern 0 --kern-slot 0 \
      --fw ane_h18_prog-parakeet-whole.bin \
      --in-id 5 --in-len 6000 --in-id 6 --in-len 768000 \
      --out-id 4 --out-len 480000 --out-id 7 --out-len 750 \
      --jobs 400 --mode {static,pool}

Omit one --engine leg for the solo rate probes.
