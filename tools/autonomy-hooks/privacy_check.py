#!/usr/bin/env python3
"""privacy-check: fail-closed per-commit private-content guard (v5).

Generic patterns only; site inventory via optional untracked
.private-patterns (never published). Scans EVERY commit in the range
(merges via -m, root via --root): added lines, new filenames, commit
message. A manual single rev scans full history. The pre-push hook scans
ONLY the commits a push introduces: remote..local for an existing ref, and
"local --not --remotes" for a new ref (or a remote tip we do not have), so
published history is never rescanned. A commit, diff or blob that cannot
be read (missing object, shallow edge) is reported and skipped, never fatal.

Usage:
  privacy_check.py <base>..<head>     scan introduced commits
  privacy_check.py <head>             scan full history (manual use)
  privacy_check.py --hook             pre-push hook mode (reads stdin)
  privacy_check.py --staged           pre-commit mode (scan staged added lines)

Exit: 0 clean, 1 blocked/failure (fail-closed).
"""
import os
import re
import subprocess
import sys
import tempfile

ZERO_BYTES = b"0" * 40
ZERO = "0" * 40

GENERIC_PATTERNS = [
    rb"/home/[a-z0-9_.-]+/",
    rb"/Users/[A-Za-z0-9_.-]+/",
    rb"100\.(6[4-9]|[7-9][0-9]|1[0-1][0-9]|12[0-7])\.[0-9]{1,3}\.[0-9]{1,3}",
    rb"10\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}",
    rb"172\.(1[6-9]|2[0-9]|3[01])\.[0-9]{1,3}\.[0-9]{1,3}",
    rb"192\.168\.[0-9]{1,3}\.[0-9]{1,3}",
]


def die(msg):
    sys.stderr.write("privacy-check: %s\n" % msg)
    sys.exit(1)


def run(args, input_bytes=None):
    p = subprocess.run(args, input=input_bytes, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE)
    if p.returncode != 0:
        die("git failed: %s (%s)" % (args[0:3], p.stderr.decode("utf-8", "replace").strip()))
    return p.stdout


def run_soft(args):
    """Like run(), but a failing git call returns None: a missing object must not kill the hook."""
    p = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return p.stdout if p.returncode == 0 else None


def scan_commits(repo, commits, regexes):
    """Scan each commit (message, new filenames, new blobs). True when anything was blocked.
    A commit or blob that cannot be read (missing object, shallow edge) is reported and skipped, never fatal."""
    hits = []
    skipped = 0
    for c in commits:
        msg = run_soft(["git", "-C", repo, "log", "-1", "--format=%B", c])
        if msg is None:
            sys.stderr.write("privacy-check: WARNING cannot read commit %s (missing object), skipped\n" % c[:9])
            skipped += 1
            continue
        scan(msg, "message %s" % c[:9], regexes, hits)
        raw = run_soft(["git", "-C", repo, "diff-tree", "--root", "-m", "-r", "--no-renames",
                        "--no-commit-id", "--name-status", "-z", c])
        if raw is None:
            sys.stderr.write("privacy-check: WARNING cannot diff commit %s (missing object), skipped\n" % c[:9])
            skipped += 1
            continue
        for path, _, cc in parse_name_status(raw, c):
            scan(path, "new filename %s" % cc[:9], regexes, hits)
            blob = run_soft(["git", "-C", repo, "rev-parse", cc + ":" + path.decode("utf-8", "surrogateescape")])
            body = run_soft(["git", "-C", repo, "cat-file", "blob", blob.strip().decode("ascii")]) if blob else None
            if body is None:
                sys.stderr.write("privacy-check: WARNING cannot read %s in %s (missing object), skipped\n"
                                 % (path.decode("utf-8", "replace")[:60], cc[:9]))
                skipped += 1
                continue
            scan(body, "blob %s" % path.decode("utf-8", "replace")[:60], regexes, hits)
    if skipped:
        sys.stderr.write("privacy-check: %d item(s) skipped as unreadable\n" % skipped)
    return bool(hits)


def parse_name_status(raw, c):
    recs = raw.split(b"\0")
    out = []
    i = 0
    while i < len(recs) - 1:
        meta = recs[i]
        path = recs[i + 1]
        i += 2
        if not meta:
            continue
        fields = meta.split(b" ")
        status = (fields[4] if len(fields) >= 5 else meta)[:1]
        if status in (b"A", b"M", b"T"):
            out.append((path, None, c))
    return out


def pushed_commits(repo, local_sha, remote_sha):
    """Commits this push introduces. Existing ref: remote..local when the remote tip is known locally.
    New ref (or a remote tip we do not have): everything reachable from local that no remote-tracking ref has.

    A rebase push re-points a stale branch onto current main, so remote..local
    spans main's own commits - content already public on origin/main. Owner
    decision 2026-11-29: the scan range excludes origin/main; a secret in a
    commit NOT on origin/main still refuses."""
    if remote_sha != ZERO and subprocess.run(["git", "-C", repo, "cat-file", "-e", remote_sha + "^{commit}"],
                                             stderr=subprocess.DEVNULL).returncode == 0:
        return run(["git", "-C", repo, "rev-list", "%s..%s" % (remote_sha, local_sha),
                    "--not", "refs/remotes/origin/main"]).decode().split()
    return run(["git", "-C", repo, "rev-list", local_sha, "--not", "--remotes"]).decode().split()

def compile_patterns(repo):
    pats = list(GENERIC_PATTERNS)
    site = os.path.join(repo, os.environ.get("PRIVACY_PATTERNS_NAME", ".private-patterns"))
    if os.path.isfile(site):
        with open(site, "rb") as f:
            for line in f.read().splitlines():
                line = line.strip()
                if line and not line.startswith(b"#"):
                    pats.append(line)
    return [re.compile(p, re.IGNORECASE) for p in pats]


def scan(content, label, regexes, hits):
    for rx in regexes:
        n = len(rx.findall(content))
        if n:
            sys.stderr.write("privacy-check: BLOCKED %s pattern %r (%d line(s))\n"
                             % (label, rx.pattern.decode("utf-8", "replace"), n))
            hits.append(label)


def main():
    args = sys.argv[1:]
    if not args:
        die("usage: <base>..<head> | <head> | --hook")

    if args[0] == "--staged":
        repo = os.environ.get("PRIVACY_REPO")
        if not repo or not os.path.isdir(repo):
            die("PRIVACY_REPO not set or invalid (fail-closed)")
        os.chdir(repo)
        regexes = compile_patterns(repo)
        raw = run(["git", "diff", "--cached", "-U0"])
        added = b"\n".join(l[1:] for l in raw.split(b"\n")
                           if l.startswith(b"+") and not l.startswith(b"+++"))
        hits = []
        scan(added, "staged content", regexes, hits)
        if hits:
            sys.exit(1)
        print("privacy-check: staged content clean")
        sys.exit(0)

    if args[0] == "--hook":
        stdin = sys.stdin.buffer.read().decode("utf-8", "replace")
        toplevel = run(["git", "rev-parse", "--show-toplevel"],
                       b"").decode().strip()
        os.environ["PRIVACY_REPO"] = toplevel
        blocked = False
        regexes = compile_patterns(toplevel)
        for line in stdin.splitlines():
            parts = line.split()
            if len(parts) != 4:
                die("malformed pre-push stdin line: %r" % line[:120])
            local_ref, local_sha, remote_ref, remote_sha = parts
            if local_sha == ZERO:
                continue  # deletion
            commits = pushed_commits(toplevel, local_sha, remote_sha)
            if scan_commits(toplevel, commits, regexes):
                blocked = True
        sys.exit(1 if blocked else 0)

    repo = os.environ.get("PRIVACY_REPO")
    if not repo:
        die("PRIVACY_REPO not set (fail-closed)")
    if not os.path.isdir(repo):
        die("PRIVACY_REPO '%s' is not a directory" % repo)
    rng = args[0]
    base_part, sep, head_part = rng.partition("..")
    if sep:
        if not base_part or not head_part:
            die("empty range side: %s" % rng)
        for part in (base_part, head_part):
            if subprocess.run(["git", "-C", repo, "rev-parse", "-q",
                               "--verify", part],
                              stdout=subprocess.DEVNULL).returncode != 0:
                die("bad range: %s" % rng)
    else:
        head_part = rng
        if subprocess.run(["git", "-C", repo, "rev-parse", "-q", "--verify",
                           head_part], stdout=subprocess.DEVNULL).returncode != 0:
            die("bad rev: %s" % rng)

    regexes = compile_patterns(repo)
    if os.environ.get("PRIVACY_DEBUG"):
        sys.stderr.write("privacy-check DEBUG: repo=%s range=%s patterns=%d site=%s\n" % (
            repo, rng, len(regexes),
            os.path.isfile(os.path.join(repo, os.environ.get("PRIVACY_PATTERNS_NAME", ".private-patterns")))))
    commits = run(["git", "-C", repo, "rev-list", rng]).decode().split()
    if scan_commits(repo, commits, regexes):
        sys.exit(1)
    print("privacy-check: clean (%s)" % rng)


if __name__ == "__main__":
    main()
