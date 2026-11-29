#!/usr/bin/env python3
"""Host checks for tools/gen_coverage_table.py. No device.

The tool reads data/ane-soc/*.json, emits the README's data-only chip table,
and --write/--check rewrites or validates the BEGIN/END block. ROOT and
README are module attributes, so a fabricated tree under tmp_path stands in
for the checkout.
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import gen_coverage_table as gct  # noqa: E402

BEGIN, END = gct.BEGIN, gct.END


def tree(tmp_path, monkeypatch, chips):
    """chips: {soc: (internal_v, n_boards, has_overlay)}."""
    monkeypatch.setattr(gct, "ROOT", tmp_path)
    monkeypatch.setattr(gct, "README", tmp_path / "README.md")
    (tmp_path / "data/ane-soc").mkdir(parents=True)
    (tmp_path / "packaging/dt").mkdir(parents=True)
    for soc, (v, nb, ov) in chips.items():
        (tmp_path / f"data/ane-soc/{soc}.json").write_text(json.dumps(
            {"soc": soc, "generation": {"v": v}, "boards": [0] * nb}))
        if ov:
            (tmp_path / f"packaging/dt/{soc}-ane-dataonly.dts").write_text("")


class TestTable:
    def test_rows_sorted_with_overlay_flag(self, tmp_path, monkeypatch):
        tree(tmp_path, monkeypatch,
             {"t8132": ("h17", 2, True), "t8103": ("h13", 1, False)})
        t = gct.table()
        lines = t.splitlines()
        assert lines[0] == "| SoC | Internal | Boards | Overlay |"
        assert "| T8103 | h13 | 1 | no |" in t
        assert "| T8132 | h17 | 2 | yes |" in t
        # Sorted by data filename, so t8103 before t8132.
        assert t.index("T8103") < t.index("T8132")

    def test_missing_generation_v_is_unknown(self, tmp_path, monkeypatch):
        tree(tmp_path, monkeypatch, {"t6000": (None, 3, False)})
        assert "| T6000 | unknown | 3 | no |" in gct.table()

    def test_empty_data_dir(self, tmp_path, monkeypatch):
        tree(tmp_path, monkeypatch, {})
        assert gct.table() == "No chip has a data file yet.\n"

    def test_print_mode_returns_zero(self, tmp_path, monkeypatch, capsys):
        tree(tmp_path, monkeypatch, {"t8103": ("h13", 1, False)})
        assert gct.main([]) == 0
        assert "| T8103 |" in capsys.readouterr().out


class TestCheckWrite:
    def readme(self, tmp_path, body="placeholder\n"):
        (tmp_path / "README.md").write_text(
            f"top\n{BEGIN}\n{body}{END}\nbottom\n")

    def test_no_block_is_rc1(self, tmp_path, monkeypatch, capsys):
        tree(tmp_path, monkeypatch, {"t8103": ("h13", 1, False)})
        (tmp_path / "README.md").write_text("no markers here\n")
        assert gct.main(["--check"]) == 1
        assert "no <!-- BEGIN" in capsys.readouterr().err

    def test_stale_check_then_write_then_clean(self, tmp_path, monkeypatch, capsys):
        tree(tmp_path, monkeypatch, {"t8103": ("h13", 1, True)})
        self.readme(tmp_path, "old row\n")
        assert gct.main(["--check"]) == 1
        assert "stale" in capsys.readouterr().err
        assert gct.main(["--write"]) == 0
        assert gct.main(["--check"]) == 0
        assert "ok" in capsys.readouterr().out

    def test_write_preserves_text_outside_markers(self, tmp_path, monkeypatch):
        tree(tmp_path, monkeypatch, {"t8103": ("h13", 1, False)})
        self.readme(tmp_path)
        assert gct.main(["--write"]) == 0
        text = (tmp_path / "README.md").read_text()
        assert text.startswith("top\n")
        assert text.endswith(f"{END}\nbottom\n")
        assert "| T8103 | h13 | 1 | no |" in text

    def test_fresh_table_is_check_ok(self, tmp_path, monkeypatch):
        tree(tmp_path, monkeypatch, {"t8103": ("h13", 1, False)})
        self.readme(tmp_path, gct.table())
        assert gct.main(["--check"]) == 0
