# M6 Dual-ANE: nothing outside the guard moved the engines during a 3-minute idle probe

## Question

The 11.0 h sweep on this boot (PR #915) saw firmware event-address warnings
arriving at about 65 per minute in the 6.5 minutes *before* its guarded row
started, 562 during the row, and none after it. Checked afterwards, no process
held `/dev/accel/accel0` or `accel1` and `ane_stats` did not move over five
seconds, so the emitter was not identified. The open question was whether some
client outside the guard is using the engines.

## Method

A guarded row that makes **no ANE call of its own**, so any movement it records
comes from something else:

- every second for 180 s, read `busy_ns` and `jobs` from
  `/sys/class/accel/accel{0,1}/device/ane_stats`;
- at the start and at the end, count event-address warnings and held-slot lines
  over the whole boot's kernel log, and list processes holding the accel
  devices.

Boot `8a74c7bf`, uptime about 11.2 h, module sha256 prefix `95c5f3bd9b546cb6`,
`pmc_floor=1`, both engines present, no held slot at the start.

## Result

Every delta is zero.

| measure | start | end | delta |
|---|---|---|---|
| accel0 `busy_ns` | 9732082524 | 9732082524 | 0 |
| accel0 `jobs` | 31355 | 31355 | 0 |
| accel1 `busy_ns` | 3318353000 | 3318353000 | 0 |
| accel1 `jobs` | 10926 | 10926 | 0 |
| event-address warnings | 4550 | 4550 | 0 |
| held-slot lines | 0 | 0 | 0 |

No process held either accel device at the start or at the end. All 180
per-second samples carry the same four counter values.

**With the guard holding the engines and nothing calling them, three minutes
pass with no engine activity and no new warning.**

## Prediction, scored

Filed in the guard ticket label before the run: no `jobs` or `busy_ns`
movement on either engine and no new event-address warning. Falsifiers: any
movement on either engine, any new event-address warning, any new held-slot
line, or a nonzero rc.

**Held.** No falsifier fired; the row returned rc 0 with a done marker.

## What this settles

There was **no persistent client outside the guard** on the M6 ANE during this
window. Whatever emitted the warnings around the 11.0 h sweep was transient: it
was active from about 05:00 to 05:07 UTC and gone afterwards, and it did not
reappear during this probe at 05:15 to 05:19 UTC.

## What this does not settle

- **An intermittent client is not excluded.** The probe makes no calls, so it
  can only observe activity that happens to fall inside its 180 s window. A
  client that touches the engines for a few seconds every few minutes would
  very likely be missed.
- **The emitter of the earlier warnings is still unidentified.** This run shows
  it was not running during this window; it does not say what it was.
- **One window on one boot.** Three minutes is a short look at a host that has
  previously wedged hours into a boot.
- **The probe cannot see the display or GPU paths.** It reads the ANE counters
  and the kernel log only.

## Files

- `data/probe.txt`: start and end counters, the accel-device holder listings and
  the computed deltas.
- `data/samples.tsv`: the 180 per-second samples.
- `scripts/ane-idle-probe.sh`: the sampler, byte-identical (sha256 prefix
  `dca798b3c0248980`) to the copy that ran.

The sampler is a shell loop with no unit tests. It was checked by a 3-second
read-only smoke run before the row was queued, and by the recorded run itself,
whose deltas are in `data/probe.txt`.
