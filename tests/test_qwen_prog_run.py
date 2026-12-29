#!/usr/bin/env python3
"""Host checks for the named-port runner contract."""

import json
import subprocess
import tempfile
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import numpy as np

from qwen_prog_run import Refuse, pack_surface, port_map_from_table, unpack_surface


def test_prog020_table_contract():
    table = json.loads((ROOT / "tests/fixtures/prog020-ports.json").read_text())
    ports = port_map_from_table(table)
    assert [ports[name]["channel"] for name in ("t0", "t2", "t7")] == [5, 6, 7]
    assert ports["t15"]["direction"] == "output"
    assert [ports[name]["bar_slot"] for name in ("t0", "t15", "t2", "t7")] == [4, 5, 6, 7]


def test_duplicate_or_missing_dma_coverage_refuses():
    table = json.loads((ROOT / "tests/fixtures/prog020-ports.json").read_text())
    slot = next(entry for entry in table["dma_coverage"] if entry["bar_slot"] == 4)
    try:
        port_map_from_table(dict(table, dma_coverage=table["dma_coverage"] + [slot]))
    except Refuse:
        pass
    else:
        raise AssertionError("duplicate slot coverage was accepted")
    try:
        port_map_from_table(dict(table, dma_coverage=[
            entry for entry in table["dma_coverage"] if entry["bar_slot"] != 4]))
    except Refuse:
        pass
    else:
        raise AssertionError("missing port slot coverage was accepted")


def test_scratch_entry_needs_coverage_and_is_never_named():
    table = json.loads((ROOT / "tests/fixtures/prog020-ports.json").read_text())
    scratch = {"name": "scratch", "direction": "scratch", "surface_bytes": 16384,
               "tile_bytes": 16384, "bar_slot": 3, "buffer_id": 64}
    covered = dict(table, ports=table["ports"] + [scratch], dma_coverage=table["dma_coverage"] + [
        {"bar_slot": 3, "buffer_id": 64, "kind": "scratch", "port": "scratch"}])
    assert "scratch" not in port_map_from_table(covered)
    try:
        port_map_from_table(dict(covered, dma_coverage=table["dma_coverage"]))
    except Refuse:
        pass
    else:
        raise AssertionError("scratch without slot-3 coverage was accepted")


def test_pack_follows_padded_descriptor_strides():
    arr = np.arange(12, dtype=np.float16).reshape(1, 2, 2, 3)
    surf = pack_surface(arr, [256, 128, 64, 2], 512)
    assert surf[64 + 32 + 2] == arr[0, 1, 1, 2]  # plane 1, row 1, element 2
    assert np.count_nonzero(surf) == np.count_nonzero(arr)
    assert np.array_equal(unpack_surface(surf.tobytes(), arr.shape, [256, 128, 64, 2]), arr)
    for strides, size in (([256, 128, 4, 2], 512), ([256, 128, 64, 2], 128)):
        try:
            pack_surface(arr, strides, size)
        except Refuse:
            pass
        else:
            raise AssertionError(f"overlapping or oversized strides {strides} in {size} B accepted")


@pytest.mark.skipif(not (ROOT / "tools/ane-run").exists(),
                    reason="needs tools/ane-run built")
def test_ane_run_refuses_surface_larger_than_tile():
    """The port table sizes the io BOs; a surface that does not fit would
    let the task DMA run past its BO. Needs tools/ane-run built."""
    table = json.loads((ROOT / "tests/fixtures/prog020-ports.json").read_text())
    with tempfile.TemporaryDirectory() as tmp:
        for surface, refused in ((4096, False), (16386, True)):
            table["ports"][0]["surface_bytes"] = surface
            path = Path(tmp) / "ports.json"
            path.write_text(json.dumps(table))
            run = subprocess.run([str(ROOT / "tools/ane-run"), "--anec", "/nonexistent.anec",
                                  "--ports", str(path), "--dry-run"],
                                 capture_output=True, text=True)
            assert run.returncode == 1
            assert ("larger than tile_bytes" in run.stderr) == refused, run.stderr
            assert ("failed to open /nonexistent.anec" in run.stderr) == (not refused), run.stderr


if __name__ == "__main__":
    test_prog020_table_contract()
    test_duplicate_or_missing_dma_coverage_refuses()
    test_ane_run_refuses_surface_larger_than_tile()
    test_scratch_entry_needs_coverage_and_is_never_named()
    test_pack_follows_padded_descriptor_strides()
    print("named-port runner checks passed")


def _session():
    """A ResidentSession shell for payload tests: no subprocess is spawned."""
    import qwen_prog_run as qpr
    s = qpr.ResidentSession.__new__(qpr.ResidentSession)
    s._plans = {}
    return s


def _in_ports():
    # strides satisfy check_strides: s3 == 2, s2 >= 2w, s1 >= s2*h, s0 >= s1*c,
    # all even, and (n-1)s0 + (c-1)s1 + (h-1)s2 + 2w <= tile_bytes.
    return [
        ("t0", {"direction": "input", "shape": [1, 2, 3, 4],
                "strides": [96, 48, 16, 2], "tile_bytes": 1024}),
        ("t1", {"direction": "input", "shape": [1, 1, 2, 8],
                "strides": [64, 64, 32, 2], "tile_bytes": 256}),
    ]


def _arrays():
    rng = np.random.default_rng(0)
    return {"t0": rng.uniform(-1, 1, 24).astype(np.float16).reshape(1, 2, 3, 4),
            "t1": rng.uniform(-1, 1, 16).astype(np.float16).reshape(1, 1, 2, 8)}


def _join_payload(ins, arrays):
    """The pre-plan payload path, verbatim."""
    import qwen_prog_run as qpr
    return b"".join(
        qpr.pack_surface(arrays[n].reshape(p["shape"]), p["strides"],
                         p["tile_bytes"]).tobytes() for n, p in ins)


def test_call_payload_is_byte_identical_to_the_per_port_join():
    import qwen_prog_run as qpr
    if qpr._fast_pack() is None:
        pytest.skip("surface_pack .so unavailable")
    s, ins = _session(), _in_ports()
    payload = s._payload("prog", ins, _arrays())
    want = _join_payload(ins, _arrays())
    assert bytes(payload) == want
    assert isinstance(payload, bytearray) and len(payload) == 1024 + 256


def test_call_payload_reuses_the_buffer_and_keeps_pads_zero():
    import qwen_prog_run as qpr
    if qpr._fast_pack() is None:
        pytest.skip("surface_pack .so unavailable")
    s, ins = _session(), _in_ports()
    first = s._payload("prog", ins, _arrays())
    second = s._payload("prog", ins, _arrays())
    assert first is second  # one persistent buffer, no per-call alloc
    rng = np.random.default_rng(9)
    arrays2 = {"t0": rng.uniform(-1, 1, 24).astype(np.float16).reshape(1, 2, 3, 4),
               "t1": rng.uniform(-1, 1, 16).astype(np.float16).reshape(1, 1, 2, 8)}
    assert bytes(s._payload("prog", ins, arrays2)) == _join_payload(ins, arrays2)


def test_call_plan_rebuilds_when_strides_change_under_the_same_name_and_size():
    import qwen_prog_run as qpr
    if qpr._fast_pack() is None:
        pytest.skip("surface_pack .so unavailable")
    s, ins = _session(), _in_ports()
    s._payload("prog", ins, _arrays())
    # Same names, same tile sizes, same shapes, different valid strides: a
    # reload with a transposed layout. The plan baked the old strides, so a
    # cache key without them would reuse it and pack into the wrong lanes.
    moved = [
        ("t0", dict(ins[0][1], strides=[192, 64, 16, 2])),
        ("t1", dict(ins[1][1], strides=[64, 32, 32, 2])),
    ]
    payload = s._payload("prog", moved, _arrays())
    assert bytes(payload) == _join_payload(moved, _arrays())


def test_call_plan_rebuilds_when_the_input_set_changes():
    import qwen_prog_run as qpr
    if qpr._fast_pack() is None:
        pytest.skip("surface_pack .so unavailable")
    s, ins = _session(), _in_ports()
    s._payload("prog", ins, _arrays())
    small = ins[:1]
    payload = s._payload("prog", small, _arrays())
    assert bytes(payload) == _join_payload(small, _arrays())
    assert len(payload) == 1024
