#!/usr/bin/env python3
"""Refresh or check the vendored Coreglass ANE safety spec bundle.

The Coreglass spec pack `ane-safety` (joshuaswarren/coreglass
specs/ane-safety.json) pins the safety and anti-hang invariants of this
repo's ANE kernel driver: the tm_timeout range and slow-complete contract,
the timeout recovery sequence, the watchdog parameters, and the
engine-window read gate. Every invariant cites files in this repo as its
source. If those sources change without the bundle being re-examined, the
pack silently stops describing the driver — a stale spec is worse than
none because CI keeps green-lighting against it.

This tool maintains a vendored copy of the pack under specs/coreglass/ —
the "bundle" — and .github/workflows/coreglass-ane-safety-spec.yml fails
any pull request in which the bundle is absent or stale:

- absent:  specs/coreglass/bundle.json or the pack file is missing, or a
           hash in it does not match (a hand-edited pack is not the pinned
           Coreglass spec).
- stale:   the content digest of the watched ANE kernel spec surfaces
           recorded in the bundle no longer matches the working tree —
           the bundle is older than the last ANE change. Staleness is a
           content comparison, not a wall-clock one, so commit ordering
           inside a pull request cannot game it.

Watched surfaces: the kernel driver trees (ane/, rtkit/, libane/), the
machine-readable spec data (data/, packaging/dt/, kernel/ patches), and
the safety-invariant source documents the pack cites
(tests/H13_TM_TIMEOUT.md, tools/wdt-hang-test/,
docs/t6021-ane-bringup-findings.md). The workflow deliberately has no
paths filter: it runs on every pull request, and this list is the single
source of truth for what makes the bundle stale.

Refresh after any watched change (the CI failure message says the same):

    git clone https://github.com/joshuaswarren/coreglass /tmp/coreglass
    git -C /tmp/coreglass checkout <pinned commit>
    python3 tools/coreglass_safety_bundle.py refresh --coreglass /tmp/coreglass

then commit the result under specs/coreglass/ in the same pull request.
`refresh` re-vendoring the pack is also how a deliberate spec revision
lands: bump the pin, refresh, commit.

Standard library only. Fails closed: an unreadable or extra-unexpected
surface is an error, never a silent skip.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

BUNDLE_DIR = Path("specs/coreglass")
PACK_NAME = "ane-safety.json"
META_NAME = "bundle.json"
META_SCHEMA = "omarchy-ane/coreglass-safety-bundle/v1"
PACK_SCHEMA = "coreglass/spec-pack/v1"
PACK_ID = "ane-safety"

# Machine-checkable shape of the spec pack itself. The pin comparison in CI
# proves provenance; these checks prove the vendored JSON is still a usable
# ane-safety spec rather than merely syntactically valid JSON. A future
# invariant kind must be added here deliberately (fail closed).
INVARIANT_REQUIRED = {
    "limits": {"metrics"},
    "relation": {"left", "right", "max_ratio"},
    "sequence": {"in_order", "forbid"},
    "bitfield": {"words", "shift", "mask", "equals"},
    "forbidden-access": {"offsets", "paths"},
}


def validate_pack(pack: object) -> list[str]:
    """Machine-checkable defects in an ane-safety spec pack."""
    if not isinstance(pack, dict):
        return ["pack root is not a JSON object"]
    problems: list[str] = []
    invariants = pack.get("invariants")
    if not isinstance(invariants, list) or not invariants:
        return ["invariants must be a non-empty list"]
    ids: set[str] = set()
    for index, inv in enumerate(invariants, 1):
        where = f"invariant {index}"
        if not isinstance(inv, dict):
            problems.append(f"{where} is not an object")
            continue
        inv_id = inv.get("id")
        if isinstance(inv_id, str) and inv_id:
            where = inv_id
            if inv_id in ids:
                problems.append(f"{where}: duplicate invariant id")
            ids.add(inv_id)
        else:
            problems.append(f"{where}: missing a non-empty string id")
        missing = {"kind", "statement", "prov", "source"} - inv.keys()
        if missing:
            problems.append(f"{where}: missing required field(s) {sorted(missing)}")
        kind = inv.get("kind")
        if kind not in INVARIANT_REQUIRED:
            problems.append(f"{where}: unknown invariant kind {kind!r}")
        else:
            missing_kind = INVARIANT_REQUIRED[kind] - inv.keys()
            if missing_kind:
                problems.append(f"{where}: kind {kind} missing field(s) {sorted(missing_kind)}")
        if "metrics" in inv and not isinstance(inv["metrics"], dict):
            problems.append(f"{where}: metrics is not an object")
    return problems


# The ANE kernel spec surfaces. A content change under any of these
# invalidates the bundle until `refresh` records the new digest.
WATCHED_PATHS = (
    "ane/",
    "rtkit/",
    "libane/",
    "data/",
    "kernel/",
    "packaging/dt/",
    "tools/wdt-hang-test/",
    "tests/H13_TM_TIMEOUT.md",
    "docs/t6021-ane-bringup-findings.md",
)


def _hash_file(path: Path) -> str:
    h = hashlib.sha256()
    h.update(path.read_bytes())
    return h.hexdigest()


def _git_visible_files(root: Path) -> set[str] | None:
    """Tracked plus untracked-but-not-ignored files, as repo-relative paths.

    This is the file set a refresh must digest: build artifacts the kernel
    compile drops inside ane/ (*.o, *.ko, .tmp_versions/) are gitignored and
    invisible, so a refresh run in a dirty developer tree digests the same
    files as a clean CI checkout; a spec file the developer has written but
    not yet staged is not ignored and IS digested. Returns None outside a
    git repository, where the caller falls back to every file on disk.
    """
    out = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z", "--cached", "--others",
         "--exclude-standard"],
        capture_output=True, check=False,
    )
    if out.returncode != 0:
        return None
    return {p for p in out.stdout.decode().split("\0") if p}


def spec_digest(root: Path, watched: tuple[str, ...] = WATCHED_PATHS) -> str:
    """Digest the watched ANE spec surfaces under root.

    A stable hash over (relative path, content hash) pairs in sorted
    order, over the git-visible file set (tracked plus untracked,
    gitignored build artifacts excluded) when root is a git repository.
    A missing watched path raises KeyError — a watched surface that does
    not exist is an error, not an empty input.
    """
    visible = _git_visible_files(root)
    entries: list[tuple[str, str]] = []
    for rel in sorted(watched):
        base = root / rel
        if base.is_file():
            entries.append((rel, _hash_file(base)))
        elif base.is_dir():
            files = sorted(p for p in base.rglob("*") if p.is_file())
            if visible is not None:
                files = [f for f in files if str(f.relative_to(root)) in visible]
            if not files:
                raise KeyError(f"watched path has no visible files: {rel}")
            for f in files:
                entries.append((str(f.relative_to(root)), _hash_file(f)))
        else:
            raise KeyError(f"watched path missing: {rel}")
    h = hashlib.sha256()
    for path, digest in entries:
        h.update(path.encode())
        h.update(b"\0")
        h.update(digest.encode())
        h.update(b"\n")
    return h.hexdigest()


def _read_meta(root: Path) -> dict:
    return json.loads((root / BUNDLE_DIR / META_NAME).read_text())


def refresh(root: Path, coreglass: Path, commit: str, commit_date: str) -> dict:
    """Vendor the ane-safety pack from a coreglass checkout into the bundle."""
    pack_src = coreglass / "specs" / PACK_NAME
    if not pack_src.is_file():
        raise SystemExit(f"error: {pack_src} not found — is --coreglass a coreglass checkout?")
    pack_bytes = pack_src.read_bytes()
    pack = json.loads(pack_bytes)
    if not isinstance(pack, dict):
        raise SystemExit(f"error: {pack_src} root is not a JSON object — refusing to vendor it")
    if pack.get("schema") != PACK_SCHEMA or pack.get("pack") != PACK_ID:
        raise SystemExit(
            f"error: {pack_src} is schema={pack.get('schema')!r} pack={pack.get('pack')!r},"
            f" want {PACK_SCHEMA}/{PACK_ID} — refusing to vendor a foreign spec"
        )
    problems = validate_pack(pack)
    if problems:
        raise SystemExit(
            f"error: {pack_src} fails the ane-safety machine checks: "
            + "; ".join(problems)
        )
    bundle = root / BUNDLE_DIR
    bundle.mkdir(parents=True, exist_ok=True)
    (bundle / PACK_NAME).write_bytes(pack_bytes)
    meta = {
        "schema": META_SCHEMA,
        "coreglass_commit": commit,
        "coreglass_commit_date": commit_date,
        "refreshed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "watched_paths": list(WATCHED_PATHS),
        "ane_spec_digest": spec_digest(root),
        "packs": {PACK_NAME: {"sha256": hashlib.sha256(pack_bytes).hexdigest()}},
    }
    (bundle / META_NAME).write_text(json.dumps(meta, indent=2) + "\n")
    return meta


def check(root: Path) -> list[str]:
    """Failings of the bundle under root; empty list means the gate passes."""
    failures: list[str] = []
    bundle = root / BUNDLE_DIR
    meta_path = bundle / META_NAME
    pack_path = bundle / PACK_NAME
    if not meta_path.is_file() or not pack_path.is_file():
        return [
            f"absent: {BUNDLE_DIR}/ does not carry both {META_NAME} and {PACK_NAME} —"
            " the Coreglass ANE safety spec bundle is missing"
        ]
    try:
        meta = json.loads(meta_path.read_text())
    except json.JSONDecodeError as e:
        return [f"absent: {meta_path} is not valid JSON ({e}) — the bundle is unreadable"]
    if not isinstance(meta, dict):
        return [f"absent: {meta_path} root is not a JSON object — the bundle is unreadable"]
    if meta.get("schema") != META_SCHEMA:
        failures.append(
            f"absent: {meta_path} schema is {meta.get('schema')!r}, want {META_SCHEMA!r}"
        )
        return failures
    packs = meta.get("packs")
    pack_meta = packs.get(PACK_NAME) if isinstance(packs, dict) else None
    want_hash = pack_meta.get("sha256") if isinstance(pack_meta, dict) else None
    got_hash = _hash_file(pack_path)
    if want_hash != got_hash:
        failures.append(
            f"absent: {pack_path} sha256 is {got_hash}, the bundle records {want_hash} —"
            " the vendored pack was edited outside a refresh"
        )
    try:
        pack = json.loads(pack_path.read_text())
    except json.JSONDecodeError as e:
        failures.append(f"absent: {pack_path} is not valid JSON ({e})")
    else:
        if not isinstance(pack, dict):
            failures.append(f"absent: {pack_path} root is not a JSON object")
        elif pack.get("schema") != PACK_SCHEMA or pack.get("pack") != PACK_ID:
            failures.append(
                f"absent: {pack_path} is schema={pack.get('schema')!r}"
                f" pack={pack.get('pack')!r}, want {PACK_SCHEMA}/{PACK_ID}"
            )
        else:
            problems = validate_pack(pack)
            if problems:
                failures.append(
                    "machine-checks: the vendored ane-safety spec is not usable: "
                    + "; ".join(problems)
                )
    if meta.get("watched_paths") != list(WATCHED_PATHS):
        failures.append(
            "stale: the bundle's watched-path list differs from the tool's —"
            " the watched surfaces moved since the last refresh"
        )
        return failures
    try:
        digest = spec_digest(root)
    except KeyError as e:
        failures.append(f"error: {e}")
        return failures
    if digest != meta.get("ane_spec_digest"):
        failures.append(
            "stale: the ANE kernel spec surfaces changed after this bundle was"
            f" refreshed (recorded digest {meta.get('ane_spec_digest')}, tree digest"
            f" {digest}) — the Coreglass spec bundle is older than the last ANE"
            " change. Refresh it: clone joshuaswarren/coreglass, check out the"
            f" pinned commit {meta.get('coreglass_commit')}, run `python3"
            " tools/coreglass_safety_bundle.py refresh --coreglass <checkout>`,"
            " and commit specs/coreglass/ in this pull request"
        )
    return failures


def _git(coreglass: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(coreglass), *args],
        check=True, capture_output=True, text=True,
    ).stdout.strip()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=REPO,
                        help="repository root the bundle lives under (default: this repo)")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check", help="fail unless the bundle is present and current")
    ref = sub.add_parser("refresh", help="re-vendor the pack and re-record the spec digest")
    ref.add_argument("--coreglass", type=Path, required=True,
                     help="path to a coreglass checkout at the pinned commit")
    ref.add_argument("--commit", default=None,
                     help="coreglass commit to record (default: git rev-parse HEAD in --coreglass)")
    ref.add_argument("--commit-date", default=None,
                     help="coreglass commit date to record (default: git log -1 --format=%cI)")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    if args.cmd == "check":
        failures = check(root)
        if failures:
            for f in failures:
                print(f"coreglass-safety-bundle: {f}", file=sys.stderr)
            return 1
        meta = _read_meta(root)
        print(
            f"coreglass-safety-bundle: present and current"
            f" (coreglass {meta['coreglass_commit']}, refreshed {meta['refreshed_at']},"
            f" spec digest {meta['ane_spec_digest'][:12]})"
        )
        return 0
    commit = args.commit or _git(args.coreglass, "rev-parse", "HEAD")
    commit_date = args.commit_date or _git(args.coreglass, "log", "-1", "--format=%cI")
    meta = refresh(root, args.coreglass, commit, commit_date)
    print(
        f"refreshed {root / BUNDLE_DIR}: coreglass {commit} ({commit_date}),"
        f" spec digest {meta['ane_spec_digest'][:12]}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
