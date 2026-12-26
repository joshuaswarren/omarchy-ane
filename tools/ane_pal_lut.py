#!/usr/bin/env python3
"""H18G Pal=1 / Pal=2 palettized LUT weight lowering and descriptor support.

A looped reasoning model (the Inkling-2-Mini shape: the same recurrent block
runs again and again) keeps its block weights hot in ANE SRAM across loop
passes. Palettizing those weights is what makes a <5 GB looped model fit at
all: the kernel reads a 4-entry (Pal=2) or 16-entry (Pal=1) fp16 lookup table
instead of the full fp16 weight plane, and each weight becomes a 2-bit or
4-bit index into that table.

This tool lowers fp16 weights to that form and emits the descriptor record
the H18G slot model carries in its kern region. The descriptor is plain
host-side data (nothing is run and no device is opened); its layout follows
plugins/H18G/H18GProgram.h from mil-hwx-compiler - the surface-aligned kern
span of a slot, section ids {1,2,3,4,5,7} for the program shape, and the
16-slot resident table.

Palette kinds (the naming the WB #355 transfer uses):

    Pal=1  4-bit indices, 16-entry table   (one nibble per weight)
    Pal=2  2-bit indices,  4-entry table   (four weights per byte)

Pal=0 and Pal=3 are not kinds of this lowering and are refused by name.

Everything is bit-exact by construction: the palette entries ARE fp16 values
(read back through struct's half-precision round trip), so decode produces
the same fp16 patterns the weights carried. Weights that are not already on
a small palette refuse to lower rather than silently approximating - this
lowering is for models quantized to a palette upstream, not a quantizer.
"""
import hashlib
import struct
from dataclasses import dataclass

PAL_1 = 1  # 4-bit indices, 16-entry table
PAL_2 = 2  # 2-bit indices, 4-entry table

_TABLE_BITS = {PAL_1: 4, PAL_2: 2}
_TABLE_ENTRIES = {PAL_1: 16, PAL_2: 4}

# H18G slot geometry (plugins/H18G/H18GProgram.h): 16 resident slots, the
# kern region of a slot is padded to the surface size.
SLOT_COUNT = 16
SECTION_IDS = (1, 2, 3, 4, 5, 7)
SURFACE_BYTES = 0x4000

_DESCRIPTOR_MAGIC = 0x50414C31  # "PAL1" in the high half; the low half carries pal

DESC_HEADER = "<IIIIIIII"  # magic, pal, entries, index_bits, table_bytes,
# packed_bytes, kdim, ndim


def _fp16(value: float) -> float:
    """Round a python float through the engine's fp16 storage pattern."""
    return struct.unpack("<e", struct.pack("<e", value))[0]


def table_entries(pal: int) -> int:
    if pal not in _TABLE_ENTRIES:
        raise ValueError(
            f"pal must be 1 (4-bit indices, 16-entry table) or 2 (2-bit indices, 4-entry table), got {pal!r}")
    return _TABLE_ENTRIES[pal]


def build_palette(weights, pal: int):
    """Distinct fp16 values of the weight vector, in first-seen order.

    The weights must already sit on the palette the model was quantized to:
    lowering refuses rather than approximating when more distinct values
    arrive than the table can name.
    """
    entries = table_entries(pal)
    if not weights:
        raise ValueError("no weights to lower")
    table = []
    seen = {}
    for w in weights:
        try:
            v = _fp16(w)
        except (OverflowError, TypeError, struct.error):
            # A finite float beyond fp16's range (1e20) or a non-number
            # cannot round-trip the storage pattern either - refuse it
            # the same way instead of leaking the struct error.
            raise ValueError(
                f"weight {w!r} is not an fp16-representable number; "
                "palettized lowering refuses non-representable values")
        if v != v or v in (float("inf"), float("-inf")):
            raise ValueError(f"weight {w!r} is not finite; palettized lowering refuses non-finite values")
        if v not in seen:
            if len(table) >= entries:
                raise ValueError(
                    f"weights carry more distinct values than the Pal={pal} table holds "
                    f"({entries} entries): refusing to approximate a {len(table) + 1}-value palette")
            seen[v] = len(table)
            table.append(v)
    return table, [seen[_fp16(w)] for w in weights]


def pack_indices(codes, pal: int) -> bytes:
    """Pack palette indices little-endian: two nibbles (Pal=1) or four
    2-bit fields (Pal=2) per byte, the first index in the low bits."""
    entries = table_entries(pal)
    bits = _TABLE_BITS[pal]
    for c in codes:
        if not isinstance(c, int) or isinstance(c, bool) or not 0 <= c < entries:
            raise ValueError(
                f"palette index {c!r} is outside the Pal={pal} table (0 to {entries - 1})")
    out = bytearray((len(codes) * bits + 7) // 8)
    for i, c in enumerate(codes):
        bit = i * bits
        out[bit // 8] |= c << (bit % 8)
    return bytes(out)


def unpack_indices(data: bytes, count: int, pal: int):
    """The exact inverse of pack_indices."""
    entries = table_entries(pal)
    bits = _TABLE_BITS[pal]
    if len(data) < (count * bits + 7) // 8:
        raise ValueError(
            f"packed index buffer holds {len(data)} bytes, Pal={pal} needs "
            f"{(count * bits + 7) // 8} for {count} indices")
    codes = []
    for i in range(count):
        bit = i * bits
        codes.append((data[bit // 8] >> (bit % 8)) & (entries - 1))
    return codes


def decode(table, codes, pal: int):
    """Gather the table: the decode half of bit-exactness."""
    entries = table_entries(pal)
    if len(table) > entries:
        raise ValueError(f"table holds {len(table)} entries, Pal={pal} allows {entries}")
    for c in codes:
        if not isinstance(c, int) or isinstance(c, bool) or not 0 <= c < len(table):
            raise ValueError(f"palette index {c!r} is outside the {len(table)}-entry table")
    return [table[c] for c in codes]


@dataclass
class PalDescriptor:
    """A lowered H18G weight record: fp16 LUT plus packed indices.

    kern_span is the slot kern region this record occupies (surface-aligned,
    per slotKernSpan in H18GProgram.h). descriptor_id is the stable content
    hash the looped-block program cache keys on.
    """
    pal: int
    table: tuple
    packed: bytes
    kdim: int
    ndim: int
    kern_span: int
    descriptor_id: str


def _pack_fp16_plane(weights, pal):
    """Use the 16-bit storage pattern as a LUT key, without Python per weight."""
    import numpy as np

    entries = table_entries(pal)
    words = weights.ravel(order="C").view("<u2")
    first = np.full(1 << 16, len(words), dtype=np.intp)
    # Bound index scratch, even for a many-million-weight plane. Select
    # the earliest occurrence of each half encoding in one indexed pass.
    chunk_size = 1 << 16
    for start in range(0, len(words), chunk_size):
        chunk = words[start:start + chunk_size]
        if np.any((chunk & 0x7C00) == 0x7C00):
            raise ValueError("palettized lowering refuses non-finite values")
        np.minimum.at(first, chunk, np.arange(start, start + len(chunk), dtype=np.intp))

    # Match the scalar palette's fp16 equality, including +0 == -0, and
    # preserve the first representative's sign in the emitted table.
    first[0] = min(first[0], first[0x8000])
    first[0x8000] = len(words)
    keys = words[np.sort(first[first < len(words)])]
    if len(keys) > entries:
        raise ValueError(f"weights carry more distinct values than the Pal={pal} table holds "
                         f"({entries} entries): refusing to approximate a {len(keys)}-value palette")
    codes = np.zeros(1 << 16, dtype=np.uint8)
    codes[keys] = np.arange(len(keys), dtype=np.uint8)
    codes[0] = codes[0x8000] = max(codes[0], codes[0x8000])

    bits = _TABLE_BITS[pal]
    lanes = 8 // bits
    packed = np.zeros((len(words) + lanes - 1) // lanes, dtype=np.uint8)
    for lane in range(lanes):
        fields = codes[words[lane::lanes]]
        packed[:len(fields)] |= fields << (lane * bits)
    return keys.view("<f2").tolist(), packed.tobytes()


def pal_descriptor(weights, pal: int, kdim: int, ndim: int) -> PalDescriptor:
    """Lower an fp16 ndarray in C order, or a flat iterable, to a Pal descriptor."""
    if kdim <= 0 or ndim <= 0:
        raise ValueError(f"weight plane geometry must be positive, got kdim={kdim!r} ndim={ndim!r}")
    count = kdim * ndim
    fp16_plane = getattr(weights, "dtype", None) == "<f2"
    weights = weights if fp16_plane else list(weights)
    size = weights.size if fp16_plane else len(weights)
    if size != count:
        raise ValueError(f"weight count {size} does not fill the {kdim}x{ndim} plane ({count} weights)")
    if fp16_plane:
        table, packed = _pack_fp16_plane(weights, pal)
    else:
        table, codes = build_palette(weights, pal)
        packed = pack_indices(codes, pal)
    # The descriptor carries the table as fp16 halves then the packed indices.
    table_bytes = b"".join(struct.pack("<e", v) for v in table)
    payload = table_bytes + packed
    span = (SURFACE_BYTES + len(payload) - 1) // SURFACE_BYTES * SURFACE_BYTES
    body = struct.pack(
        DESC_HEADER,
        _DESCRIPTOR_MAGIC | (pal << 28), pal, len(table), _TABLE_BITS[pal],
        len(table_bytes), len(packed), kdim, ndim) + payload
    return PalDescriptor(
        pal=pal, table=tuple(table), packed=packed, kdim=kdim, ndim=ndim,
        kern_span=span,
        descriptor_id=hashlib.sha256(body).hexdigest())


def descriptor_bytes(desc: PalDescriptor) -> bytes:
    """The wire form a slot's kern region carries for this descriptor."""
    header = struct.pack(
        DESC_HEADER,
        _DESCRIPTOR_MAGIC | (desc.pal << 28), desc.pal, len(desc.table), _TABLE_BITS[desc.pal],
        len(desc.table) * 2, len(desc.packed), desc.kdim, desc.ndim)
    return header + b"".join(struct.pack("<e", v) for v in desc.table) + desc.packed


def parse_descriptor(data: bytes) -> PalDescriptor:
    """Read back what descriptor_bytes wrote (the decode half of the format)."""
    if len(data) < struct.calcsize(DESC_HEADER):
        raise ValueError(f"descriptor too small: {len(data)} bytes, header needs {struct.calcsize(DESC_HEADER)}")
    magic, pal, count, index_bits, table_bytes, packed_bytes, kdim, ndim = struct.unpack_from(
        DESC_HEADER, data)
    if magic != _DESCRIPTOR_MAGIC | (pal << 28):
        raise ValueError(f"descriptor magic {magic:#x} does not match pal {pal}")
    if pal not in _TABLE_ENTRIES:
        raise ValueError(f"descriptor pal {pal!r} is not a known palette kind")
    if index_bits != _TABLE_BITS[pal]:
        raise ValueError(f"descriptor index_bits {index_bits} disagrees with Pal={pal}")
    entries = _TABLE_ENTRIES[pal]
    if not 1 <= count <= entries:
        raise ValueError(f"descriptor table count {count} is outside 1 to {entries} for Pal={pal}")
    if count * 2 != table_bytes:
        raise ValueError(
            f"descriptor table_bytes {table_bytes} disagrees with {count} fp16 entries")
    if kdim <= 0 or ndim <= 0:
        raise ValueError(f"descriptor geometry must be positive, got kdim={kdim!r} ndim={ndim!r}")
    header = struct.calcsize(DESC_HEADER)
    if len(data) < header + table_bytes:
        raise ValueError(
            f"descriptor table overruns the buffer: {len(data)} bytes, "
            f"header and table need {header + table_bytes}")
    table = list(struct.unpack_from(f"<{count}e", data, header))
    packed = data[header + table_bytes:header + table_bytes + packed_bytes]
    codes = unpack_indices(packed, kdim * ndim, pal)
    return PalDescriptor(
        pal=pal, table=tuple(table), packed=packed, kdim=kdim, ndim=ndim,
        kern_span=(SURFACE_BYTES + len(data) - 1) // SURFACE_BYTES * SURFACE_BYTES,
        descriptor_id=hashlib.sha256(data).hexdigest()), decode(table, codes, pal)
