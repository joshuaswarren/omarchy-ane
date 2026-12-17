# M6 Mac mini, dual ANE: where the wall time goes (plain calls)

Receipt only, no driver or runtime change. One run on the M6 Mac mini with both ANE engines, kernel 7.3.0-m6-union+,
`ane_h18.ko` sha256 prefix `95c5f3bd` (no `callm` verb in this build, `pmc_floor=0`). The tools are the tree at the
parent commit of this receipt, unmodified: `ane_chain.py` `cd9050c9`, `ane_wavefront.py` `172ad4c6`,
`ane_wavefront_bench.py` `5ff9550c` (sha256 prefixes). `scripts/profile-dual.py` is new.

Question: PR 841 measured 2.06x for 16 programs per engine on two engines against one, with plain calls. Is the remaining
gap to the ideal 2x host time (dispatch, thread start, ioctl-equivalent write/read), or something else?

## Method

`scripts/profile-dual.py`: 16 programs per engine from the 32-program spec used in PR 841. 40 blocks, each four arms in the
order D S S D. S is 32 serial calls on engine 0. D is one thread per engine, each running its own 16 serial calls at the same
time. Per arm: wall time, the driver's `ane_stats` `busy_ns` and `jobs` deltas on each engine, and per call the wall time
against the reply `ns`. Every pass's xor digest is checked against a solo reference taken first, and the run aborts on a
mismatch. Which `ane_stats` node belongs to which debugfs engine is detected by calling one program and watching which
`jobs` counter moves (here engine 0 is the first node, engine 1 the second). `scripts/run-profile.sh` wraps it with a kernel
log diff. `scripts/selftest-profile-dual.py` runs it against fake engines (stats-node detection in both orders, a corrupted
digest aborts); removing the dual-arm digest check makes that self-test fail.

## Predictions, written into the queue label before the run

| # | prediction | measured | |
|---|---|---|---|
| 1 | single-engine host share of wall under 10% | 3.0% | held |
| 2 | busier engine busy at least 88% of the dual wall | 94.7% | held |
| 3 | dual over single median 1.95 to 2.10, every block 1.8 or more, within 5% of the ratio the device times allow | median 1.965, min block 1.880, 3.5% under the device-limited 2.037 | held |
| 4 | per-call wall minus reply ns median 15 to 40 us | 10.2 us (p90 12.3, max 19.6) | missed, lower |
| 5 | device busy per job in the dual arm within 3% of the single arm | 288.2 us against 304.9 us, 5.5% lower | missed |

Falsifier (host share over 15%, median ratio under 1.8, digest mismatch, nonzero rc, any Oops/BUG/KASAN/slab line): none
fired. rc 0, every digest equal to its solo reference, kernel log delta 0 lines.

## Result

Whole run (`data/summary-all.txt`): single 32 calls on one engine 10063 us wall, 9758 us device busy, host 305 us (3.0%).
Dual 4913 us wall, engine 0 busy 4611 us, engine 1 busy 4653 us, host 303 us and 260 us (6.2% and 5.3%). Dual over single
per block: median 1.965, range 1.880 to 2.239.

Host side closes. Removing all host time from the single arm would save 3.0% of its wall, and from the dual arm at most
6.2%. That is the ceiling for any dispatch change (a `callm` burst, a thinner ioctl path, a pinned submit thread); the
`callm` burst measured 1.032x and 1.037x over serial calls on one engine in `2026-12-15-w7s-m6-dual-wavefront` and
`2026-12-15-w7r-m6-h18g-wavefront` (a different module build) sits inside it. A dispatch PR is not worth building
on this chip with these programs.

What the host share does not explain is the device time itself, which is not constant over the run (`data/regimes.txt`,
split chosen after looking at the data, so a description and not a test). Counting an arm slow when its device time per job
is 285 us or more, the last slow arm is in block 22, 726 ms into the run:

| | blocks | single, device per job | dual, device per job (eng 0 / eng 1) | single wall | dual wall | dual over single |
|---|---|---|---|---|---|---|
| up to block 22 | 23 | 325.4 us | 298.2 / 300.3 us | 10719 us | 5072 us | 2.140 (1.880 to 2.239) |
| after it | 17 | 277.3 us | 274.6 / 278.0 us | 9176 us | 4698 us | 1.953 (1.948 to 1.962) |

Before the split the state flips between slow and fast 7 times between neighbouring arms inside a block; block 16 is all
fast and blocks 17 and 19 to 21 are slow again. After it, every arm on both engines stays between 271 and 281 us per job
(102 arm-engine values). Host share is 2.9 to 5.3% in all four cells. In the settled state the two engines give 1.953x,
which is the device limit (2.0x) minus the host
share, so engine-to-engine scaling is not what is missing. The 2.1x to 2.2x seen early is an artifact of the single arm
running at the slower device speed, not of better scaling.

Consequences for earlier numbers: the 2.057x in PR 841 came from six pairs measured in the early, mixed state and
overstates the settled scaling by about 5%. Its digests, rc and kernel log result stand.

## What is ruled out and what is not

- Not CPU frequency: on this boot the CPUs sampled afterwards (0, 4, 8 and 11) are on the `performance` governor at their
  maximum (4788 MHz on 0, 8 and 11, 2940 MHz on 4). That was read once after the run, not during it.
- Unlikely to be the submitter backing off: the driver's completion wait spins for 512 us before it sleeps
  (`call_spin_us=512`), and a call is about 280 to 340 us, so the waiting thread stays on the CPU.
- Candidate, not tested: SoC/DRAM clocks ramping up with sustained ANE load. The module has a `pmc_floor` that raises the
  floor while ANE work is active; here it is 0 (off). It is not tested because of the earlier finding in
  `receipts/2026-12-15-w7s-m6-dual-wavefront` that `pmc_attach` has an out-of-bounds access on this 4096-CPU kernel and
  `pmc_floor` has to stay 0 until that is patched (an out-of-bounds access in code the 0 setting never reaches). Setting it
  here would run that code.
- Not measured: whether the slow state returns after an idle gap, and after how long. A run with idle gaps between
  sustained bursts would say whether a short warm-up is a lever that needs no `pmc_floor` change.

## Caveats

- `busy_ns` and the sum of the reply `ns` fields are equal in every arm (9758 us and 9758 us in the single arm), so the
  "device busy" figures are the driver's per-call latency summed, not a second, independent counter. Host share here means
  wall time outside the driver-timed calls.
- One boot, one run of 40 blocks. The slow state's timing (726 ms in) may differ on another run; the ratio in the settled
  state (1.948 to 1.962 in 17 blocks) says nothing about whether it is always reached.
- Both engines use Python threads; thread start and join are inside the dual wall and part of the dual host share.
- The first call of each arm reports a lower `ns` than the rest (mean by call index: 247 and 271 us for the first call of
  the dual arm on engines 0 and 1, 267 us for the single arm, against 288 to 307 us for the other calls); not investigated.
- Provenance correction for PR 841: that run used older staged copies of `ane_chain.py` and `ane_wavefront.py` (sha256
  prefixes `904f0f13`, `a6e681b0`). They differ from this tree only by the accel-node `CALLM` ioctl wrapper (PR 825) and one
  comment. The bench uses the debugfs session, so the measured path is the same, but the receipt did not say so.
- The kernel's unresolved heap-corruption oops on this host (`receipts/2026-12-17-m6-ane-h18-slab-oops`) is not addressed
  here. 5,120 plain calls ran in the recorded arms with no kernel log line; that is not evidence the bug is absent.

## Reproduce

On a two-engine M6 with `ane_h18` loaded and the 32 `w7rwf-N.anep` programs under `/lib/firmware`, stage `tools/`,
`spec32.json` and the two scripts in one directory and run `bash run-profile.sh` (needs passwordless `sudo` for debugfs and
`dmesg`). `python3 scripts/analyze-regimes.py data/run/result.json` reproduces `data/regimes.txt`.
