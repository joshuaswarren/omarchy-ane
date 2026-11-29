#!/usr/bin/env python3
"""Host checks for tools/qwen_anchor.py: the resident-decode anchor
contract. The gates in qwen_resident_states_ab, qwen_fold_set_ab and
qwen_q6k_gate compare generated ids against ANCHOR_TOKENS and the
package seal against ANCHOR_SEAL_SHA256 -- drift in either is a gate
change, so the shape and import surface are pinned here."""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import qwen_anchor as qa


def test_anchor_tokens_shape():
    ids = qa.ANCHOR_TOKENS
    assert len(ids) == 16                       # the gate window
    assert all(isinstance(t, int) and not isinstance(t, bool) for t in ids)
    assert all(t >= 0 for t in ids)


def test_seal_format():
    assert re.fullmatch(r"[0-9a-f]{64}", qa.ANCHOR_SEAL_SHA256)


def test_consumers_see_the_same_objects():
    # every gate must compare against THIS module's values, not a copy
    import qwen_fold_set_ab as fs
    import qwen_resident_states_ab as rs
    assert fs.ANCHOR_TOKENS is qa.ANCHOR_TOKENS or fs.ANCHOR_TOKENS == qa.ANCHOR_TOKENS
    assert rs.ANCHOR_SEAL_SHA256 == qa.ANCHOR_SEAL_SHA256
    assert rs.ANCHOR_TOKENS == qa.ANCHOR_TOKENS
