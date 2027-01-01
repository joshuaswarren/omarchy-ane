M6 dual-engine resident call timeout watchdog (goal G05, issue #1085): the engine returns to service after a late answer, and the other engine's open is never blocked

Goal G05 asked for a watchdog so that a resident call timeout on one ANE does not block the second
ANE's resident open and no `-108` (`ESHUTDOWN`) is returned for later resident opens on the M6
device tree, with CI proving it. This receipt records the driver change, what the harness proves,
and what it does not claim about the board.

## 1. What changed in `ane_h18`

A per-engine **resident call timeout watchdog** (`struct ane_h18.res_watchdog`, a `delayed_work`).

- Before: a timed-out call probed the engine with TERMINATE_PROCESS + DESTROY_PROGRAM; an unanswered
  probe left the slot HELD, the module pinned and `live_broken` set, and every later open returned
  `ESHUTDOWN` until reboot. Nothing ever rang the pending command again.
- Now: that quarantine is unchanged, and the pending command is handed to the watchdog. Every
  `res_watchdog_ms` tick serves the engine the way every other wait in this driver does
  (`ane_h18_prog_settle`: interrupt acknowledgement, SHAREDMALLOC, IO_T2H), takes the answer if the
  firmware has returned the slot, else rings the doorbell once and tries again, up to
  `res_watchdog_tries` rings per command. An answered TERMINATE is followed by the settle window an
  unload keeps, then DESTROY (taken on a later tick), then the same window, then the slot's
  surfaces are freed, the slot marked FREE and `live_broken` cleared, so the next open returns 0.
  A refusal keeps the slot HELD and the pin but clears `live_broken` (the channel answered), as the
  caller's own path does. A wrong reply, or a spent budget, leaves the engine broken until reboot.
  A refused open of a broken engine arms the watchdog again with a fresh budget, so a firmware that
  answers late is caught whenever the user retries; the open itself still returns `ESHUTDOWN` while
  the unload is pending.
- Why the serve step and the windows matter (review round 1, lane w71): a tick that only reads the
  command slot breaks the case this is for. A firmware that asks for memory before it answers
  waits for it and answers nothing; the hung call's finish event, if it lands late, sits in
  `IO_T2H` for the next session to misread (a hang then looks like protocol confusion, and with ids
  the firmware reuses, a call that never finished returns success); and the surfaces must not go
  the instant DESTROY is acknowledged. A tick still never sleeps under `res_lock`: the settle
  window is the delay of the next tick.
- A tick never sleeps under `res_lock` and never puts a command on the ring other than the unload
  the verbs asked for. While an engine is broken every verb refuses before the ring (checked), so the
  watchdog is the ring's only user. `ane_h18_remove` cancels the work after the teardown sweep.
  The module pin is kept: only a reboot drops it.
- The budget is per command. A tick of an engine that is no longer broken exits without ringing, and
  the next wedge starts a fresh budget whether the watchdog was idle or still watching another
  command. That is what makes the watchdog and an in-place engine reset on open (#1098, the
  dead-firmware route) compose in either merge order: the reset runs under the same `res_lock` and
  clears `live_broken`, so the tick cannot interleave with it and exits on its next run.
- Module parameters, checked at probe before any bus access: `res_watchdog_ms` (period, default
  1000; 0 disables, which is the behaviour before this change; else 100 to 60000) and
  `res_watchdog_tries` (rings per command, default 60, 1 to 600).
- Refactor without behaviour change: `ane_h18_cmd_body` is `ane_h18_cmd_submit` + the wait, and
  `ane_h18_cmd_retry` is a ring + `ane_h18_cmd_take`, so the watchdog can submit without waiting
  and take an answer without ringing.
- Not covered: the `callm` timeout path frees its surfaces before it quarantines, so it is left as
  it was.

## 2. What CI proves

`make -C ane/h18 sim-test` (dt-overlays workflow) runs the positive controls with the new WD and DE
series; `sim_h18 resident-spec` (coreglass-hw-spec workflow, the required `ane-safety-spec` check,
30 s cap) runs the watchdog recovery check. At this commit:

- WD1: the caller's terminate unanswered, the firmware answers the third watchdog ring. While broken
  the open refuses at once (0 ms of simulated time, no ring) and free/retain/call refuse before the
  ring; the cursor moves only on an answer; the destroy is submitted with a budget of its own; the
  slot is freed with its surfaces unmapped and the engine is live again; the session reopens with 0,
  not `ESHUTDOWN`, and a new program runs. The pin stays.
- WD2: the budget stops the rings after `res_watchdog_tries` and logs one line; a refused open
  re-arms the watchdog without ringing; remove cancels the work (not pending, not known to the
  system, no ring after); with `live_broken` cleared while the watchdog is still armed, the next
  wedge of another command starts a fresh budget and the stale tick exits without ringing.
- WD3: `res_watchdog_ms=0` reproduces the old behaviour exactly (the pre-existing QC8f/QC8g shape).
- WD4/WD5: a refusal on a watchdog ring makes the engine live again with the slot HELD; a wrong
  reply keeps it broken with nothing pending, so a refused open cannot arm anything.
- WD6: the parameter bounds are refused at probe before any bus access.
- WD7/WD8: the `free` verb's unanswered unload, and an unanswered DESTROY after an answered
  TERMINATE, are owned the same way.
- WD9: the hung call's finish event lands after the caller gave up. The first watchdog tick takes it
  and gives its slot back. The next session's hanging call then takes the normal recovery, both with
  distinct ids and with the firmware reusing the hung program's ids for the new one (where the
  stale event would otherwise have made the call "succeed").
- WD10: the firmware posts a SHAREDMALLOC request on the watchdog's first ring instead of an
  answer. The next tick serves it first, then its ring is answered, and the engine recovers; the
  firmware's buffer goes with the engine at remove.
- DE (the dual-engine tree, `debugfs/ane` + `debugfs/ane1`): ANE0 is quarantined with its watchdog
  ringing; ANE1 is brought up on the same bus while ANE0 stays attached. ANE0's watchdog rang 5
  times during ANE1's boot and ANE1 booted with no bus fault (every ring landed on ANE0's parked
  doorbell). ANE1's resident open returns 0 at once (no simulated wait, no ring on either engine),
  ANE1 retains and calls with the digest a healthy engine gives for the same program, three more
  watchdog ticks on ANE0 change nothing on ANE1, ANE1 tears down cleanly and leaves ANE0's
  quarantine alone, and removing ANE0 cancels its watchdog.
- Eleven mutation controls (`make sim-all`, 120 controls discriminate, 0 do not): never armed (pos
  and resident-spec modes), never rings, recovered engine kept broken, cancel removed, re-arm
  removed, refusal kept broken, a module-global quarantine flag run against the dual-engine check
  alone (fails exactly at DE2, ANE1's open refused for ANE0's wedge), and for round 1: the tick
  serves nothing (fails exactly at WD10c-f), drains nothing (fails exactly at WD9b and WD9e), and
  the settle window never runs (fails at the settle checks).

Evidence: `data/sim-pos.txt`, `data/sim-resident-spec.txt`, `data/sim-pos-dual-engine.txt`,
`data/sim-all-verdicts.txt`, hashed in `data/SHA256SUMS`.

## 3. What this does not claim: the M6 board

The firmware behind a wedged resident call on the M6 answered no ring at all (receipt
`2026-12-27-m6-ane-unload-retry`: 34 rings over 28 minutes, nothing). With a firmware like that the
watchdog spends its budget and the engine stays quarantined: the open still returns 108 while the
unload is pending. What the watchdog adds there is bounded and harmless (a doorbell write and a slot
read per tick, under the engine's own lock, 60 ticks by default), and it removes the permanence for a
firmware that does answer late. No boot with this build has been run on the M6: that discriminator is
UNKNOWN and is the next step, together with the in-place engine reset that remains the open question.
