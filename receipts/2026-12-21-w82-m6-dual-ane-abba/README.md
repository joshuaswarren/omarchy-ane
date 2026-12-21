# M6 dual-ANE on a fresh union boot: 1.81–2.15x across n=4–16, and the n=8 collapse does not reproduce

Measured on the M6 Mac mini (T8152, two ANE engines 419600000.ane + 481600000.ane), kernel
`7.3.0-m6-union+`, boot `8a74c7bf`, `ane_h18.ko` sha256 `95c5f3bd…` — the same module build the
12-17 serial-wavefront receipt and the n-sweep receipt (#900) measured. The module has no `callm`
verb, so every arm is plain serial calls, matching both earlier receipts' mode.

**Result.** Dual-engine against single-engine wavefront, n programs per engine, six alternating
pairs per run, plain `call` on both sides, two reps per n:

| n (programs per engine) | run | single median | dual median | dual/single ratio |
|---|---|---|---|---|
| 4 | r1 | 2070 µs | 1146 µs | 1.806 |
| 4 | r2 | 2601 µs | 1288 µs | 2.019 |
| 8 | r1 | 5090 µs | 2477 µs | 2.055 |
| 8 | r2 | 5037 µs | 2433 µs | 2.070 |
| 10 | r1 | 6857 µs | 3116 µs | 2.201 |
| 10 | r2 | 6719 µs | 3164 µs | 2.123 |
| 12 | r1 | 7981 µs | 3763 µs | 2.121 |
| 12 | r2 | 8163 µs | 3791 µs | 2.153 |
| 14 | r1 | 7793 µs | 4004 µs | 1.946 |
| 14 | r2 | 9218 µs | 4410 µs | 2.090 |
| 16 | r1 | 11035 µs | 5200 µs | 2.122 |
| 16 | r2 | 11217 µs | 5210 µs | 2.153 |

Every run exited 0 and every `dual_parity` check is identical on both engines (each engine's
dual-arm xor digest equals its own solo serial xor in every pair). The n = 4/8/16 runs carry
per-run kernel-log deltas (`data/n*-r*.dmesg`) holding only the driver's ordinary
doorbell/command-trace lines; the n = 10/12/14 runs were added after and their kernel-log evidence
is the post-sweep `dmesg` grep — zero oops, timeout, or WARN lines across all twelve runs
(`data/summary.txt`).

Both engines were demonstrably busy during each dual arm: the new per-arm `ane_stats` deltas in the
bench JSON show engine 0 at busy ≈ 0.93–0.97 and engine 1 at ≈ 0.31–0.34 of the measurement window,
with `jobs` deltas of 72/24, 144/48, 288/96 at n = 4/8/16. Engine 0's larger job count is expected —
it also runs the solo-serial arm inside the same capture window; engine 1 only runs its dual share.

## The n=8 collapse from #900 was boot state, not program count

The n-sweep receipt earlier today (boot `35cbef7c`, same module sha, same serial mode) measured a
median ratio of 1.191 at n=8 — a collapse it predicted and saw in all three of its runs, with two
n=8 reps failing `EBUSY` on engine 0's resident node. On this boot the same bench, same spec, same
engines and same pair count measure 2.055–2.070 at n=8, above the 1.8 bar that receipt set for
healthy scaling at n=4.

The falsifier #900 pre-registered — *a median ratio at n=10, 12 or 14 at or above 1.9* — **fires on
this boot at all three points**: 2.16 at n=10, 2.14 at n=12, 2.02 at n=14 (means of two reps). On
#900's boot those same points read 1.386, 1.503 and 1.602. Scaling here is flat-to-rising across the
whole range (1.81 → 2.20), so the mid-range collapse is not a stable property of the program count —
it belonged to that boot's engine state. The remaining difference between the two boots is
unidentified; #900's boot had already served resident-node EBUSY contention mid-sweep while this
boot's twelve runs were clean (all rc=0, zero bad kernel lines).

## Residency ceiling: exactly 16 resident programs per engine

Above n=16 the bench cannot retain the working set at all: n=17, 18, 20, 24 and 32 all fail
`OSError: [Errno 16] Device or resource busy` inside `retain_all` on engine 0's first arm — the
resident table, not a timed call, is the binding resource (`data/n17.log`, `n18.log`, `n20.log`,
`n24-r1.log`, `n32-r1.log`). n=16 passes twice; n=17 fails at retain. This answers the open
question #900 left: the earlier n=32 `EBUSY` on `write` is a **residency limit**, reproduced on a
boot where every n ≤ 16 run was clean — it is not a transient busy condition. The dual-ANE
wavefront's throughput range on this engine is therefore bounded at 16 resident programs per
engine, and the capacity boundary sits between 16 and 17.

## Matched-split pass (`--same-progs`) — and the 3:1 busy asymmetry explained

The first pass gave engine 0 programs 0..n-1 and engine 1 programs n..2n-1 — different program
sets. A second pass (`matched/`, `--same-progs`, same boot) retained the **identical** first-n set
on both engines, so the dual arm runs byte-identical work per engine. Ratios unchanged — the
scaling claim does not depend on the split choice:

| n    | rep1  | rep2  |
|------|-------|-------|
| 4    | 2.078 | 2.155 |
| 8    | 2.115 | 2.070 |
| 10   | 2.126 | 1.929 |
| 12   | 2.185 | 2.122 |
| 14   | 2.150 | 2.087 |
| 16   | 2.188 | 2.154 |

All 12 runs rc=0, `dual_parity` identical on both engines, zero bad kernel-log lines.

The identical-work pass also resolves the per-engine `ane_stats` asymmetry (accel0 busy ≈0.95,
accel1 ≈0.31; jobs 3:1). It is **not** a driver bug and not uneven program work: the stats window
covers the whole arm, and in each pair engine 0 runs 3n calls (n in the dual wave, then 2n on the
single side) while engine 1 runs n — exactly the 3:1 jobs ratio, at every n, for both splits.
accel1's 0.31 is its true duty cycle: it idles during the single-engine side by ABBA design —
it must, or it would contaminate the single-engine measurement. The counters were accurate;
the interpretation needed the matched control to prove it.

## Boot path

The machine had cold-rebooted to its disk image; the union kernel was re-fed over USB from the feed
host (`tuxvdmtool … reboot debugusb`, then kisd + linux.py feeding Image.gz, graft-v6.dtb and the
union initramfs). Both engines reported `stage=boot verdict=PASS`, `/dev/accel/accel0` and `accel1`
came up render-group-accessible, and `ane_stats` was live on both. A ~15 s host-feed window on the
ESP aura-proxy means the feed must start immediately after the VDM reset.

## Coreglass capture — and a real sampler gap it exposed

The pass ran under `coreglass/sampler.py` at 10 Hz (1822 samples, `data/sampler-capture.jsonl`).
The capture's own meta proves a coreglass bug: `engines: ["ane"]` and `accel: ["ane_h18","ane_h18"]` —
`sampler.engines()` kept only the first glob hit per type, so accel1's `ane_stats` was never read on
a dual-ANE host. Fix filed as joshuaswarren/coreglass#114 (per-device keys `ane0`/`ane1`, verified
live on this same host). To keep this run's evidence honest without the fix, the bench itself reads
`ane_stats` on both devices around each arm — that is the per-arm counter data in the JSON above.

## Bench changes in this PR

`tools/ane_wavefront_bench.py` now:

- Falls back to `/dev/accel/accel*` when the debugfs `*/resident` glob is empty (the resident node is
  root-only on this boot; the accel ABI needs no root).
- Captures `ane_stats` (`busy_ns`/`jobs`/`busy` deltas) per device around the burst and dual arms and
  writes them into the result JSON under `ane_stats`.
- Adds `--same-progs`: engine 1 retains the same first-n programs as engine 0 (the strictly matched
  split), which also drops the spec-size requirement from 2n to n for the dual arm.

## What this does not show

- Two reps per n against the sweep's five; one boot, an otherwise idle host, 10 Hz sampling.
- Serial mode only — `callm` is still absent on this module build, so the burst arms were skipped.
- Engine busy fractions come from a coarse per-arm window, not per-pair.
- No prediction was filed for this pass; treat the ratios as measurement, not a scored forecast.

## Reproduce

```
python3 tools/ane_wavefront_bench.py --spec spec32.json --engines 0,1 --n {4,8,16} --pairs 6 --json out.json
python3 sampler.py --hz 10   # coreglass, staged on the target
```

Data: `data/` — per-run JSON (timing, parity, per-arm `ane_stats`), bench logs, kernel-log deltas,
run summary, and the coreglass capture. No kernel module was loaded or changed; the host was rebooted
once into the union kernel as described above.
