# M6 ANE resident call timeout (issue #1085): the retry, what the board already answered, and why the acceptance is not met

Goal G05 asked for retry logic so that later resident opens succeed after a `-108` timeout, verified by
the issue's repro. This receipt records what was built and what the board said.

## 1. The retry exists and is proven in the harness; it is off by default

`cmd_retries` (module parameter, default **0**): when the firmware does not answer a resident slot's
TERMINATE_PROCESS or DESTROY_PROGRAM within `hs_wait_ms`, the driver rings the IO doorbell on the
still-pending slot again and waits as long, up to `cmd_retries` times, before the slot is HELD and
the engine broken. A slot the firmware returned in the meantime is taken without a ring; the cursor
moves only on an answer and the answer is validated like `ane_h18_cmd_body`'s. Sim QC8a-e
(`cmd_retries=2`): answered on the second ring, slot torn down, no pin, the session reopens and a new
program runs; QC8f-g (the default): one unanswered wait costs the engine, nothing rung again.

Why 0: on the M6 the firmware behind a wedged resident call does not take a second ring. The kernel
journal of another lane's retry build (`data/journal-other-lane-retry-build.txt`, 2026-12-27 15:25Z and
15:55Z) shows the TERMINATE slot still held by the firmware (header `0x3ffffbc0400`) after the first
5 s wait, after two more 5 s rings, and after a 1 s ring at open; that build's source records nine
rings over three minutes, none answered. Rings at the failure only add their wait, so they are not the
default. The mechanism stays for a firmware that does answer.

## 2. On main the issue's repro no longer reaches the wedge

Step 4 of #1085 retains `ane_h18_prog-matvec.bin` and calls it. Since #1091 (2026-12-27 09:54 CST,
merged) the three known stalling task streams (H14 ReLU, H14 matvec, H18 clip-low/high) are refused
at retain with `-EOPNOTSUPP` on T8152, so on current main that call never goes out and the engine
never wedges: the open after it succeeds trivially. The retry is for the next unknown stream.

## 3. What was not done, and why

- **No hardware run of this build.** `ane_h18` is `[permanent]` on `7.3.0-m6-union+`: `rmmod` fails with
  EBUSY at refcnt 0 (`/proc/modules`: `ane_h18 163840 0 [permanent], Live`), so a module swap needs a
  boot. The M6 was in use by other lanes (eight boots that day by a boot-loop lane, a dual-ANE
  benchmark at 17:19Z, an RX 7600 sweep from 17:56Z), so I did not boot it. The build is on the M6 at
  `~/scratch/g05-retry/h18/ane_h18.ko` (sha256 `4244406294752d4d99efca67a6494caafc3e15921325babfb490e35d14a32dde`,
  vermagic `7.3.0-m6-union+`, gcc 16.1.1 against the prepared headers tree `~/g05-kbuild/linux`) with
  two experiment-only edits on top of the committed code (`data/experiment-only.patch`): the #1091
  refusal off so the matvec repro passes retain, and the call-timeout channel snapshot with the
  firmware console text on. At 18:09Z the M6 stopped answering ssh (connection refused at
  its wired LAN address; its port controller still answers from jwm1, partner `0x74243114`); not touched by me.
- **The installed module is not a package.** `/lib/modules/7.3.0-m6-union+/updates/ane_h18.ko`
  (`80ef7cdc...`, 15:59Z) is the other lane's retry build, copied over the packaged file by
  `m6-load-ane` at boot. That build predates #1091, so the matvec wedge is still reachable on it.

## 4. The harness was red; it is green again

Since #780 refused resident calls on programs with embedded input, every `call sim.bin` in the h18
harness got `-EOPNOTSUPP` and 39 positive controls failed on main (the h18 sim is not in CI). Commit
`sim/h18: the resident program files a test calls carry no embedded input` repairs that: 364 PASS,
0 FAIL before the retry commit, 371 after; `make sim-all` negative and mutation controls pass.

## 5. Next discriminator

Ringing does not reach a firmware that took a hung call. The open question is whether the engine can
be reset in place: the hs_prog path's `ane_h18_failpath_recover` (PSD off/on, core start) is
recorded as ending `core-not-stopped` on the M6 for matvec, and the resident path never re-runs the
RTKit/CSNE setup. Before designing that, read what the firmware prints at the wedge: the terminal
ring had 568 non-zero lines on 2026-12-21 (`receipts/2026-12-21-m6-matvec-call-wedge`), and the
experiment build's `full` snapshot logs it at the timeout. One boot with that build answers
"alive but refusing" vs "stopped printing", which decides between a command the firmware would take
and a domain reset.

## Evidence

- `data/journal-other-lane-retry-build.txt`: the M6 journal lines of the 14:13Z (old behaviour) and
  15:25Z/15:55Z (retry build) runs, with the read command and the build's identity.
- `data/experiment-only.patch`: the two edits on top of the committed code for the hardware build.
- `data/m6-state-20261227T1806Z.txt`: the swap attempt (rmmod EBUSY, insmod EEXIST), the module
  state, ane_stats before anything was touched.
- Private lab notebook (outside every public repo): entry and artifacts
  `20261227T1804Z-m6-ane-unload-retry` by squawk-c7bea215, including the other lane's source and its
  diff against main, saved from the M6.
