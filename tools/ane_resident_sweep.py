#!/usr/bin/env python3
"""Multi-resident retain sweep on one H18 engine.

Two passes on one engine. Pass 1 measures each program's true solo
baseline: retain, one CALL_MULTI_IO, free, with nothing else resident.
Pass 2 retains every program the spec names - each with its own
--iova-base window - then CALL_MULTI_IOs every live handle and compares
each output digest to its solo baseline. Reports the co-residency
reach: how many packs stayed LIVE together, where the first retain
failed, and whether outputs changed under co-residency.

This is the hardware verify for disjoint-window co-residency
(ane_h18_res_check_overlap only refuses same-window retains; the
firmware-side resident count is unproven above the ane_chain-measured
16 same-window bound, and the max_resident module param hosts the slots).

Spec (JSON):
  {"programs": {"tile0": {"file": "t0.anep", "bufs": "0x30000000",
                          "text": "0x30010000", "kern": "0x30018000",
                          "text_const": "0x140", "kern_slot": 1}, ...}}
Layout fields default to _resolve_layout's emitter-link derivation, so
a spec naming only "file" reproduces the pack's compiled window.

Exit 0: every program retained and called. Exit 1: a retain or call
failed (the JSON "retained"/"failed_at" fields say where). Exit 2:
unavailable (engine missing, CAP_SYS_ADMIN for retain_mem, parse error).
"""
import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ane_chain import (AccelResident, ChainError, OsDev, Resident,
                       _resolve_layout, parse_anep)


def _emit(res, reason, code):
    res["reason"] = reason
    print(json.dumps(res))
    return code


def _sudo_check(args):
    if args.engine.startswith("/dev/accel/"):
        return
    if os.geteuid() != 0:
        os.execvp("sudo", ["sudo", "-n", sys.executable] + sys.argv)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", required=True,
                    help="debugfs resident node or /dev/accel/accelN")
    ap.add_argument("--spec", required=True, help="JSON programs map")
    ap.add_argument("--calls", type=int, default=3,
                    help="calls per live handle (default 3)")
    ap.add_argument("--keep", action="store_true",
                    help="leave retained handles resident after the "
                         "call ring (default: free them)")
    args = ap.parse_args()
    _sudo_check(args)

    try:
        spec = json.loads(open(args.spec).read())
    except (OSError, ValueError) as e:
        return _emit({}, "spec: %s" % e, 2)
    programs = spec.get("programs") or {}
    if not programs:
        return _emit({}, "spec has no programs", 2)

    res = {"engine": args.engine, "packs": len(programs),
           "retained": 0, "calls_ok": 0, "handles": [],
           "failed_at": None, "digests": {}, "solo_match": None}

    try:
        eng = (AccelResident(args.engine).open()
               if args.engine.startswith("/dev/")
               else Resident(args.engine, OsDev()).open())
    except OSError as e:
        return _emit(res, "open %s: %s" % (args.engine, e), 2)

    def _retain(name, prog, blob, lay):
        if isinstance(eng, AccelResident):
            return eng.retain_mem(
                blob, lay["bufs"], lay["text"], lay["text_const"],
                lay["kern"], lay["kern_slot"])
        # debugfs retain names a staged /lib/firmware file
        return eng.retain(
            os.path.basename(prog["file"]), lay["bufs"],
            lay["text"], lay["text_const"], lay["kern"], lay["kern_slot"])

    plans = []         # (name, prog, blob, ins, outs)
    for name, prog in programs.items():
        try:
            blob = bytearray(open(prog["file"], "rb").read())
            secs, ios = parse_anep(bytes(blob))
            lay = _resolve_layout(name, prog, secs, ios)
        except (OSError, ValueError, ChainError) as e:
            res["failed_at"] = {"name": name, "phase": "parse",
                                "error": str(e)}
            break
        ins = [(bid, bytes(size)) for bid, d, size, _o, _s in ios
               if d == 0]
        outs = [(bid, size) for bid, d, size, _o, _s in ios if d == 1]
        plans.append((name, prog, blob, lay, ins, outs))

    # pass 1: true solo baseline - retain, call, free each program while
    # nothing else is resident; pass 2's ring digests must equal these
    if not res["failed_at"]:
        for name, prog, blob, lay, ins, outs in plans:
            try:
                handle = _retain(name, prog, blob, lay)
            except (OSError, ValueError, ChainError) as e:
                res["failed_at"] = {"name": name, "phase": "solo-retain",
                                    "error": str(e)}
                break
            try:
                _lat, digest, _out = eng.call_multi(handle, ins, outs)
            except (OSError, ChainError) as e:
                res["failed_at"] = {"name": name, "phase": "solo-call",
                                    "error": str(e)}
                try:
                    eng.free(handle)
                except (OSError, ChainError):
                    pass
                break
            try:
                eng.free(handle)
            except (OSError, ChainError):
                pass
            res["digests"][name] = [hex(digest)]

    live = []          # (name, handle, ins, outs)
    try:
        if not res["failed_at"]:
            for name, prog, blob, lay, ins, outs in plans:
                try:
                    handle = _retain(name, prog, blob, lay)
                except (OSError, ValueError, ChainError) as e:
                    res["failed_at"] = {"name": name, "phase": "retain",
                                        "error": str(e)}
                    break
                live.append((name, handle, ins, outs))
                res["retained"] += 1
                res["handles"].append(hex(handle))

            call_err = False
            for name, handle, ins, outs in live:
                for _c in range(max(1, args.calls)):
                    try:
                        t0 = time.monotonic()
                        lat, digest, _out = eng.call_multi(handle, ins, outs)
                        res["calls_ok"] += 1
                        base = res["digests"].get(name, [None])[0]
                        res["digests"].setdefault(name, []).append(
                            (lat, hex(digest), round(
                                (time.monotonic() - t0) * 1e3, 1)))
                        if base is not None and digest != int(base, 16):
                            res["solo_match"] = False
                    except (OSError, ChainError) as e:
                        res["failed_at"] = {"name": name, "phase": "call",
                                            "error": str(e)}
                        call_err = True
                        break
                if call_err:
                    break
            if res["solo_match"] is None:
                res["solo_match"] = True
    finally:
        if not args.keep:
            for _name, handle, _i, _o in live:
                try:
                    eng.free(handle)
                except (OSError, ChainError):
                    pass
        eng.close()

    if res["failed_at"]:
        return _emit(res, "%s %s failed" % (
            res["failed_at"]["name"], res["failed_at"]["phase"]), 1)
    if not res["solo_match"]:
        return _emit(res, "FAIL co-resident output differs from solo", 1)
    return _emit(res, "PASS %d/%d co-resident, %d calls"
                 % (res["retained"], res["packs"], res["calls_ok"]), 0)


if __name__ == "__main__":
    sys.exit(main())
