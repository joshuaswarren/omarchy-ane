#!/usr/bin/env python3
"""Kernel-log lines added during a run, robust to a wrapped ring buffer.

The run scripts used to take N0 = `dmesg | wc -l` before and `tail -n +N0+1` after. On a ring that is already full every new line
evicts an old one, the count never grows, and the diff is empty whatever happened (seen on the M6: 2207 lines held steady while the
oldest timestamp moved forward). This marks the log with a journal cursor when journald has the kernel log, else with the last
timestamp and the number of lines that share it, and returns what came after.

usage (as root where dmesg is restricted):
  TOKEN=$(klog_delta.py mark)             # before the run
  klog_delta.py delta "$TOKEN" > delta.txt # after the run: the new lines
  klog_delta.py bad "$TOKEN"               # prints the failure lines, exit 1 if there are any
  --dmesg or --journal forces the source; the token says which one made it and the other refuses it.
"""
import re
import shutil
import subprocess
import sys

# shapes seen on hardware: kernel oops family, plus the ane_h18 call-timeout and failed-recovery lines that put an engine out of service
BAD = re.compile(
    r"Oops|BUG:|KASAN|Unable to handle|kernel panic|slab"
    r"|resident call timed out|no answer within|recovery failed|engine broken until reboot|resident open refused|slot HELD",
    re.I,
)
TS = re.compile(r"^\[\s*(\d+\.\d+)\]")
JOURNAL = ["journalctl", "-k", "-b", "0", "--no-pager", "-o", "short-monotonic"]


def _sh(cmd):
    return subprocess.run(cmd, capture_output=True, text=True, check=True).stdout


def _stamped(text):
    """(timestamp string, line) per log line; a line without a stamp carries the previous one's"""
    out, last = [], "-1"
    for raw in text.splitlines():
        if not raw.strip() or raw.startswith("-- "):
            continue
        m = TS.match(raw)
        last = m.group(1) if m else last
        out.append((last, raw))
    return out


def mark(run, use_journal):
    if use_journal:
        text = run(JOURNAL + ["--show-cursor", "-n", "0"])
        m = re.search(r"-- cursor: (\S+)", text)
        if not m:
            raise ValueError("journalctl printed no cursor")
        return "j:" + m.group(1)
    rows = _stamped(run(["dmesg"]))
    if not rows:
        return "d:-1:0"
    ts = rows[-1][0]
    return f"d:{ts}:{sum(1 for t, _ in rows if t == ts)}"


def delta(run, token, use_journal):
    kind, _, rest = token.partition(":")
    if kind != ("j" if use_journal else "d"):
        raise ValueError(f"token {token!r} was not made by the {'journal' if use_journal else 'dmesg'} source")
    if use_journal:
        return [r for _, r in _stamped(run(JOURNAL + ["--after-cursor=" + rest]))]
    ts0, count = rest.rsplit(":", 1)
    ts0, count, seen, out = float(ts0), int(count), 0, []
    for ts, raw in _stamped(run(["dmesg"])):
        t = float(ts)
        if t < ts0 and not out and seen == 0:
            continue  # older than the mark: the pre-run ring content
        if t < ts0:
            # the monotonic clock moved backward mid-run (suspend/resume or
            # ring slot reuse): the mark is meaningless from here on. The old
            # drop silently hid every post-reset kernel line (fail-open).
            out.append(raw)
            continue
        if t == ts0 and seen < count:
            seen += 1
            continue
        out.append(raw)
    return out


def bad_lines(lines):
    return [x for x in lines if BAD.search(x)]


def main(argv, run=_sh):
    args = [a for a in argv if not a.startswith("--")]
    flags = {a for a in argv if a.startswith("--")}
    if not args or args[0] not in ("mark", "delta", "bad") or flags - {"--dmesg", "--journal"}:
        print(__doc__, file=sys.stderr)
        return 2
    if "--dmesg" in flags:
        use_journal = False
    elif "--journal" in flags:
        use_journal = True
    else:
        use_journal = shutil.which("journalctl") is not None
    if args[0] == "mark":
        print(mark(run, use_journal))
        return 0
    if len(args) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    lines = delta(run, args[1], use_journal)
    if args[0] == "delta":
        if lines:  # an empty list would print one blank line, which wc -l reads as a line
            print("\n".join(lines))
        return 0
    bad = bad_lines(lines)
    if bad:
        print("\n".join(bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
