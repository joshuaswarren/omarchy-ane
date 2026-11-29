#!/usr/bin/env python3
"""Host checks for tools/anec_compare.py. ANEC packages are fabricated:
0x1000 header (content, first_task, task_count, stream_size, const_size,
input_count, version + 32-tile table at 0x28) + aligned stream + constants.
"""

import struct
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import anec_compare as ac  # noqa: E402

H = 0x1000


def package(stream=b"", constants=b"", task_count=1, first_task=0x40,
            input_count=2, version=7, tiles=None, extra_header=b""):
    """Build one ANEC blob matching the layout parse_anec reads."""
    stream_pad = (len(stream) + 63) // 64 * 64
    content = stream_pad + len(constants)
    hdr = bytearray(H)
    struct.pack_into("<QIIQQII", hdr, 0, content, first_task, task_count,
                     len(stream), len(constants), input_count, version)
    t = tiles or [content // 0x4000] + [0] * 31
    struct.pack_into(f"<{ac.CHANNEL_COUNT}I", hdr, ac.TILE_TABLE_OFFSET, *t)
    return bytes(hdr) + stream + b"\0" * (stream_pad - len(stream)) + constants


def pkg(stream=b"S" * 64, const=b"K" * 128, **kw):
    return package(stream, const, **kw)


class TestParse:
    def test_round_trip(self):
        info = ac.parse_anec(pkg(task_count=3, input_count=4, version=9))
        assert info["task_count"] == 3 and info["input_count"] == 4
        assert info["version"] == 9
        assert info["stream_bytes"] == 64 and info["constant_bytes"] == 128

    def test_short_file(self):
        with pytest.raises(ac.AnecError, match="shorter"):
            ac.parse_anec(b"\0" * 100)

    def test_content_mismatch(self):
        blob = bytearray(pkg())
        struct.pack_into("<Q", blob, 0, 9999)  # wrong content size
        with pytest.raises(ac.AnecError, match="content size"):
            ac.parse_anec(bytes(blob))

    def test_truncated_body(self):
        blob = pkg()
        hdr, body = blob[:H], blob[H:]
        hdr = bytearray(hdr)
        struct.pack_into("<Q", hdr, 0, 10_000_000)  # claims more than file
        # also need the stream/const sizes consistent: adjust so parse reaches the length check
        with pytest.raises(ac.AnecError):
            ac.parse_anec(bytes(hdr) + body)


class TestCompare:
    def test_identical(self):
        a = ac.parse_anec(pkg())
        r = ac.compare(a, a)
        assert all(r[k] for k in ("counts_equal", "stream_equal",
                                  "constants_equal", "constants_contained",
                                  "tiles_equal"))

    def test_different_stream(self):
        a = ac.parse_anec(pkg(stream=b"A" * 64))
        b = ac.parse_anec(pkg(stream=b"B" * 64))
        r = ac.compare(a, b)
        assert not r["stream_equal"] and not r["counts_equal"] is False
        assert r["constants_equal"]

    def test_constants_contained_not_equal(self):
        inner = b"K" * 64
        a = ac.parse_anec(pkg(const=inner))
        b = ac.parse_anec(pkg(const=b"XX" + inner + b"YY"))
        r = ac.compare(a, b)
        assert not r["constants_equal"]
        assert r["constants_contained"]

    def test_tiles_index0_skipped(self):
        ta = [111] + [5] * 10 + [0] * 21
        tb = [999] + [5] * 10 + [0] * 21
        a = ac.parse_anec(pkg(tiles=ta))
        b = ac.parse_anec(pkg(tiles=tb))
        assert ac.compare(a, b)["tiles_equal"]

    def test_tiles_differ(self):
        a = ac.parse_anec(pkg(tiles=[1, 0, 7] + [0] * 29))
        b = ac.parse_anec(pkg(tiles=[1, 0, 9] + [0] * 29))
        assert not ac.compare(a, b)["tiles_equal"]


def run_tool(*argv):
    return subprocess.run([sys.executable, str(ROOT / "tools/anec_compare.py"),
                           *[str(a) for a in argv]],
                          capture_output=True, text=True)


class TestMain:
    def test_equal_rc0(self, tmp_path):
        pa, pb = tmp_path / "a.anec", tmp_path / "b.anec"
        pa.write_bytes(pkg())
        pb.write_bytes(pkg())
        r = run_tool(pa, pb)
        assert r.returncode == 0
        assert "stream_equal: True" in r.stdout

    def test_diff_rc1(self, tmp_path):
        pa, pb = tmp_path / "a.anec", tmp_path / "b.anec"
        pa.write_bytes(pkg(stream=b"A" * 64))
        pb.write_bytes(pkg(stream=b"B" * 64))
        r = run_tool(pa, pb)
        assert r.returncode == 1

    def test_constants_equal_flag(self, tmp_path):
        pa, pb = tmp_path / "a.anec", tmp_path / "b.anec"
        pa.write_bytes(pkg(stream=b"A" * 64))
        pb.write_bytes(pkg(stream=b"B" * 64))
        r = run_tool(pa, pb, "--constants-equal")
        assert r.returncode == 0  # constants identical even though stream differs

    def test_bad_file_rc2(self, tmp_path):
        pa, pb = tmp_path / "a.anec", tmp_path / "b.anec"
        pa.write_bytes(b"junk")
        pb.write_bytes(pkg())
        r = run_tool(pa, pb)
        assert r.returncode == 2

    def test_json_output(self, tmp_path):
        pa, pb = tmp_path / "a.anec", tmp_path / "b.anec"
        pa.write_bytes(pkg(tiles=[1, 0, 0, 3] + [0] * 28))
        pb.write_bytes(pa.read_bytes())
        r = run_tool(pa, pb, "--json")
        import json
        doc = json.loads(r.stdout)
        assert doc["a"]["channels_with_tiles"] == [3]
        assert doc["compare"]["counts_equal"] is True
