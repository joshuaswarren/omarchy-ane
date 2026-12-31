13-inch M1 boot-lease heartbeat is live in the hourly G05 report, and the reachability gate is armed

Goal G05 asked that the 13-inch M1 appear in the hourly G05 report with a
`real_work_busy_percent` and a heartbeat timestamp, and that two consecutive missed
hours trigger the reachability gate. This receipt records the live verification of
both, the one deployment step that was missing (the documented collector unit that
dispatches the gate), and what the numbers do and do not claim. The code itself is
the G05 series already on main (#1117, #1118, #1120, #1121, #1122, #1123, #1124,
#1125); nothing in `tools/` changed for this receipt.

## 1. The 13-inch M1 in the hourly report

The collector runs the generic `omarchy-ane-heartbeat@` observer for the 13-inch M1
alongside the other three registry Macs, exactly as `tools/systemd/`
`omarchy-ane-heartbeat@.service` documents: `DEVICE="13-inch M1"`, stream transport,
60 s interval, journal identifier `omarchy-ane-heartbeat`. The sampler streams the
read-only counters over SSH; only the collector holds the lease file. At the report
for the hour ending 2026-12-31 11:00 UTC (receipt timestamp 1798714800.4):

- `13-inch M1`: `reachability` reachable, `heartbeat_timestamp` 1798714768.7,
  `real_work_busy_percent` 0.7020113 (`real_work_busy_pct` same, ratio 0.00702).
- All four Macs were reachable in the same hour; `multi_lane_collisions` 0, so the
  snapshot is also a zero-collision receipt.
- The underlying heartbeat for the M1 carries both engines with a closed window
  (`ane0` and `mlx0`, `observed_s` 3600.0 each), so the 0.702 percent is a measured
  hour, not a cold start: `mlx0` supplied the busiest-engine percentage while `ane0`
  measured idle.

The CI-hosted copy of the report stays reachability-only by design (#1123): the
collector dispatches registered identities and last-seen timestamps, never counters,
so `heartbeat_timestamp` and the busy fields are null there. The authoritative values
above are from the collector's own hourly feed.

## 2. Arming the gate

`tools/systemd/omarchy-ane-g05-ci.service` — the unit whose header says to install it
alongside `omarchy-ane-g05.service` — had never been installed on the collector, so
the gate had only ever fired on manual dispatches (run 52801689701, 2026-12-30
17:23 UTC, failed with `G05: unreachable for two consecutive hours: 13-inch M1` on a
replayed two-hour input). Installing that one unit file (byte-identical to this
commit, sha256 e959f17856736d59) and enabling it wires the dispatch into the hourly
timer: each `omarchy-ane-g05.service` run now also reduces the trailing journal to
`--g05-ci-input` and dispatches `g05-reachability.yml`.

Thirty minutes before that first armed dispatch, #1132 widened the hosted gate:
`--g05-ci-input` now also carries each Mac's hourly busiest-engine busy percentage
as a redacted aggregate engine, and the gate exits 1 when any Mac reports
`real_work_busy_percent` below 90 in the latest complete hour. The armed run 52959130125
still passed on the reachability rule alone, because the collector's deployed
`boot_lease_heartbeat.py` copy predates #1132 and its dispatch therefore carries no
busy measurements; a Mac without a measurement keeps failing on reachability alone.
Refreshing that deployed copy is what activates the utilization criterion, and it is
deliberately not done here: every lab Mac measured 0.0 to 0.7 percent busy in the
verified hour, so switching the input over now would turn the gate red on policy,
not on a heartbeat defect.

First armed dispatch, 2026-12-31 11:48 UTC: run 52959130125, conclusion success, all
four Macs reachable (`data/armed-dispatch-report.json`). The negative control was
re-checked in-session on the same CLI path at this commit: a two-hour replay with
heartbeats from the other three boards and none from the M1 exits 1 with
`G05: unreachable for two consecutive hours: 13-inch M1` (as-of 10800, matching the
`--g05-gate` replay contract). `tests/test_boot_lease_heartbeat.py` passes 93 cases
at this commit, including the per-Mac gate cases and #1132's busy-gate cases.

## 3. What this does not claim

- Busy percentages are one sampled hour per Mac, not fleet load: the M1's 0.702
  percent is the busiest engine of that hour, and a measured idle hour would print
  0.0, not null.
- The gate judges the registered boards from the collector's journal: two consecutive
  unreachable hours, and — once the collector's tool copy is refreshed past #1132 —
  an hourly real-work busy percent below 90. As deployed with this receipt it
  enforces the reachability rule only. If the collector itself stops dispatching,
  the workflow goes quiet rather than red; it is not a dead-man's switch for the
  collector host.
- The observer is read-only. This change installed no code on any Mac, wrote no
  lease files, and touched no driver; the sampler contract (cumulative `busy_ns`,
  device-tree identity check) is unchanged.
