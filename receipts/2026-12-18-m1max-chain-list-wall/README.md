# M1 Max: wall-clock of a 2-member hetero chain, serial members against one SUBMIT_BATCH list

Question left open by the exec-list receipt (#870): it timed the session's own `exec_us` on unlinked `CHAIN`s only. A decode loop re-runs
the same chain with its inputs resident (`CHAINR`), a producer can feed a consumer on the device (`LINK`), and `exec_us` leaves out the
host's share of every command. So: what does the list path buy in wall time, in each shape?

## Result

Add then matvec (the two `h13-anec` fixtures), M1 Max, on the driver build that was already loaded (a patched in-tree build, see Limits).
Serial is `ANE_SESSION_CHAIN_SERIAL=1`; list is the same binary unpinned. ABBA x3 blocks, 100 calls per arm, 600 calls per mode.

| configuration | serial wall (exec) | list wall (exec) | wall speedup | per ABBA block | host time outside exec, serial / list |
|---|---|---|---|---|---|
| `CHAIN` (payload every call) | 271.0 us (239) | 142.9 us (113) | **1.897x** | 1.872, 1.910, 1.956 | 32.0 / 29.9 us |
| `CHAINR` (inputs resident) | 264.8 us (252) | 127.2 us (115) | **2.082x** | 2.102, 2.084, 2.064 | 12.8 / 12.2 us |

- The reply payload digest is the same in every arm of both configurations (`70b9f6203efdca53`): serial against list, and `CHAIN` against `CHAINR`.
  A mismatch is refused by the tool, not timed.
- The wall speedup is smaller than the exec ratio (2.1x on `CHAIN`, 2.2x on `CHAINR`) because the host spends about 30 us per `CHAIN` and about
  12 us per `CHAINR` outside the device call, the same in both modes. The list path removes 126 us of device-call time per `CHAIN` (about 63 us per
  member) and about 2 us of the host time.
- `CHAINR` is the cheaper command on both paths: 2.3% less wall than `CHAIN` serial and 11.0% less on list. Against a decode loop that uses plain serial
  `CHAIN`, `CHAINR` over the list path is **2.13x** (271.0 to 127.2 us). The serial `CHAINR` exec time is higher than the serial `CHAIN` one (252 against
  239 us) while its wall time is lower; this run does not explain that.
- No kernel-log failure line and no log lines at all during the run; `rc=0`.

### LINK is not testable on this program pair

The session accepts a `LINK` edge only when the two ports have the same tile size. All three candidate edges between the add and the matvec were
refused: `LINK b 0 a out 0`, `a in 0` and `a in 1` each answered `ERR LINK b tile-bytes-differ`. So the `CHAIN+LINK` and `CHAINR+LINK`
configurations were not timed, and the prediction about LINK below is neither held nor missed: it is untested. Measuring an edge needs a
second fixture pair whose output and input tiles match.

## Predictions, as filed in the ticket before the run

1. `CHAIN` wall speedup 1.8 to 2.3x. **Held** (1.897x, the low end of the range).
2. `CHAINR` wall speedup 1.5x or more, and serial `CHAINR` faster than serial `CHAIN`. **Held** (2.082x; 2.3% faster, which is small).
3. A LINK edge moves either mode by less than 5 percent, if the session accepts one. **Untested** (it accepts none for this pair).
4. Digests equal in every configuration, `rc` 0, no kernel-log failure line. **Held.**

No falsifier fired. The ticket was filed after two failed attempts (below). Its prediction is the same text apart from the conditional wording on LINK,
which I added because the second attempt had already shown the `out 0` edge refused. It was filed before the third run, but not blind for the first
claim: the second attempt had already shown the unlinked `CHAIN` at about 1.9x, and the range I filed (1.8 to 2.3x) was written with that in view.
The `CHAINR` claim and the digest claim had no earlier data behind them.

## Attempts

1. First run hung. The bench read the fourth token of any `OK` reply as a payload length; the session answers `LOADIDX` with
   `OK LOADIDX <name> <n_in> <n_out>`, so the bench waited for bytes that never came. I stopped it (`rc=143`); the kernel log delta was 170 lines from
   other tenants (GPU driver client mismatches and memory-log lines), none from the ANE, and is not kept here. The test fake had replied with three
   tokens, which hid the bug; the fake now replies like the session, a regression test reproduces the hang, and a watchdog kills a session that stops answering.
2. Second run: the unlinked `CHAIN` configuration completed all 12 arms (arm medians: serial 267 to 285 us wall, list 140 to 146 us, consistent with the final run),
   then the first linked arm was refused with `tile-bytes-differ` and the bench exited `rc=1`. No raw samples survived (the bench writes them at the end),
   only the per-arm medians in `summary.txt`. The bench now probes the candidate edges and records every reply.
3. The run above.

## Limits

- **One driver build, identified by its parameter set only.** The loaded module has the parameters `submit_qid` and `batch_poahead` besides the in-tree ones,
  so it is a patched in-tree build, not the stock one and not the repo's `ane/src` driver. I matched it to a file with the same parameter set; I did not
  compare a hash of the loaded module to a file. The #870 receipt measured the repo driver at about 3% for the same list/serial pair, because its persistent
  iova model already avoids the per-submit remap; this run does not repeat that. The 1.9 to 2.1x here is the in-tree build's per-submit cost, and it
  is not a statement about the repo driver. `module-identity.txt` in each run records the loaded module line, every parameter and the taint word.
- **Two members, two fixtures, one chip.** Distinct programs are required for the list path (a chain that repeats a program silently runs serial inside the
  session and shows as a ratio near 1.0), and only two exist.
- **Wall time includes the driver-side pipe round trip** between the bench and the session, the same in every arm.
- **Drift.** Within `CHAIN` serial the block medians moved from 267 to 283 us across the three blocks; ABBA pools this symmetrically, and the per-block
  speedups above show it as 1.87 to 1.96x.
- The arming call of every arm is discarded.

## Reproduce

`scripts/run-chain-ab.sh` (needs a built `tools/ane-session`, the fixtures, and a loaded driver; it measures what is loaded and writes nothing to a module
parameter) and `scripts/summarize.py data/<run>/result.json` for every number above. The bench is `tools/ane_chain_list_ab.py` (19 tests, 19 of 19
script mutants killed).
