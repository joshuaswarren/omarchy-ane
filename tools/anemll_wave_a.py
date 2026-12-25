#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only OR MIT
"""Wave A (WB #376) Linux ANE verification/planner helpers ported from the ANEMLL sweep.

Three standalone helpers for the Linux ANE verification/planner path. Pure functions and
one frozen dataclass: no module is loaded, no ANE register is touched, no file is written.

(1) fp16_mib_cliff — flag and guard FP16 payloads that cross the 1 MiB single-surface
    boundary where measured ANE FP16 throughput falls off a cliff. Callers split the
    surface or refuse before enqueue instead of silently eating the cliff.

(2) m5_int8_projection_split — pick the 2/4/8x projection split factor for M5 INT8
    plans: the smallest configured factor whose per-split chunk fits the configured
    per-split byte cap. When no factor fits, refuse by name — never a silent 1x.

(3) Bonsai paired-VQ descriptor and verification — a frozen descriptor for a paired-VQ
    entry (two codebooks that must describe the same lattice) and verify_paired_vq(),
    which checks the pairing invariants by name before a descriptor reaches a plan.
"""
from __future__ import annotations

from dataclasses import dataclass

FP16_MIB_CLIFF_BYTES = 1 << 20
FP16_ELEMENT_BYTES = 2
M5_SPLIT_FACTORS = (2, 4, 8)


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
    """A paired-VQ entry: two codebooks that must describe the same lattice.

    `a` and `b` carry each side's row count, per-row dimension and element dtype.
    The pairing invariants (equality across sides, allowed dtypes) live in
    verify_paired_vq so a descriptor can be built anywhere and verified where it
    is about to be used.
    """

    name: str
    rows_a: int
    rows_b: int
    dim_a: int
    dim_b: int
    dtype_a: str
    dtype_b: str


BONSAI_PAIRED_VQ_DTYPES = frozenset({"u4", "u8", "s8", "fp16"})


def verify_paired_vq(
    desc: PairedVQDescriptor,
    allowed_dtypes=BONSAI_PAIRED_VQ_DTYPES,
) -> dict:
    """Check a paired-VQ descriptor's invariants; return the verified summary or refuse.

    Invariants: non-empty name; both sides present with equal row counts (a paired
    entry indexes one lattice), equal per-row dims, equal dtype; dtype in the allowed
    set; all counts and dims positive ints. First violated invariant is named.
    """
    if not isinstance(desc, PairedVQDescriptor):
        raise PairedVQError(f"verify_paired_vq expects a PairedVQDescriptor, got {type(desc).__name__}")
    if not isinstance(desc.name, str) or not desc.name.strip():
        raise PairedVQError("descriptor name must be a non-empty string")
    try:
        rows_a = _positive_int(desc.rows_a, "rows_a")
        rows_b = _positive_int(desc.rows_b, "rows_b")
        dim_a = _positive_int(desc.dim_a, "dim_a")
        dim_b = _positive_int(desc.dim_b, "dim_b")
    except WaveAError as e:
        raise PairedVQError(f"{desc.name}: {e}") from e
    if rows_a == 0 or rows_b == 0:
        raise PairedVQError(f"{desc.name}: a paired-VQ entry needs rows on both sides")
    if rows_a != rows_b:
        raise PairedVQError(
            f"{desc.name}: paired-VQ sides must have equal rows (a={rows_a}, b={rows_b})"
        )
    if dim_a != dim_b:
        raise PairedVQError(f"{desc.name}: paired-VQ sides must have equal dims (a={dim_a}, b={dim_b})")
    for side in ("dtype_a", "dtype_b"):
        dtype = getattr(desc, side)
        if dtype not in allowed_dtypes:
            raise PairedVQError(f"{desc.name}: {side}={dtype!r} is not an allowed VQ dtype")
    if desc.dtype_a != desc.dtype_b:
        raise PairedVQError(
            f"{desc.name}: paired-VQ sides must have equal dtype (a={desc.dtype_a!r}, b={desc.dtype_b!r})"
        )
    return {"name": desc.name, "rows": rows_a, "dim": dim_a, "dtype": desc.dtype_a}
