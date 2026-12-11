# t8152 dual-ANE: engine pool vs static dispatch A/B

Date: 2026-12-11. Bench host: Mac mini M6 (T8152, H18, accel0 +
accel1), kernel `7.3.0-m6-union+`, boot id `dd949198`, python
3.14.10, driver `ane_h18` (debugfs `ane`/`ane1` resident nodes +
`/dev/accel` resident ioctls registered on the same minors).
Driver: `tools/ane_pool_bench.py` (#721, #726, #729) over
`tools/ane_chain.py` + `tools/ane_engine_pool.py`.
Program: `ane_h18_prog-parakeet-whole.bin` retained once per
engine (0.17-0.26 s), driver-default (all-zero) layout; real io
surfaces in {5: 6000 B, 6: 768000 B} out {4: 480000 B, 7: 750 B}.

## What

ABBA, 400 jobs per leg, both resident sessions on the debugfs
nodes, work-conserving pull queue vs the static alternating split:

| leg | wall s | split eng0/eng1 | avg ms/job |
|---|---:|---:|---:|
| static | 20.371 | 200/200 | 101.86 / 101.66 |
| pool   | 20.729 | 199/201 | 103.79 / 103.13 |
| pool   | 20.314 | 200/200 | 101.56 / 101.19 |
| static | 20.663 | 200/200 | 103.31 / 102.99 |

Means: static 20.52 s, pool 20.52 s. All four legs on boot
`dd949198`; bench output `~/scratch/w91-pool-bench/abba2.log`
on the host (one JSON line per leg; the earlier interrupted
static leg is `ab-run1.log`, same boot: 400 jobs, 25.038 s,
200/200 split).

## Results

- **Null result, as predicted**: the engines were rate-matched to
  ~0.2 % on this boot (~102 ms/job each), so the pull queue had
  nothing to absorb. pool > static is falsified under symmetric
  engines; the queue's value is absorbing per-call rate
  asymmetry (a separate boot of the same module, `28cb0ae9`,
  showed ~5 %: 105.94 vs 110.99 avg ms/chunk single-engine on
  ane0/ane1 — `~/scratch/w91-dual-ane-scaling/run.log` on the
  host, SUMMARY_DUAL lines for the ane0 and ane1 legs) and
  per-job cost variance.
- **Dual-aggregate contention**: a solo soak on accel0 ran
  88-91 ms p50/call vs ~102 ms/job when both engines were loaded
  — the pair contends ~12 %, so dual aggregate is ~1.8x, not 2x.
  Same boot `dd949198`; soak output
  `~/scratch/w91-pool-bench/bg-soak-ane0.log` on the host.
- **Resident sessions are exclusive per engine on both
  transports**: a second open of either the debugfs node or the
  `/dev/accel` minor while a session lives returns EBUSY
  (`~/scratch/w91-pool-bench/asym.log` on the host records the
  OSError errno 16 probe, boot `dd949198`).
- **Zero errors**: ~2900 CALL_MULTI_IO across ~12 retains on both
  engines, matching digests, clean frees, no dmesg oops through
  the bench legs (boot `dd949198`). A later probe on a different
  code path — the embedded `call` opcode on an embedded-input
  program — wedged engine 0 on the same boot; that is a separate
  defect tracked as omarchy-ane#731, dmesg capture
  `~/scratch/w91-h18-smoke/wedge-dmesg-3d16b431.log` on the host.

## Reproduce

    sudo python3 tools/ane_pool_bench.py \
      --engine /sys/kernel/debug/ane/resident \
      --engine /sys/kernel/debug/ane1/resident \
      --bufs 0 --text 0 --text-const 0 --kern 0 --kern-slot 0 \
      --fw ane_h18_prog-parakeet-whole.bin \
      --in-id 5 --in-len 6000 --in-id 6 --in-len 768000 \
      --out-id 4 --out-len 480000 --out-id 7 --out-len 750 \
      --jobs 400 --mode {static,pool}

The pack-derived emitter layout is refused EINVAL by this driver;
the all-zero layout selects driver defaults, matching the C
worker's zeroed `ane_h18_resident_layout`.
