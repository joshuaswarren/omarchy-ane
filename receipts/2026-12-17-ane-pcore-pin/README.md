# Falsification: pinning the ANE submitter to the performance cores is not a speedup and is unsafe as a default (RSI-1 #12799 next)

Date: 2026-12-17. Host: a 16-inch M1 Max (T6001, H13) running the in-tree `ane`
driver (ABI-1), kernel 7.3.0-6-2-egpu-ARCH, cpufreq governor `performance` on
every core, `boost_idle_ms` = 100. Tree: origin/main 9765e6b4, `make -C tools
ane-session ane-run`. No outer flock on `/var/tmp/ane-run.lock` (the tools take
it internally); userspace only, no kernel or module change. Receipts-only PR:
no bit-exact speedup was found, so there is no code to ship.

## Why this lever

The previous receipt (2026-12-16-jw16-ane-submit-tax-falsification) showed the
8-block pass is ~20 ms wall, of which ~10.4 ms is per-submit kernel machinery
inside the blocking SUBMIT ioctl, and closed batch submit, async submit, thread
overlap, MIL fusion and weight packing. It did not test where the submitting
thread runs. The M2 Max receipt (2026-10-15-m2-qwen-pin-pcores) found that when
the scheduler moved the submitter to the efficiency cores, per-call wall rose
about 15% while device exec time did not change. The same shape (host-side
cost, identical exec) could hide in the jw16-class tax, and affinity is
userspace-only and bit-exact by construction. DVFS is already closed here:
the governor is `performance` and every core reads max frequency.

Topology (`cpu_capacity`): cpu0-1 are efficiency cores (456, 2.064 GHz), cpu2-9
are performance cores (1024, 3.228 GHz).

## Method

`tools-used/pin_abba.py` (stamps `[wall_ms, device_ms]` per pass from
`tools/qwen4/session_mlp.py --blocks 8`, CHAIN default, 120 rounds per leg,
pass 0 dropped, leg value = median pass, arm value = median of leg medians).
Arms differ only in the CPU affinity mask (`taskset -c`, inherited by the
`ane-session` child):

- **U** the inherited mask, every CPU (the shipping default)
- **P** performance cores only (cpu2-9)
- **E** efficiency cores only (cpu0-1), a negative control that shows the metric
  is sensitive to placement

Per rep the legs run U P P U then E. For every leg the harness samples the
threads of the `ane-session` child that are in state R every 10 ms and bins
them by core class (`eff_share`), so each arm's real placement is measured, not
assumed. Every leg's final output is hashed (sha256 of `--save-out`); the run
fails unless all hashes are equal.

Three conditions, each with the harness's own CPU spinner processes (one
`taskset`-pinned busy loop per performance core, killed in a `finally`):
idle, 6 spinners (cpu2-7 busy, two P cores free), 8 spinners (every P core busy).

## Results

All 100 legs produce the same output hash (`0f6f2e98910e...`): bit-exact,
0 mismatches. Wall = pass wall median (ms), median of leg medians.

| condition | legs (U/P/E) | U wall | P wall | E wall | P/U | U eff_share (range over legs) |
|---|---|---|---|---|---|---|
| idle | 16/16/8 | 20.460 | 20.420 | 23.055 | **0.998** | 0.00 - 0.06 |
| 6 spinners | 12/12/6 | 20.380 | 20.255 | 22.370 | **0.994** | 0.00 - 0.08 |
| 8 spinners | 12/12/6 | 23.955 | 40.950 | 26.505 | **1.709** | 0.46 - 1.00 |

(`data/summary_*.json`: per-leg medians, min/max, eff_share, sha256; `data/run_load*.log`.)

## Reading

1. **Placement matters, the default already handles it.** The E-core control is
   +12.7% at idle (23.055 vs 20.460 ms, +2.6 ms/pass) with identical device
   exec work, so a submitter on an efficiency core would be a real loss. But on
   an idle machine the unpinned default sits on the performance cores in 15 of
   16 legs (the 16th: 6% of samples on an E core) and P vs U is 0.998, inside
   the leg-to-leg noise. The ioctl's completion poll keeps the thread hot, so
   the scheduler does not demote it.
2. **Two free performance cores: still no gain.** With cpu2-7 busy the default
   leaks up to 8% of samples onto the E cores and its legs spread 20.21-21.43 ms
   against 20.17-20.81 ms for P, but the medians are 20.380 vs 20.255
   (P/U 0.994): well under the +2% bar this repo requires.
3. **All performance cores busy: pinning is a 1.71x regression.** The scheduler
   moves the default onto the E cores (eff_share 0.46-1.00) and loses only 17%
   (23.955 ms vs 20.4 idle). The P-pinned arm has to timeshare with the spinners
   and takes 40.950 ms. A default affinity mask to the performance cores would
   turn a contended machine's 17% loss into 100%.

## Conclusion

Affinity is not a bit-exact speedup on this surface: the default placement is
already optimal when cores are free and better than pinning when they are not,
so no pinning code is shipped. Together with the previous receipt, every
userspace-reachable lever on the ABI-1 per-submit tax (batch, async, overlap,
fusion, packing, state buffers, DVFS, placement) is now measured and closed;
the remaining ~10 ms/pass needs a kernel driver change (single-lock multi-submit
or work in `ane_tm_execute`), which is outside userspace-only lanes.

## Reproduce

```
make -C tools ane-session ane-run
python3 receipts/2026-12-17-ane-pcore-pin/tools-used/pin_abba.py \
    . PACKS_DIR OUT_DIR --reps=8 --rounds=120 --blocks=8 [--load=N]
# PACKS_DIR holds mm_gate/ mm_up/ mm_down/ silu_mul/ x.npy (qwen4 packs)
```

`tools-used/run_loaded.sh` is the wrapper that ran the two loaded sweeps. The
idle summary was produced by the same harness before the `--load` option
existed (identical arm logic); its summary therefore has no `load_spinners`
field.
