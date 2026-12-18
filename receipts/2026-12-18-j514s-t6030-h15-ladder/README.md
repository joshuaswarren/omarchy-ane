# J514S (T6030, M3 Pro, G15S) H15 ladder receipt — stage-5 overlay sweep, pass/fail per rung

2026-12-18, lane w7W (devin/swe-2), for row R52 / issue #304. Written from the Omarchy Mac
Lab job record — the runs themselves executed on real hardware (`ryan-m3pro-binned`, a
volunteer **14-inch** M3 Pro, **J514S board** (per lane w82's 2026-12-01 lab report for this
device), T6030 SoC, 11-core CPU / 14-core GPU, MRX63LL/A)
on 2026-12-03. The device has been `needs_hands` since that session (kernel
`Internal error: Oops: 0000000096000004 [#1] SMP`; physical power cycle requested, still
pending); a 2026-12-10 retry job `j1210-151525-0503` was canceled waiting for the device.

Note on board id: J514S is the 14-inch M3 Pro; J516S is the 16-inch M3 Pro (both T6030 —
see `data/ane-soc/t6030.json` boards and `ane/h15/run-stage-sources.md`). The stage-0/1
passes linked to PR #173 were recorded on the 16-inch J516S, not this device.

## Ladder rungs on this Mac (J514S)

| Rung | Result | Evidence |
| --- | --- | --- |
| stage 0 `dt` | PASS | lane w82 lab report 2026-12-01 on this device (dt-parse-only) |
| stage 1 `status` | PASS | lane w82 lab report 2026-12-01, job `j1201-073341-e5c9` — 5 ANE power domains attached, pmgr ACTUAL=0xf |
| stage 2 `wrapper` (read) | measured | lane w82 lab report 2026-12-01, job `j1201-073821-edb9` — pwgate=closed, RVBAR/mbox/debug regs read; T6030 `rvbar` = `0x0000010000000001` also recorded (issue #176; `ane/h15/README-bringup.md`) |
| stage 3 `boot` | not run on J514S | — |
| stage 4 `dart` | PASS | lane w82 lab report 2026-12-01, job `j1201-074124-1046` — 4 DART instances surveyed, live_streams=0 |
| stage 5 `run` | mixed — see sweep below | lane w82 lab report 2026-12-01, job `j1201-074358-8cfd`: FAIL core-not-stopped (CPU_STATUS pinned at 0x300028); 2026-12-03 overlay sweep below |
| stage 6 `rtkit` | not attempted | README: run only after a stage-5 result |

## 2026-12-03 stage-5 overlay sweep (all jobs submitted by the lab account, one boot each, `panic=10`)

Every job: `boot-health` pass, then the `h15-job-s5-overlay-*` test, on kernels below.

| Variant | Job | Kernel | Outcome |
| --- | --- | --- | --- |
| 73m-v55 | j1203-031938-eca0, j1203-032302-8de5 | staged 7.2.11-ARCH (c8815e23) | crashed_or_hung ×2 (~61–62 s silent then panic-reboot) |
| 73n-v56 | j1203-032849-3d15, j1203-034121-f96e | staged 7.2.11-ARCH | crashed_or_hung ×2 |
| 73h-v57 | j1203-033310-4db2 | staged 7.2.11-ARCH | crashed_or_hung |
| 73h-v58 | j1203-033657-85d7 | staged 7.2.11-ARCH | crashed_or_hung |
| 73h-v60q4 | j1203-034423-0d70 | staged 7.2.11-ARCH | crashed_or_hung |
| 73n-v61 | j1203-034810-d8e0 | staged 7.2.11-ARCH | crashed_or_hung |
| 73o-v62 | j1203-035402-507f | staged 7.2.11-ARCH | crashed_or_hung |
| 73p-v63 | j1203-040043-4aa2 | staged 7.2.11-ARCH | crashed_or_hung |
| 73p-v64 | j1203-040404-18d8 | staged 7.2.11-ARCH | crashed_or_hung |
| 73p-v65 | j1203-040933-df55 | staged 7.2.11-ARCH | crashed_or_hung |
| 73q-v66 | j1203-041658-4770 | staged 7.2.11-ARCH | crashed_or_hung |
| **73q-v67** | **j1203-042051-273a** | known-good 7.2.11-16-1-ARCH | **PASS (4 s)** |
| **73r-v68** | **j1203-042538-f571** | known-good 7.2.11-16-1-ARCH | **PASS (4 s)** |
| 73r2-v69 | j1203-043159-6d0f | known-good 7.2.11-16-1-ARCH | FAIL exit 15 — overlay refused: `/soc/pmp-report@3503c0000/report@5` (label `pmp_report_ane`) is not in this DT |
| 73q-v70 | j1203-043653-55d5 | known-good 7.2.11-16-1-ARCH | FAIL exit 15 |
| (next variant) | j1203-045105-104b | — | stage_failed: corrupt staged artifact |
| (next variant) | j1203-045158-5e1b | — | canceled while booting |

Totals: 13 crashed_or_hung (11 job rows, two of them ×2), 2 PASS, 2 FAIL, 1 stage_failed,
1 canceled — 19 jobs.

The crash jobs "went silent quick, like a kernel panic" (`panic=10` rebooted each time, ~60–65 s
back) and the lost boots left no journals — attribution of the v55–v66 panics to the staged
kernel vs the overlay variant is not separable from the record.

## Verdict

- **Stages 0, 1, 2 and 4 pass on J514S** (lane w82's 2026-12-01 ladder run on this device);
  stage-2 reads measured. The H15 block answers probes on J514S.
- **Stage 5 has two exit-0 completions on this Mac**: variants v67 and v68 exited 0 in ~4 s
  on the known-good kernel `7.2.11-16-1-ARCH`. That is what the stored record proves — the
  stage-5 test's own stdout is not in the stored files, so the record shows a non-crashing
  completion, not what the run printed. The v69/v70 fails are overlay-content refusals
  (`pmp_report_ane` is absent from this board's DT), not engine faults.
- **No verified ANE program yet.** A 4 s exit-0 is a non-crashing stage-5 run, not proof of
  computed output; the coverage table's "No Linux ANE program yet" for M3 Pro stands until a
  stage-5 run prints a compute verdict on J514S.
- **The device is currently down**: kernel Oops later in this session, `needs_hands` power
  cycle pending. Follow-on rungs (stage 3, a verdict-bearing stage 5, stage 6) queue behind that.

## Evidence pointers

- Lab jobs above are retrievable with `lab job <id>` / `lab logs <id> <file>` (maclab,
  Maintainer token). Boot logs pulled for `j1203-042538-f571` and `j1203-043653-55d5`
  (`boot0/kernel.txt`, `boot0/journal.txt`, `boot0/dmesg-errors.txt`) — they carry only the
  boot-level warnings; the stage-5 test's own stdout is not in the stored files.
- Coverage row: README "Measured result" for M3 Pro (T6030).

Author-Model: devin/swe-2
