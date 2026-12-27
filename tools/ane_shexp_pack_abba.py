#!/usr/bin/env python3
"""Time H18G shared-expert compilation including ANEP packing, with exact output parity."""
import argparse
import hashlib
import json
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

from ane_shexp_build import MEASURED_SHAPES, PACKER, fingerprint, weight_paths


def snapshot(out):
    paths = sorted(out.glob('*.anep')) + sorted(out.glob('spec-*.json'))
    return {p.name: p.read_bytes() for p in paths}


def bench(root, compiler, rounds):
    # This is the same converter source, on a different path to exercise
    # the original two-CLI path without maintaining a second packer.
    external = root / 'external_hwx2anep.py'
    shutil.copyfile(PACKER, external)
    rng = np.random.default_rng(1052)
    for role, path in weight_paths(root, 0).items():
        weights = (rng.standard_normal(MEASURED_SHAPES[role]) * 0.02).astype('<f2')
        np.save(path, weights)
    script = Path(__file__).with_name('ane_shexp_build.py')
    report = {}
    for layout, flags, count in [('fused', [], 4), ('legacy', ['--legacy-tiles'], 48)]:
        timings = {'two_cli': [], 'single_pass': []}
        expected = None
        for trial, arm in enumerate(('two_cli', 'single_pass', 'single_pass', 'two_cli') * (rounds + 1)):
            out = root / f'{layout}-{trial}'
            command = [sys.executable, str(script), '--rows', '8', '--npy', str(root),
                       '--milc', str(compiler), '--out', str(out), *flags]
            if arm == 'two_cli':
                command += ['--hwx2anep', str(external)]
            start = time.perf_counter_ns()
            subprocess.run(command, check=True, stdout=subprocess.DEVNULL)
            elapsed = time.perf_counter_ns() - start
            result = snapshot(out)
            if len(result) != count + 1:
                raise RuntimeError(f'{layout}: expected {count} packs and the runner spec')
            if expected is None:
                expected = result
            if result != expected:
                raise RuntimeError(f'{layout}/{arm}: ANEP or runner spec changed')
            if trial >= 4:  # one untimed warm-up block
                timings[arm].append(elapsed)
            shutil.rmtree(out)
        medians = {arm: statistics.median(times) for arm, times in timings.items()}
        report[layout] = {'samples_ns': timings, 'median_ns': medians,
                          'speedup': medians['two_cli'] / medians['single_pass'],
                          'packs': count, 'bytes': sum(map(len, expected.values())),
                          'sha256': {k: hashlib.sha256(v).hexdigest() for k, v in expected.items()}}
    return {'kernel': platform.release(), 'machine': platform.machine(), 'rounds': rounds,
            'mil_hwxc_sha256': fingerprint(compiler), 'layouts': report}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--milc', required=True, type=Path)
    parser.add_argument('--rounds', default=5, type=int)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error('--rounds must be positive')
    with tempfile.TemporaryDirectory(prefix='ane-shexp-pack-abba-') as root:
        print(json.dumps(bench(Path(root), args.milc.resolve(), args.rounds), indent=2))


if __name__ == '__main__':
    main()
