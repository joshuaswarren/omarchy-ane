# M1 Max: every job of the MLP chain was 13 to 15 us shorter in one row than in three others the same day; the amount is the same for a 19 us and a 39 us program

Receipt only: an analysis of driver ring dumps that are already in this repo. No run, no driver change, no tool
change. 16-inch M1 Max (T6001, H13), kernel `7.3.0-6-2-egpu-ARCH`, boot `2a3d20c7`, 2026-12-23, driver 0.5.15.be0e5dc
in every set (set C also holds legs of a build of `g3/tq-bar-shadow` at mode 0, which writes what the installed
module writes).

## What was found

`per_program_exec.py` takes every leg that ran the 20-member MLP chain as serial submits and gives the median time
from the doorbell to the completion the driver saw, per program (`out.txt`):

| set | time (UTC) | legs | sum per pass, us | the 12 long programs, us | the 8 short ones, us |
|---|---|---|---|---|---|
| A `submitter-cluster` row 2 | 16:29 | 12 | 915.6 | 53.5 to 54.2 | 32.8 to 34.0 |
| B `chain-list-cut` row 1 | 19:57 | 20 | 884.6 | 51.7 to 52.9 | 28.8 to 33.0 |
| C `tq-bar-shadow` run 2, installed module and mode 0 | 20:22 | 12 | 873.7 | 51.6 to 52.8 | 29.0 to 32.3 |
| D `chain-list-cut` row 2, arm O | 20:32 | 28 | 616.8 | 38.8 to 39.0 | 17.3 to 19.2 |

Set minus D, per program: A +14.7 to +15.5 us (median +14.9), B +11.5 to +14.1 (+13.5), C +11.6 to +13.9 (+13.1).
The medians for the short and for the long programs are +14.9 and +14.9 in A, +13.7 and +13.3 in B, +12.2 and +13.1
in C.

1. **The difference is a fixed amount per job, not a share of the job.** A program that takes 19 us in D and one
   that takes 39 us both take 13 to 15 us longer in A, B and C. A slower clock or a slower memory path would add in
   proportion to a program's length, and the long programs would then carry about twice the addition of the short
   ones. They do not.
2. **It is 260 to 300 us of a pass**, 20 jobs at 13 to 15 us: about a fifth of the wall time of a pass in sets A to
   C (1.2 to 1.5 ms per leg). Per job that is more than the queue write that
   `receipts/2026-12-23-m1max-tq-bar-shadow` removes (about 10 us).
3. **All 28 legs of D are in the short state and all 44 legs of A, B and C in the long one.** The per-leg median over
   all jobs is 36.2 to 39.5 us in D and 50.7 to 53.7 us in the others; no leg is in between and no set holds both.
   D lasted 26 s (26 legs at blocks=1 and 2 at blocks=8).

## What it is not

- **Not the driver build or the boot.** Same boot. A, B and D ran the installed module; the build id in the identity
  files of B and D is the same (`f6797638...`).
- **Not a fresh module load.** The last leg of set C (`C orig-after`, start stamp at uptime 30222 s) ran the
  installed module right after it was loaded again and is in the long state (48.3 us of busy time per job). D ran
  500 s later; the kernel log read on the machine after D has its last driver load line at 30222.23 s.
- **Not the session binary or the runner.** Arm O of B and D is one `ane-session` file, run by one script.
- **Not the clock level the driver asks for.** The ring's level word is 6 (level 5) in every entry of all four sets.
- **Not "a GPU job was running".** The lab's job log has a GPU decode ticket running beside D (20:28:29Z to
  20:45:15Z) and another of the same kind submitted at 16:27:25Z with a 20 minute cap and no completion logged before
  16:50Z, so beside A as well. One set of each kind had one.

## What is not known

- The cause.
- Whether the 13 to 15 us are spent in the engine or between the engine's completion and the driver seeing it. The
  ring's raw tick could split the two: across the four sets it tracks the host clock at 24 ticks per microsecond,
  drifting from it by 112 to 117 ticks per second (4.7 parts per million, the size of a clock slew). Over the 500 s
  between C and D that drift is 60,000 ticks, against the 320 ticks in question, so these dumps cannot do it. A
  single row that holds both states could.
- Whether the short state has occurred at any other time. These four are the sets in the repo from this boot with
  serial legs of this chain; two earlier receipts of the day (`jw16-mlp-busy-vs-wall`,
  `jw16-repo-driver-mlp-speedup`) report 47 to 58 us of busy time per job, the long state, on other module builds.
- What a list (SUBMIT_BATCH) does to it. Arm N of row 2 ran in the same 26 s as D.
- Whether it shows in anything but this chain. A job of 199 ms (the encoder) cannot show 15 us.

## What would settle it

Nothing here was run. In order of cost:

1. Record, in every leg of any later row of this chain, the busy time per job (two reads of `ane_stats`). The state
   shows in that one number: about 34 us against about 48 us. It costs nothing and finds out how often the short
   state occurs and beside what.
2. In a row that sees both states, compare the ring's raw tick with the end stamp per job. If the tick-to-end
   distance is what changes, the time is on the host's side of the completion; if not, in the engine.
3. Only then a change.

## Reproduce

```
python3 receipts/2026-12-23-m1max-lean-job-fixed-cost/per_program_exec.py > out.txt
```

The script reads `receipts/2026-12-23-m1max-{submitter-cluster,chain-list-cut,tq-bar-shadow}`, skips any leg whose
ring holds a list or a failed job, and checks that the 20 programs fall in a group of 8 and a group of 12.
