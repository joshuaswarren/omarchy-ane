# M6 Mac mini, fresh boot: the dual-ANE profile again, and a late first call after about 5 ms of idle that is certain when the gap repeats

Question: after the M6's reboot both ANE engines came back healthy. Does the dual-engine profile of the earlier M6 receipt (PR 842) reproduce on
this boot, and if not, where does the difference sit?

Answer: the dual scaling reproduces (dual over single per-run median 1.90 to 2.01 in six runs), the device time per job is a different level
(single arm 320 to 341 us, the earlier boot 277 to 325), and the dual arm's host share is 13 to 17 percent where it was 5 to 6 percent. **The whole
difference in host share is one event**: engine 1's first call in the last dual arm of every block is 0.85 to 0.96 ms slower in wall time than the
reply ns it reports, in 40 of 40 blocks in all six runs. Eight probe rows on the same boot show what that event is and is not. It is a late first
call of an engine that has been idle for about 5 ms or more. It is not specific to engine 1, not the submitting thread, not the order two threads
start in, not a busy neighbor engine, not a switch of program, and not the profile's own reads of `ane_stats`. **Whether a given burst is late
depends on the engine's idle history.** With the same gap repeated back to back, which is the profile's own pattern, the first call is late in 100
percent of bursts at every gap from 5 ms to 50 ms (12 of 12 cells, 720 bursts) and in 0 percent at 0 ms; with the gaps visited in a shuffled
mix it is late in about 40 percent of bursts at 3 programs per engine and about 77 percent at 8 and at 16. The cost when late grows with the gap
(median 0.96 ms at 5 ms, 1.14 at 22, 1.37 at 50). That reproduces the profile's 100 percent. It says the dual arm's extra 0.85 to 0.96 ms is the
wake of an engine that sat idle, which the harness did not cause. It does not say why the engine behaves so (the driver or the hardware's idle
handling), and it does not say whether the product path pays it in a real dual run. No default is changed. A pre-wake of the idle engine ahead of a
dual burst, overlapped with the other engine's work, is the candidate lever; it is untested here.

## The boot

| | earlier profile receipt | this receipt |
|---|---|---|
| boot | 64fcdda3 | f4149273 |
| `ane_h18` module | build 95c5f3bd (file hash), 180224 bytes loaded | loaded build-id begins a6712f75, 196608 bytes; the parameter set is the same except `max_resident` is gone |
| amdgpu | blocked on the command line | loaded, the RX 7600 bound to it (module list and pci driver link read; nothing else of it opened) |
| `pmc_floor`, `call_spin_us`, `engine_mask` | 0, 512, 3 | 0, 512, 3 |
| cpufreq policy0 / policy1 | not recorded | 4788000 / 2940000 kHz, unchanged across every run |

Three things differ at once (boot, module build, amdgpu), so a difference in level cannot be put on one of them. The module here is not the one
the earlier M6 receipts measured: a file with a different build replaced it on disk after the boot loaded the driver, so the run script reads the
loaded module's build-id from its notes and refuses a row whose pin does not match (`scripts/run-fresh-boot.sh`). Neither build has a `callm` verb,
so only plain calls were measured. Other M6 receipts describe a per-call level of 285 to 355 us on one boot and a flat 470 us on another with amdgpu
bound. This boot, also with amdgpu bound, sits at 320 to 341 us per job in the single arm, so amdgpu bound does not by itself give the 470 us level
(the module build differs from that boot's, so that is all this says).

## The matched profile

The merged `profile-dual.py` unchanged, with the same arguments as the earlier receipt (16 programs per engine, 40 blocks of D S S D) and the same
tool files that run used (`ane_chain.py`, `ane_wavefront.py`, `ane_wavefront_bench.py`, `spec32.json`). Two sets of three runs, 22:33Z and 23:06Z.

| | 22:33Z run 1 | run 2 | run 3 | 23:06Z run 1 | run 2 | run 3 | earlier boot |
|---|---|---|---|---|---|---|---|
| dual over single, per-run median of blocks | 2.012 | 1.902 | 1.968 | 1.962 | 1.984 | 1.931 | 1.965 |
| lowest block | 1.690 | 1.619 | 1.682 | 1.723 | 1.379 | 1.508 | 1.880 |
| single arm, device busy per job (us) | 340.9 | 320.3 | 339.5 | 325.8 | 325.2 | 320.7 | 304.9 |
| dual arm, busy per job, engine 0 / engine 1 (us) | 306.5 / 312.0 | 296.1 / 300.5 | 306.8 / 312.5 | 292.5 / 301.0 | 290.9 / 298.2 | 293.0 / 301.0 | 288.2 / 290.8 |
| single arm host share of wall | 4.1% | 3.2% | 3.4% | 3.7% | 3.3% | 3.6% | 3.0% |
| dual arm host share, engine 0 / engine 1 | 14.5 / 12.9% | 15.7 / 14.4% | 15.0 / 13.4% | 15.8 / 13.4% | 16.8 / 14.7% | 16.4 / 14.1% | 6.2 / 5.3% |
| engine 1 first call late, last dual arm / first dual arm | 40 / 1 of 40 | 40 / 1 | 40 / 0 | 40 / 1 | 40 / 1 | 40 / 1 | not split |

Every run: rc 0, every digest equal to its solo reference, no failure line in the kernel log (3120 to 3125 lines per set, all ordinary driver
retain, free, doorbell and command lines). A call is late here when its wall time minus its reply ns is over 100 us.

The dual arm's host time (wall minus the busiest engine's device time) has a median of 825 to 1088 us against 251 us on the earlier boot. Dual arms
whose engine 1 first call is not late have a host median of 255 to 258 us in the first set, the earlier boot's value; arms where it is late have 1099
to 1236 us. The first call of a dual-arm thread has a median of 13 to 16 us and a mean of 253 to 278 us (the earlier boot: 14.4 and 14.9 us); later calls are
normal (median 11.2 us). Single arms are unchanged (host median 303 to 327 us against 307). When it is late, the median extra cost is 851 to 958 us.

The last dual arm of a block follows two serial arms on engine 0, so engine 1 has made no call for about 22 ms. The first dual arm follows the
previous block's last dual arm directly.

## The probes

`tools/ane_wake_probe.py` (new, 24 tests, 51 mutants killed): bursts of K plain calls on one engine after an idle gap counted from that engine's own
previous call (a priming call opens each cell), cost = call wall minus reply ns, every call's digest checked against a solo reference. Cells are
visited in a seeded shuffled order each round, or with `--blocked` all rounds of a cell back to back. Submitters: P a persistent thread asleep
through the gap, W the same spinning, F a new thread per burst, N the other engine kept busy through the gap, C and R two fresh threads started
together (the cold engine's first, or the neighbor's first). The priming call runs the burst's own first program (prime +0) or the engine's last
(prime -1). `--stats-paths` runs every cell with and without both `ane_stats` nodes read just before the burst, as the profile does. Share of
bursts with a first call over 100 us late, pooled over both engines:

| time (UTC) | structure | K | gaps 0 and 2 ms | gaps 5 ms and up | late median (gaps 5 ms and up) |
|---|---|---|---|---|---|
| 22:46 | P / W / F, nothing else running | 3 | 2.0% | **26.8%** (P 25.7, W 28.3, F 26.3; engine 0 26.4, engine 1 27.1) | 837 us |
| 22:58 | P | 3 | 7.1% | **50.2%** | 703 us |
| 22:58 | N, the other engine busy through the gap | 3 | 18.3% | **52.5%** (22 and 50 ms: 57.1%) | 685 us |
| 23:15 | P / C / R | 3 | 0.5 / 0.5 / 1.0% | **47.0 / 48.7 / 49.0%** | 1261 / 957 / 1447 us |
| 23:21 | P / R, prime -1 and +0 | 3 | 0.5 / 1.8% | **39.2 / 40.6%** (prime -1 against +0 at 22 and 50 ms: 41.5 against 39.8%) | 1110 / 1404 us |
| 23:27 | P / R, prime -1 | 16 | 0.0 / 2.5% | **78.6 / 80.0%** (per cell 72 to 87%) | 890 / 1249 us |
| 23:29 | P / R, prime -1 | 8 | 0.0 / 6.7% | **77.8 / 80.0%** (per cell 72 to 87%) | 1171 / 1407 us |
| 23:46 | P / R, prime -1, no stats read / stats read | 16 | P 0.8 / 0.8, R 2.5 / 8.3% | **P 79.2 / 75.6, R 78.3 / 77.5%** | P 897 / 923, R 1228 / 1246 us |
| 23:54 | P / R, prime -1, **blocked** (one cell's 60 rounds back to back) | 16 | 0.0 / 0.0% | **100.0 / 100.0%** (every cell: 12 of 12 at 5, 22 and 50 ms) | P 1003, R 1286 us |

What the probes say:

- **Not engine 1.** Engine 0 is late as often as engine 1 (26.4 and 27.1 percent in the first row, 47.9 and 57.1 in the N row).
- **Not the submitting thread.** A persistent thread asleep (25.7 percent), the same thread spinning so its CPU stays warm (28.3), and a new thread per
  burst (26.3) are the same. In the 23:15Z pair row the neighbor engine's own first call, started in a fresh thread at the same instant, is late in 0
  to 5 percent of bursts while the cold engine's is late in 43 to 51 (the later rows with the pair give the neighbor 0 to 5 percent as well): it
  follows the engine that was idle, in either start order.
- **Not a busy neighbor.** Keeping the other engine calling through the gap gives 52.5 percent against 50.2 with nothing running.
- **Not a program switch.** Priming with the engine's last program, so the burst starts on a different resident program, gives 41.5 percent at 22 and
  50 ms against 39.8 with the same program.
- **It needs idle.** At gaps of 0 and 2 ms the pooled share is 0 to 7 percent in the rows without a neighbor busy through the gap (18 percent with one),
  and it appears at 5 ms (24 to 57 percent in a cell at K=3); in the first row it does not grow with the gap from 5 ms to 500 ms. The second call of a
  burst costs 6 to 17 us in every cell.
- **It depends on the number of programs an engine cycles through (K), in a step and not a slope.** About 40 percent at K=3, 77.8 at K=8, 78.6 at
  K=16 (P). K between 3 and 8 was not measured, and the late cost does not follow K either (1171 us at K=8, 890 at K=16 for P).
- **Neither its share nor its cost is stable over time.** Mode P at K=3 and gaps of 5 ms and up: 25.7 percent at 22:46Z, 50.2 at 22:58Z, 47.0 at
  23:15Z, 39.2 at 23:21Z; the late median 863 us, 703, 1261, 1110. Something outside the probe moves them; it is not identified.
- **Not the profile's `ane_stats` reads.** Reading both nodes just before the burst, as the profile does, gives P 75.6 and R 77.5 percent at gaps of 5
  ms and up against 79.2 and 78.3 without the read (23:46Z, K=16; at 22 and 50 ms P 77.9 against 80.8, R 77.9 against 75.0).
- **It is the engine's idle history.** The same cells as the 23:46Z row, visited blocked (all 60 rounds of a cell back to back, so the engine sees
  the same gap 60 times running), give 100 percent late at every gap from 5 ms to 50 ms in both modes and on both engines, and 0 percent at gap 0.
  Shuffled, the same cells give 63 to 87 percent. The profile repeats a 22 ms gap on the idle engine every other arm for 40 blocks in a row; that is
  the blocked case. The late cost in the blocked row grows with the gap: median 956 us at 5 ms, 1137 at 22, 1368 at 50. The row does not say how
  many repeats or what mix of gaps it takes, or what in the engine or its driver keeps track.

## Predictions as filed

Each row's label carries its prediction and falsifiers, written before the row ran. Scored here, including the misses.

| row | filed | held | missed |
|---|---|---|---|
| profile, 22:33Z | 5 | median ratio 1.90 to 2.10 in each run; single-arm host share under 6% (3.2 to 4.1%); engine 1 within 5% of engine 0 (1.5 to 1.9%) | every block at least 1.8 (lowest 1.62 to 1.69); the three runs agree within 3% on busy per job (6.4% spread); level 440 to 500 us (measured 320 to 341) |
| wake probe, 22:46Z | 7 | gaps 0 and 2 ms under 10% and onset between 2 and 22 ms (onset at 5 ms); late median 700 to 1000 us, no growth with the gap; second call under 30 us; digests, rc, log | engine 1 mode F at 22 ms and up at least 80% late (measured 16 to 44% per gap); engine 1 modes P and W at least 60% (16 to 40%); engine 0 mode P at least 50% (16 to 40%). The falsifier (F, engine 1, under 40%) fired |
| neighbor, 22:58Z | 7 | second call; digests, rc, log | N at 10, 22 and 50 ms at least 80% (45 to 65%); N at 5 ms at least 50% (40 and 52%); N at gaps 0 and 2 ms under 10% (18.3%, 35 to 38% at 2 ms); mode P pooled 15 to 40% (50.2%); late median 700 to 1000 us in N (685; 714 at 22 and 50 ms). The falsifier on mode P pooled outside 10 to 50% fired by 0.2 points |
| profile again, 23:06Z | 5 | late median 700 to 1000 us (853 to 898); median ratio 1.90 to 2.10 with a block under 1.8 in some run (all three); single busy per job 300 to 360 us (320.7 to 325.8); digests, rc, log | the share falls to 30 to 70% (it stayed 100%). The falsifier (still 90% or more in all three runs) fired |
| pair, 23:15Z | 7 | neighbor's own first call at most 20% (0 to 5%); gap 0 under 10% (at most 2%); mode P pooled 20 to 60% (47.0%); second call (at most 13.0 us); digests, rc, log | mode R at 22 and 50 ms at least 80% (43 to 51%); mode C at least 80% (44 to 50%). The falsifier (R under 60%) fired |
| switch, 23:21Z | 7 | mode P same program pooled 20 to 60% (38%); switch at gap 0 under 10% (0 to 1%); second call; digests, rc, log | switch at 22 and 50 ms at least 90% (41.5%); late median after a switch 700 to 1100 us (1266); mode R with the switch cold engine at least 90% (27 to 44%; the neighbor at most 20% held, 0 to 2%). The falsifier (under 60%) fired |
| K=16, 23:27Z | 6 | gap 0 under 10% (0 to 3%); second call; digests, rc, log; neighbor at most 20% (0 to 2%) | mode P at 22 and 50 ms at least 90% (77.1%); mode R cold engine at least 90% (72 to 85%); late median 700 to 1100 us (P 1036 held, R 1301). The falsifier (P under 60%) did not fire |
| K=8, 23:29Z | 6 | R within 10 points of P at 22 and 50 ms (78.8 against 76.2%); second call (at most 16.6 us); digests, rc, log | P at 22 and 50 ms 50 to 70% (76.2%); late median 800 to 1000 us (P 1359 at 22 and 50 ms). Gap 0 under 10% held pooled (3.3%) but one cell, R on engine 0, read 10%. The falsifier (under 35% or over 85%) did not fire |
| stats read, 23:46Z | 7 | without the read P at 22 and 50 ms 65 to 90% (80.8%); the warm neighbor at most 20% with and without the read (at most 8%); second call (at most 16.0 us); digests, rc, log | with the read P at 22 and 50 ms at least 90% (77.9%); the read raises the share by at least 10 points in P and in R (-2.9 and +2.9); gap 0 under 10% in every cell (one cell, R engine 1 with the read, at 10%). The falsifier (under 10 points in P) fired |
| blocked, 23:54Z | 6 | P at 22 and 50 ms at least 95% (100%); R cold engine at least 95% (100%) and the neighbor at most 20% (at most 7%); gap 0 under 10% (0%); second call (at most 19.2 us); digests, rc, log | late median 700 to 1400 us: P 1102 held, R 1410 at 22 and 50 ms is 10 us over (1286 over all gaps of 5 ms and up). The falsifier (P under 87%) did not fire |

The label of the profile row at 22:33Z did not say which arm its "host share over 15 percent" falsifier meant. I read it as the single arm, as the
earlier receipt did; read for the dual arm it fires in run 2 (15.7%) and, at 15.0%, is at its edge in run 3.

## What this closes and what it does not

- It closes the guess that the extra dual-arm host time is a property of engine 1, of how two threads are started, of the profile's `ane_stats`
  reads, or of a program switch. It is the first call of an engine that has been idle, on either engine, the warm neighbor in the same arm does not
  have it, and with a repeated gap it is certain.
- It explains why the probes under shuffled gaps showed 27 to 87 percent and moved with time: the share depends on the mix of gaps the engine has just
  seen (and on the programs it cycles through), so a run's share is a property of its schedule as much as of the machine.
- It does not say what in the engine, its firmware or the driver keeps the idle history, and it does not say whether the late call is a power-state
  exit (nothing here reads one).
- The product path `ane_wavefront.parallel_wavefront` starts a fresh thread per engine in engine order on every call, as the profile's dual arm
  does; whether it pays this cost in a real dual run is not measured here.
- The kernel's side is not looked at: nothing here reads a runtime power state, an interrupt count or a clock of the engines (no sysfs node reports
  an ANE clock on this machine, per the other M6 receipts).

## Limits

- One boot (f4149273) and one module build; the earlier receipts' module build is not loaded, and the boot, the build and amdgpu all differ from them.
- 100 us as the late threshold is a choice. The shares move a little with it; the split between cold and warm engines in the pair rows does not.
- Rows ran in the order listed over about 55 minutes and the share and the cost drifted between them, so a comparison between rows is a comparison
  at different times; within a row the cells are interleaved and steady (the K=3 neighbor row's late share by thirds of the run: 50, 52, 51 percent).
- The probe's K=8 and K=16 bursts make 8 and 16 calls; only the first and second call are analysed.
- The blocked row ran once, at K=16, with one repeated gap per cell; a mixed schedule that keeps the engine unpredictable was only run shuffled.
- GPU jobs queued by others were held by the guard while each row ran (the rows carry `quiet-gpu`); nothing else on the machine was controlled.
  Other activity could explain the drift in the share and the cost over time; the probe does not measure it.

## Files

- `scripts/run-fresh-boot.sh`: records the loaded module by build-id, its parameters, amdgpu and the pci driver link (read only), cpufreq before and
  after each run, and marks and checks the kernel log with `tools/klog_delta.py`; refuses a row whose pinned build-id does not match.
- `scripts/pooled.py`, `scripts/call-overhead.py`: every pooled number above. `python3 scripts/pooled.py wake <result.json>`, `... profile <result.json>`.
- `tools/ane_wake_probe.py`; `python3 tools/ane_wake_probe.py --summarize <result.json>` prints a row's table.
- `data/fresh-f4149273-223323` and `-230608`: the two profile sets. `-224549`, `-225751`, `-231528`, `-232123`, `-232704`, `-232852`, `-234605`,
  `-235354`: the probe rows in the order of the table. Each holds `steps.txt`, `module-identity.txt`, the kernel-log delta and check, and `run*/result.json`.
- The profile's analysis: `python3 receipts/2026-12-17-m6-dual-ane-profile/scripts/analyze-regimes.py <result.json>`.
