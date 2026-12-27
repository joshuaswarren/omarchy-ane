#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""tools/ane_chain_plan.py: the zero-remap chain plan builder, verified on
the committed h18 fixture packs - liveness slot packing, the ANCP image
layout, the decoded 0x1408 handle table and the 0x209/0x20a prime records,
plus every refusal path."""

import json
import struct
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import ane_chain
import ane_chain_plan
from ane_chain_plan import (PlanError, build_plan, handle_table,
                            inputs_ready_request, output_enqueue_requests)

PACK = ROOT / "tests" / "fixtures" / "h18-relu" / "pack-plain.anep"
SURFACE = 32768          # relu pack: input 5 and output 4, 32 KiB each


def _spec(tmp_path, steps, programs=None, data=None, emit=None,
          names=None):
    pack = tmp_path / "p.anep"
    pack.write_bytes(PACK.read_bytes())
    if programs is None:
        programs = {n: {"file": str(pack)} for n in (names or ("p",))}
    spec = {
        "engines": ["eng0"],
        "programs": programs,
        "data": data or {},
        "steps": steps,
    }
    if emit is not None:
        spec["emit"] = emit
    return spec


def _two_step(tmp_path, emit=None):
    """x -> p0 -> mid -> p1 -> out: the canonical reuse chain, named
    per step on one cached key so the session's per-name borrows stay
    unambiguous."""
    return _spec(tmp_path, [
        {"program": "p0", "inputs": {"5": "x"}, "outputs": {"4": "mid"}},
        {"program": "p1", "inputs": {"5": "mid"}, "outputs": {"4": "out"}},
    ], names=("p0", "p1"),
        data={"x": {"hex": "00" * 16}}, emit=emit or {"out": "out.bin"})


def test_two_step_arena_and_slots(tmp_path):
    plan, image = build_plan(_two_step(tmp_path))
    # Three values (x, mid, out) pack into 2 slots: a step's input and
    # output are simultaneously live, so x and mid must not share (mid
    # could clobber x mid-call), but out can reuse x's dead slot.
    assert len(plan["slots"]) == 2
    assert plan["arena_size"] == 2 * 0x8000
    offs = sorted(s["off"] for s in plan["slots"])
    assert offs == [0, 0x8000]
    assert len(plan["bindings"]) == 4
    assert len(plan["steps"]) == 2
    slot_of = {v: plan["values"][v]["slot"] for v in ("x", "mid", "out")}
    assert slot_of["mid"] != slot_of["x"]
    assert slot_of["out"] == slot_of["x"]


def test_dead_value_slot_is_reused(tmp_path):
    """A produced-once, consumed-once intermediate frees its slot for a
    later chain segment with a disjoint live range."""
    steps = [
        {"program": "p0", "inputs": {"5": "x"}, "outputs": {"4": "a"}},
        {"program": "p1", "inputs": {"5": "a"}, "outputs": {"4": "b"}},
        {"program": "p2", "inputs": {"5": "b"}, "outputs": {"4": "c"}},
    ]
    spec = _spec(tmp_path, steps, names=("p0", "p1", "p2"),
                 data={"x": {"hex": "00" * 16}},
                 emit={"c": "c.bin"})
    plan, _ = build_plan(spec)
    # Live ranges x(*,0), a(0,1), b(1,2), c(2,end): a shares with c
    # (1 < 2), x shares with b (0 < 1): two slots cover the chain.
    assert len(plan["slots"]) == 2
    slot_of = {v: plan["values"][v]["slot"]
               for v in ("x", "a", "b", "c")}
    assert slot_of["a"] == slot_of["c"]
    assert slot_of["x"] == slot_of["b"]
    assert slot_of["a"] != slot_of["b"]
    assert plan["arena_size"] == 2 * 0x8000


def test_partial_fill_data_slot_covers_surface(tmp_path):
    """A data blob smaller than its bound input surface still needs a
    slot at least the surface's declared size: the prime records wire
    only the slot's iova, and the program's surface descriptor declares
    the read size, so a blob-sized slot lets that read run into the
    next slot's live bytes. Emit x to pin it in a slot of its own -
    without emit its undersized slot hides inside out's 32 KiB one."""
    spec = _spec(tmp_path, [
        {"program": "p0", "inputs": {"5": "x"}, "outputs": {"4": "mid"}},
        {"program": "p1", "inputs": {"5": "mid"}, "outputs": {"4": "out"}},
    ], names=("p0", "p1"),
        data={"x": {"hex": "00" * 16}},
        emit={"x": "x.bin", "out": "out.bin"})
    plan, _ = build_plan(spec)
    slot = plan["slots"][plan["values"]["x"]["slot"]]
    assert slot["size"] >= SURFACE
    assert slot["size"] % 0x4000 == 0


def test_no_alias_when_simultaneously_live(tmp_path):
    """Every value pair live in the same step lands in disjoint slots -
    the packing can never place a producer on top of a consumer."""
    spec = _two_step(tmp_path)
    plan, _ = build_plan(spec)
    for i, step in enumerate(plan["steps"]):
        ins = {plan["values"][b["value"]]["slot"]
               for b in (plan["bindings"][j] for j in step["bindings"])
               if b["dir"] == 0}
        outs = {plan["values"][b["value"]]["slot"]
                for b in (plan["bindings"][j] for j in step["bindings"])
                if b["dir"] == 1}
        assert ins.isdisjoint(outs), (i, ins, outs)


def test_diamond_disjoint_branches_share(tmp_path):
    """Two independent branches can reuse each other's slots because
    their live ranges interleave only inside a shared interval check."""
    pack = tmp_path / "p.anep"
    pack.write_bytes(PACK.read_bytes())
    spec = _spec(tmp_path, [
        {"program": "p0", "inputs": {"5": "x"}, "outputs": {"4": "a"}},
        {"program": "p1", "inputs": {"5": "y"}, "outputs": {"4": "b"}},
        {"program": "p2", "inputs": {"5": "a"}, "outputs": {"4": "out_a"}},
        {"program": "p3", "inputs": {"5": "b"}, "outputs": {"4": "out_b"}},
    ], names=("p0", "p1", "p2", "p3"),
        data={"x": {"hex": "00" * 16}, "y": {"hex": "11" * 16}},
        emit={"out_a": "a.bin", "out_b": "b.bin"})
    plan, _ = build_plan(spec)
    # a[0,2] and b[1,3] overlap; out_a[2,end] vs b[1,3] overlap; out_b
    # [3,end] vs a[0,2] is disjoint (2 < 3), and out_a vs out_b disjoint
    # (2 < 3 on the hi<lo side is not strict: out_a.hi=len=4 vs b ranges
    # [1,3] -> 4 > 3 so not disjoint... verify via the packed result
    # instead of by hand: every pair of values sharing a slot has
    # non-overlapping intervals, every pair not sharing has disjoint
    # arena offsets.
    for si, slot in enumerate(plan["slots"]):
        busy = sorted(slot["busy"])
        for (l1, h1), (l2, h2) in zip(busy, busy[1:]):
            assert h1 < l2, (si, busy)
    offs = {s["off"] for s in plan["slots"]}
    assert len(offs) == len(plan["slots"])
    for s in plan["slots"]:
        assert s["off"] % 0x4000 == 0 and s["size"] % 0x4000 == 0
        assert s["off"] + s["size"] <= plan["arena_size"]


def test_image_layout(tmp_path):
    plan, image = build_plan(_two_step(tmp_path))
    assert len(image) == ane_chain_plan.ANCP_SIZE == 0xA620
    (magic, ver, n_progs, n_steps, n_slots, n_binds,
     base, size) = struct.unpack_from("<6I2Q", image, 0)
    assert magic == 0x50434E41 and ver == 1
    assert (n_progs, n_steps, n_slots, n_binds) == (2, 2, 2, 4)
    assert base == 0 and size == 0x10000
    prog = image[0x40:0x80]
    assert prog[8:10] == b"p0"
    engine, kern_slot, bufs, text, kern, tc = \
        struct.unpack_from("<2I4Q", prog, 0x18)
    assert (engine, kern_slot, bufs, text, tc) == \
        (0, 0, 0x30000000, 0x30010000, 0x140)
    step0 = struct.unpack_from("<4I2Q", image, 0x1040)
    assert step0[:4] == (0, 0, 0, 2)
    bind0 = struct.unpack_from("<4IQ", image, 0x5C40)
    assert bind0[:4] == (5, 0, plan["values"]["x"]["slot"], 0)
    crc = struct.unpack_from("<I", image, 0x28)[0]
    assert crc != 0
    # Trailing pad is zero-filled.
    assert image[0xA048:] == b"\x00" * (0xA620 - 0xA048)


def test_wire_groups_follow_execution_order_not_program_order(tmp_path):
    spec = _spec(tmp_path, [
        {"program": "p2", "engine": 3, "inputs": {"5": "x"}, "outputs": {"4": "mid"}},
        {"program": "p1", "engine": 1},
        {"program": "p0", "engine": 2, "inputs": {"5": "mid"}, "outputs": {"4": "out"}},
    ], names=("p3", "p2", "p1", "p0"), data={"x": {"hex": "00" * 16}})
    plan, image = build_plan(spec)

    programs = plan["programs"]
    assert [(p["name"], p["engine"]) for p in programs] == [
        ("p0", 2), ("p1", 1), ("p2", 3), ("p3", 0)]
    assert [s["bindings"] for s in plan["steps"]] == [[0, 1], [], [2, 3]]
    assert [(b["step"], b["dir"], b["surface"]) for b in plan["bindings"]] == [
        (0, 0, 5), (0, 1, 4), (2, 0, 5), (2, 1, 4)]
    for i, expected in enumerate([(2, 3, 0, 2), (1, 1, ane_chain_plan.SLOT_FREE, 0),
                                  (0, 2, 2, 2)]):
        offset = ane_chain_plan.STEP_OFF + i * ane_chain_plan.STEP_STRIDE
        assert struct.unpack_from("<4I", image, offset) == expected


def test_image_determinism_and_base(tmp_path):
    _p1, img1 = build_plan(_two_step(tmp_path))
    _p2, img2 = build_plan(_two_step(tmp_path))
    assert img1 == img2
    plan3, img3 = build_plan(_two_step(tmp_path), arena_base=0x40000000)
    assert struct.unpack_from("<Q", img3, 0x18)[0] == 0x40000000


def test_handle_table_wire(tmp_path):
    plan, _ = build_plan(_two_step(tmp_path))
    tab = handle_table(plan)
    assert len(tab) == 0x1408
    c1, c2 = struct.unpack_from("<2I", tab, 0)
    assert c1 == 2 and c2 == 1          # slots + emitted
    e0 = struct.unpack_from("<2I2Q", tab, 0x008)
    assert e0[0] == 1 and e0[2] == 0 and e0[3] == 0x8000
    b2 = struct.unpack_from("<2I2Q", tab, 0xA08)
    assert b2[0] == 0x100
    out_slot = plan["values"]["out"]["slot"]
    assert b2[2] == plan["slots"][out_slot]["off"]
    assert tab[0x008 + 2 * 0x28:0xA08] == b"\x00" * (0xA08 - 0x008 - 2 * 0x28)


def test_inputs_ready_request_wire(tmp_path):
    """The decoded 0xc18 H11ANEInputBuffersReadyStruct: client handle
    (kernel-planted, zero), program handle, seq, count, index array at
    +0x18, address array at +0x418."""
    plan, _ = build_plan(_two_step(tmp_path), arena_base=0x40000000)
    rec = inputs_ready_request(plan["steps"][1], plan)
    assert len(rec) == 0xC18
    assert struct.unpack_from("<Q", rec, 0x00)[0] == 0   # kernel-planted
    assert struct.unpack_from("<Q", rec, 0x08)[0] == 2   # program handle
    assert struct.unpack_from("<I", rec, 0x10)[0] == 1   # seq = step 1
    assert struct.unpack_from("<I", rec, 0x14)[0] == 1   # one input
    mid_slot = plan["values"]["mid"]["slot"]
    assert struct.unpack_from("<I", rec, 0x18)[0] == \
        plan["input_sets"][mid_slot]
    addr = struct.unpack_from("<Q", rec, 0x418)[0]
    assert addr == 0x40000000 + plan["slots"][mid_slot]["off"]
    assert struct.unpack_from("<I", rec, 0xC10)[0] == 0  # extra count
    assert inputs_ready_request(plan["steps"][0], plan) != b""


def test_output_enqueue_requests_wire(tmp_path):
    """The decoded 0x28 H11ANEBufferSetEnqueueRequestStruct per output:
    program handle, set index <0xd, arena address, two flag bytes."""
    plan, _ = build_plan(_two_step(tmp_path), arena_base=0x40000000)
    recs = output_enqueue_requests(plan["steps"][1], plan)
    assert len(recs) == 1
    rec = recs[0]
    assert len(rec) == 0x28
    assert struct.unpack_from("<Q", rec, 0x00)[0] == 0
    assert struct.unpack_from("<Q", rec, 0x08)[0] == 2
    out_slot = plan["values"]["out"]["slot"]
    idx = struct.unpack_from("<I", rec, 0x14)[0]
    assert idx == plan["output_sets"][out_slot] < 0xD
    assert struct.unpack_from("<Q", rec, 0x18)[0] == \
        0x40000000 + plan["slots"][out_slot]["off"]
    assert rec[0x20:0x22] == b"\x00\x00"                # flags


def test_output_set_table_bound(tmp_path):
    """More than 0xd distinct output-bound slots exceeds the decoded
    output-set table and must be refused."""
    steps = []
    for i in range(14):
        steps.append({"program": "p%d" % i,
                      "inputs": {"5": "x%d" % i},
                      "outputs": {"4": "o%d" % i}})
    # Every output is emitted, so all 14 live ranges overlap the chain
    # end and each needs its own slot.
    spec = _spec(tmp_path, steps,
                 names=tuple("p%d" % i for i in range(14)),
                 data={"x%d" % i: {"hex": "00" * 16} for i in range(14)},
                 emit={"o%d" % i: "o%d.bin" % i for i in range(14)})
    with pytest.raises(PlanError, match="output-set table"):
        build_plan(spec)


def test_output_alias_matches_runner_semantics(tmp_path):
    """The runner's surface-id checks apply identically in the planner."""
    spec = _spec(tmp_path, [
        {"program": "p", "inputs": {"5": "x"}, "outputs": {"5": "bad"}},
    ], data={"x": {"hex": "00" * 16}})
    with pytest.raises(PlanError, match="not an output surface"):
        build_plan(spec)


def test_input_bytes_exceed_surface_refused(tmp_path):
    spec = _spec(tmp_path, [
        {"program": "p", "inputs": {"5": "x"}, "outputs": {"4": "o"}},
    ], data={"x": {"hex": "00" * (SURFACE + 1)}}, emit={"o": "o.bin"})
    with pytest.raises(PlanError, match="input bytes exceed"):
        build_plan(spec)


def _resized(tmp_path, name, **sizes):
    """The relu pack with other sizes declared for its surfaces: inp is
    input 5, out is output 4."""
    blob = bytearray(PACK.read_bytes())
    nsec, nio = struct.unpack_from("<2I", blob, 8)
    ids = {"inp": 5, "out": 4}
    for side, size in sizes.items():
        rec = next(r for r in (0x20 + (nsec + i) * 0x20 for i in range(nio))
                   if struct.unpack_from("<I", blob, r)[0] == ids[side])
        struct.pack_into("<Q", blob, rec + 8, size)
    path = tmp_path / (name + ".anep")
    path.write_bytes(blob)
    return {"file": str(path)}


def _chain_of_two(tmp_path, out, inp):
    """x -> p0 -> mid -> p1, where p0 writes `out` bytes and p1 reads `inp`."""
    return _spec(tmp_path, [
        {"program": "p0", "inputs": {"5": "x"}, "outputs": {"4": "mid"}},
        {"program": "p1", "inputs": {"5": "mid"}, "outputs": {"4": "o"}},
    ], programs={"p0": _resized(tmp_path, "p0", out=out),
                 "p1": _resized(tmp_path, "p1", inp=inp)},
        data={"x": {"hex": "00" * 16}}, emit={"o": "o.bin"})


@pytest.mark.parametrize("out, inp", [
    (SURFACE, SURFACE // 2), (SURFACE // 2, SURFACE)])
def test_a_value_between_steps_must_fill_the_surface(tmp_path, out, inp):
    """Too long, the step read only the first part of the value. Too short,
    it also read whatever an earlier value had left in the slot."""
    with pytest.raises(PlanError, match=(
            "step 1: input 'mid' has %d bytes from step 0, "
            "surface 5 reads %d" % (out, inp))):
        build_plan(_chain_of_two(tmp_path, out, inp))


def test_the_plan_refuses_the_long_value_the_runner_refuses(tmp_path):
    spec = _chain_of_two(tmp_path, SURFACE, SURFACE // 2)
    _, ios = ane_chain.parse_anep(
        Path(spec["programs"]["p1"]["file"]).read_bytes())
    with pytest.raises(ane_chain.ChainError, match="exceed surface 5"):
        ane_chain._check_surfaces("p1", ios, [(5, bytes(SURFACE))], [])
    with pytest.raises(PlanError):
        build_plan(spec)


def test_equal_sizes_and_short_data_still_plan(tmp_path):
    """The rule is about values between steps: a data input may be shorter
    than its surface, and steps may read it through surfaces of two sizes."""
    half = SURFACE // 2
    spec = _spec(tmp_path, [
        {"program": "p0", "inputs": {"5": "x"}, "outputs": {"4": "mid"}},
        {"program": "p1", "inputs": {"5": "mid"}, "outputs": {"4": "a"}},
        {"program": "p2", "inputs": {"5": "x"}, "outputs": {"4": "b"}},
    ], programs={"p0": _resized(tmp_path, "p0", out=half),
                 "p1": _resized(tmp_path, "p1", inp=half),
                 "p2": _resized(tmp_path, "p2", inp=half)},
        data={"x": {"hex": "00" * 16}}, emit={"a": "a.bin", "b": "b.bin"})
    values = build_plan(spec)[0]["values"]
    assert (values["x"]["size"], values["mid"]["size"]) == (SURFACE, half)


def test_producer_graph_refusals(tmp_path):
    for steps, msg in (
        ([{"program": "p", "outputs": {"4": "a"}},
          {"program": "p", "outputs": {"4": "a"}}], "produced twice"),
        ([{"program": "p", "inputs": {"5": "ghost"}}], "never produced"),
        ([{"program": "p", "inputs": {"5": "a"}},
          {"program": "p", "outputs": {"4": "a"}}], "produced later"),
        ([{"program": "p", "outputs": {"4": "a"}}],
         "reading outputs needs explicit inputs"),
        ([{"program": "nope"}], "unknown program"),
    ):
        with pytest.raises(PlanError, match=msg):
            build_plan(_spec(tmp_path, steps))
    # A valid producer graph that still runs one program at two steps is
    # refused: the session's borrows apply per program name, so both
    # steps would see the union of their edges.
    spec = _spec(tmp_path, [
        {"program": "p", "inputs": {"5": "x"}, "outputs": {"4": "a"}},
        {"program": "p", "inputs": {"5": "a"}, "outputs": {"4": "b"}},
    ], data={"x": {"hex": "00" * 16}})
    with pytest.raises(PlanError, match="more than one step"):
        build_plan(spec)


def test_malformed_spec_shapes_refuse_by_name(tmp_path):
    """Every wrong-shaped spec field used to escape as a traceback; each
    now refuses with a named PlanError (the runner's own contract)."""
    good = _two_step(tmp_path)
    with pytest.raises(PlanError, match="JSON object"):
        build_plan(["not", "an", "object"])
    for mutate, msg in (
        (lambda s: s.pop("steps"), "needs a 'steps' list"),
        (lambda s: s.update(steps="p"), "needs a 'steps' list"),
        (lambda s: s.update(programs=["p"]), "must be an object"),
        (lambda s: s.update(data=["x"]), "must be an object"),
        (lambda s: s.update(emit=["out"]), "must be an object"),
        (lambda s: s.update(programs={"p": "p.anep"}), "needs a 'file' path"),
        (lambda s: s.update(programs={"p": {"file": 7}}), "needs a 'file' path"),
        (lambda s: s.update(steps=["x"]), "not an object"),
        (lambda s: s.update(steps=[{"outputs": {"4": "a"}}]), "has no 'program'"),
        (lambda s: s.update(steps=[{"program": "p", "inputs": ["5"]}]),
         "not an object"),
        (lambda s: s.update(steps=[{"program": "p", "inputs": {"z": "x"}}]),
         "not an integer"),
        (lambda s: s.update(data={"x": "blob"}), "exactly one"),
        (lambda s: s.update(data={"x": {"file": "f", "hex": "00"}}),
         "exactly one"),
        (lambda s: s.update(data={"x": {"hex": 7}}), "must be a string"),
        (lambda s: s.update(data={"x": {"hex": "zz"}}), "invalid hex"),
    ):
        spec = dict(good)
        spec["steps"] = list(good["steps"])
        spec["programs"] = dict(good["programs"])
        spec["data"] = dict(good["data"])
        mutate(spec)
        with pytest.raises(PlanError, match=msg):
            build_plan(spec)


def test_io_count_and_step_bounds(tmp_path):
    spec = _spec(tmp_path, [
        {"program": "p",
         "inputs": {str(i): "x" for i in range(9)}},
    ], data={"x": {"hex": "00" * 16}})
    with pytest.raises(PlanError, match="io surfaces"):
        build_plan(spec)
    spec = _spec(tmp_path, [{"program": "p"}] * 257)
    with pytest.raises(PlanError, match="steps exceed"):
        build_plan(spec)


def test_slot_bank_overflow_refused(tmp_path):
    """65 simultaneously-live values cannot fit the 64-entry bank. A
    broadcast input read by every step stays live to the last call, and
    all 64 outputs are emitted (live to chain end): 65 ranges pairwise
    overlap. Steps are per-name programs on one cached key, which the
    64-entry program table admits."""
    steps = [{"program": "p%d" % i,
              "inputs": {"5": "x"},
              "outputs": {"4": "o%d" % i}}
             for i in range(64)]
    spec = _spec(tmp_path, steps,
                 names=tuple("p%d" % i for i in range(64)),
                 data={"x": {"hex": "00" * 16}},
                 emit={"o%d" % i: "o%d.bin" % i for i in range(64)})
    with pytest.raises(PlanError, match="handle bank"):
        build_plan(spec)


def test_step_engine_must_fit_the_u32_field(tmp_path):
    """engine packs into a u32 wire field; a value outside it used to
    reach struct.pack and die as a traceback instead of a named refusal."""
    for engine in (-1, 2**32, 1.5, "0", True):
        spec = _two_step(tmp_path)
        spec["steps"][0]["engine"] = engine
        with pytest.raises(PlanError, match="engine"):
            build_plan(spec)
    spec = _two_step(tmp_path)
    spec["steps"][0]["engine"] = 0xFFFFFFFF
    build_plan(spec)  # the top of the field is still a real engine value


def test_arena_base_must_fit_the_u64_field(tmp_path):
    for base in (-1, 2**64, 1.5, "0x40000000"):
        with pytest.raises(PlanError, match="arena_base"):
            build_plan(_two_step(tmp_path), arena_base=base)


def test_cli(tmp_path):
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(json.dumps(_two_step(tmp_path)))
    tool = ROOT / "tools" / "ane_chain_plan.py"
    r = subprocess.run([sys.executable, str(tool), str(spec_path)],
                       capture_output=True, text=True)
    assert r.returncode == 2
    r = subprocess.run([sys.executable, str(tool), str(spec_path),
                        "--dry"], capture_output=True, text=True)
    assert r.returncode == 0 and "arena: base 0x0" in r.stdout
    out = tmp_path / "plan.bin"
    r = subprocess.run([sys.executable, str(tool), str(spec_path),
                        "-o", str(out), "--arena-base", "0x40000000"],
                       capture_output=True, text=True)
    assert r.returncode == 0
    assert len(out.read_bytes()) == 0xA620


def test_cli_refuses_a_malformed_spec_by_name(tmp_path):
    """Bad input used to die as a traceback; it now prints a named
    refusal and exits 2, the way ane_td_ne reports bad input."""
    tool = ROOT / "tools" / "ane_chain_plan.py"
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    for target in (str(bad), str(tmp_path / "missing.json")):
        r = subprocess.run([sys.executable, str(tool), target, "--dry"],
                           capture_output=True, text=True)
        assert r.returncode == 2
        assert "ane_chain_plan:" in r.stderr
        assert "Traceback" not in r.stderr
