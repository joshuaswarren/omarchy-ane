#!/usr/bin/env python3
"""Host checks for tools/gen_coverage_table.py: the README data-only
chip table. The data root and README are fabricated under tmp_path so
each check is deterministic and the real README is never touched."""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import gen_coverage_table as gct

BEGIN = "<!-- BEGIN DATA-ONLY TABLE -->"
END = "<!-- END DATA-ONLY TABLE -->"


def make_root(tmp_path, socs):
    """Fabricate a data root: {soc: (gen_v, n_boards, has_overlay)}."""
    data = tmp_path / "data" / "ane-soc"
    data.mkdir(parents=True)
    for soc, (gen_v, n_boards, overlay) in socs.items():
        (data / f"{soc}.json").write_text(json.dumps({
            "soc": soc,
            "generation": {"v": gen_v},
            "boards": [{"id": i} for i in range(n_boards)],
        }))
        if overlay:
            d = tmp_path / "packaging" / "dt"
            d.mkdir(parents=True, exist_ok=True)
            (d / f"{soc}-ane-dataonly.dts").write_text("/ {};\n")
    return tmp_path


def test_table_rows(tmp_path, monkeypatch):
    root = make_root(tmp_path, {
        "t6000": (3, 2, True),
        "t8103": (None, 1, False),
    })
    monkeypatch.setattr(gct, "ROOT", root)
    out = gct.table()
    assert out.startswith("| SoC | Internal | Boards | Overlay |")
    assert "| T6000 | 3 | 2 | yes |" in out
    # generation.v absent renders "unknown", missing overlay is "no"
    assert "| T8103 | unknown | 1 | no |" in out


def test_table_empty(tmp_path, monkeypatch):
    (tmp_path / "data" / "ane-soc").mkdir(parents=True)
    monkeypatch.setattr(gct, "ROOT", tmp_path)
    assert gct.table() == "No chip has a data file yet.\n"


def readme_for(table_text):
    return f"head\n{BEGIN}\n{table_text}{END}\ntail\n"


def test_check_fresh_and_stale(tmp_path, monkeypatch, capsys):
    root = make_root(tmp_path, {"t6000": (3, 2, True)})
    monkeypatch.setattr(gct, "ROOT", root)
    readme = tmp_path / "README.md"
    monkeypatch.setattr(gct, "README", readme)

    readme.write_text(readme_for(gct.table()))
    assert gct.main(["--check"]) == 0
    assert "ok" in capsys.readouterr().out

    readme.write_text(readme_for("| SoC | --- |\n| STALE |\n"))
    assert gct.main(["--check"]) == 1
    assert "stale" in capsys.readouterr().err


def test_check_no_markers(tmp_path, monkeypatch, capsys):
    root = make_root(tmp_path, {"t6000": (3, 2, True)})
    monkeypatch.setattr(gct, "ROOT", root)
    readme = tmp_path / "README.md"
    readme.write_text("no markers here\n")
    monkeypatch.setattr(gct, "README", readme)
    assert gct.main(["--check"]) == 1
    assert "no <!-- BEGIN" in capsys.readouterr().err


def test_write_preserves_head_and_tail(tmp_path, monkeypatch):
    root = make_root(tmp_path, {"t6000": (3, 2, True)})
    monkeypatch.setattr(gct, "ROOT", root)
    readme = tmp_path / "README.md"
    readme.write_text(readme_for("| OLD |\n"))
    monkeypatch.setattr(gct, "README", readme)
    assert gct.main(["--write"]) == 0
    text = readme.read_text()
    assert text.startswith("head\n")
    assert text.endswith("tail\n")
    assert "| T6000 | 3 | 2 | yes |" in text
    assert "| OLD |" not in text
    # a fresh --check now passes
    assert gct.main(["--check"]) == 0


def test_default_prints_table(tmp_path, monkeypatch, capsys):
    root = make_root(tmp_path, {"t6000": (3, 2, True)})
    monkeypatch.setattr(gct, "ROOT", root)
    assert gct.main([]) == 0
    out = capsys.readouterr().out
    assert "| T6000 | 3 | 2 | yes |" in out
