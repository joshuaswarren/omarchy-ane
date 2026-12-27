"""kv_handoff_descriptor: unified-memory ANE-prefill -> GPU-decode KV handoff contract (Workbook #5 / Track 2)."""
import errno
import os
import sys
from dataclasses import replace

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import kv_handoff_descriptor as kh


def region(layer=0, role="K", offset=0, tokens=128, head_dim=64, surface_bytes=1 << 20,
           dtype="fp16", layout=None, surface_dir=1, surface_idx=0, seal=""):
    return kh.KvRegion(
        layer=layer, role=role, surface_dir=surface_dir, surface_idx=surface_idx,
        surface_bytes=surface_bytes, offset=offset, tokens=tokens, head_dim=head_dim,
        dtype=dtype,
        layout=layout or kh.KvLayout(kind="dense"),
        seal=seal,
    )


# --- region invariants ----------------------------------------------------------

def test_extent_math_dense_and_strided():
    r = region(tokens=128, head_dim=64, dtype="fp16")
    assert r.extent_bytes() == 128 * 64 * 2
    st = kh.KvLayout(kind="strided", row_bytes=128 * 2, rows=32)
    r2 = region(tokens=32, head_dim=64, layout=st)
    assert r2.extent_bytes() == 32 * (128 * 2)


def test_offset_alignment_is_the_surface_rule():
    try:
        region(offset=16)
    except kh.HandoffError as e:
        assert "not 32-byte aligned" in str(e)
    else:
        raise AssertionError("a 16-byte offset must refuse on the 32-byte DMA boundary")
    region(offset=32)  # legal


def test_extent_overrun_refuses_by_name():
    try:
        region(tokens=8192, head_dim=64, surface_bytes=(1 << 20) - 64)
        # 8192*64*2 = 1048576 extent > 1048512 surface
    except kh.HandoffError as e:
        assert "overruns" in str(e) and "1048576" in str(e)
    else:
        raise AssertionError("an overrunning extent must refuse")
    region(tokens=8192, head_dim=64, surface_bytes=1 << 20)  # exactly fits


def test_field_refusals_name_the_field():
    bads = [
        {"role": "Q"}, {"surface_dir": 2}, {"surface_bytes": 0}, {"offset": -32},
        {"tokens": 0}, {"dtype": "int8"}, {"layer": -1},
    ]
    for kw in bads:
        try:
            region(**kw)
        except kh.HandoffError:
            pass
        else:
            raise AssertionError(f"{kw} must refuse")


def test_layout_invariants():
    try:
        kh.KvLayout(kind="dense", row_bytes=64)
    except kh.HandoffError:
        pass
    else:
        raise AssertionError("dense layout with row fields must refuse")
    try:
        kh.KvLayout(kind="strided", row_bytes=0, rows=4)
    except kh.HandoffError:
        pass
    else:
        raise AssertionError("strided layout needs a positive pitch")


# --- descriptor cross-region rules ----------------------------------------------

def test_descriptor_overlap_refuses_by_name():
    a = region(layer=0, role="K", offset=32, tokens=8, head_dim=64)   # 1024 bytes
    b = region(layer=1, role="K", offset=512, tokens=8, head_dim=64)  # overlaps: 32+1024 > 512
    try:
        kh.KvHandoffDescriptor(model_id="q4", n_layers=2, head_dim=64, dtype="fp16", tokens=8,
                               regions=(a, b))
    except kh.HandoffError as e:
        assert "overlaps" in str(e) and "layer 1" in str(e)
    else:
        raise AssertionError("overlapping regions must refuse")


def test_descriptor_pairing_rule():
    # Both regions match the header and do not overlap, so pairing is the
    # only check that can reject this descriptor.
    try:
        kh.KvHandoffDescriptor(model_id="q4", n_layers=2, head_dim=64, dtype="fp16", tokens=8,
                               regions=(region(layer=0, role="K", tokens=8),
                                        region(layer=1, role="K", tokens=8, offset=1024)))
    except kh.HandoffError as e:
        assert "both K and V" in str(e)
    else:
        raise AssertionError("a layer with K only must refuse")


def test_header_disagreements_refuse():
    base = dict(model_id="q4", n_layers=2, head_dim=64, dtype="fp16", tokens=128)
    try:
        kh.KvHandoffDescriptor(**base, regions=(region(layer=0, role="K", tokens=64), region(layer=0, role="V")))
    except kh.HandoffError as e:
        assert "token span" in str(e)
    else:
        raise AssertionError("token span disagreement must refuse")
    try:
        kh.KvHandoffDescriptor(**base, regions=(region(layer=0, role="K", dtype="fp32"),
                                               region(layer=0, role="V", dtype="fp32")))
    except kh.HandoffError as e:
        assert "dtype" in str(e)
    else:
        raise AssertionError("dtype disagreement must refuse")
    try:
        kh.KvHandoffDescriptor(**base, regions=(region(layer=5, role="K"),
                                               region(layer=5, role="V")))
    except kh.HandoffError as e:
        assert "outside" in str(e)
    else:
        raise AssertionError("out-of-range layer must refuse")


def test_happy_descriptor_and_zero_copy_claim():
    rs = []
    off = 0
    for layer in range(2):
        for role in ("K", "V"):
            rs.append(region(layer=layer, role=role, offset=off, tokens=8, head_dim=64))
            off += 1024  # each block exactly 1 KiB, 32-byte aligned, no overlap
    d = kh.KvHandoffDescriptor(model_id="q4", n_layers=2, head_dim=64, dtype="fp16",
                               tokens=8, regions=tuple(rs))
    assert len(d.regions) == 4


def test_partial_layer_coverage_refuses():
    # n_layers=2 but only layer 0 recorded: a consumer would bind 1 layer of nothing.
    try:
        kh.KvHandoffDescriptor(model_id="q4", n_layers=2, head_dim=64, dtype="fp16", tokens=8,
                               regions=(region(layer=0, role="K", tokens=8),
                                        region(layer=0, role="V", tokens=8, offset=1024)))
    except kh.HandoffError as e:
        assert "cover" in str(e) and "missing" in str(e)
    else:
        raise AssertionError("partial layer coverage must refuse")


def test_duplicate_layer_role_records_refuse():
    # The builder refuses a double record; a hand-built descriptor must too, even
    # when the duplicate sits on a disjoint offset (or a different surface).
    try:
        kh.KvHandoffDescriptor(model_id="q4", n_layers=1, head_dim=64, dtype="fp16", tokens=8,
                               regions=(region(layer=0, role="K", tokens=8),
                                        region(layer=0, role="K", tokens=8, offset=2048),
                                        region(layer=0, role="V", tokens=8, offset=4096)))
    except kh.HandoffError as e:
        assert "more than once" in str(e)
    else:
        raise AssertionError("a duplicate (layer, role) must refuse")


def test_strided_pitch_narrower_than_a_row_refuses():
    st = kh.KvLayout(kind="strided", row_bytes=32, rows=32)
    try:
        region(layer=0, role="K", tokens=32, head_dim=64, layout=st)
    except kh.HandoffError as e:
        assert "pitch" in str(e)
    else:
        raise AssertionError("a pitch narrower than a content row must refuse")


# --- builder and json round trip ------------------------------------------------

def test_builder_freeze_and_double_record_refuse():
    b = kh.KvHandoffBuilder(model_id="q4", n_layers=1, head_dim=64, dtype="fp16", tokens=8)
    k = region(role="K", tokens=8)
    v = region(role="V", tokens=8, offset=1024)
    b.record(k).record(v)
    d = b.freeze()
    assert len(d.regions) == 2
    d2 = b.freeze()
    assert d2 is d
    try:
        b.record(k)
    except kh.HandoffError as e:
        assert "frozen" in str(e)
    else:
        raise AssertionError("a frozen builder must refuse more records")
    try:
        kh.KvHandoffBuilder(model_id="q4", n_layers=1, head_dim=64, dtype="fp16", tokens=8).record(
            k).record(k).freeze()
    except kh.HandoffError as e:
        assert "twice" in str(e)
    else:
        raise AssertionError("recording a role twice must refuse")


def test_json_round_trip_preserves_strided_layout():
    b = kh.KvHandoffBuilder(model_id="q4", n_layers=1, head_dim=64, dtype="fp16", tokens=32)
    st = kh.KvLayout(kind="strided", row_bytes=128, rows=32)
    b.record(region(layer=0, role="K", tokens=32, layout=st, seal="deadbeefdeadbeef"))
    b.record(region(layer=0, role="V", tokens=32, offset=4096, seal="0000000000000000"))
    d = b.freeze()
    d2 = kh.KvHandoffDescriptor.from_json(d.to_json())
    assert d2.model_id == d.model_id and len(d2.regions) == 2
    k = d2.regions[0]
    assert k.layout.kind == "strided" and k.layout.row_bytes == 128 and k.layout.rows == 32
    assert k.seal == "deadbeefdeadbeef" and d2.regions[1].offset == 4096
    try:
        kh.KvHandoffDescriptor.from_json("{not json")
    except kh.HandoffError as e:
        assert "not valid JSON" in str(e)
    else:
        raise AssertionError("broken JSON must refuse")


def test_from_json_wraps_missing_and_mistyped_fields():
    base = '{"model_id":"q4","n_layers":1,"head_dim":64,"dtype":"fp16","tokens":8,"regions":[%s]}'
    full = ('{"layer":0,"role":"K","surface_dir":1,"surface_idx":0,"surface_bytes":1048576,'
            '"offset":0,"tokens":8,"head_dim":64,"dtype":"fp16","layout":{"kind":"dense"},'
            '"seal":""}')
    missing = full.replace('"tokens":8,', '')
    try:
        kh.KvHandoffDescriptor.from_json(base % (full + "," + missing))
    except kh.HandoffError as e:
        assert "missing" in str(e) or "shape" in str(e)
    else:
        raise AssertionError("a region missing a field must refuse as HandoffError")
    for bad in ('[]', '"x"'):
        try:
            kh.KvHandoffDescriptor.from_json(bad)
        except kh.HandoffError as e:
            assert "shape" in str(e) or "missing" in str(e)
        else:
            raise AssertionError("a non-object top level must refuse as HandoffError")



# --- seal helper ----------------------------------------------------------------

def test_seal_is_stable_and_windowed():
    data = bytes(range(256)) * 4
    s1 = kh.seal_extent(data, 0, 1024)
    assert s1 == kh.seal_extent(data, 0, 1024) and len(s1) == 16
    assert kh.seal_extent(data, 1, 1023) != s1  # a shifted window seals differently
    try:
        kh.seal_extent(data, 0, 99999)
    except kh.HandoffError as e:
        assert "outside" in str(e)
    else:
        raise AssertionError("an out-of-window seal must refuse")


def test_seal_is_published_fnv1a64():
    # The documented fnv-1a 64 vector: seal_extent(b"a") == af63dc4c8601ec8c.
    assert kh.seal_extent(b"a", 0, 1) == "af63dc4c8601ec8c"


def test_shared_mixed_width_kv_keeps_absolute_positions():
    # 1,024 prompt tokens; sliding owner retained only the last 512.
    sliding = tuple(replace(region(role=role, offset=off, tokens=512, head_dim=256),
                            token_start=512) for role, off in (("K", 0), ("V", 1 << 18)))
    full = tuple(region(layer=1, role=role, tokens=1024, head_dim=512, surface_idx=idx)
                 for role, idx in (("K", 1), ("V", 2)))
    descriptor = kh.KvHandoffDescriptor("gemma", 4, None, "fp16", 1024, sliding + full, (0, 1, 0, 1))
    assert kh.KvHandoffDescriptor.from_json(descriptor.to_json()) == descriptor
    with pytest.raises(kh.HandoffError, match="same token span"):
        bad = replace(sliding[1], tokens=511, token_start=513)
        replace(descriptor, regions=(sliding[0], bad, *full))
    with pytest.raises(kh.HandoffError, match="physical KV owner"):
        replace(descriptor, layer_sources=(0, 0, 1, 1))


def test_partial_export_failure_releases_owned_fds(tmp_path):
    backing = tmp_path / "buffer"
    with backing.open("wb") as stream:
        stream.truncate(1 << 20)
    descriptor = kh.KvHandoffDescriptor("gemma", 1, 64, "fp16", 8, (
        region(tokens=8), region(role="V", tokens=8, surface_idx=1),
    ))
    fd = os.open(backing, os.O_RDONLY)

    def export(_direction, index):
        return fd if index == 0 else -errno.EOPNOTSUPP

    with pytest.raises(OSError, match=r"surface \(1, 1\)"), kh.export_kv_surfaces(descriptor, export):
        pytest.fail("incomplete handle set reached the importer")
    with pytest.raises(OSError):
        os.fstat(fd)

