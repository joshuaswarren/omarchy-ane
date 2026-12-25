#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only OR MIT
"""Wave A (WB #376) Linux ANE verification/planner helpers, modeled on the ANEMLL sweep.

Three standalone helpers for the Linux ANE verification/planner path. Pure functions and
one frozen dataclass: no module is loaded, no ANE register is touched, no file is written.

Provenance is stated per helper — nothing here claims a measurement it does not carry.

(1) fp16_mib_cliff — flag and guard FP16 payloads crossing a 1 MiB single-surface
    boundary. ASSUMPTION, not a receipt: no in-repo or ANEMLL measurement pins 1 MiB
    as an ANE FP16 cliff; the constant exists so callers can encode the boundary
    their own measurement found. The guard refuses by name with an explicit
    allow_over opt-out for exactly that reason.

(2) m5_int8_projection_split — pick the smallest configured split factor whose
    per-split chunk fits a caller-supplied byte cap. The factor set is CALLER
    POLICY (default 2/4/8x): ANEMLL's M5 INT8 results do not publish a split
    ladder, so choose factors and caps from your own measurement and pass them in.
    No factor fits: refuse by name — never a silent 1x.

(3) Bonsai paired-VQ descriptor and verification — a frozen descriptor for ONE
    shared VQ table as ANEMLL's Bonsai 2.5 article describes it (source:
    huggingface.co/blog/anemll/ternary-to-vq-bonsai-2-5-27b-m6): a table of
    entries where each entry is a PAIR of weights, an index picks the entry, and
    each output carries one scale. verify_paired_vq checks the descriptor's
    invariants by name before it reaches a plan.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

FP16_MIB_CLIFF_BYTES = 1 << 20  # assumption — encode your measured boundary, not gospel
FP16_ELEMENT_BYTES = 2
M5_SPLIT_FACTORS = (2, 4, 8)  # caller policy — override per your own measurement


class WaveAError(ValueError):
    """A Wave A helper refused its input or its plan; the message names the field."""


class CliffError(WaveAError):
    """An FP16 surface crosses the 1 MiB cliff and the caller did not allow it."""


class SplitPlanError(WaveAError):
    """No configured split factor brings a projection chunk under the cap."""


class PairedVQError(WaveAError):
    """A paired-VQ descriptor violates a pairing invariant."""


def _positive_int(value: int, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise WaveAError(f"{field} must be an int, got {type(value).__name__}")
    if value < 0:
        raise WaveAError(f"{field} must be >= 0, got {value}")
    return value


def fp16_surface_bytes(n_elements: int) -> int:
    """Byte size of an FP16 surface of n_elements (2 bytes per element)."""
    return _positive_int(n_elements, "n_elements") * FP16_ELEMENT_BYTES


def detect_fp16_cliff(n_elements: int) -> dict:
    """Report whether an FP16 surface crosses the 1 MiB cliff, and by how much."""
    size = fp16_surface_bytes(n_elements)
    return {
        "bytes": size,
        "crosses": size > FP16_MIB_CLIFF_BYTES,
        "headroom_bytes": FP16_MIB_CLIFF_BYTES - size,
    }


def guard_fp16_surface(name: str, n_elements: int, allow_over: bool = False) -> dict:
    """Guard an FP16 surface named `name`: return the detection dict, or refuse.

    A surface crossing the 1 MiB cliff raises CliffError naming the surface and the
    overhang unless allow_over is set (the caller opted into the cliff explicitly).
    """
    report = detect_fp16_cliff(n_elements)
    if report["crosses"] and not allow_over:
        raise CliffError(
            f"{name}: FP16 surface of {report['bytes']} bytes crosses the 1 MiB cliff "
            f"by {-report['headroom_bytes']} bytes; split it or pass allow_over=True"
        )
    return report


def _split_factors(factors) -> tuple[int, ...]:
    if not factors:
        raise SplitPlanError("factors config is empty")
    seen = []
    for f in factors:
        if isinstance(f, bool) or not isinstance(f, int) or f < 1:
            raise SplitPlanError(f"split factors must be positive ints, got {f!r}")
        if f in seen:
            raise SplitPlanError(f"split factor {f} is configured twice")
        seen.append(f)
    return tuple(sorted(seen))


def plan_m5_int8_projection_split(
    n_elements: int,
    per_split_cap_bytes: int,
    dtype_bytes: int = 1,
    factors=M5_SPLIT_FACTORS,
) -> dict:
    """Pick the smallest configured split factor whose chunk fits per_split_cap_bytes.

    INT8 default (1 byte per element). The chunk size is ceil-divided — a chunk that
    does not fit whole does not fit. No factor fits: SplitPlanError naming the total,
    the cap and the largest configured factor (never a silent 1x).
    """
    try:
        _positive_int(n_elements, "n_elements")
        if n_elements == 0:
            raise SplitPlanError("n_elements must be > 0 for a projection split plan")
        total = n_elements * _positive_int(dtype_bytes, "dtype_bytes")
        cap = _positive_int(per_split_cap_bytes, "per_split_cap_bytes")
    except WaveAError as e:
        raise SplitPlanError(str(e)) from e
    if cap == 0:
        raise SplitPlanError("per_split_cap_bytes must be > 0 for any split to fit")
    ordered = _split_factors(factors)
    for factor in ordered:
        chunk_elements = -(-n_elements // factor)
        chunk_bytes = chunk_elements * dtype_bytes
        if chunk_bytes <= cap:
            return {
                "factor": factor,
                "chunks": factor,
                "chunk_elements": chunk_elements,
                "chunk_bytes": chunk_bytes,
                "total_bytes": total,
            }
    raise SplitPlanError(
        f"projection of {total} bytes fits no configured factor "
        f"(largest tried {ordered[-1]}x -> {-(-n_elements // ordered[-1]) * dtype_bytes} bytes "
        f"per chunk, cap {cap})"
    )


@dataclass(frozen=True)
class PairedVQDescriptor:
    """ONE shared VQ table whose entries are pairs, as Bonsai 2.5 uses it.

    Modeled on ANEMLL's article (huggingface.co/blog/anemll/
    ternary-to-vq-bonsai-2-5-27b-m6): a single table of entries where each entry
    is a pair of two weights; an index (u4/u8) picks the entry; each output
    carries one scale. `entries` is the table length (Bonsai 2.5 ships 16),
    `entry_width` is the weights per entry (2 for a paired table), `scales` is
    the per-output scale tuple.
    """

    name: str
    entries: int
    entry_width: int
    index_dtype: str
    scales: tuple[float, ...]


BONSAI_PAIRED_VQ_INDEX_DTYPES = frozenset({"u4", "u8"})
BONSAI_PAIRED_VQ_ENTRY_WIDTH = 2  # a paired entry is a pair of weights


def verify_paired_vq(
    desc: PairedVQDescriptor,
    index_dtypes=BONSAI_PAIRED_VQ_INDEX_DTYPES,
    max_entries: int = 65536,
) -> dict:
    """Check a paired-VQ table descriptor's invariants; return the summary or refuse.

    Invariants: non-empty name; entry_width == 2 (a paired entry is a pair of
    weights); entries a positive int that the index dtype can address
    (u4 -> 16) and under max_entries; index_dtype allowed; scales a non-empty
    tuple of finite positive numbers (one per output). First violation is named.
    """
    if not isinstance(desc, PairedVQDescriptor):
        raise PairedVQError(f"verify_paired_vq expects a PairedVQDescriptor, got {type(desc).__name__}")
    if not isinstance(desc.name, str) or not desc.name.strip():
        raise PairedVQError("descriptor name must be a non-empty string")
    try:
        entries = _positive_int(desc.entries, "entries")
        width = _positive_int(desc.entry_width, "entry_width")
    except WaveAError as e:
        raise PairedVQError(f"{desc.name}: {e}") from e
    if entries == 0:
        raise PairedVQError(f"{desc.name}: entries must be > 0, got 0 — an empty table pairs nothing")
    if width != BONSAI_PAIRED_VQ_ENTRY_WIDTH:
        raise PairedVQError(
            f"{desc.name}: a paired-VQ entry holds {BONSAI_PAIRED_VQ_ENTRY_WIDTH} weights, got {width}"
        )
    if desc.index_dtype not in index_dtypes:
        raise PairedVQError(f"{desc.name}: index_dtype={desc.index_dtype!r} is not an allowed index dtype")
    addressable = 1 << (4 if desc.index_dtype == "u4" else 8)
    if entries > addressable:
        raise PairedVQError(
            f"{desc.name}: {entries} entries cannot be addressed by {desc.index_dtype} "
            f"({addressable} addressable)"
        )
    if entries > max_entries:
        raise PairedVQError(f"{desc.name}: {entries} entries exceed the max_entries cap {max_entries}")
    scales = desc.scales
    if not isinstance(scales, tuple) or not scales:
        raise PairedVQError(f"{desc.name}: scales must be a non-empty tuple (one per output)")
    for i, scale in enumerate(scales):
        if isinstance(scale, bool) or not isinstance(scale, (int, float)) or not math.isfinite(scale) or scale <= 0:
            raise PairedVQError(f"{desc.name}: scales[{i}] must be a finite positive number, got {scale!r}")
    return {
        "name": desc.name,
        "entries": entries,
        "entry_width": width,
        "index_dtype": desc.index_dtype,
        "scales_count": len(scales),
    }
