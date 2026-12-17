"""ane_spin_ab: pooled and block-paired comparison of the M6 completion-wait spin settings."""
import json
import os
import random
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import ane_spin_ab as sa  # noqa: E402

TOOL = os.path.join(os.path.dirname(__file__), "..", "tools", "ane_spin_ab.py")


def block(spin, single_us, dual_us, pairs=6, parity=True):
    return {
        "spin": spin,
        "dual_pairs": [{"single_ns": int(single_us * 1000), "dual_ns": int(dual_us * 1000)} for _ in range(pairs)],
        "dual_parity": {"eng0": {"identical": parity}, "eng1": {"identical": parity}},
    }


def abba(penalty_single, penalty_dual, drift=0.0, rounds=2, seed=1):
    """Blocks in 512,0,0,512 order. spin 0 adds a fixed fraction on top of a base; drift is a linear creep per block."""
    rnd = random.Random(seed)
    out, i = [], 0
    for _ in range(rounds):
        for spin in (512, 0, 0, 512):
            f = 1 + (penalty_single if spin == 0 else 0)
            g = 1 + (penalty_dual if spin == 0 else 0)
            d = 1 + drift * i
            out.append(block(spin, 10000 * f * d * (1 + rnd.uniform(-0.002, 0.002)), 5000 * g * d))
            i += 1
    return out


def test_pooled_ratio_per_spin_value():
    s = sa.summarize(abba(0.10, 0.04))
    assert abs(s["arms"][0]["single_med_us"] / s["arms"][512]["single_med_us"] - 1.10) < 0.01
    assert abs(s["arms"][0]["dual_med_us"] / s["arms"][512]["dual_med_us"] - 1.04) < 0.01
    assert s["arms"][512]["n_blocks"] == 4 and s["arms"][0]["n_blocks"] == 4


def test_abba_cancels_linear_drift():
    # no real effect, 3% creep per block: pooled medians differ, the adjacent-pair estimate must not
    s = sa.summarize(abba(0.0, 0.0, drift=0.03))
    assert abs(s["paired"][0]["single_pct"]) < 1.0


def test_paired_estimate_beats_pooled_on_alternating_order_with_drift():
    # 512,0,512,0,512,0 with 10% creep per block and no real effect: a pooled median would read about +10%
    blocks = [block(spin, 10000 * (1 + 0.10 * i), 5000 * (1 + 0.10 * i)) for i, spin in enumerate((512, 0, 512, 0, 512, 0))]
    s = sa.summarize(blocks)
    assert abs(s["paired"][0]["single_pct"]) < 2.0
    assert s["arms"][0]["single_med_us"] / s["arms"][512]["single_med_us"] > 1.05


def test_paired_estimate_sees_the_effect_through_drift():
    s = sa.summarize(abba(0.10, 0.0, drift=0.03))
    assert 8.0 < s["paired"][0]["single_pct"] < 12.0
    assert abs(s["paired"][0]["dual_pct"]) < 1.0


def test_sign_share_counts_blocks_where_the_setting_is_slower():
    s = sa.summarize(abba(0.10, 0.0))
    assert s["paired"][0]["single_slower_blocks"] == s["paired"][0]["n_pairs"]
    s = sa.summarize(abba(0.0, 0.0, seed=3))
    assert s["paired"][0]["single_slower_blocks"] < s["paired"][0]["n_pairs"]


def test_digest_mismatch_is_refused():
    blocks = abba(0.0, 0.0)
    blocks[3]["dual_parity"]["eng1"]["identical"] = False
    try:
        sa.summarize(blocks)
    except sa.SpinError as e:
        assert "parity" in str(e)
    else:
        raise AssertionError("a block with a digest mismatch must be refused")


def test_baseline_must_be_present():
    try:
        sa.summarize([block(0, 10000, 5000), block(64, 10000, 5000)])
    except sa.SpinError as e:
        assert "512" in str(e)
    else:
        raise AssertionError("no baseline block")


def test_cli_reads_block_files_and_prints_a_table(tmp_path):
    paths = []
    for i, b in enumerate(abba(0.10, 0.04)):
        p = tmp_path / f"b{i:02d}-{b['spin']}.json"
        p.write_text(json.dumps(b))
        paths.append(str(p))
    r = subprocess.run([sys.executable, TOOL, "--baseline", "512", *paths], capture_output=True, text=True, check=False)
    assert r.returncode == 0, r.stderr
    assert "spin 0" in r.stdout and "spin 512" in r.stdout and "paired" in r.stdout
