# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""pooled.py: the pooled shares and positions quoted in the M6 first-call receipt, from hand-built records whose answers are known."""
import importlib.util
import pathlib

SCRIPT = (pathlib.Path(__file__).resolve().parent.parent
          / "receipts/2026-12-18-m6-dual-ane-first-call-stall-fresh-boot/scripts/pooled.py")
spec = importlib.util.spec_from_file_location("pooled", SCRIPT)
pooled = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pooled)


def rec(mode, engine, gap, first_cost_us, second_cost_us=5.0):
    return {"mode": mode, "engine": engine, "gap_ms": gap, "round": 0,
            "wall_ns": [int((first_cost_us + 300) * 1000), int((second_cost_us + 300) * 1000)], "reply_ns": [300_000, 300_000]}


def test_share_and_late_median_are_computed_over_the_selected_cells_only():
    recs = ([rec("P", 0, 22, 500)] * 3 + [rec("P", 0, 22, 5)] * 7      # 30 percent late, late median 500
            + [rec("P", 1, 22, 900)] * 10                                # engine 1: all late
            + [rec("P", 0, 2, 900)] * 10)                                # a gap below 5 ms is a separate group
    t = pooled.wake_tables(recs)
    assert t["mode P, engine 0, gaps 5 ms and up"] == {"n": 10, "share": 30.0, "late_median_us": 500.0}
    assert t["mode P, engine 1, gaps 5 ms and up"] == {"n": 10, "share": 100.0, "late_median_us": 900.0}
    assert t["mode P, gaps 0 and 2 ms"]["share"] == 100.0
    assert t["mode P, gaps 5 ms and up"]["n"] == 20 and t["mode P, gaps 5 ms and up"]["share"] == 65.0


def test_the_threshold_is_a_cost_strictly_over_100_us():
    t = pooled.wake_tables([rec("F", 0, 50, 100.0), rec("F", 0, 50, 100.5)])
    assert t["mode F, gaps 5 ms and up"]["share"] == 50.0


def test_the_5_ms_gap_belongs_to_the_long_band_and_the_22_ms_group_starts_at_22():
    t = pooled.wake_tables([rec("P", 0, 5, 500), rec("P", 0, 10, 500), rec("P", 0, 22, 5), rec("P", 0, 2, 5)])
    assert t["mode P, gaps 5 ms and up"]["n"] == 3 and t["mode P, gaps 0 and 2 ms"]["n"] == 1
    assert t["mode P, gaps 22 ms and up"] == {"n": 1, "share": 0.0, "late_median_us": 0.0}


def test_a_result_with_both_stats_settings_is_pooled_separately_and_one_without_is_not():
    both = [dict(rec("P", 0, 22, 5), stats=False)] * 2 + [dict(rec("P", 0, 22, 500), stats=True)] * 2  # the first record is a no-read one
    t = pooled.wake_tables(both)
    assert t["mode P, gaps 5 ms and up, stats read"]["share"] == 100.0
    assert t["mode P, gaps 5 ms and up, no stats read"]["share"] == 0.0
    assert not any(label.endswith("gaps 5 ms and up") and label.startswith("mode P") for label in t)  # no pooled-over-both row
    plain = pooled.wake_tables([rec("P", 0, 22, 500), rec("P", 0, 22, 5)])
    assert plain["mode P, gaps 5 ms and up"]["share"] == 50.0 and not any("stats" in label for label in plain)


def test_a_mode_with_no_record_in_a_group_is_absent_not_zero():
    t = pooled.wake_tables([rec("P", 0, 22, 5)])
    assert "mode N, gaps 5 ms and up" not in t


def block(first_d_late, last_d_late):
    def arm(kind, late):
        c = [300_000 + (900_000 if late else 0), 300_000]
        return {"arm": kind, "wall_ns": 1, "busy_ns": [1, 1], "jobs": [16, 16],
                "call_wall_ns": [[300_000, 300_000], c], "call_reply_ns": [[300_000, 300_000], [300_000, 300_000]]}
    return [arm("D", first_d_late), arm("S", False), arm("S", False), arm("D", last_d_late)]


def test_the_profile_positions_count_engine_1s_first_call_in_the_first_and_last_dual_arm():
    res = {"blocks": [block(False, True), block(False, True), block(True, True), block(False, False)]}
    p = pooled.profile_positions(res)
    assert p["first dual arm"] == {"late": 1, "n": 4}
    assert p["last dual arm"] == {"late": 3, "n": 4}


def test_the_late_median_of_the_profile_spikes_is_over_the_late_ones_only():
    res = {"blocks": [block(False, True), block(False, True), block(False, False)]}
    assert pooled.profile_positions(res)["last dual arm late median us"] == 900.0
