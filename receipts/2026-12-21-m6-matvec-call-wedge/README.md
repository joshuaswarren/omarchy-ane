# M6: a `call` on `ane_h18_prog-matvec.bin` wedges one engine until reboot — second occurrence of the class

A concurrent-scaling extension leg on the M6 Mac mini (boot `0d833ec9`, kernel `7.3.0-m6-union+`,
`ane_h18.ko` sha256 prefix `95c5f3bd`) ran `dual_ane_scaling.py --fw ane_h18_prog-matvec.bin`
(the matvec program from the w91 program pack) at 17:16 UTC. Retain succeeded and returned a
handle; the first `call` never answered. 5 s later the driver logged `resident call timed out
(prog=0x9 proc=0x9 waited=5000ms)`, then `resident call recovery failed (term=-110 destroy=0):
slot HELD, engine broken until reboot` (`data/journal-wedge-lines.txt`). Engine 0
(`419600000.ane`) rejected every further command with ESHUTDOWN until the host was rebooted
for unrelated work.

## What is new over `2026-12-18-m6-ane-engines-broken-and-klog-ring`

That receipt documented the same three-line signature (`call timed out` → `recovery failed` →
`engine broken until reboot`) on both engines at once, from `m6c-h18-clip-low/high.anep`, and
fixed `tools/klog_delta.py` to catch it. This event:

1. **Is a second, independent occurrence** — the signature is a repeatable failure class, not
   a one-off.
2. **Names a different trigger firmware.** `ane_h18_prog-matvec.bin` retains fine and wedges on
   `call`. The hazard is therefore not specific to the clip aneps: any resident program whose
   call the engine cannot complete puts its slot out of service. Do not pilot an unfamiliar
   `.bin`/.anep with a sweep — one call is enough to lose the engine.
3. **Is the first measured per-engine wedge.** Engine 1 (`481600000.ane`) logged zero error
   lines across the whole boot and stayed fully functional (a 40-call encoder leg ran on it
   immediately after, medians matching its earlier solo leg). The wedge is per-slot/per-engine,
   not chip-global: when one engine dies, the survivor keeps working — a dual-ANE lane degrades
   to single, it does not stop.

## Facts for the next lane

- The driver bounds a stuck call at 5000 ms on its own; a longer userspace timeout (the probe
  uses 300 s) is dead time — the engine is already gone.
- `term=-110` is ETIMEDOUT; `destroy=0` means the failed slot could not be torn down. `slot HELD`
  pins the module; `rmmod` was not tried. A host reboot is the recovery path, and on this lab it
  needs Main's same-hour word.
- Detection: `tools/klog_delta.py`'s filter (added after the Dec-18 event) already covers
  `resident call timed out` / `recovery failed` / `engine broken until reboot` — it would have
  flagged this run had the leg used it.
- The whole-encoder fw (`ane_h18_prog-parakeet-whole.bin`) remains clean: 160 calls across both
  engines earlier the same boot, bit-exact (`receipts: m6 dual-ANE concurrent scaling`, PR #906).

## Evidence

- `data/journal-wedge-lines.txt` — `journalctl -k` extract for the wedge: retain line, the
  5000 ms call timeout, the channel snapshot headers, and the recovery-failed line. No
  `481600000.ane` error lines exist anywhere in boot `0d833ec9`.

NOT CHECKED: which call variant the matvec program expects (`call` vs `callm` or different
retain args) — the engine is gone before that can be probed in-session, and per the hazard
rule above it should not be probed casually again.
