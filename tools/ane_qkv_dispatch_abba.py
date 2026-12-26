#!/usr/bin/env python3
"""Match single- and dual-ANE dispatch on the same native H18G QKV packs."""
import argparse
import hashlib
import json
import platform
import statistics
import time
from contextlib import ExitStack, closing
from pathlib import Path

import numpy as np

from ane_qkv_projection import AccelResident, Geometry, NATIVE, ROLES, build_projection, run_native


def prepare(root, compiler, tokens):
    # Qwen2.5-7B projection geometry; deterministic synthetic FP16 data.
    geometry = Geometry(3584, 28, 4, 128, 128)
    rng = np.random.default_rng(471)
    weights = {role: (rng.standard_normal((heads * dim, geometry.inputs)) * 0.02).astype('<f2')
               for role, (heads, dim) in zip(ROLES, geometry.heads(), strict=True)}
    build_projection(weights, geometry, NATIVE, root, compiler)
    np.save(root / 'input.npy', (rng.standard_normal((tokens, geometry.inputs)) * 0.5).astype('<f2'))


def abba(root, devices, rounds):
    spec = json.loads((root / 'qkv.json').read_text())
    x = np.load(root / 'input.npy', allow_pickle=False)
    results = {'single': [], 'dual': []}
    expected = None
    with ExitStack() as stack:
        first, second = [stack.enter_context(closing(AccelResident(dev).open())) for dev in devices]
        for arm in ('single', 'dual', 'dual', 'single') * (rounds + 1):
            t0 = time.perf_counter_ns()
            output, report = run_native(first, root, spec, 'fused', x,
                                        **({'peer': second} if arm == 'dual' else {}))
            elapsed = time.perf_counter_ns() - t0
            bits = tuple(output[role].tobytes() for role in ROLES)
            if expected is None:
                if not all(np.isfinite(tile).all() and np.any(tile) for tile in output.values()):
                    raise RuntimeError('expected nonzero, finite Q, K and V outputs')
                expected = bits
                expected_calls = report['calls']
            if bits != expected or report['calls'] != expected_calls:
                raise RuntimeError(f'{arm}: output bytes or dispatch count changed')
            results[arm].append({'wall_ns': elapsed, **report})
    results = {arm: samples[2:] for arm, samples in results.items()}  # discard first matched block
    medians = {arm: statistics.median(s['wall_ns'] for s in samples) for arm, samples in results.items()}
    return {'kernel': platform.release(), 'machine': platform.machine(), 'devices': devices,
            'boot_id': Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
            'geometry': spec['geometry'], 'grid': spec['grid'], 'tokens': len(x), 'rounds': rounds,
            'output_sha256': hashlib.sha256(b''.join(expected)).hexdigest(), 'calls_per_pass': expected_calls,
            'median_wall_ns': medians, 'speedup': medians['single'] / medians['dual'], 'samples': results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path, help='directory for the benchmark input and compiled ANEP packs')
    parser.add_argument('--prepare', type=Path, metavar='MIL_HWXC', help='only build the benchmark fixture')
    parser.add_argument('--tokens', type=int, default=513)
    parser.add_argument('--devices', nargs=2, default=['/dev/accel/accel0', '/dev/accel/accel1'])
    parser.add_argument('--rounds', type=int, default=5)
    args = parser.parse_args()
    if min(args.tokens, args.rounds) < 1:
        parser.error('--tokens and --rounds must be positive')
    if args.prepare:
        prepare(args.root, args.prepare, args.tokens)
    else:
        print(json.dumps(abba(args.root, args.devices, args.rounds), indent=2))


if __name__ == '__main__':
    main()
