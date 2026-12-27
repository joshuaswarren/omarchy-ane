"""ANCP planner equivalence for interval masks and per-build ANEP decoding."""

import random
import sys
from copy import deepcopy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import ane_chain_plan as anc


def naive_pack(values):
    """Independent closed-interval implementation of the first-fit policy."""
    slots = []
    for name, v in sorted(values.items(), key=lambda item: (-item[1]["size"], item[0])):
        lo, hi = v["producer"], v["last_use"]
        for i, slot in enumerate(slots):
            if not any(max(lo, prev_lo) <= min(hi, prev_hi) for prev_lo, prev_hi in slot["busy"]):
                slot["busy"].append((lo, hi))
                slot["names"].append(name)
                break
        else:
            i = len(slots)
            slots.append({"size": v["size"], "busy": [(lo, hi)], "names": [name]})
        v["slot"] = i
    off = 0
    for slot in slots:
        size = ((slot["size"] + 16383) // 16384) * 16384
        slot.update(size=size, off=off)
        off += size
    return slots, off


def test_interval_masks_match_reference_including_input_and_emit_sentinels():
    rng = random.Random(1069)
    for _ in range(12):
        values = {"input": {"size": 32768, "producer": -1, "last_use": 0},
                  "emit": {"size": 32768, "producer": 255, "last_use": 256},
                  "edge": {"size": 32768, "producer": 254, "last_use": 255}}
        for i in range(220):
            start = rng.randrange(256)
            values[f"v{i:03d}"] = {"size": rng.choice((1, 16383, 16385, 32768)),
                                   "producer": start, "last_use": min(start + rng.randrange(15), 256)}
        ref = deepcopy(values)
        assert anc._pack_slots(values) == naive_pack(ref)
        assert values == ref
        assert values["edge"]["slot"] != values["emit"]["slot"]


def test_data_lifetime_is_collected_from_normalized_input_edges():
    spec = {"data": {"in": {}, "unused": {}}, "emit": {"result": "o"},
            "steps": [{"program": "p0", "inputs": {"5": "in"}, "outputs": {"4": "temp"}},
                      {"program": "p1", "inputs": {"5": "temp"}, "outputs": {"4": "saved"}},
                      {"program": "p2", "inputs": {"5": "in"}, "outputs": {"4": "result"}}]}
    values, _ = anc._collect_steps(spec)
    assert {k: v["last_use"] for k, v in values.items()} == {
        "in": 2, "unused": 0, "temp": 1, "saved": 1, "result": 3,
    }


def test_decode_shared_pack_once_per_build_without_sharing_iova_overrides(tmp_path, monkeypatch):
    pack = tmp_path / "pack.anep"
    fixtures = ROOT / "tests" / "fixtures"
    pack.write_bytes((fixtures / "h18-relu/pack-plain.anep").read_bytes())
    read_metadata = anc.read_anep_metadata
    calls = []

    def count(path):
        calls.append(path)
        return read_metadata(path)

    monkeypatch.setattr(anc, "read_anep_metadata", count)
    spec = {"data": {"x": {"hex": "1234"}}, "emit": {"out": "o.bin"},
            "programs": {"p0": {"file": str(pack), "bufs": "0x30000000"},
                         "p1": {"file": str(pack), "bufs": "0x31000000"}},
            "steps": [{"program": "p0", "inputs": {"5": "x"}, "outputs": {"4": "mid"}},
                      {"program": "p1", "inputs": {"5": "mid"}, "outputs": {"4": "out"}}]}
    first, first_image = anc.build_plan(spec)
    assert calls == [pack]
    assert [p["bufs"] for p in first["programs"]] == [0x30000000, 0x31000000]
    pack.write_bytes((fixtures / "h18-clip-low/pack-plain.anep").read_bytes())
    second, second_image = anc.build_plan(spec)
    assert calls == [pack, pack]
    assert [p["kern_slot"] for p in first["programs"]] == [0, 0]
    assert [p["kern_slot"] for p in second["programs"]] == [1, 1]
    assert first_image != second_image


def test_slot_bank_limit_unchanged():
    values = {str(i): {"size": 1, "producer": 0, "last_use": 1} for i in range(anc.MAX_SLOTS + 1)}
    with pytest.raises(anc.PlanError, match="live-range-packed slots exceed"):
        anc._pack_slots(values)
