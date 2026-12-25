# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""ane_chain_list_ab drives a real session binary; these tests run it against a fake one that speaks the same
line protocol, logs what it was sent, and answers with timings that depend on the serial pin."""
import json
import os
import pathlib
import stat
import subprocess
import sys
import time

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import ane_chain_list_ab as ab  # noqa: E402

FAKE = r'''#!/usr/bin/env python3
import os, sys
log = open(os.environ["FAKE_LOG"], "a")
serial = os.environ.get("ANE_SESSION_CHAIN_SERIAL") == "1"
bad = os.environ.get("FAKE_BAD") or ""
armed = False
out = sys.stdout.buffer
inp = sys.stdin.buffer
while True:
    line = inp.readline().decode().strip()
    if not line:
        break
    w = line.split()
    log.write(("serial " if serial else "list ") + line + "\n"); log.flush()
    if w[0] == "LINK":
        # which "<dir> <pos>" edges the fake accepts; the real session refuses an edge whose tile sizes differ
        ok = f"{w[4]} {w[5]}" in os.environ.get("FAKE_LINK_OK", "out 0").split(",")
        if bad == "weirdlink":
            out.write(b"OK LINKED-ISH\n"); out.flush(); continue
        out.write((f"OK LINK {w[1]} {w[2]}\n" if ok else f"ERR LINK {w[1]} tile-bytes-differ\n").encode()); out.flush()
    elif w[0] == "LOADIDX":
        # the real reply carries more fields: OK LOADIDX <name> <n_in> <n_out>
        out.write(f"OK {w[0]} {w[1]} 2 1\n".encode()); out.flush()
    elif w[0] == "CHAIN":
        payload = inp.read(int(os.environ["FAKE_IN"]))
        armed = True
        if bad == "hang":
            import time; time.sleep(30)
        if bad == "err":
            out.write(b"ERR CHAIN exec-failed\n"); out.flush(); continue
        if bad == "shortexec":
            out.write(b"OK CHAIN\n"); out.flush(); continue
        if bad == "badlen":
            out.write(b"OK CHAIN 115 notanumber\n"); out.flush(); continue
        if bad == "neglen":
            out.write(b"OK CHAIN 115 -4\n"); out.flush(); continue
        if bad == "short":
            out.write(b"OK CHAIN 115 999\n"); out.flush()
            out.write(b"abc"); out.flush(); break
        body = bytes((b + 1) & 255 for b in payload[:8]) + (b"X" if bad == "diverge" and not serial else b"Y")
        ex = "nan-not" if bad == "badexec" else (250 if serial else 115)
        if bad == "wrongverb":
            out.write(f"OK CHAINR {ex} {len(body)}\n".encode()); out.flush()
            out.write(body); out.flush(); continue
        out.write(f"OK CHAIN {ex} {len(body)}\n".encode()); out.flush()
        import time; time.sleep(float(os.environ.get("FAKE_SLEEP", "0")))  # the payload trails the header
        out.write(body); out.flush()
    elif w[0] == "CHAINR":
        if not armed:
            out.write(b"ERR CHAINR not-armed\n"); out.flush(); continue
        body = bytes(range(8)) + b"Y"
        out.write(f"OK CHAINR {150 if serial else 60} {len(body)}\n".encode() + body); out.flush()
    elif w[0] == "QUIT":
        out.write(b"OK QUIT\n"); out.flush()
        break
'''


@pytest.fixture
def fake(tmp_path, monkeypatch):
    p = tmp_path / "fake-session"
    p.write_text(FAKE)
    p.chmod(p.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "log"
    log.write_text("")
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("FAKE_IN", str(ab.IN_BYTES))
    return p, log


def lines(log):
    return log.read_text().splitlines()


def test_a_chain_arm_loads_two_programs_arms_once_and_repeats_chain_with_the_payload(fake):
    p, log = fake
    s = ab.run_arm([str(p)], ab.Cfg(reuse=False, link=False), serial=False, repeats=3)
    ls = lines(log)
    assert [x.split()[1] for x in ls] == ["LOADIDX", "LOADIDX", "CHAIN", "CHAIN", "CHAIN", "CHAIN", "QUIT"]
    assert len(s["wall_us"]) == 3 and s["exec_us"] == [115, 115, 115]
    assert all(w > 0 for w in s["wall_us"])


def test_a_reuse_arm_repeats_chainr_after_one_arming_chain(fake):
    p, log = fake
    s = ab.run_arm([str(p)], ab.Cfg(reuse=True, link=False), serial=False, repeats=2)
    assert [x.split()[1] for x in lines(log)] == ["LOADIDX", "LOADIDX", "CHAIN", "CHAINR", "CHAINR", "QUIT"]
    assert s["exec_us"] == [60, 60]


def test_a_load_reply_with_extra_fields_is_not_mistaken_for_a_payload_length(fake):
    # the real session answers LOADIDX with "OK LOADIDX a 2 1": reading the 4th token as a payload length hangs the pair forever
    p, log = fake
    s = ab.run_arm([str(p)], ab.Cfg(reuse=False, link=True), serial=False, repeats=1)
    assert s["exec_us"] == [115]


def test_probe_takes_the_first_edge_the_session_accepts(fake, monkeypatch):
    p, log = fake
    monkeypatch.setenv("FAKE_LINK_OK", "in 0,in 1")
    edge, replies = ab.probe_edges([str(p)])
    assert edge == "in 0"
    assert replies["out 0"].startswith("ERR LINK") and replies["in 0"].startswith("OK LINK")


def test_probe_finding_no_edge_returns_none_with_every_refusal_recorded(fake, monkeypatch):
    p, _ = fake
    monkeypatch.setenv("FAKE_LINK_OK", "none")
    edge, replies = ab.probe_edges([str(p)])
    assert edge is None
    assert set(replies) == {"out 0", "in 0", "in 1"} and all("tile-bytes-differ" in r for r in replies.values())




def test_a_reply_for_the_other_verb_is_not_an_answer(fake, monkeypatch):
    """The reply check was a prefix match: "OK CHAINR" answered a CHAIN call and its
    exec_us landed in the wrong arm's timings."""
    p, _ = fake
    monkeypatch.setenv("FAKE_BAD", "wrongverb")
    with pytest.raises(RuntimeError, match="CHAIN a b"):
        ab.run_arm([str(p)], ab.Cfg(reuse=False, link=False), serial=False, repeats=1)


def test_a_reply_without_exec_us_is_refused_not_an_index_error(fake, monkeypatch):
    """"OK CHAIN" alone used to raise IndexError where every other bad reply is RuntimeError."""
    p, _ = fake
    monkeypatch.setenv("FAKE_BAD", "shortexec")
    with pytest.raises(RuntimeError, match="exec_us is not an integer"):
        ab.run_arm([str(p)], ab.Cfg(reuse=False, link=False), serial=False, repeats=1)


def test_probe_does_not_accept_a_reply_that_only_prefixed_ok_link(fake, monkeypatch):
    """"OK LINKED-ISH" startswith "OK LINK"; the edge probe took it as an accepted edge."""
    p, _ = fake
    monkeypatch.setenv("FAKE_BAD", "weirdlink")
    edge, replies = ab.probe_edges([str(p)])
    assert edge is None and all(r == "OK LINKED-ISH" for r in replies.values())


def test_a_link_arm_uses_the_probed_edge(fake, monkeypatch):
    p, log = fake
    monkeypatch.setenv("FAKE_LINK_OK", "in 1")
    ab.run_arm([str(p)], ab.Cfg(reuse=False, link=True), serial=False, repeats=1, edge="in 1")
    assert any(x.endswith("LINK b 0 a in 1") for x in lines(log))


def test_cli_without_a_valid_edge_times_only_the_unlinked_configs_and_records_why(fake, tmp_path, monkeypatch):
    p, _ = fake
    monkeypatch.setenv("FAKE_LINK_OK", "none")
    out = tmp_path / "r.json"
    r = subprocess.run([sys.executable, str(ROOT / "tools/ane_chain_list_ab.py"), "--session", str(p), "--repeats", "3",
                        "--rounds", "1", "--out", str(out)], capture_output=True, text=True, env=os.environ)
    assert r.returncode == 0, r.stdout + r.stderr
    d = json.loads(out.read_text())
    assert set(d["configs"]) == {"chain", "chainr"}
    assert d["link_edge"] is None and "tile-bytes-differ" in d["link_probe"]["out 0"]


def test_a_link_arm_sends_the_link_command_before_the_first_chain(fake):
    p, log = fake
    ab.run_arm([str(p)], ab.Cfg(reuse=False, link=True), serial=False, repeats=1)
    assert [x.split()[1] for x in lines(log)][:4] == ["LOADIDX", "LOADIDX", "LINK", "CHAIN"]
    assert any(x.endswith("LINK b 0 a out 0") for x in lines(log))  # the default edge
    ab.run_arm([str(p)], ab.Cfg(reuse=False, link=False), serial=False, repeats=1)
    assert [x.split()[1] for x in lines(log)].count("LINK") == 1


def test_only_the_serial_arm_pins_the_session_to_serial(fake):
    p, log = fake
    s = ab.run_arm([str(p)], ab.Cfg(reuse=False, link=False), serial=True, repeats=1)
    assert s["exec_us"] == [250] and lines(log)[0].startswith("serial ")
    ab.run_arm([str(p)], ab.Cfg(reuse=False, link=False), serial=False, repeats=1)
    assert lines(log)[-1].startswith("list ")


def test_a_pin_inherited_from_the_callers_environment_never_leaks_into_the_list_arm(fake, monkeypatch):
    p, log = fake
    monkeypatch.setenv("ANE_SESSION_CHAIN_SERIAL", "1")
    s = ab.run_arm([str(p)], ab.Cfg(reuse=False, link=False), serial=False, repeats=1)
    assert s["exec_us"] == [115]


def test_wall_time_covers_the_payload_that_trails_the_header(fake, monkeypatch):
    p, _ = fake
    monkeypatch.setenv("FAKE_SLEEP", "0.05")
    s = ab.run_arm([str(p)], ab.Cfg(reuse=False, link=False), serial=False, repeats=1)
    assert s["wall_us"][0] >= 50_000


def test_a_session_that_stops_answering_is_killed_and_the_arm_refused(fake, monkeypatch):
    p, _ = fake
    monkeypatch.setenv("FAKE_BAD", "hang")
    t0 = time.monotonic()
    with pytest.raises(RuntimeError):
        ab.run_arm([str(p)], ab.Cfg(reuse=False, link=False), serial=False, repeats=1, hang_s=1)
    assert time.monotonic() - t0 < 10


def test_an_error_reply_aborts_instead_of_being_timed(fake, monkeypatch):
    p, _ = fake
    monkeypatch.setenv("FAKE_BAD", "err")
    with pytest.raises(RuntimeError, match="ERR CHAIN"):
        ab.run_arm([str(p)], ab.Cfg(reuse=False, link=False), serial=False, repeats=1)


@pytest.mark.parametrize("bad, match", [
    ("badlen", "payload length is not an integer"),
    ("neglen", "negative payload length"),
    ("short", "of the 999 payload bytes"),
])
def test_a_malformed_chain_reply_is_refused_by_name(fake, monkeypatch, bad, match):
    p, _ = fake
    monkeypatch.setenv("FAKE_BAD", bad)
    with pytest.raises(RuntimeError, match=match):
        ab.run_arm([str(p)], ab.Cfg(reuse=False, link=False), serial=False, repeats=1)


def test_a_chain_reply_whose_exec_field_is_not_a_number_is_refused_by_name(fake, monkeypatch):
    p, _ = fake
    monkeypatch.setenv("FAKE_BAD", "badexec")
    with pytest.raises(RuntimeError, match="exec_us is not an integer"):
        # the arming call's exec is never parsed: the refusal needs one timed repeat
        ab.run_arm([str(p)], ab.Cfg(reuse=False, link=False), serial=False, repeats=2)


def test_chainr_without_an_arming_chain_is_the_session_answering_not_armed():
    # the tool's own sequencing guard: a reuse arm must arm first; the order list is the contract
    assert ab.arm_order(ab.Cfg(reuse=True, link=False), repeats=2) == ["CHAIN", "CHAINR", "CHAINR"]
    assert ab.arm_order(ab.Cfg(reuse=False, link=False), repeats=2) == ["CHAIN", "CHAIN", "CHAIN"]


def test_abba_order_per_config_and_round():
    got = ab.schedule([ab.Cfg(False, False), ab.Cfg(True, False)], rounds=2)
    assert got == [(ab.Cfg(False, False), m) for m in ["serial", "list", "list", "serial"] * 2] + \
                  [(ab.Cfg(True, False), m) for m in ["serial", "list", "list", "serial"] * 2]


def _samples(serial_wall, list_wall, sha="a", n=5):
    return {"serial": {"wall_us": [serial_wall] * n, "exec_us": [serial_wall - 20] * n, "sha": [sha] * n},
            "list": {"wall_us": [list_wall] * n, "exec_us": [list_wall - 20] * n, "sha": [sha] * n}}


def test_analyze_reports_wall_speedup_and_host_share():
    r = ab.analyze({ab.Cfg(False, False): _samples(300, 150)})["chain"]
    assert r["serial_wall_median"] == 300 and r["list_wall_median"] == 150
    assert r["wall_speedup"] == pytest.approx(2.0)
    assert r["host_share_serial"] == pytest.approx(20 / 300)
    assert r["parity"] is True


def test_analyze_refuses_when_serial_and_list_payloads_differ():
    s = _samples(300, 150)
    s["list"]["sha"] = ["b"] * 5
    with pytest.raises(ValueError, match="payload"):
        ab.analyze({ab.Cfg(False, False): s})


@pytest.mark.parametrize("field", ["wall_us", "exec_us"])
@pytest.mark.parametrize("arm", ["serial", "list"])
def test_analyze_refuses_a_nonpositive_median(field, arm):
    # a session reporting exec_us=0 for a re-executed call is not a measurable ratio
    s = _samples(300, 150)
    s[arm][field] = [0] * 5
    with pytest.raises(ValueError, match="is not positive"):
        ab.analyze({ab.Cfg(False, False): s})


def test_analyze_uses_the_median_not_the_mean():
    s = _samples(300, 150)
    s["serial"]["wall_us"] = [300, 300, 300, 300, 9000]
    assert ab.analyze({ab.Cfg(False, False): s})["chain"]["serial_wall_median"] == 300


def test_cli_writes_json_and_returns_zero(fake, tmp_path, monkeypatch):
    p, _ = fake
    out = tmp_path / "r.json"
    r = subprocess.run([sys.executable, str(ROOT / "tools/ane_chain_list_ab.py"), "--session", str(p), "--repeats", "4",
                        "--rounds", "1", "--out", str(out)], capture_output=True, text=True, env=os.environ)
    assert r.returncode == 0, r.stdout + r.stderr
    d = json.loads(out.read_text())
    assert set(d["configs"]) == {"chain", "chain+link", "chainr", "chainr+link"}
    assert d["configs"]["chain"]["wall_speedup"] > 0


def test_main_refuses_repeats_and_rounds_below_one():
    # arm_order drops the arming call, so repeats=0 leaves every arm with zero timed calls
    for argv in (["--repeats", "0"], ["--repeats", "-2"], ["--rounds", "0"], ["--rounds", "-1"]):
        with pytest.raises(SystemExit) as caught:
            ab.main(argv)
        assert caught.value.code == 2, argv


def test_analyze_refuses_an_arm_with_no_timed_calls():
    s = _samples(300, 150)
    s["list"]["wall_us"] = []
    with pytest.raises(ValueError, match="no timed calls"):
        ab.analyze({ab.Cfg(False, False): s})
