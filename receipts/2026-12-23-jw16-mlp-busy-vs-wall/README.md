# jw16: the ANE idles ~70 us per job in an MLP block-pass; the two exec-time groups are not the clock

Receipt only (one ABBA run and its data). No driver, module, parameter or
device-tree change; nothing loaded; no reboot. Host: jw16 (16-inch M1 Max /
T6001, `accel0`, in-tree `ane` module 7.3.0-6-2-egpu-ARCH, boot 0c66412c),
source under test omarchy-ane origin/main, session driver `tools/qwen4/
session_mlp.py` against `tools/ane-session`, input seeded rng 0 (16384 fp32).

## Why

The companion receipt 2026-12-23-jw16-mlp-two-groups ruled out every
host-side placement candidate for the two per-leg exec-time groups (fast
2.20, slow 2.47 ms) and left "ANE-side state (boost/DVFS) or ambient phase".
The live module exposes `/sys/devices/platform/soc/285c04000.ane/ane_stats`
(cumulative `busy_ns`, `jobs`) — enough to ask the question that settles
clock-vs-submit: does engine busy differ between the groups?

## Method

16 ABBA legs at blocks=1 (U P P U U P P U U P P U U P P U; arm P pins only
the python driver to a P core after the session child spawns) and 8 legs at
blocks=8, 40 rounds each, exactly the companion receipt's design. New per
leg: `ane_stats` read immediately before and after the driver process, so
each leg attributes `d_busy = busy_ns delta` and `d_jobs = jobs delta`
exactly (no other ANE client ran). `busy_per_job = d_busy / d_jobs`. Group
classification unchanged (slow = device median > 2.35 ms). Data in `data/`
(results2.tsv, the runner, two representative raw leg logs; full raw legs
in the run's lab artifacts with SHA256SUMS).

## Results

- Engine busy per job is flat and tiny everywhere: 0.049-0.058 ms on all 16
  b1 legs (800 jobs each) and 0.055-0.058 ms on all 8 b8 legs (6400 jobs
  each). No group structure: H-clock is refuted for the two groups.
- Each block-pass is 20 jobs (800/40). Engine busy is therefore ~1.0 ms of
  every ~2.5 ms block-pass: the ANE idles roughly 70 us per job between the
  20 jobs of a pass. The same gap holds at blocks=8 (~9 ms busy of ~19.6 ms,
  160 jobs/pass).
- ~70 us per job matches the kernel-side submit tax measured host-side in
  receipts/2026-12-16-jw16-ane-submit-tax-falsification, now seen from the
  device side: with serial submits, the engine waits for each next submit.
- Why serial here: the session posts a chain as one ioctl when the driver
  has it (`cmd_chain_run` -> `chain_exec_list`: SUBMIT_BATCH on M1 family,
  EXEC_LIST on t6021) and falls back to per-member execs when the ioctl is
  missing (-2). jw16's loaded module predates #870, so the fallback ran.
  The batched path is merged for both families (#866, #870); the repo
  driver also builds clean for this exact kernel (see Enablement).
- Quantified expectation on this workload with a driver that has
  SUBMIT_BATCH: block-pass wall ~2.5 ms -> ~1.1-1.3 ms (-45 to -55 percent),
  blocks=8 ~20 ms -> ~9-10 ms. On jwm1 #870's own receipt showed only ~3
  percent because that workload's chains are short and engine-bound; this
  workload's chains are 20 lean members, where the tax is the wall.
- Outputs stayed bit-exact: sha256 identical across all legs of each shape.
- Ambient note: load1 2.6-2.8 (higher than the companion run); the busy
  deltas are internal to each leg, so the flatness conclusion does not
  depend on ambient CPU.

## Enablement

receipts/2026-12-17-m1max-ane-clock-level recorded that the repo module
"cannot be built for the running kernel". That is outdated:
`/usr/src/linux-aurora` (a symlink to `/usr/lib/modules/7.3.0-6-1-ARCH/
build`) carries generated headers whose utsrelease matches the RUNNING
kernel (7.3.0-6-2-egpu-ARCH) plus Module.symvers, and both `ane.ko` and
`ane_t6021.ko` build clean against it with matching vermagic. Caveat:
symbol-CRC compatibility is only provable by a test load. Loading the repo
module (which asks for level 5 by default and has SUBMIT_BATCH) replaces the
in-tree driver and stays a lane decision per the 12-17 receipt; it was not
attempted.

## Commands

```
bash run_legs2.sh   # as shipped in data/ (runner of the ABBA legs)
cat /sys/devices/platform/soc/285c04000.ane/ane_stats   # busy_ns, jobs
```
