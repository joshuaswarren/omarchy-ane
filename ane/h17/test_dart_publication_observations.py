#!/usr/bin/env python3
"""Self-test for ane/h17/dart_publication_observations.py.

analyze() over synthetic publication logs: a valid three-candidate
snapshot parses (capture=PARSED, relations computed), then each
refusal and each relation class. Host-run (stdlib only).
"""
import importlib.util
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "dpo", REPO / "ane/h17/dart_publication_observations.py")
dpo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dpo)

DEV = "401800000.iommu"
SHIFT = 14
BITS = SHIFT - 3
ENTRIES = 1 << BITS
CANDS = sorted(dpo.CANDIDATES)


def index_slot(dva, levels=3):
    index = 0 if levels == 4 else dva >> (SHIFT + 2 * BITS)
    slot = (dva >> (SHIFT + (levels - 2) * BITS)) & (ENTRIES - 1)
    return index, slot


def line(dva, seq=1, device=DEV, result="published", deferred=0,
         ret=0, levels=4, ttbrs=4, present=7, host=0, owned=0,
         live=0, index=None, slot=None):
    di, ds = index_slot(dva, levels)
    if index is None:
        index = di
    if slot is None:
        slot = ds
    return (f"apple-dart {device}: h17-pub seq={seq} result={result} "
            f"deferred={deferred} ret={ret} levels={levels} "
            f"ttbrs={ttbrs} dva={dva:#x} index={index} slot={slot} "
            f"present={present:#x} host={host:#x} owned={owned:#x} "
            f"live={live:#x}")


def snapshot(device=DEV, seq=1, **kw):
    return [line(dva, seq=seq, device=device, **kw)
            for dva in CANDS]


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)

    def reason(text, shift=SHIFT):
        r = dpo.analyze(text, shift)
        return r["capture"], r.get("reason"), r

    # valid capture: one device, seq 1, three candidates
    cap, why, r = reason("\n".join(snapshot()))
    check("valid", cap == "PARSED")
    check("valid why", why == "software-root-observations-only")
    check("devices_seen", r["devices_seen"] == [DEV])
    check("devices_missing", r["devices_missing"] ==
          sorted(dpo.DEVICES - {DEV}))
    check("limit", r["limit_reached"] == [])
    cands = r["snapshots"][0]["candidates"]
    check("three cands", len(cands) == 3)
    check("all-zero relation", all(
        c["relation"] == "all-words-zero" for c in cands))

    # relations
    cap, why, r = reason("\n".join(snapshot(host=5, owned=5,
                                          live=5)))
    check("equal rel", all(c["relation"] == "all-words-equal"
                           for c in r["snapshots"][0]["candidates"]))
    cap, why, r = reason("\n".join(snapshot(host=1, owned=2,
                                          live=3)))
    check("differ rel", all(c["relation"] == "words-differ"
                            for c in r["snapshots"][0]["candidates"]))
    cap, why, r = reason("\n".join(snapshot(present=5, host=0x123, live=0x456)))
    cands = r["snapshots"][0]["candidates"]
    check("unavail rel", all(c["relation"] ==
                             "table-state-unavailable"
                             for c in cands))
    # outside bounds: at levels=3 two real candidates have index>=4;
    # they must carry present=0 -> outside-software-table-bounds
    lvl3 = [line(d, levels=3, present=0) for d in CANDS]
    cap, why, r = reason("\n".join(lvl3))
    rels = {c["dva"]: c["relation"]
            for c in r["snapshots"][0]["candidates"]}
    check("outside rel", cap == "PARSED" and any(
        v == "outside-software-table-bounds" for v in rels.values()))

    # refusals
    cap, why, _ = reason("\n".join(snapshot()), shift=13)
    check("bad shift", "unsupported page-shift" in why)
    cap, why, _ = reason("apple-dart x: h17-pub nonsense")
    check("malformed", "malformed" in why)
    cap, why, _ = reason("\n".join(snapshot(device="999.iommu")))
    check("bad device", "unexpected device" in why)
    cap, why, _ = reason("\n".join(snapshot(seq=99)))
    check("bad seq", "sequence outside" in why)
    cap, why, _ = reason("\n".join(snapshot(levels=5)))
    check("bad levels", "software table geometry" in why)
    cap, why, _ = reason("\n".join(
        snapshot() + [line(0x777, seq=2)]))
    check("bad dva", "unexpected candidate" in why)
    cap, why, _ = reason("\n".join(
        [line(d, slot=0) for d in CANDS]))
    check("bad slot", "index/slot contradict" in why)
    cap, why, _ = reason("\n".join(
        [line(d, present=5, owned=0x9) for d in CANDS]))
    check("absent word", "absent table" in why)
    cap, why, _ = reason("\n".join(
        [line(d, present=3) for d in CANDS]))
    check("owned w/o live", "without a live root" in why)
    cap, why, _ = reason("\n".join(
        [line(d, ret=-1) for d in CANDS]))
    check("ret contradict", "return code" in why)
    cap, why, _ = reason("\n".join(
        [line(d, result="deferred-missing-root") for d in CANDS]))
    check("deferred flag", "deferred sync" in why)
    cap, why, _ = reason("\n".join(
        snapshot() + [line(CANDS[0])]))
    check("dup cand", "duplicate candidate" in why)
    cap, why, _ = reason("\n".join(
        [line(d) for d in CANDS] +
        [line(d, seq=2, ret=1) for d in CANDS]))
    check("ret>0", "return code" in why)
    cap, why, _ = reason("\n".join(
        [line(CANDS[0]), line(CANDS[1]),
         line(CANDS[2], ttbrs=2)]))
    check("inconsistent meta", "inconsistent snapshot" in why)
    cap, why, _ = reason("nothing here")
    check("no snaps", "no diagnostic snapshots" in why)
    cap, why, _ = reason("\n".join(
        snapshot(seq=1) + snapshot(seq=3)))
    check("missing seq", "missing initial or intermediate" in why)
    cap, why, _ = reason("\n".join(snapshot()[:2]))
    check("incomplete", "incomplete three-candidate" in why)

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
