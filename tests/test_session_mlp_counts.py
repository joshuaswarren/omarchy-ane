"""tools/qwen4/session_mlp_plan.py and session_mlp.py refuse a zero or negative --blocks / --rounds
before any session or measurement work (no device, no libane, no real packs)."""
import sys
from pathlib import Path

import pytest

QWEN4 = Path(__file__).resolve().parents[1] / "tools" / "qwen4"
sys.path.insert(0, str(QWEN4))
sys.path.insert(0, str(QWEN4.parent))

import session_mlp  # noqa: E402
import session_mlp_plan  # noqa: E402


@pytest.mark.parametrize("flag", ["--blocks", "--rounds"])
@pytest.mark.parametrize("value", ["0", "-2"])
def test_plan_refuses_bad_counts(monkeypatch, flag, value):
    # --blocks 0 left `spans` empty, so the pass print divided
    # stamps[-1][0] by blocks -> ZeroDivisionError; --rounds 0 wrote a
    # DONE receipt over an empty stamps list.
    monkeypatch.setattr(
        sys, "argv", ["session_mlp_plan.py", "bin", "base", "x.npy", flag, value])
    with pytest.raises(SystemExit):
        session_mlp_plan.main()


@pytest.mark.parametrize("flag", ["--blocks", "--rounds"])
@pytest.mark.parametrize("value", ["0", "-2"])
def test_mlp_refuses_bad_counts(monkeypatch, flag, value):
    # --rounds 0 wrote `final_out = None` to --save-out (TypeError) or a
    # silently empty stamps receipt; --blocks 0 built an empty call plan.
    monkeypatch.setattr(
        sys, "argv", ["session_mlp.py", "bin", "base", "x.npy", flag, value])
    with pytest.raises(SystemExit):
        session_mlp.main()
