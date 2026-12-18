# The M6's second ANE engine is as slow as the first on the slow boot: the 36 percent is on both engines

On the M6 Mac mini's current boot an ANE engine takes about 36 percent longer per call than on the previous boot (470 us
against 347 to 353 us for one engine-0 stream, #859). That run watched engine 0 only, so it left open whether the slowdown
belongs to one engine or to the whole chip. This receipt reruns the engine-solo A/B from #850 unchanged on the current boot.
Both engines are slowed by the same amount, all of it device time.

## Result

Same 16 programs retained on both engines, run serially one engine at a time in the order 0 1 1 0 four times (16 blocks of 24
passes of 16 calls), every call digest equal between the engines, rc 0, no kernel-log lines during the run. Guarded row,
hash-pinned and boot-pinned, 6,144 plain calls (3,072 per engine, matching the driver's job counters).

| | engine 0 | engine 1 | previous boot (#850), engine 0 | previous boot, engine 1 |
|---|---|---|---|---|
| pass wall, median over blocks (16 calls) | 7732.4 us | 7720.2 us | 5675.9 us | 5703.5 us |
| per call | 483.3 us | 482.5 us | 354.7 us | 356.5 us |
| driver `busy_ns` per job over the run (3072 jobs each) | 464.3 us | 469.2 us | 337.4 us | 343.2 us |
| host gap per call (wall minus busy) | 19.0 us | 13.3 us | 17.3 us | 13.3 us |

- Paired, engine 1 against engine 0: **-0.4 %** (engine 1 faster in 3 of 8 paired blocks). Previous boot: -0.3 %.
- Against the previous boot: pass wall **+36.2 %** on engine 0 and **+35.4 %** on engine 1; driver busy time per job **+37.6 %**
  and **+36.7 %**. The host gap per call did not move (19.0 against 17.3 us, 13.3 against 13.3 us), so the extra time is device
  time on both engines.
- The two engines still do not differ on the same programs at the resolution of this run, so a dynamic dispatch that prefers
  one engine has nothing to win on this boot either.

Busy time per job is the change in the driver's `busy_ns` over the run divided by the change in its job count, from
`data/stats-before` and `data/stats-after`. The raw blocks are in `data/solo.json`,
the tool's two lines in `data/solo.log`, and the empty kernel-log delta in `data/dmesg-delta.txt`.

## Predictions, as filed before the run

| prediction | result | |
|---|---|---|
| both engines slow: each above 420 us per call | 483.3 and 482.5 us | held |
| paired difference between the engines under 3 percent | -0.4 % | held |
| so the state is boot-wide or chip-wide, not per-engine | consistent with both engines slowed 35 to 38 percent; not a test of where the state lives | inference |

Falsifier (engine 1 under 380 us per call, a paired difference over 10 percent, a retain refused, a digest that differs between
engines, or any oops, BUG, KASAN, slab or Unable-to-handle line): did not fire.

## What this does not show

- **One boot, one run.** 16 blocks, 8 pairs. The paired -0.4 % has no usable spread at this size; the claim is "no engine
  difference at this resolution", as on the previous boot.
- **No cause.** It cannot say whether the state comes from the boot command line (amdgpu is loaded on this boot and was
  blacklisted on the previous one), from a boot-time ANE clock or power state, or from something else. The row that
  separates them is the same one on a boot with amdgpu blacklisted again, ideally twice per configuration. Nothing here was
  changed on the machine: no module parameter written, no amdgpu or RX 7600 action.
- **Program mix.** This run uses programs 0 to 15 on both engines. #859's stream used a different program set on engine 0
  (470 us per call), so the 483 us here and the 470 us there are not the same quantity and are not compared.
- **Scripts.** The run used `tools/ane_engine_solo_ab.py` and `receipts/2026-12-17-m6-ane-engine-solo/scripts/run-solo.sh`
  from #850, unchanged. The staged `ane_wavefront.py` was the version from before the parallel retain and free additions;
  the solo tool reaches only `retain_all` and `free_all` from the bench, so those later additions are not on this path.
- **Path.** Plain calls only: no `ioctl_multi`, no `callm`.
