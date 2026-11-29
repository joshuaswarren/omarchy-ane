#!/usr/bin/env python3
"""Self-test for ane/h17/plan-stage4.py — offline evidence gate.

Valid evidence -> READY_FOR_REVIEW, then each refusal: schema,
target, sha shape, hardware-execution flag, proposal kind, register
selection, resource size, duplicate IDs, missing source, width/
alignment/range, non-bool qualification, unknown register,
artifact absent/mismatch, missing/unqualified prerequisites,
non-32-bit register, unsafe read. Plus integer() and
hash_artifact's symlink/regular-file rules. Host-run.
"""
import copy
import importlib.util
import os
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "plan_stage4", REPO / "ane/h17/plan-stage4.py")
ps = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ps)


def evidence():
    return {
        "schema": ps.SCHEMA,
        "target": {"soc": "t8140", "board": "j700", "aneType": 512},
        "artifact": {"sha256": "ab" * 32},
        "snapshotProposal": {
            "hardwareExecutionAllowed": False,
            "kind": "single-read-only-observation",
            "registerIds": ["reg0"],
            "resourceBytes": "0x1000",
        },
        "sources": {"src1": {"kind": "decompile"}},
        "registers": [{
            "id": "reg0", "source": "src1", "offset": "0x10",
            "widthBytes": 4, "readSafetyQualified": True,
        }],
        "prerequisites": {name: {"state": "qualified", "receipt": "r"}
                          for name in ps.PREREQUISITES},
    }


def check_raises(name, ev, needle=None, sha="ab" * 32):
    try:
        ps.check(ev, sha)
    except ValueError as e:
        if needle is None or needle in str(e):
            return
        print(f"{name}: wrong message: {e}", file=sys.stderr)
    else:
        print(f"{name}: accepted", file=sys.stderr)
    return name


def check_blocked(name, ev, blocker, sha="ab" * 32):
    out = ps.check(ev, sha)
    if out["verdict"] == "BLOCKED" and any(
            b["id"] == blocker for b in out["blockers"]):
        return None
    print(f"{name}: {out['verdict']} {out['blockers']}", file=sys.stderr)
    return name


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)

    ev = evidence()
    out = ps.check(ev, "ab" * 32)
    check("ready", out["verdict"] == "READY_FOR_REVIEW")
    check("no hw exec", out["hardwareExecutionAllowed"] is False)
    check("op shape", out["operations"] == [{
        "direction": "read", "id": "reg0", "offset": "0x10",
        "widthBytes": 4, "source": "src1"}])

    for name, mutate, needle in (
        ("schema", lambda e: e.update(schema="x"), "schema"),
        ("target", lambda e: e.update(target={"soc": "t6030"}),
         "J700"),
        ("sha shape", lambda e: e["artifact"].update(sha256="zz"),
         "SHA-256"),
        ("hw allowed", lambda e: e["snapshotProposal"].update(
            hardwareExecutionAllowed=True), "hardware execution"),
        ("kind", lambda e: e["snapshotProposal"].update(kind="x"),
         "read-only"),
        ("two ids", lambda e: e["snapshotProposal"].update(
            registerIds=["reg0", "reg1"]), "exactly one"),
        ("resource zero", lambda e: e["snapshotProposal"].update(
            resourceBytes=0), "resource size"),
        ("dup id", lambda e: e["registers"].append(
            dict(e["registers"][0])), "duplicate"),
        ("bad source", lambda e: e["registers"][0].update(
            source="nope"), "evidence source"),
        ("bad width", lambda e: e["registers"][0].update(
            widthBytes=2), "width"),
        ("unaligned", lambda e: e["registers"][0].update(
            offset="0x12"), "alignment"),
        ("over range", lambda e: e["registers"][0].update(
            offset="0x1000"), "range"),
        ("nonbool qual", lambda e: e["registers"][0].update(
            readSafetyQualified="yes"), "boolean"),
        ("unknown reg", lambda e: e["snapshotProposal"].update(
            registerIds=["ghost"]), "unknown register"),
    ):
        e = evidence()
        mutate(e)
        f = check_raises(name, e, needle)
        if f:
            fails.append(f)

    # non-dict case needs the raw value, not a dict
    f = check_raises("not dict", [], None)
    if f:
        fails.append(f)

    e = evidence()
    f = check_blocked("no artifact", e, "artifact-bytes", sha=None)
    if f:
        fails.append(f)
    e = evidence()
    f = check_blocked("artifact mismatch", e, "artifact-bytes",
                      sha="cd" * 32)
    if f:
        fails.append(f)
    e = evidence()
    e["prerequisites"]["power-entry"] = {"state": "open"}
    f = check_blocked("unqualified prereq", e, "power-entry")
    if f:
        fails.append(f)
    e = evidence()
    del e["prerequisites"]["adapter-review"]
    f = check_blocked("missing prereq", e, "adapter-review")
    if f:
        fails.append(f)
    e = evidence()
    e["registers"][0]["widthBytes"] = 8
    f = check_raises("64-bit reg", e, "32-bit")
    if f:
        fails.append(f)
    e = evidence()
    e["registers"][0]["readSafetyQualified"] = False
    f = check_blocked("unsafe read", e, "read-safety:reg0")
    if f:
        fails.append(f)

    # integer()
    check("int dec", ps.integer("42") == 42)
    check("int hex", ps.integer("0x10") == 16)
    check("int int", ps.integer(7) == 7)
    for bad in (True, 1.5, None, []):
        try:
            ps.integer(bad)
            fails.append(f"integer {bad!r}")
        except ValueError:
            pass

    # hash_artifact
    with tempfile.TemporaryDirectory() as td:
        fp = Path(td) / "a.bin"
        fp.write_bytes(b"hello")
        import hashlib
        check("hash", ps.hash_artifact(str(fp)) ==
              hashlib.sha256(b"hello").hexdigest())
        link = Path(td) / "link"
        link.symlink_to(fp)
        try:
            ps.hash_artifact(str(link))
            fails.append("symlink accepted")
        except (ValueError, OSError):
            pass
        try:
            ps.hash_artifact(td)
            fails.append("dir accepted")
        except (ValueError, OSError):
            pass

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
