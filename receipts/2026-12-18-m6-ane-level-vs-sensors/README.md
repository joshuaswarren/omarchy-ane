# M6 per-call level, boot 97b1f67b: flat at 470 us, 33 to 35% above the earlier boot's idle state, and no sensor tracks it

Receipt plus one new tool (`tools/ane_level_trace.py`, 13 tests, 19 mutants each killed). No driver or runtime change; every read is
sysfs, every ANE call is a plain debugfs call (no `ioctl_multi`, no `callm`), no module parameter was written.

Question, from the earlier M6 receipts (#842, #847): the per-call time of a plain-call stream sat near 355 us for seconds and near
285 us at other times, a 20% swing with the cause open. The one sensor device on the M6 is `macsmc_hwmon` (125 temperature inputs and
a fan; no power node, no frequency node). Does the level track any of it, or the cpufreq policies, or the ANE's runtime power state?

Answer: on this boot the question does not arise, because the two levels are not there. Four 100 s runs of the same stream that #847
used (engine 0, 8 programs of the 32-program spec, plain calls, main process on CPU 8) sat at **470 us per call in 94 to 97 of 98
one-second windows in every run**, with 1 to 4 isolated windows at 372 to 412 us. No second persistent level, and not the 285 us
level. The M6 has been rebooted since #847, and the same stream measured 347 to 353 us per call in all three #847 rounds, so this boot
is 33 to 35% slower for the identical stream. The whole difference is device time (reply ns is 97.4 to 97.8% of the call wall, and the
driver's own `ane_stats` counter gives 449 us of device busy per job). Within the boot, nothing slow tracks the level: the sensors that
moved most changed by 5.7 to 10.2 C inside each sampled run (all temperatures 36 to 61 C, fan fixed at its 1000 rpm floor) and the
first 20 and last 20 windows of every run agree within 0.6%.

## Method

Four runs of 100 s each, in the order ON OFF OFF ON. ON = a separate sampler process on CPU 1 read every `macsmc_hwmon` temperature,
the fan, both cpufreq policies' `scaling_cur_freq`, both engines' runtime-PM status and suspended time, and `ane_stats`, once a second
(a full sweep costs 10 to 21 ms); OFF = no sampler, so a sampler that is itself a companion (#847) could not hide. The stream records
every pass (start, wall, the sum of the reply ns); the analysis takes the median call time of each 1 s window (first and last window
dropped), splits the series into two levels (1-D two-means; "one level" under a 10% gap), says how much of the level gap is device
time, and tests every sensor with the maximum |Spearman rho| over sensors against circular shifts of the level series (shifts of 5
windows or more, 89 of them), which keeps the level's autocorrelation. One step against one trend cannot be told from drift by any
shift test, and the p cannot go below about 2/90.

| run | sampler | calls | wall per call, p10 / p50 / p90 (us) | windows below the split (of 98) | device share, main level |
|---|---|---|---|---|---|
| 1 | ON | 217,536 | 460.2 / 470.0 / 476.7 | 4, at 402, 378, 372, 405 us | 0.978 |
| 2 | OFF | 216,664 | 464.2 / 470.2 / 475.6 | 3, at 399, 374, 408 us | 0.978 |
| 3 | OFF | 216,928 | 466.9 / 470.0 / 473.2 | 1, at 400 us | 0.978 |
| 4 | ON | 217,544 | 465.4 / 468.8 / 476.4 | 2, at 412, 392 us | 0.978 |

Total 868,672 plain calls; every pass's digests equal the first pass's (the recorder refuses otherwise), rc 0 on all four, the kernel
log delta is 14 lines (12 of driver command traffic and two "watchdog did not stop" lines from another process at the end), none
matching Oops, BUG, KASAN, Unable to handle, panic or slab.

## Predictions, as filed in the ticket before the run

| # | prediction | result | |
|---|---|---|---|
| 1 | at least 2 of 4 runs show two levels (two-means gap of 10% or more) | gap 14.4 to 17.2% in 4 of 4 | held as written; the criterion was too weak, see below |
| 2 | where two levels show, at least 70% of the wall gap is device time | 98 to 99.5% in all four (80.3 of 80.7, 75.8 of 77.1, 68.4 of 69.9, 66.2 of 67.5 us) | held |
| 3 | circular-shift p of max abs rho over all sensors above 0.05 in both ON runs | p 0.089 (best temp106, SMC Tp0g, rho -0.32) and 0.722 (best temp50, SMC TVN0, rho +0.20) | held, run 1 narrowly and on 4 low windows |
| 4 | cpufreq constant, ANE runtime status active, suspended time unchanged | policy0 4788000 and policy1 2940000 in every sample; both engines active, suspended 0 ms | held |
| 5 | ON against OFF median call time within 3% in both neighbour pairs | ON 470.0 against OFF 470.2 (-0.04%); OFF 470.0 against ON 468.8 (-0.26%) | held |
| 6 | digests equal, rc 0, clean kernel log | yes | held |

No falsifier fired. Prediction 1 is the weak one: the two-means split of a series that is 94 of 98 windows at one value and a few
dips will always report a gap of 15%, and that is what it did. What I meant, and what the earlier receipts showed on the earlier boot,
was a level that alternates for seconds at a time. This boot has none of that. I should have written the criterion as "each level
holds at least 10 windows"; by that rule prediction 1 missed (0 of 4 runs).

## What the sensors say

- Temperatures are not a driver on this boot. In run 1 the largest mover (`TPD0`) ranged 10.15 C and the next three 7.4 to 8.1 C; in
  run 4 the largest ranged 7.95 C (`extras.txt` has the four largest of each). The first-20 and last-20 window medians differ by 0.6%
  or less in every run (run 1: 471.0 against 468.3). A thermal-throttle story would show the level following temperature; it does not
  move over a 36 to 61 C range.
- The 4 dips of run 1 are single seconds (windows 36, 59, 69, 96), not a state. The sensor test over 128 series has 4 low windows to
  work with, so it has little power; its best |rho| of 0.32 comes with p 0.089 in run 1 and 0.20 with p 0.722 in run 4.
- cpufreq is constant, as is the fan, and both engines stay `runtime_status` active with 0 ms suspended for the whole boot (6.5 million
  ms of active time at the first read), so the ANE block is not being power-gated between calls.
- The sampler is not a companion at 1 Hz on this boot: ON and OFF runs agree within 0.3%.

## What differs between the boots, and what I cannot tell

The module is the same file (sha prefix 95c5f3bd), `pmc_floor=0` and `call_spin_us=512` as before, and the kernel version is the same
(I did not read the module's other parameters on the earlier boot). What I can see is the kernel command line: this boot's has no
`modprobe.blacklist=amdgpu module_blacklist=amdgpu` (my reads of `/proc/cmdline` on the earlier boot showed both; that is not in any
receipt), `amdgpu` is loaded, and its hwmon device is present. The RX 7600 was rebound between the two boots by other work; I did not
touch it. Two readings fit the data and I cannot separate them with a read-only run on one boot: a boot-time ANE clock state that
differs between boots (the earlier boot's two levels could have been that state changing, this boot's flat 470 us that state parked
low), or the GPU being bound. The driver's counter says the ANE itself runs 41 to 48% longer per job (449 us) than the 304 to 318 us
it showed on the earlier boot (`ane_stats`, but those were the 16-program-per-engine wavefront bench, not this stream, so the 33 to
35% on the identical stream is the number to use).

A decisive test needs a boot with `amdgpu` blacklisted again, followed by this same row (about 8 minutes, read-only), and ideally two
boots of each configuration, since a boot-time clock state would otherwise be confounded with the configuration. That is a reboot the
owner of the RX 7600 work would have to schedule. The row generator is ready; its pins (boot id, module hash) are re-read per boot.

## Not measured

- Anything the ANE clock does: no sysfs node reports it on the M6. Device time is the only evidence, and it says only that the ANE is
  slow, not why.
- One boot with the GPU bound. No boot with it blacklisted was available.
- Power: `macsmc_hwmon` has no power node here, so there is no watt reading to correlate.
- The dual-engine paths (#841 and later). This is one engine's stream with the other engine idle.
- Whether the earlier boot's alternation was thermal. It may have been; this boot's 36 to 61 C range shows nothing, and the earlier
  boot's temperatures were not recorded.

## Reproduce

```
python3 receipts/2026-12-18-m6-ane-level-vs-sensors/scripts/check-regen.py receipts/2026-12-18-m6-ane-level-vs-sensors/data/m6-boot-97b1f67b
python3 receipts/2026-12-18-m6-ane-level-vs-sensors/scripts/extras.py receipts/2026-12-18-m6-ane-level-vs-sensors/data/m6-boot-97b1f67b
python3 -m pytest tests/test_ane_level_trace.py
```

`check-regen.py` recomputes each run's analysis from its recorded trace and samples and compares the rendered text with `summary.txt`
(all four match). The first attempt at this row failed before it opened an engine, because the script did not pass `--no-lock` under
sudo (the guard already holds the device lock); it produced no data and the script is fixed.

## Files

- `scripts/run-level.sh`: the on-host runner (arm order, sampler start and stop, kernel-log gate).
- `scripts/check-regen.py`, `scripts/extras.py`: the regeneration check and the per-run extras above.
- `data/m6-boot-97b1f67b/`: `NN-ON|OFF.trace` (every pass), `NN-ON.samples` (one line per second), `NN-*.analysis.json`,
  `summary.txt`, `extras.txt`, `dmesg-delta.txt`.
