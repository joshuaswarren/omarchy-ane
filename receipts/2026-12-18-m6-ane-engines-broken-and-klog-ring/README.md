# M6: both ANE engines out of service since a call timeout, and a kernel-log diff that could not have seen it

A guarded profile row on the M6 Mac mini (boot `5e39515a`, kernel `7.3.0-m6-union+`, `ane_h18.ko` sha256 prefix `95c5f3bd`) failed at the first
open of an engine. Both engines refuse every open with `ESHUTDOWN`. They were put out of service about two hours before the row started, by
a different run on the same boot. The row made no calls, so it measured nothing. Two findings came out of looking for why, and one fix.

## The prediction is unscored

The row (`m6-dual-profile-boot2`) predicted a dual-over-single median of 1.85 to 1.95 and a dual busy-per-job ratio of 0.97 or more. It never
ran a call: run 1 ended `rc=1` at the open, run 2 was chained with `&&` and never started. Neither prediction is held or missed. The row
is re-queued on the next boot with its prediction unchanged.

## Finding 1: both engines are broken until a reboot

The kernel journal (`journalctl -k -b 0`) has what the log ring had already lost. `data/journal-flagged-lines.txt` is every line the
filter below flags in the whole boot: six lines, three per engine.

| engine | uptime | program | what the driver logged |
|---|---|---|---|
| 0 (`419600000.ane`) | 6646.8 s | `m6c-h18-clip-low.anep` | resident call timed out (waited 5000 ms); command 0x203 got no answer within 5000 ms; recovery failed (term=-110 destroy=0): slot HELD, engine broken until reboot |
| 1 (`481600000.ane`) | 6706.6 s | `m6c-h18-clip-high.anep` | the same three lines |

The programs are not from the profile set (`w7rwf-N.anep`). Afterwards `/sys/kernel/debug/ane/resident` and `ane1/resident` both return errno
108 to an open (`data/open-probe.txt`), and `ane_stats` of both engines is unchanged from before the row (9125 and 6632 jobs), so the row made no
call. The module's use count is 2 and `ps` shows no ANE process. Read from the driver source (`ane_h18_main.c`), a slot that fails to
unload is marked held and pins the module; that is a reading of source, not a test, and `rmmod` was not tried. A reboot is the way back.

This is not the kmalloc-8k heap corruption of `2026-12-17-m6-ane-h18-slab-oops`: there is no oops, BUG or slab line, only a call that never
completed and a recovery that failed.

Why the first call timed out is not known. The ring no longer has the lines before it and nothing here tests a cause.

## Finding 2: a line-count dmesg diff is empty on a full ring

The run scripts of this repo's M6 receipts take `N0=$(dmesg | wc -l)` before a run and `tail -n +$((N0+1))` after it. The ring on this boot is full:
2207 lines held steady for minutes while the oldest timestamp moved from 7093 s to 7253 s (`data/ring-wrap.txt`), filled by a
`watchdog did not stop` line every 5 s. On such a ring the diff is empty whatever the run did. The failed row's `dmesg_delta_lines=0 bad_lines=0` is
that case and says nothing. Receipts from earlier M6 boots with non-empty deltas (for example 1234 lines) were taken before the ring filled
and are not affected; whether their rings had filled is not re-checked here.

The old pattern was also blind to this failure's shape: it looked for `Oops|BUG:|KASAN|Unable to handle|kernel panic|slab`, and none of the
six lines contains one of those.

## The fix

`tools/klog_delta.py`: `mark` before a run, `delta TOKEN` and `bad TOKEN` after it. The token is a journal cursor when `journalctl` exists
(otherwise the last dmesg timestamp plus the number of lines that share it), so it survives a wrapped ring. A token made by one source is
refused by the other. The failure filter adds `resident call timed out`, `no answer within`, `recovery failed`, `engine broken until reboot`,
`resident open refused` and `slot HELD` to the old patterns. Over the whole 11671-line journal it flags exactly the six lines above and nothing else.

- 24 tests, written failing-first against a fake `dmesg` ring that keeps six lines and a fake `journalctl` (`tests/test_klog_delta.py`).
  The first one builds the full ring and shows the line-count diff reading `[]` while `delta` returns the new error line.
- 12 mutants (an off-by-one in the timestamp compare, marked lines re-read, a count of one, the journal command without `-k`, an
  unchecked token kind, each of four filter patterns removed, a `bad` that always exits 0, an ignored cursor, a delta that keeps only the last line):
  all killed. Three survived the first version of the tests, because the sample lines matched several patterns at once; single-pattern lines fixed that.
- On the M6, both sources: `mark`, 7 s idle, `delta` returned the new watchdog lines (one from the journal, two from `dmesg`) and `bad` exited 0.

The M6 receipts' run scripts are not rewritten here; the next one that is run will call this tool.

## Limits

- One boot, one occurrence. Nothing here shows the call timeout repeats, or how it starts.
- The out-of-service engines are an observation of this boot; the cause of the first timeout is untested.
- Only the M6's ring was read. The other hosts' rings were not checked.
- The pin that the module stays loaded is from source plus the use count, not from an `rmmod`.

## Files

- `data/journal-flagged-lines.txt`: the six flagged journal lines of the boot.
- `data/open-probe.txt`, `scripts/open-probe.py`: the refused opens and the unchanged `ane_stats`.
- `data/ring-wrap.txt`: the ring readings.
- `tools/klog_delta.py`, `tests/test_klog_delta.py`.
