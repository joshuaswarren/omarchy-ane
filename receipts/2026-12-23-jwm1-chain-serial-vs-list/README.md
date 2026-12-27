# jwm1: the loaded module has no submit-batch ioctl; the serial chain floor is 170.5 us per 2-member chain

Receipt only (one 72-call probe, two harness scripts). No driver, module or
parameter change; nothing loaded. Host: jwm1 (13-inch M1 / T8103, H13, in-tree
`ane` module 7.3.0-6-1-ARCH, boot 11a39461), source under test omarchy-ane
origin/main, `tools/ane-session` built fresh from it.

## Why

Main asked for the "PMP 0xC / program-pack dispatch overhead" investigation
against the 1.45x M1 Max encoder gap (docs/parakeet-encoder-pairs.md: Linux
199.04 ms vs macOS 137.39 ms at clock level 5, busy == wall). 0xC is
DRM_ANE_SUBMIT_BATCH (uapi 0x0c), merged into the repo driver as #866/#870 -
the cure for the dispatch overhead that dominates LEAN multi-program chains
(jw16: 20 jobs per MLP block-pass, ~70 us engine idle per job, receipts/
2026-12-23-jw16-mlp-busy-vs-wall). The question this receipt answers: does
any wired box's LOADED module have the ioctl today?

## Method

The 2026-12-18 protocol unchanged (receipts/2026-12-18-jw16-m1-exec-list/
w70-jw16-chain-abba.py): add -> matvec 2-member chain over the h13-anec
fixtures, 20 calls per arm, ABBA, serial arm forces
ANE_SESSION_CHAIN_SERIAL=1, default arm takes the exec-list path when the
ioctl exists. `ane-session` built fresh from origin/main (the checkout's
old binary predates LOADIDX and could not run the harness at all - itself
a sign of how stale the on-box builds are). ~20 s of device time; the
idle-guard measuring ticket built from this probe went through
append_ticket admission (hash c97e16c4, position 2 in jwm1-ane.queue) so
the measurement keeps running under the guard.

## Result

| arm | n | median | p10 | p90 |
|---|---|---|---|---|
| serial | 72 | 170.5 us | 160 | 190 |
| list | 72 | 172.0 us | 162 | 211 |

The arms are indistinguishable: the list path fell back, so jwm1's loaded
module has no submit-batch ioctl. Together with jw16 (serial fallback proven
by the busy-vs-wall receipt), NO wired box currently loads a driver with the
merged batch ioctl. The measured -54 percent (2026-12-18, patched in-tree
module on jw16) and the quantified -45 to -55 percent on 20-member MLP
chains stay gated on a module load - a lane decision per
receipts/2026-12-17-m1max-ane-clock-level.

Side observations:
- jwm1's serial floor (~170 us per 2-member chain, ~85 us per member) is
  well under jw16's in-tree serial (~125 us/member plus confine, 12-18
  receipt) - T8103's host side is faster; the repo driver's persistent-iova
  floor is ~58 us/member there.
- The on-box `~/src/omarchy-ane` checkout is stale enough that its built
  `ane-session` predates LOADIDX; the probe needed a fresh main build.

## What this changes

- The 1.45x encoder gap is NOT dispatch overhead (busy == wall there); the
  dispatch overhead is the lean-chain disease, and its merged cure is
  unloaded everywhere. Both facts are now receipts, not inferences.
- Until a box loads a SUBMIT_BATCH driver, the honest measured speedup
  expectation stands at -54 percent per chain member-pair (2-member) and
  -45 to -55 percent per 20-member MLP pass, with jwm1's serial floor
  refreshed by this receipt.
- The idle-guard ticket (data/ carries the harness and wrapper) re-measures
  the serial-vs-list pair on every run, so the moment a module with the
  ioctl lands, the guard's own receipt shows the win without a new harness.

## Commands

```
bash data/jwm1-chain-abba-ticket.sh    # appends to /var/tmp/w73-jwm1-chain-abba-receipt.txt
python3 data/jwm1-chain-abba.py        # the bare ABBA harness
```
