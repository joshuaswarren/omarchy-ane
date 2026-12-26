#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""Unified-memory ANE-prefill -> GPU-decode KV handoff descriptor (Workbook #5 / Track 2).

The Qwen decode split this repo already measures (Workbook #5: CUDA prefill -> M1 Max
Vulkan decode, 4.5x TTFT; workbook combination 11: ANE prefill -> GPU decode over
`ane_m2_chan_map` zero-copy IO, #709) needs one artifact the ANE prefill side and the
GPU decode side both read: a descriptor of where every layer's K and V live, in what
surface layout, so the decode side binds the same buffers the prefill side wrote with
no copy in between.

On Apple silicon Linux both engines see the same unified memory, and libane already
exposes the mapped DMA surfaces (`ane_chan_map` on every ABI; #709 added the m2 path).
What was missing is the *contract*: which offsets in which surfaces hold which layer's
K/V after an S-token prefill, at what element granularity, with which seals, so a GPU
decoder can treat the ANE's surfaces as its KV page table instead of copying.

This module is that contract, as data:

  * `KvHandoffBuilder` — one call per prefill block; records each (layer, K|V) as a
    `KvRegion`: the io surface it lives in (dir/idx from the program's port map), the
    byte offset and extent inside the mapped BO, the element layout (`KvLayout`:
    dense NCHW fp16 in the H13 64-byte-channel convention, or the strided H13
    `ports.json` convention tools/h13_surface.py implements), and a `seal` field the
    producer fills with its own content hash.
  * `KvHandoffDescriptor` — the frozen, `to_json`-able result: header (model id,
    heads/dim/dtype, token span the regions cover) + the region list. `verify_…`
    checks the invariants the consumer must rely on before it binds: no region
    overlaps another, every extent fits its surface, every offset is 32-byte
    aligned (the DMA surface convention this repo's tools write), K/V dtypes match
    the header, and the token spans of the layers agree.
  * Zero-copy claim: the descriptor carries only offsets into BOs the producer
    already mapped. The consumer side is expected to reach the same pages through
    the GEM namespace (ane_io_handle / exec_map borrow on ABI-1/3, the io BO map on
    ABI-2) — this module records *where*, never *how to move*.

Provenance discipline (the Wave A rule): nothing here claims a measurement. The
constant `SURFACE_ALIGN = 32` encodes the DMA surface convention the repo's own
tools write (h13_surface packs 64-byte channels; ane-session wire sizes are
ports.json tile_bytes); a caller whose surfaces differ passes its own alignment.

Pure stdlib + dataclasses: no numpy, no ANE register, no file writes.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from itertools import pairwise

SURFACE_ALIGN = 32  # DMA surface offset convention: 64-byte channels, 32-byte minimum
VALID_DTYPES = ("fp16", "bf16", "fp32")


class HandoffError(ValueError):
    """A KV handoff descriptor is malformed for a zero-copy consumer bind."""


@dataclass(frozen=True)
class KvLayout:
    """How one region's elements sit inside its surface span.

    dense: values are packed element-dense from `offset` (the H13 64-byte-channel
    convention: channels are dense halves, the pad half is skipped by extent math).
    strided: `row_bytes` is the surface's per-row byte pitch (ports.json strides
    convention, tools/h13_surface.py) and rows sit at offset + row * row_bytes.
    """

    kind: str                 # "dense" | "strided"
    row_bytes: int = 0        # strided only: the per-row pitch in bytes
    rows: int = 0             # strided only: rows the region spans

    def __post_init__(self):
        if self.kind not in ("dense", "strided"):
            raise HandoffError(f"layout kind must be dense or strided, got {self.kind!r}")
        if self.kind == "strided":
            if self.row_bytes <= 0:
                raise HandoffError(f"strided layout needs a positive row_bytes, got {self.row_bytes}")
            if self.rows <= 0:
                raise HandoffError(f"strided layout needs positive rows, got {self.rows}")
        elif self.row_bytes or self.rows:
            raise HandoffError("dense layout takes no row_bytes/rows")

    def extent_bytes(self, row_elems: int, elem_bytes: int) -> int:
        """Bytes the region occupies: rows * pitch for strided, or the dense span."""
        if self.kind == "strided":
            return self.rows * self.row_bytes
        return row_elems * elem_bytes


@dataclass(frozen=True)
class KvRegion:
    """One (layer, K|V) block: where it lives and how to read it."""

    layer: int
    role: str                 # "K" | "V"
    surface_dir: int          # 0 = input (src bind), 1 = output (dst bind)
    surface_idx: int          # io index in the program's port order
    surface_bytes: int        # the mapped BO's declared size (guard tails excluded)
    offset: int               # byte offset of the block inside the surface
    tokens: int               # token positions the block holds
    head_dim: int             # elements per token row (one head group per row)
    dtype: str                # "fp16" | "bf16" | "fp32"
    layout: KvLayout
    seal: str = ""            # producer's content seal (sha256 or similar), advisory

    def __post_init__(self):
        if self.layer < 0:
            raise HandoffError(f"layer must be >= 0, got {self.layer}")
        if self.role not in ("K", "V"):
            raise HandoffError(f"role must be K or V, got {self.role!r}")
        if self.surface_dir not in (0, 1):
            raise HandoffError(f"surface_dir must be 0 or 1, got {self.surface_dir}")
        if self.surface_idx < 0:
            raise HandoffError(f"surface_idx must be >= 0, got {self.surface_idx}")
        if self.surface_bytes <= 0:
            raise HandoffError(f"surface_bytes must be > 0, got {self.surface_bytes}")
        if self.offset < 0:
            raise HandoffError(f"offset must be >= 0, got {self.offset}")
        if self.offset % SURFACE_ALIGN:
            raise HandoffError(
                f"offset {self.offset} is not {SURFACE_ALIGN}-byte aligned; DMA surfaces "
                "hand off at the repo's 64-byte-channel/32-byte boundary"
            )
        if self.tokens <= 0 or self.head_dim <= 0:
            raise HandoffError(f"tokens/head_dim must be > 0, got {self.tokens}/{self.head_dim}")
        if self.dtype not in VALID_DTYPES:
            raise HandoffError(f"dtype must be one of {VALID_DTYPES}, got {self.dtype!r}")
        if self.layout.kind == "strided":
            content = self.head_dim * _ELEM_BYTES[self.dtype]
            if self.layout.row_bytes < content:
                raise HandoffError(
                    f"layer {self.layer} {self.role}: strided pitch {self.layout.row_bytes} bytes is "
                    f"narrower than a {content}-byte content row; row tails would overlap the next row"
                )
        need = self.layout.extent_bytes(self.tokens * self.head_dim, _ELEM_BYTES[self.dtype])
        if self.offset + need > self.surface_bytes:
            raise HandoffError(
                f"layer {self.layer} {self.role}: extent {need} bytes at offset {self.offset} "
                f"overruns its {self.surface_bytes}-byte surface"
            )

    def extent_bytes(self) -> int:
        return self.layout.extent_bytes(self.tokens * self.head_dim, _ELEM_BYTES[self.dtype])


_ELEM_BYTES = {"fp16": 2, "bf16": 2, "fp32": 4}


@dataclass(frozen=True)
class KvHandoffDescriptor:
    """The whole handoff: header + regions, json-able both ways."""

    model_id: str
    n_layers: int
    head_dim: int
    dtype: str
    tokens: int               # the token span the regions jointly cover
    regions: tuple[KvRegion, ...] = field(default=())

    def __post_init__(self):
        if not self.model_id:
            raise HandoffError("model_id must be set")
        if self.n_layers <= 0:
            raise HandoffError(f"n_layers must be > 0, got {self.n_layers}")
        if self.head_dim <= 0:
            raise HandoffError(f"head_dim must be > 0, got {self.head_dim}")
        if self.dtype not in VALID_DTYPES:
            raise HandoffError(f"dtype must be one of {VALID_DTYPES}, got {self.dtype!r}")
        if self.tokens <= 0:
            raise HandoffError(f"tokens must be > 0, got {self.tokens}")
        verify_handoff(self)

    def to_json(self) -> str:
        return json.dumps(
            {
                "model_id": self.model_id,
                "n_layers": self.n_layers,
                "head_dim": self.head_dim,
                "dtype": self.dtype,
                "tokens": self.tokens,
                "regions": [
                    {
                        "layer": r.layer,
                        "role": r.role,
                        "surface_dir": r.surface_dir,
                        "surface_idx": r.surface_idx,
                        "surface_bytes": r.surface_bytes,
                        "offset": r.offset,
                        "tokens": r.tokens,
                        "head_dim": r.head_dim,
                        "dtype": r.dtype,
                        "layout": {"kind": r.layout.kind, "row_bytes": r.layout.row_bytes, "rows": r.layout.rows},
                        "seal": r.seal,
                    }
                    for r in self.regions
                ],
            }
        )

    @staticmethod
    def from_json(text: str) -> KvHandoffDescriptor:
        try:
            d = json.loads(text)
        except json.JSONDecodeError as e:
            raise HandoffError(f"descriptor is not valid JSON: {e}") from e
        try:
            regions = []
            for r in d.get("regions", []):
                lay = r.get("layout", {})
                regions.append(
                    KvRegion(
                        layer=r["layer"],
                        role=r["role"],
                        surface_dir=r["surface_dir"],
                        surface_idx=r["surface_idx"],
                        surface_bytes=r["surface_bytes"],
                        offset=r["offset"],
                        tokens=r["tokens"],
                        head_dim=r["head_dim"],
                        dtype=r["dtype"],
                        layout=KvLayout(kind=lay.get("kind", "dense"), row_bytes=lay.get("row_bytes", 0), rows=lay.get("rows", 0)),
                        seal=r.get("seal", ""),
                    )
                )
            return KvHandoffDescriptor(
                model_id=d["model_id"],
                n_layers=d["n_layers"],
                head_dim=d["head_dim"],
                dtype=d["dtype"],
                tokens=d["tokens"],
                regions=tuple(regions),
            )
        except (KeyError, TypeError, AttributeError) as e:
            raise HandoffError(f"descriptor field is missing or has the wrong shape: {e}") from e


def verify_handoff(d: KvHandoffDescriptor) -> None:
    """The consumer's pre-bind check: the invariants zero-copy binding relies on.

    Refuses by name: two regions on the same surface that overlap, a region whose
    tokens or head_dim disagree with the header, K/V pairs of a layer whose token
    spans disagree, a layer that names only one of its K and V, a (layer, role)
    recorded twice, and a region set that leaves any declared layer uncovered.
    """
    by_surface: dict[tuple[int, int], list[KvRegion]] = {}
    for r in d.regions:
        if r.head_dim != d.head_dim:
            raise HandoffError(f"layer {r.layer} {r.role}: head_dim {r.head_dim} disagrees with the header's {d.head_dim}")
        if r.dtype != d.dtype:
            raise HandoffError(f"layer {r.layer} {r.role}: dtype {r.dtype} disagrees with the header's {d.dtype}")
        if r.tokens != d.tokens:
            raise HandoffError(f"layer {r.layer} {r.role}: token span {r.tokens} disagrees with the header's {d.tokens}")
        if r.layer >= d.n_layers:
            raise HandoffError(f"layer {r.layer} is outside the header's {d.n_layers}-layer model")
        by_surface.setdefault((r.surface_dir, r.surface_idx), []).append(r)

    for (sdir, sidx), rs in sorted(by_surface.items()):
        ordered = sorted(rs, key=lambda r: r.offset)
        for a, b in pairwise(ordered):
            if a.offset + a.extent_bytes() > b.offset:
                raise HandoffError(
                    f"surface dir {sdir} idx {sidx}: layer {a.layer} {a.role} "
                    f"[{a.offset}, {a.offset + a.extent_bytes()}) overlaps layer {b.layer} {b.role} at {b.offset}"
                )

    seen: dict[int, set[str]] = {}
    for r in d.regions:
        if r.role in seen.get(r.layer, ()):
            raise HandoffError(f"layer {r.layer} {r.role} is recorded more than once")
        seen.setdefault(r.layer, set()).add(r.role)
    for layer, roles in sorted(seen.items()):
        if roles != {"K", "V"}:
            raise HandoffError(f"layer {layer} names only {sorted(roles)}; a handoff needs both K and V per layer")
    missing = sorted(set(range(d.n_layers)) - seen.keys())
    if missing:
        raise HandoffError(
            f"regions cover {len(seen)} of the header's {d.n_layers} declared layers; "
            f"missing layer(s) {missing}"
        )


def seal_extent(data: bytes, start: int, n: int) -> str:
    """A producer's content seal over one region's bytes (fnv-1a 64, hex).

    Advisory only — the consumer compares seals it re-computed over the same
    mapped pages; the field exists so a mismatching prefill is caught before
    decode binds, not for cryptography.
    """
    if start < 0 or n < 0 or start + n > len(data):
        raise HandoffError(f"seal window [{start}, {start + n}) is outside the {len(data)}-byte buffer")
    h = 14695981039346656037
    for b in data[start:start + n]:
        h = ((h ^ b) * 1099511628211) & 0xFFFFFFFFFFFFFFFF
    return f"{h:016x}"


class KvHandoffBuilder:
    """Accumulates one region per (layer, role) and freezes the descriptor.

    The producer calls record() once per (layer, K|V) with the io surface and
    offset its port map gave it, then freeze() before the decode side reads
    the descriptor.
    """

    def __init__(self, model_id: str, n_layers: int, head_dim: int, dtype: str, tokens: int):
        self._kwargs = dict(model_id=model_id, n_layers=n_layers, head_dim=head_dim, dtype=dtype, tokens=tokens)
        self._regions: list[KvRegion] = []
        self._frozen: KvHandoffDescriptor | None = None

    def record(self, region: KvRegion) -> "KvHandoffBuilder":
        if self._frozen is not None:
            raise HandoffError("builder is frozen; make a new one for the next block")
        if any(r.layer == region.layer and r.role == region.role for r in self._regions):
            raise HandoffError(f"layer {region.layer} {region.role} is recorded twice")
        self._regions.append(region)
        return self

    def freeze(self) -> KvHandoffDescriptor:
        if self._frozen is not None:
            return self._frozen
        self._frozen = KvHandoffDescriptor(**self._kwargs, regions=tuple(self._regions))
        return self._frozen
