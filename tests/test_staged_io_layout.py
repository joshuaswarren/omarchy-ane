"""A staged ANEC plan must allocate the span its native tiler clears."""

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("staged_io_layout", ROOT / "tools/staged-qwen/io_layout.py")
layout = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(layout)


@pytest.mark.parametrize(
    ("n", "c", "plane", "batch_stride", "old_tiles", "packed_bytes", "tiles"),
    [
        (1, 2, 12288, 0, 1, 24576, 2),
        (1, 2, 16384, 16384, 1, 32768, 2),
        (1, 2, 8192, 32768, 1, 32768, 2),
        (2, 2, 8192, 16384, 3, 32768, 3),
    ],
    ids=["singleton-zero-pitch", "singleton-short-pitch", "singleton-larger-pitch", "batched-tile-floor"],
)
def test_plan_and_apply_allocate_the_padded_surface(
    tmp_path, monkeypatch, n, c, plane, batch_stride, old_tiles, packed_bytes, tiles,
):
    # Model a parsed HWX surface. For the first case the logical rows fit in
    # one tile, but ane_tile clears both padded channel planes in full.
    surface = {
        "name": "input", "apple_channel": 4, "role": "in", "dims": "nchw",
        "shape": [n, c, 1, 16], "strides": [batch_stride, plane, 64, 2],
        "element_size": 2, "section_bytes": n * c * plane,
    }
    monkeypatch.setattr(layout, "parse_hwx", lambda _: ([surface], b""))
    anec_fmt = str(tmp_path / "prog_%03d.anec")
    path = Path(anec_fmt % 0)
    header = {
        "size": layout.ANEC_HEADER_SIZE, "td_size": 0, "td_count": 0,
        "tsk_size": 0, "krn_size": 0, "src_count": 1, "dst_count": 0,
        "tiles": [0] * layout.TILE_COUNT, "nchw": [[0] * 6 for _ in range(layout.TILE_COUNT)],
    }
    header["tiles"][4] = old_tiles
    path.write_bytes(layout.header_bytes(header).ljust(layout.ANEC_HEADER_SIZE, b"\0"))
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"programs": [{"srcs": [{"port": "input"}], "dsts": [], "states": []}]}))
    out = tmp_path / "layout.json"
    layout.plan(SimpleNamespace(export=tmp_path, anec=anec_fmt, hwx=str(tmp_path / "prog_%03d.hwx"), out=out))
    row, = json.loads(out.read_text())["programs"][0]["surfaces"]
    assert row["packed_bytes"] == packed_bytes
    assert row["tiles"] == tiles
    assert row["nchw"] == [n, c, 1, 16, plane, 64]

    layout.apply(SimpleNamespace(plan=out, export=tmp_path, anec=anec_fmt))
    applied, _, _ = layout.read_anec_header(path)
    assert applied["nchw"][4] == row["nchw"]
    assert applied["tiles"][4] == tiles
    assert applied["tiles"][4] << layout.TILE_SHIFT >= n * c * plane
    assert json.loads(manifest.read_text())["programs"][0]["src_channels"] == [4]


def test_short_batch_pitch_is_never_ignored_for_multiple_batches():
    surface = {"name": "input", "dims": "nchw", "shape": [2, 2, 1, 16],
               "strides": [8192, 8192, 64, 2], "element_size": 2}
    with pytest.raises(ValueError, match="not expressible as ANEC nchw"):
        layout.anec_geometry(surface)
