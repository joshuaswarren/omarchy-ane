"""ane_list_overlap_sim: serial-vs-list overlap model, anchored to the wired-box receipts."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import ane_list_overlap_sim as sim  # noqa: E402

M1MAX = next(c for c in sim.CHIPS if c.chip == "m1max")
M6 = next(c for c in sim.CHIPS if c.chip == "m6")


def test_fixture_chain_intree_lands_on_the_measured_band():
    # receipts/2026-12-18-jw16-m1-exec-list: in-tree driver, 2-member
    # add -> matvec chain, SUBMIT_BATCH saved ~54%.
    r = sim.simulate(sim.preset("fixture-chain"), M1MAX, driver="intree")
    assert r["list_eligible"]
    assert 35.0 <= r["saving_pct"] <= 65.0
    assert r["list_wall_us"] < r["serial_wall_us"]


def test_fixture_chain_repo_driver_saves_only_the_round_trips():
    # Same receipt: under the persistent-iova repo driver the serial arm is
    # already lean (~58 us/member), so the batch saves only a few percent.
    r = sim.simulate(sim.preset("fixture-chain"), M1MAX, driver="repo")
    assert r["list_eligible"]
    assert r["saving_pct"] < 15.0
    assert r["saving_pct"] > 0.0


def test_mlp_pass_serial_wall_matches_the_measured_block_pass():
    # receipts/2026-12-23-jw16-mlp-busy-vs-wall: in-tree serial wall ~2.59 ms
    # over 20 members of ~52.5 us busy each.
    r = sim.simulate(sim.preset("mlp-pass"), M1MAX, driver="intree")
    assert 2000.0 <= r["serial_wall_us"] <= 3200.0


def test_mlp_pass_is_list_ineligible_and_that_is_the_finding():
    # 15 distinct programs over 20 members: over the 16-member cap AND with
    # repeats - the measured ~70 us/job idle is exactly where the batch
    # cannot reach under the session rule.
    r = sim.simulate(sim.preset("mlp-pass"), M1MAX, driver="repo")
    assert not r["list_eligible"]
    assert r["list_wall_us"] is None
    assert r["saving_pct"] is None


def test_a_batchable_block_removes_most_of_the_bubble():
    r = sim.simulate(sim.preset("mlp-block8"), M1MAX, driver="repo")
    assert r["list_eligible"]
    exec_sum = r["exec_sum_us"]
    assert r["list_bubble_us"] < 0.5 * r["serial_bubble_us"]
    assert r["list_wall_us"] - exec_sum == r["list_bubble_us"]


def test_link_edges_remove_the_transfer_residual():
    spec = {"members": [
        {"program": "a", "exec_us": 5.0, "io_kib": 4096},
        {"program": "b", "exec_us": 5.0, "io_kib": 0},
    ]}
    nolink = sim.simulate(sim._chain(spec), M1MAX, driver="repo")
    linked = sim.simulate(sim._chain({**spec, "links": [[0, 1]]}), M1MAX, driver="repo")
    assert nolink["list_wall_us"] > linked["list_wall_us"]
    # 4 MiB at 30 GB/s dwarfs a 5 us exec: without the link the staging
    # cannot hide under the producer and lands as residual bubble.
    assert linked["list_bubble_us"] < nolink["list_bubble_us"]


def test_serial_wall_is_never_below_the_list_wall():
    for chip in sim.CHIPS:
        for driver in ("intree", "repo"):
            r = sim.simulate(sim.preset("mlp-block8"), chip, driver=driver)
            assert r["list_wall_us"] <= r["serial_wall_us"]
            assert r["saving_pct"] >= 0.0


def test_every_chip_row_covers_m1_through_m6():
    chips = {c.chip for c in sim.CHIPS}
    assert "m1" in chips and "m6" in chips
    assert M6.verb == "EXEC_LIST"
    assert M6.engines == 2
    for c in sim.CHIPS:
        for key in ("serial_gap_us", "confine_us", "list_switch_us"):
            assert key in c.prov


def test_repeated_program_falls_back_serial():
    spec = {"members": [
        {"program": "same", "exec_us": 10.0, "io_kib": 8},
        {"program": "same", "exec_us": 10.0, "io_kib": 0},
    ]}
    r = sim.simulate(sim._chain(spec), M1MAX, driver="repo")
    assert not r["list_eligible"]


def test_bad_member_values_refuse():
    for bad in (float("nan"), -1.0, "fast"):
        try:
            sim.Member("p", bad, 0)
        except ValueError:
            pass
        else:
            raise AssertionError(f"exec_us {bad!r} accepted")


def test_non_adjacent_link_refuses():
    try:
        sim._chain({"members": [
            {"program": "a", "exec_us": 1.0, "io_kib": 1},
            {"program": "b", "exec_us": 1.0, "io_kib": 1},
            {"program": "c", "exec_us": 1.0, "io_kib": 0},
        ], "links": [[0, 2]]})
    except ValueError:
        pass
    else:
        raise AssertionError("non-adjacent link accepted")
