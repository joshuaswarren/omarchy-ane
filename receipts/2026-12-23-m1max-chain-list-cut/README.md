# M1 Max: a chain with one repeated program ran as serial submits; cut into lists it is 2.7 percent shorter, bit-exact

Receipt for two guarded rows on the 16-inch M1 Max (jw16, T6001, H13, kernel `7.3.0-6-2-egpu-ARCH`, boot `2a3d20c7`,
2026-12-23) and one change to `tools/ane-session.c`. No driver change, no module load, no parameter change by these
rows. Loaded driver in both rows: `updates/ane.ko` 0.5.15.be0e5dc, build id `f6797638...`.

## What was found

1. **The 20-member MLP chain never used the list path.** The driver ring in
   `receipts/2026-12-23-m1max-submitter-cluster/data/row2-mlp-pstates/logs/mlp_*.timeline.gz` has `tasks=1` in every
   entry: 20 SUBMIT ioctls per pass, where `SUBMIT_BATCH` would write one entry per list. So the sentence in
   `receipts/2026-12-23-jw16-repo-driver-mlp-speedup` that SUBMIT_BATCH adds nothing for this shape compared serial
   with serial.
2. **Two gates in `cmd_chain_run` sent it to the serial loop, and the second one is the one that held this chain.**
   A chain of more than 16 members was serial as a whole. A chain with any two members on one program was serial as
   a whole, and this chain has six: `mm_gate/out/program-{4,5,6}.anec` and `mm_up/out/program-{4,5,6}.anec` are one
   file (sha256 `992a8370...`), loaded under six names with the same port lists, so one content key and one `nn`.
3. **Row 1 measured nothing, because it lifted only the first gate.** Lists of 16 and 4 were predicted; the ring
   still showed `tasks=1` in all 12 N legs. Wall per pass -0.88 percent, 95 percent interval -5.76 to +3.99. Two of
   the four criteria set before the run failed and no speedup was claimed. That row is the evidence for finding 2.
4. **Row 2, with both gates lifted: -2.74 percent wall per pass** (interval -4.82 to -0.66; 20 legs per arm, 200
   passes per leg, order N O O N), outputs identical in all 56 legs. The prediction written before the run was -3 to
   -8 percent, so this is below it: by the rule fixed beforehand it is reported as measured, not as the predicted
   effect.

## The change

`tools/ane-session.c` `cmd_chain_run`: a chain is posted as consecutive lists. A list ends at 16 members
(`ANE_SESSION_LIST_MAX`, the T6021 ring depth) or before a member whose `nn` it already holds. Members of one list
still have distinct `nn`s, which is what the old rule protected (a list places every input before any exec, and
same-key members share buffers); lists run in order, each one's outputs read before the next one's inputs. A list
that libane refuses before posting hands the rest of the chain to the serial loop, which skips the wire read only
for that list's members. `ANE_SESSION_CHAIN_SERIAL` still forces serial.

For this chain (g0 g1 g2 g3 g4 g5 g6 u0 u1 u2 u3 u4 u5 u6 s0 s1 d0 d1 d2 d3) the lists are 5, 1, 5, 1, 1, 7: six
ioctls per pass instead of 20.

## Row 2 (`data/run2-20261223T203212Z`)

Arm N: `ane-session` from commit `bdcebc3f`. Arm O: the same file from origin/main `b57b3a20`. Both cross-built on
another machine with one compiler (`aarch64-linux-gnu-gcc` 12.2.0, the Makefile's flags); nothing was built on the
Mac. Workload: `tools/qwen4/session_mlp.py <ane-session> ~/qwen4-ane x.npy --blocks 1 --rounds 200`.

| legs | measure | N | O | difference | 95 percent interval |
|---|---|---|---|---|---|
| 20 + 20, no CPU mask (primary) | wall per pass, ms | 0.9580 | 0.9850 | -2.74 % | -4.82 to -0.66 |
| | session device time per pass, ms | 0.8901 | 0.9104 | -2.23 % | -4.25 to -0.21 |
| | ring pass span, us | 888.1 | 909.8 | -2.39 % | -4.69 to -0.08 |
| 6 + 6, `ANE_SESSION_CPUS=2-5` | wall per pass, ms | 0.9283 | 0.9517 | -2.45 % | -4.53 to -0.37 |
| | session device time per pass, ms | 0.8627 | 0.8732 | -1.20 % | -1.67 to -0.73 |
| | ring pass span, us | 864.2 | 875.0 | -1.23 % | -2.05 to -0.41 |

Each cell is the mean over legs of the per-leg median; intervals are Welch over legs. Ring pass span is the first
submit stamp to the last end stamp of a pass in the driver's ring.

- Criterion 1 (every leg rc 0, one digest): PASS. 52 legs at blocks=1 `715b3244779915ac` (the digest of the g3 rows of
  this boot), 4 legs at blocks=8 `0babac0349b90910`.
- Criterion 2 (ring): PASS. Every N pass read from the ring is six entries with tasks 5, 1, 5, 1, 1, 7 (42 whole
  passes per leg); every O entry is `tasks=1`.
- Criterion 3: interval excludes 0, size below the 3 percent the prediction started at.
- Criterion 4: no flagged dmesg line, same module, no session left.
- blocks=8 (2 legs per arm): N 8.23 and 8.26 ms, O 8.40 and 7.88 ms. Nothing can be read from four legs.

### Why the gain is small: a list pays the queue write per member too

Ring medians over the 52 blocks=1 legs: a single SUBMIT takes 2.08 us from the submit stamp to the doorbell, 37.0 us
of exec, and 12.0 us from its end to the next submit stamp. A list takes 12.12 us from the submit stamp to the
doorbell at every length (1, 5 or 7 members), and 2.2 us separate a list's end from the next submit stamp. The
only work that sits inside the stamp-to-doorbell window for a list and before the stamp for a single submit is
`ane_tm_enqueue` for the first member: about 10 us. So of the 12 us between two serial jobs, about 10 are the queue
write and about 2 are the ioctl boundary and the session's own code, and 14 fewer boundaries at 2 us are 28 us of a
985 us pass, 2.8 percent, which is what the legs show. The profile leg has the same order: of 315,975 `cpu-clock`
samples at 9973 Hz over 4 s,
taken while arm O ran 2000 passes (40,000 jobs), `ane_tm_enqueue` has 0.81 percent, which is 6.4 us per job;
`ane_tm_execute` itself 0.68 percent (5.4 us), `ane_tm_collect_events` 0.29 percent (2.3 us),
`arch_timer_read_cntvct_el0` in the session thread 1.80 percent (14.2 us, the completion poll's clock reads).
`ane_tm_enqueue` writes 36 queue registers per job, 32 of them tile addresses (`ANE_TILE_COUNT` 0x20). That cost is
per member inside a list as well, so a list removes only the ioctl boundary. `data/run2-.../perf-flat-ane-session.txt`
holds the `ane-session` rows of the system-wide report and the idle row; the rows of other processes on the machine are
not published, so that directory's `SHA256SUMS` was rewritten for the files kept here.

That queue write is what `receipts/2026-12-23-m1max-tq-bar-shadow` (the `tq_bar_cache` parameter, merged the same
day while this change was in review) measures directly, at 12.3 to 12.8 us per enqueue, and shortens. The two
figures above were taken without knowledge of that work and are of the same order. Both rows here ran on the
installed driver, which has no `tq_bar_cache`; the list change on top of `tq_bar_cache=1` was not measured.

## Row 1 (`data/run-20261223T195725Z`), the null

Arm N there: commit `34b4e25a` (lists of at most 16, whole chain still serial on a repeated program). 10 legs per arm
at blocks=1. Wall per pass N 1.3480 ms, O 1.3600 ms, -0.88 percent (-5.76 to +3.99); device time -0.25 percent
(-5.48 to +4.97). Ring: `tasks=1` in 256 of 256 entries of every leg of both arms. The "ring pass span" column of
that run's `verdict.txt` for N legs is wrong (it assumed two entries per pass) and is not a result.

## Not explained

The same arm O binary on the same module file and boot took 1.36 ms per pass in row 1 (19:57Z) and 0.985 ms in row 2
(20:32Z), and engine exec per job in the ring went from about 51 us to about 38.5 us. Between the rows another lane's
row swapped the module and put the same file back (kernel log: `loaded ane` at 20:23:18Z and 20:23:52Z; same build
id before and after). What a module reload changes for a lean job was not measured here. Each row's comparison is
inside the row, so neither result rests on it; absolute times of the two rows must not be compared as an effect of
this change.

## Verification without hardware

- `tools/test_ane_session_link` (fake DRM node), scenarios 11 to 13: a 20-member chain posts lists of 16 and 4 for
  CHAIN and for CHAINR and no single SUBMIT; with the second of three lists refused, 16 members are listed, 20 run
  serially and the CALL after the chain is still parsed; `x b y` with x and y on one key posts lists of 2 and 1.
  Each failed before its change for the stated reason. One mutant (the serial loop skipping every wire read after a
  refusal) fails scenario 12 in four checks.
- `pytest tests/test_ane_session_chainr_fixes.py tests/test_ane_chain_list_ab.py
  tests/test_session_transport_defaults.py`: 44 passed. One source pin was rewritten for the new guard.

## Not done

- A repeated program still ends a list. Six of this chain's 20 members are one program, so three of the six lists
  hold a single member. Letting a member share a list with its twin when it has no wire input and only linked
  outputs would give two or three lists; that needs its own safety argument and test.
- No T6021 (M2) or M6 run. On T6021 a chain of more than 16 members, or with a repeated program, now takes
  EXEC_LIST where it used to run serially. The fake-device test covers the M1 surface only.
- `tools/ane-run`, `ane-chain` and `ane-stream` are untouched.
- One Mac, one boot, one afternoon, one chain; other jobs ran on the machine throughout (load average 1.1 to 2.1).
- The other host tests that include `ane-session.c` (`test_ane_session_{cache,state,idx,plan,reply}`) were not
  rebuilt for this change.

## Files

`data/run-20261223T195725Z` and `data/run2-20261223T203212Z`: `results.tsv`, `verdict.txt`, `identity.txt`,
`post-state.txt`, `run.log`, `dmesg-delta.txt`, per-leg stamps, session output and gzipped ring under `logs/`, saved
outputs under `outs/`, `SHA256SUMS`; row 2 also `perf-flat-ane-session.txt` and `perf-ane-session-callers.txt`. `data/scripts`:
the two runners, the two verdict scripts, the cross-build script, the two queue tickets and their requirement
lists.
