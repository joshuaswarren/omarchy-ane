#!/usr/bin/env python3
"""Host-only positive controls and mutations for the required kernel gate."""
import hashlib
import struct
import tempfile
import unittest
from pathlib import Path

from ane_kernel_spec import ROOT, check, workspace


class KernelSpec(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.spec = self.root / 'budget.tsv'
        self.kernel = self.root / 'add.anec'
        self.paths = {self.kernel.name}
        self.data = bytearray((ROOT / 'fixtures/h13-anec/add/program-0.anec').read_bytes())
        self.pin()

    def pin(self):
        self.kernel.write_bytes(self.data)
        digest = hashlib.sha256(self.data).hexdigest()
        self.spec.write_text(f'add.anec\t0\t3\t{digest}\n')

    def test_at_limit_and_stale_evidence(self):
        check(self.root, self.paths, self.spec)
        self.data[-1] ^= 1
        self.kernel.write_bytes(self.data)
        with self.assertRaisesRegex(ValueError, 'SHA-256 changed'):
            check(self.root, self.paths, self.spec)

    def test_scratch_growth_with_unchanged_occupancy_and_new_digest(self):
        struct.pack_into('<II', self.data, 0x28 + 3 * 4, 1, 0)
        self.pin()
        with self.assertRaisesRegex(ValueError, 'spill 1/0, occupancy 3/3'):
            check(self.root, self.paths, self.spec)

    def test_occupancy_growth_without_spill(self):
        struct.pack_into('<I', self.data, 0x28 + 4 * 4, 2)
        self.pin()
        with self.assertRaisesRegex(ValueError, 'spill 0/0, occupancy 4/3'):
            check(self.root, self.paths, self.spec)

    def test_missing_extra_empty_or_duplicate_evidence(self):
        row = self.spec.read_text()
        for paths, spec in [(set(), ''), (set(), row), (self.paths, ''),
                            (self.paths | {'new.hwx'}, row), (self.paths, row * 2)]:
            with self.subTest(paths=paths, spec=spec), self.assertRaises(ValueError):
                self.spec.write_text(spec)
                check(self.root, paths, self.spec)

    def test_unreadable_kernel_even_with_matching_digest(self):
        self.data = self.data[:32]
        self.pin()
        with self.assertRaisesRegex(ValueError, 'add.anec'):
            check(self.root, self.paths, self.spec)

    def test_hwx_scratch_and_per_surface_rounding(self):
        data = (ROOT / 'tests/fixtures/h18-matvec/program-0.hwx').read_bytes()
        # 32 KiB scratch + 32, 8, 8 KiB I/O; each small surface gets a tile.
        self.assertEqual(workspace('.hwx', data), (2, 6))

    def test_anep_embedded_data_must_fit_and_not_overlap(self):
        data = bytearray((ROOT / 'tests/fixtures/h18-relu/pack.anep').read_bytes())
        self.assertEqual(workspace('.anep', data), (0, 4))
        first_payload = struct.unpack_from('<Q', data, 32 + 16)[0]
        for offset, length in [(16, 1), (first_payload, 1), (len(data), 1),
                               (first_payload, 0), (first_payload, 32769)]:
            with self.subTest(offset=offset, length=length), self.assertRaises(ValueError):
                struct.pack_into('<QQ', data, 32 * (1 + 6) + 16, offset, length)
                workspace('.anep', data)

    def test_anep_scratch_and_unknown_direction(self):
        data = bytearray((ROOT / 'tests/fixtures/h18-relu/pack-plain.anep').read_bytes())
        self.assertEqual(workspace('.anep', data), (0, 4))
        direction = 32 * (1 + 6) + 4
        struct.pack_into('<I', data, direction, 2)
        self.assertEqual(workspace('.anep', data), (2, 4))
        struct.pack_into('<I', data, direction, 3)
        with self.assertRaisesRegex(ValueError, 'invalid ANEP buffer'):
            workspace('.anep', data)


if __name__ == '__main__':
    unittest.main()
