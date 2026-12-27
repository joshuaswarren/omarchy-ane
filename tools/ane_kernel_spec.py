#!/usr/bin/env python3
"""Check every tracked ANE program against its reviewed workspace budget.

These are static ANE declarations, not GPU register counts or a measurement
of firmware traffic. Spill is external scratch; occupancy is the total I/O
and scratch allocation, rounded per surface to 16 KiB tiles. Code and weights
are not workspace. A changed program needs a reviewed SHA even if it fits the
old ceilings; don't regenerate the ceilings from the candidate in CI.
"""
from __future__ import annotations

import hashlib
import struct
import subprocess
import sys
from pathlib import Path

from anec_compare import AnecError, parse_anec
from hwx2anep import ANEP_MAGIC, ANEP_MAX_BUF, ANEP_MAX_SECS, ANEP_VERSION, parse_hwx
from hwx_ports import TILE_BYTES, round_up

ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / 'tools/ci/ane-kernels.tsv'


def workspace(suffix: str, data: bytes) -> tuple[int, int]:
    """Return (spill tiles, occupied tiles) from the compiled program itself."""
    if suffix == '.anec':
        header = parse_anec(data)
        if header['version'] != 1 or not header['task_count'] or not header['stream_bytes']:
            raise ValueError('unsupported or empty ANEC')
        # libane/ane_m2.c: channel 3 declares scratch, channels 4+ are I/O.
        tiles = header['tiles']
        if not any(tiles[4:]):
            raise ValueError('no ANEC I/O')
        return tiles[3], sum(tiles[3:])

    spill = occupied = 0
    if suffix == '.hwx':
        subtype, sections, refs = parse_hwx(data)
        if subtype not in (5, 6, 9, 10, 11) or not refs or ('__TEXT', '__text') not in sections:
            raise ValueError('unsupported HWX or missing task or buffer references')
        for (segment, name), records in sections.items():
            if segment in ('__TEXT', '__KERN', '__KERN_0') or (segment, name) == ('__FVMLIB', '__KERN_0'):
                continue
            if segment not in ('__DATA', '__FVMLIB'):
                raise ValueError(f'unclassified HWX segment {segment}')
            for record in records:
                if not record['size']:
                    raise ValueError('zero-length HWX surface')
                tiles = round_up(record['size']) // TILE_BYTES
                occupied += tiles
                if segment == '__DATA':  # descriptor scratch (BAR slot 3)
                    spill += tiles
    elif suffix == '.anep':
        magic, version, nsec, nio, length = struct.unpack_from('<IIIIQ', data)
        table_end = (1 + nsec + nio) * 32
        if ((magic, version, length) != (ANEP_MAGIC, ANEP_VERSION, len(data))
                or not 1 <= nsec <= ANEP_MAX_SECS or not 1 <= nio <= 16
                or table_end > length):
            raise ValueError('invalid ANEP header or record count')
        # Like ane_h18_prog_parse, require disjoint payloads after the tables.
        # Otherwise a repinned but unreadable program could look in budget.
        spans = []
        for i in range(nsec):
            size, offset = struct.unpack_from('<QQ', data, (1 + i) * 32 + 8)
            if not size or offset % 16:
                raise ValueError('invalid ANEP section')
            spans.append((offset, offset + size))
        ids = set()
        for i in range(nio):
            bid, direction, size, offset, initial = struct.unpack_from('<IIQQQ', data, (1 + nsec + i) * 32)
            if (bid in ids or direction > 2 or not 0 < size <= ANEP_MAX_BUF
                    or initial > size or (not initial and offset)):
                raise ValueError('invalid ANEP buffer')
            ids.add(bid)
            if initial:
                spans.append((offset, offset + initial))
            tiles = round_up(size) // TILE_BYTES
            occupied += tiles
            if direction == 2:
                spill += tiles
        previous_end = table_end
        for start, end in sorted(spans):
            if start < previous_end or end > length:
                raise ValueError('overlapping or out-of-range ANEP payload')
            previous_end = end
    else:
        raise ValueError(f'unsupported kernel type {suffix}')
    if occupied <= spill:
        raise ValueError('no I/O surfaces')
    return spill, occupied


def check(root: Path, paths: set[str], spec: Path) -> None:
    budgets = {}
    for line in spec.read_text().splitlines():
        if line.startswith('#'):
            continue
        name, spill, occupied, digest = line.split('\t')
        if name in budgets or not 0 <= int(spill) < int(occupied):
            raise ValueError(f'{name}: duplicate or invalid budget')
        budgets[name] = int(spill), int(occupied), digest
    if not paths or paths != budgets.keys():
        raise ValueError(f'unverified kernels: {sorted(paths - budgets.keys())}; '
                         f'missing kernels: {sorted(budgets.keys() - paths)}')
    for name, (spill_max, occupied_max, digest) in budgets.items():
        path = root / name
        if path.is_symlink():
            raise ValueError(f'{name}: expected regular kernel file')
        data = path.read_bytes()
        try:
            spill, occupied = workspace(path.suffix.lower(), data)
        except (ValueError, AnecError, struct.error) as exc:
            raise ValueError(f'{name}: {exc}') from exc
        if spill > spill_max or occupied > occupied_max:
            raise ValueError(f'{name}: spill {spill}/{spill_max}, occupancy {occupied}/{occupied_max} tiles')
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f'{name}: unverified kernel (SHA-256 changed)')


def main() -> int:
    tracked = subprocess.check_output(['git', 'ls-files', '-z'], cwd=ROOT).decode().split('\0')
    paths = {name for name in tracked if name.lower().endswith(('.anec', '.hwx', '.anep'))}
    try:
        check(ROOT, paths, SPEC)
    except (ValueError, OSError) as exc:
        print(f'ane_kernel_spec: {exc}', file=sys.stderr)
        return 1
    print(f'ane_kernel_spec: {len(paths)} kernels within spill and occupancy ceilings')
    return 0


if __name__ == '__main__':
    sys.exit(main())
