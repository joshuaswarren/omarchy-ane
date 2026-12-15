#!/usr/bin/env python3
"""Offline check of the wavefront receipt's bit-identity claims.

Reads digests-both.json (per-program CALL digests captured on each
engine) and wf-result.json (the ane_wavefront_bench run output), then
verifies:

  1. Every program returns the identical FNV-1a output digest on eng0
     and eng1 (cross-engine bit identity).
  2. xor over the first parity.callm_n eng0 digests reproduces the
     recorded serial_dgxor, and it equals the callm burst digest
     (the bench's parity gate, recomputed).

Exit 0 when both hold; prints the first mismatch and exits 1 otherwise.
"""

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main() -> int:
    digests = json.loads((HERE / "digests-both.json").read_text())
    wf = json.loads((HERE / "wf-result.json").read_text())

    mismatches = [
        p for p, d in digests.items() if d["0"] != d["1"]
    ]
    if mismatches:
        print(
            f"FAIL: {len(mismatches)}/{len(digests)} programs differ "
            f"across engines; first: program {mismatches[0]} "
            f"eng0={digests[mismatches[0]]['0']} "
            f"eng1={digests[mismatches[0]]['1']}"
        )
        return 1
    print(f"OK: {len(digests)}/{len(digests)} programs identical on eng0 and eng1")

    parity = wf["parity"]
    serial_xor = 0
    for p in range(parity["callm_n"]):
        serial_xor ^= int(digests[str(p)]["0"], 16)
    recomputed = f"{serial_xor:016x}"

    if recomputed != parity["serial_dgxor"]:
        print(
            f"FAIL: xor of first {parity['callm_n']} serial digests "
            f"= {recomputed}, receipt records {parity['serial_dgxor']}"
        )
        return 1
    if parity["serial_dgxor"] != parity["callm_digest"]:
        print(
            f"FAIL: parity gate broken: serial_dgxor "
            f"{parity['serial_dgxor']} != callm_digest "
            f"{parity['callm_digest']}"
        )
        return 1
    print(
        f"OK: xor of first {parity['callm_n']} serial digests = "
        f"{recomputed} == callm burst digest"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
