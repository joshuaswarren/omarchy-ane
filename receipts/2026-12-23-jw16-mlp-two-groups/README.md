# The MLP block's two per-leg exec-time groups are not the driver process's CPU placement

Lane: g3-ane-profile (Main G3 ANE throughput dispatch). Date: 2026-12-23.
Host: jw16 (16-inch M1 Max / T6001, `accel0`, H13, in-tree `ane` driver
7.3.0-6-2-egpu-ARCH, boot 0c66412c), source under test omarchy-ane origin/main
199f92d. Receipts only: no driver, tool or default change.

## Why

The 2026-12-23 session-load work on this box recorded two per-leg exec-time
groups at blocks=1 (near 2.21 and 2.47 ms, interleaved in time, permutation
p = 0.97, in both arms of their A/B, cause recorded as unknown in its
pre-registered lab entry). Every host-side placement candidate was ruled out by
the record except one: `ane-session` has pinned its submitter to the fast
cluster since #868, but the qwen4 python driver processes (`session_mlp.py`
and friends) are not pinned. If the python driver lands on an efficiency
core, its pass pacing could leave the whole leg in the slow group.

## Method

16 legs of `tools/qwen4/session_mlp.py tools/ane-session ~/qwen4-ane
<input> --blocks 1 --rounds 40` in ABBA order U P P U U P P U U P P U U P P U,
where arm P pins ONLY the python process to CPU 4 (a P core) with
`sched_setaffinity` applied after the session child is spawned, so the
session keeps its own fast-cluster mask -- a single-CPU pin of the session
itself is a known confound (receipts/2026-12-17-ane-prefill-pin-ab). Arm U is
unmodified current main. A deterministic seeded input (numpy rng 0, 16384
fp32) replaces the ad-hoc per-run inputs so every leg is byte-comparable.
Then 8 legs at blocks=8 (U P P U U P P U) as a regression arm. load1 was
1.25-1.45 during the runs; the box answered no other ANE client.

Results per leg: stamps (json), per-pass wall/device lines, sha256 of the
saved output, the python process's CPU before and after the leg (read from
/proc/self/stat), load1 and UTC time. The full raw legs, the runner and the
seeded input live in this run's private lab artifacts with a SHA256SUMS;
`data/` here carries results.tsv, the per-leg summary and four
representative raw leg logs.

## Results

Device median per leg (median of the 40 per-pass device times), by arm:

| leg | arm | dev med (ms) | group |
|---|---|---|---|
| b1_1 | U | 2.202 | fast |
| b1_2 | P | 2.203 | fast |
| b1_3 | P | 2.203 | fast |
| b1_4 | U | 2.212 | fast |
| b1_5 | U | 2.473 | **slow** |
| b1_6 | P | 2.224 | fast |
| b1_7 | P | 2.483 | **slow** |
| b1_8 | U | 2.210 | fast |
| b1_9 | U | 2.481 | **slow** |
| b1_10 | P | 2.251 | mid |
| b1_11 | P | 2.278 | mid |
| b1_12 | U | 2.495 | **slow** |
| b1_13 | U | 2.219 | fast |
| b1_14 | P | 2.276 | mid |
| b1_15 | P | 2.208 | fast |
| b1_16 | U | 2.200 | fast |

- The bimodality reproduced: fast 2.200-2.224 ms (10 legs), mid 2.251-2.278
  (3 legs), slow 2.473-2.495 (4 legs, +11.7% over fast -- the same split
  opus-a1 recorded).
- The pre-registered criterion (>= 3 slow legs in U arms and 0 in P arms)
  FAILED: slow legs appear in both arms (U 3/8, P 1/8 plus two P mid legs),
  and the wall medians of the two arms are indistinguishable (2.58 vs
  2.59 ms).
- Bit-exact: all 16 outputs are sha256-identical (715b3244...); all 8
  blocks=8 outputs are identical to each other (0babac03...).
- blocks=8: wall means 19.974-20.395 ms, no arm separation (U median 20.22,
  P median 20.24) -- no regression from the pin.
- Every leg's pass 1 is an outlier (7.7-8.6 ms, both arms): a per-leg
  first-exec constant, separate from the group structure.
- Profile of current main on this shape (question the G3 dispatch asked):
  blocks=1 wall median per leg 2.27-2.68 ms, device median 2.20-2.50 ms;
  blocks=8 wall mean 19.97-20.40 ms. The 2026-12-16 falsification numbers
  (2.400/2.258 wall/device at blocks=1, 20.075 at blocks=8, taken before
  #868/#870) sit inside today's bands: the merged dispatch work (#868 pin,
  #870 exec-list, #919/#921 linking, #923/#924 session key) neither
  regressed nor left userspace-reachable headroom on this shape.

## Interpretation

The two-group phenomenon is not the python driver's CPU placement. Together
with the record -- the session submitter pinned since #868, no idle-gap
response on this chip (receipts/2026-12-17-ane-idle-gap-response), and
groups interleaved in time in both studies -- every host-side placement
candidate is ruled out. What remains is ANE-side state (clock/DVFS/boost
path in the driver: ane_boost_begin/end, ane_dvfs) or an ambient
memory-controller phase. Both need kernel-side counters a userspace receipt
cannot read; the next discriminator belongs to a lane that may add or read
driver state (the driver's own ane_stats ring or a guarded clock read).

## Commands

```
# on jw16 (source = git archive of origin/main 199f92d at ~/src/omarchy-ane-g3prof)
bash ~/src/omarchy-ane-g3prof/run_legs.sh          # runner; lab artifacts hold a copy
python3 tools/qwen4/session_mlp.py tools/ane-session ~/qwen4-ane <x.npy> \
    --blocks 1 --rounds 40 --save-out <leg>.bin --stamps <leg>.json
```

The input builder and the env-gated pin hook (applied only for the P arms)
are recorded verbatim in the run's private lab artifacts; the hook is eight
lines: read G3_PIN_CPU, sched_setaffinity this process, log the CPU before
and after from /proc/self/stat.
