#!/usr/bin/env python3
"""H18G Pal=1 / Pal=2 palettized LUT lowering: bit-exactness and guards (WB #355)."""
import struct
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import ane_pal_lut as pal  # noqa: E402


def _palette_weights(table):
    return [table[i % len(table)] for i in range(64)]


class TestTableKinds:
    def test_pal_kinds_hold_four_or_sixteen_entries(self):
        assert pal.table_entries(1) == 16
        assert pal.table_entries(2) == 4

    def test_unknown_pal_codes_refuse_by_name(self):
        for bad in (0, 3, -1, "1", None):
            with pytest.raises(ValueError, match="pal must be 1"):
                pal.table_entries(bad)


class TestEncodeDecodeBitExactness:
    def test_pal1_sixteen_value_weights_round_trip_bit_exact(self):
        # 16 distinct fp16 values, including the edge patterns.
        table = [0.0, 1.0, -1.0, 0.5, -0.25, 65504.0, 2.0 ** -14, 1.5,
                 -2.5, 3.0, -4.0, 0.0625, 7.0, -8.0, 11.0, -13.0]
        weights = _palette_weights(table)
        lut, codes = pal.build_palette(weights, pal.PAL_1)
        assert len(lut) == 16
        packed = pal.pack_indices(codes, pal.PAL_1)
        assert len(packed) == 32  # 64 nibbles = 32 bytes
        unpacked = pal.unpack_indices(packed, 64, pal.PAL_1)
        decoded = pal.decode(lut, unpacked, pal.PAL_1)
        assert decoded == [struct.unpack("<e", struct.pack("<e", w))[0] for w in weights]

    def test_pal2_four_value_weights_round_trip_bit_exact(self):
        table = [0.0, 1.0, -0.5, 2.0]
        weights = _palette_weights(table)
        lut, codes = pal.build_palette(weights, pal.PAL_2)
        assert len(lut) == 4
        packed = pal.pack_indices(codes, pal.PAL_2)
        assert len(packed) == 16  # 64 two-bit fields = 16 bytes
        decoded = pal.decode(lut, pal.unpack_indices(packed, 64, pal.PAL_2), pal.PAL_2)
        assert decoded == [struct.unpack("<e", struct.pack("<e", w))[0] for w in weights]

    def test_first_index_sits_in_the_low_bits(self):
        packed = pal.pack_indices([3, 2, 1, 0], pal.PAL_2)
        assert packed[0] == 0b00_01_10_11  # 3 in bits 0-1, then 2, 1, 0

    def test_odd_counts_pack_without_trailing_garbage(self):
        for count in (1, 3, 5, 7, 9, 17, 63):
            codes = [i % 16 for i in range(count)]
            packed = pal.pack_indices(codes, pal.PAL_1)
            assert pal.unpack_indices(packed, count, pal.PAL_1) == codes
            tail = packed[(count // 2) + 1:]
            assert set(tail) <= {0}  # nothing written past the last nibble

    def test_fp16_rounding_is_visible_not_silent(self):
        # A value only representable after fp16 rounding lowers to its fp16
        # pattern; the palette entry IS the fp16 value, so decode matches it.
        lut, codes = pal.build_palette([0.1, 0.2, 0.1, 0.2], pal.PAL_2)
        assert pal.decode(lut, codes, pal.PAL_2) == [lut[0], lut[1], lut[0], lut[1]]
        assert all(struct.unpack("<e", struct.pack("<e", v))[0] == v for v in lut)


class TestInvalidPaletteGuards:
    def test_pal1_refuses_a_seventeenth_distinct_value(self):
        weights = [float(i) for i in range(17)]
        with pytest.raises(ValueError, match="more distinct values than the Pal=1 table"):
            pal.build_palette(weights, pal.PAL_1)

    def test_pal2_refuses_a_fifth_distinct_value(self):
        weights = [float(i) for i in range(5)]
        with pytest.raises(ValueError, match="more distinct values than the Pal=2 table"):
            pal.build_palette(weights, pal.PAL_2)

    def test_non_finite_weights_refuse(self):
        for bad in (float("nan"), float("inf"), float("-inf")):
            with pytest.raises(ValueError, match="not finite"):
                pal.build_palette([1.0, bad], pal.PAL_2)

    def test_empty_weights_refuse(self):
        with pytest.raises(ValueError, match="no weights"):
            pal.build_palette([], pal.PAL_1)

    def test_out_of_range_codes_refuse_by_name(self):
        for bad in (16, -1, 1.0, True):
            with pytest.raises(ValueError, match="outside the Pal"):
                pal.pack_indices([bad], pal.PAL_1)
        with pytest.raises(ValueError, match="outside the Pal"):
            pal.pack_indices([4], pal.PAL_2)  # 4 is fine for Pal=1, over for Pal=2

    def test_short_packed_buffer_refuses(self):
        with pytest.raises(ValueError, match="packed index buffer"):
            pal.unpack_indices(b"\x00", 64, pal.PAL_1)

    def test_decode_refuses_an_oversized_table(self):
        with pytest.raises(ValueError, match="table holds 17 entries"):
            pal.decode([0.0] * 17, [0], pal.PAL_1)


class TestDescriptor:
    def test_descriptor_round_trips_through_the_wire_form(self):
        table = [0.0, 1.0, -1.0, 2.0]
        weights = _palette_weights(table)
        desc = pal.pal_descriptor(weights, pal.PAL_2, kdim=8, ndim=8)
        wire = pal.descriptor_bytes(desc)
        parsed, decoded = pal.parse_descriptor(wire)
        assert parsed.pal == 2 and parsed.kdim == 8 and parsed.ndim == 8
        assert parsed.table == desc.table
        assert decoded == [struct.unpack("<e", struct.pack("<e", w))[0] for w in weights]

    def test_kern_span_is_surface_aligned(self):
        desc = pal.pal_descriptor([0.0, 1.0] * 8, pal.PAL_2, kdim=4, ndim=4)
        assert desc.kern_span >= pal.SURFACE_BYTES
        assert desc.kern_span % pal.SURFACE_BYTES == 0

    def test_descriptor_id_is_content_stable_and_weight_sensitive(self):
        a = pal.pal_descriptor([0.0, 1.0] * 8, pal.PAL_2, kdim=4, ndim=4)
        b = pal.pal_descriptor([0.0, 1.0] * 8, pal.PAL_2, kdim=4, ndim=4)
        c = pal.pal_descriptor([0.0, 2.0] * 8, pal.PAL_2, kdim=4, ndim=4)
        assert a.descriptor_id == b.descriptor_id
        assert a.descriptor_id != c.descriptor_id

    def test_geometry_mismatch_refuses_by_name(self):
        with pytest.raises(ValueError, match="does not fill"):
            pal.pal_descriptor([0.0, 1.0, 2.0], pal.PAL_2, kdim=2, ndim=2)

    def test_bad_geometry_refuses(self):
        with pytest.raises(ValueError, match="must be positive"):
            pal.pal_descriptor([0.0], pal.PAL_2, kdim=0, ndim=1)

    def test_truncated_descriptor_refuses(self):
        with pytest.raises(ValueError, match="descriptor too small"):
            pal.parse_descriptor(b"\x00" * 8)

    def test_magic_pal_mismatch_refuses(self):
        desc = pal.pal_descriptor([0.0, 1.0, 0.0, 1.0], pal.PAL_2, kdim=2, ndim=2)
        wire = bytearray(pal.descriptor_bytes(desc))
        wire[4] = 1  # claim Pal=1 against a Pal=2 body
        with pytest.raises(ValueError, match="does not match pal"):
            pal.parse_descriptor(bytes(wire))

    def test_table_count_and_bytes_must_agree(self):
        desc = pal.pal_descriptor([0.0, 1.0] * 8, pal.PAL_2, kdim=4, ndim=4)
        wire = bytearray(pal.descriptor_bytes(desc))
        wire[8] = 1  # claim one table entry against a table_bytes of 4
        with pytest.raises(ValueError, match="table_bytes"):
            pal.parse_descriptor(bytes(wire))

    def test_an_index_past_the_table_refuses_not_crashes(self):
        table = struct.pack("<e", 1.0)
        packed = pal.pack_indices([1] + [0] * 15, pal.PAL_1)  # first weight names entry 1
        header = struct.pack(pal.DESC_HEADER, pal._DESCRIPTOR_MAGIC | (1 << 28),
                             pal.PAL_1, 1, 4, 2, len(packed), 4, 4)
        with pytest.raises(ValueError, match="outside the 1-entry table"):
            pal.parse_descriptor(header + table + packed)

    def test_parse_refuses_bad_geometry(self):
        desc = pal.pal_descriptor([0.0, 1.0] * 8, pal.PAL_2, kdim=4, ndim=4)
        wire = bytearray(pal.descriptor_bytes(desc))
        wire[24] = 0  # kdim 0 can never be emitted by pal_descriptor
        with pytest.raises(ValueError, match="geometry"):
            pal.parse_descriptor(bytes(wire))

    def test_a_table_overrunning_the_buffer_refuses(self):
        table = struct.pack("<e", 1.0)
        header = struct.pack(pal.DESC_HEADER, pal._DESCRIPTOR_MAGIC | (1 << 28),
                             pal.PAL_1, 1, 4, 2, 0, 4, 4)
        with pytest.raises(ValueError, match="overruns"):
            pal.parse_descriptor(header + table[:1])  # one half where two are declared

    def test_decode_refuses_an_index_past_the_table(self):
        with pytest.raises(ValueError, match="outside the 2-entry table"):
            pal.decode([0.0, 1.0], [2], pal.PAL_1)


@pytest.mark.parametrize("kind", [pal.PAL_1, pal.PAL_2])
def test_fp16_plane_preserves_wire_on_strided_input_and_partial_byte(kind):
    # Both encodings have a partial last byte. The earliest zero is
    # negative, so the vector path must match the scalar zero representative.
    flat = np.resize(np.array([1.0, -0.0, -3.0, 0.0, 9.0], dtype="<f2"), 15)
    backing = np.zeros((3, 10), dtype="<f2")
    weights = backing[:, ::2]
    weights[...] = flat.reshape(3, 5)
    scalar = pal.pal_descriptor(flat.tolist(), kind, 3, 5)
    vector = pal.pal_descriptor(weights, kind, 3, 5)
    assert pal.descriptor_bytes(vector) == pal.descriptor_bytes(scalar)
    assert vector.descriptor_id == scalar.descriptor_id
    assert vector.kern_span == scalar.kern_span
    assert struct.pack("<e", vector.table[1]) == b"\x00\x80"
    assert len(vector.packed) == (15 * (4 if kind == pal.PAL_1 else 2) + 7) // 8


@pytest.mark.parametrize("kind", [pal.PAL_1, pal.PAL_2])
def test_fp16_plane_fills_lut_with_late_entries(kind):
    n = pal.table_entries(kind)
    weights = np.full((2, 65536), 0.25, dtype="<f2")
    weights[0, 1] = -1
    weights[1, :n - 2] = np.arange(1, n - 1)
    scalar = pal.pal_descriptor(weights.ravel().tolist(), kind, *weights.shape)
    vector = pal.pal_descriptor(weights, kind, *weights.shape)
    assert len(vector.table) == n
    assert pal.descriptor_bytes(vector) == pal.descriptor_bytes(scalar)
    assert vector.descriptor_id == scalar.descriptor_id


def test_build_palette_refuses_unrepresentable_weights():
    # A finite float beyond fp16's range crashed _fp16 with the raw
    # struct OverflowError before the non-finite check could refuse it;
    # a non-numeric weight crashed with struct.error. Both must refuse
    # like the module's other malformed weights.
    for bad in (1e20, -1e20, "abc", None):
        with pytest.raises(ValueError):
            pal.build_palette([1.0, bad], pal.PAL_1)


@pytest.mark.parametrize("kind", [pal.PAL_1, pal.PAL_2])
def test_fp16_plane_late_nonfinite_and_late_overflow_refuse(kind):
    n = pal.table_entries(kind)
    base = np.full((1, 8192), 1.0, dtype="<f2")
    for bad in (np.float16("nan"), np.float16("inf"), np.float16("-inf")):
        w = base.copy()
        w[0, 5000] = bad
        with pytest.raises(ValueError, match="non-finite"):
            pal.pal_descriptor(w, kind, 1, 8192)

    w = base.copy()
    w[0, 5000:5000 + n] = np.arange(2, 2 + n, dtype="<f2")
    with pytest.raises(ValueError, match="more distinct values"):
        pal.pal_descriptor(w, kind, 1, 8192)


@pytest.mark.parametrize("kind", [pal.PAL_1, pal.PAL_2])
def test_fp16_plane_signed_zero_across_prefix_boundary(kind):
    # Case 1: +0.0 in prefix, -0.0 past prefix -> table preserves +0.0
    w1 = np.full((1, 8192), 1.0, dtype="<f2")
    w1[0, 10] = np.float16(0.0)
    w1[0, 6000] = np.float16(-0.0)
    d1 = pal.pal_descriptor(w1, kind, 1, 8192)
    s1 = pal.pal_descriptor(w1.ravel().tolist(), kind, 1, 8192)
    assert pal.descriptor_bytes(d1) == pal.descriptor_bytes(s1)
    assert struct.pack("<e", d1.table[1]) == b"\x00\x00"

    # Case 2: neither zero in prefix, -0.0 before +0.0 past prefix -> table preserves -0.0
    w2 = np.full((1, 8192), 1.0, dtype="<f2")
    w2[0, 5500] = np.float16(-0.0)
    w2[0, 6500] = np.float16(0.0)
    d2 = pal.pal_descriptor(w2, kind, 1, 8192)
    s2 = pal.pal_descriptor(w2.ravel().tolist(), kind, 1, 8192)
    assert pal.descriptor_bytes(d2) == pal.descriptor_bytes(s2)
    assert struct.pack("<e", d2.table[1]) == b"\x00\x80"
    parsed, decoded = pal.parse_descriptor(pal.descriptor_bytes(d2))
    assert struct.pack("<e", parsed.table[1]) == b"\x00\x80"
    assert struct.pack("<e", decoded[5500]) == b"\x00\x80"
    assert struct.pack("<e", decoded[6500]) == b"\x00\x80"


def test_swar_pack_and_lut_unpack_exhaustive_all_byte_patterns():
    # Pal=1: all 16^2 = 256 pairs of 4-bit nibbles.
    p1_codes = np.array([c for hi in range(16) for lo in range(16) for c in (lo, hi)], dtype=np.uint8)
    packed1 = pal.pack_indices(p1_codes, pal.PAL_1)
    assert packed1 == bytes(range(256))
    assert pal.unpack_indices(packed1, len(p1_codes), pal.PAL_1) == p1_codes.tolist()

    # Pal=2: all 4^4 = 256 quads of 2-bit codes.
    p2_codes = np.array(
        [c for b in range(256) for c in (b & 3, (b >> 2) & 3, (b >> 4) & 3, (b >> 6) & 3)],
        dtype=np.uint8,
    )
    packed2 = pal.pack_indices(p2_codes, pal.PAL_2)
    assert packed2 == bytes(range(256))
    assert pal.unpack_indices(packed2, len(p2_codes), pal.PAL_2) == p2_codes.tolist()


def test_ndarray_pack_and_decode_guards():
    codes = np.array([0, 1, 2, 3, 2], dtype=np.int32)
    packed = pal.pack_indices(codes, pal.PAL_2)
    assert packed == pal.pack_indices(codes.tolist(), pal.PAL_2)
    assert pal.decode([0.5, -1.0, 2.0, 4.0], codes, pal.PAL_2) == [0.5, -1.0, 2.0, 4.0, 2.0]
    with pytest.raises(ValueError, match="outside the Pal"):
        pal.pack_indices(np.array([0, 4], dtype=np.int32), pal.PAL_2)
    with pytest.raises(ValueError, match="outside the Pal"):
        pal.pack_indices(np.array([True], dtype=bool), pal.PAL_1)
    with pytest.raises(ValueError, match="outside the 2-entry table"):
        pal.decode([0.0, 1.0], np.array([0, 2], dtype=np.uint8), pal.PAL_1)
