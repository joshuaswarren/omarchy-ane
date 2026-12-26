#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""Serial-vs-batched command-list overlap simulator for multi-member ANE chains.

tools/ane_chain_list_ab.py measures the serial/list A/B on a wired box. This
tool is the offline half: a discrete-event model of the same two timelines
that answers, for every chip generation M1 through M6, how much of a lean
multi-layer chain is engine idle - and how much of that the batched list
ioctl removes.

Model (per member i of an N-member chain, each member one compiled program
that consumes member i-1's output):

  serial   the session issues one submit per member. Between members the
           engine idles through the kernel-side submit tax and the host
           turnaround; every intermediate round-trips through userspace
           (ane_chain.py moves them with CALL_MULTI_IO). Member wall =
           exec_i + gap + io_i/dma.
  list     the session posts the whole chain as one ioctl (SUBMIT_BATCH on
           the M1 family, EXEC_LIST on t6021+). Members transition at the
           engine switch time, intermediates stay in the shared arena
           (ane_chain_plan.py), and an unlinked intermediate's staging
           overlaps the producing member's exec; a LINK edge removes the
           transfer entirely.

Measured anchors (receipts/, each param's provenance is in ChipProfile.prov):
  - 2026-12-23-jw16-mlp-busy-vs-wall: ~70 us engine idle per job on a
    20-member MLP pass, in-tree driver; serial pass 2.59 ms.
  - 2026-12-18-jw16-m1-exec-list: in-tree serial ~125 us/member vs repo
    persistent-iova serial ~58 us/member; SUBMIT_BATCH list -54% on the
    2-member fixture chain, ~3% under the repo driver.
  - 2026-12-23-jwm1-chain-serial-vs-list: ~85 us/member serial floor on
    jwm1 (T8103).
  - 2026-12-23-jw16-repo-driver-mlp-speedup: list-path block-pass 1.24-1.54
    ms, -41 to -55% from the submit path on the 20-member chain.
Chips with no wired-box receipt inherit the nearest measured family's
numbers and say so in `prov` - the sweep is a hypothesis to go measure,
not a measurement.

  ane_list_overlap_sim.py sim --chain CHAIN.json
  ane_list_overlap_sim.py bench [--preset mlp-pass|fixture-chain|gemma-block] [--json out.json]

CHAIN.json: {"members": [{"program": "p1", "exec_us": 52.5, "io_kib": 256}, ...],
             "links": [[i, j], ...]}  - links mark device-side edges that carry
             member i's output to member j's input with no transfer.
"""
import argparse
import json
import math
import sys
from dataclasses import dataclass, field

SCHEMA = "ane-list-overlap-sim/1"

# One ioctl round-trip + reply parse on the session path, shared by both arms
# (per-list once, per-member on serial). Modeled from the session's measured
# per-command wall-vs-exec delta; not receipt-anchored per chip.
SUBMIT_US = 15.0


@dataclass(frozen=True)
class ChipProfile:
    """One chip's submission-path parameters.

    serial_gap_us: total non-exec cost per member on the serial path of the
        repo (persistent-iova) driver - submit ioctl, host turnaround and
        engine idle folded together (per-member wall share minus exec).
    confine_us:    the in-tree driver's extra per-member dart_confine remap,
        added on top of serial_gap_us when driver="intree"; unioning the
        batch into one confine removes it from the list path.
    list_switch_us: per-member transition inside one batched list
        (engine switch + shared-arena hand-off, no host round-trip).
    dma_gbps:      userspace staging bandwidth for intermediates that
        round-trip (serial) or are not link-covered (list).
    """

    chip: str
    soc: str
    gen: str
    verb: str
    engines: int
    serial_gap_us: float
    confine_us: float
    list_switch_us: float
    dma_gbps: float
    list_members_max: int = 16
    prov: dict = field(default_factory=dict)


# M1 family: the only wired-box measurements. m1/m1max are receipt-anchored;
# m1pro/m1ultra share the t600x family.
M1_PROV = {
    "serial_gap_us": "receipts/2026-12-18-jw16-m1-exec-list (repo driver serial ~58 us/member on the fixture chain)",
    "confine_us": "receipts/2026-12-18-jw16-m1-exec-list (in-tree ~125 vs repo ~58 us/member) "
                  "and 2026-12-23-jw16-mlp-busy-vs-wall (~70-80 us idle/job)",
    "list_switch_us": "modeled: tuned inside the measured bands (in-tree list ~115 us/chain; repo saves <5%)",
}
M1_JWM1_PROV = {
    "serial_gap_us": "modeled from the jw16 repo figure; jwm1 receipt gives the in-tree floor instead",
    "confine_us": "receipts/2026-12-23-jwm1-chain-serial-vs-list (~85 us/member serial floor incl. lean exec)",
    "list_switch_us": "modeled: tuned inside the measured bands",
}
# H14-H17: no wired-box chain receipt. Inherit the H13 kernel-side submit
# tax at a modest modeled discount; measurement pending.
LATER_PROV = {
    "serial_gap_us": "modeled: H13 receipt value at a modest generation discount; no wired-box receipt yet",
    "confine_us": "modeled from the M1 Max in-tree/repo delta",
    "list_switch_us": "modeled",
}
# t6021 / H18-class: dual-engine, EXEC_LIST instead of SUBMIT_BATCH; a serial
# dependency chain still schedules members in order - the engines do not
# parallelize one chain.
H18G_PROV = {
    "serial_gap_us": "modeled: same kernel-side submit-tax class as H13; no wired-box receipt yet",
    "confine_us": "modeled from the M1 Max in-tree/repo delta",
    "list_switch_us": "modeled",
}

CHIPS = [
    ChipProfile("m1", "t8103", "h13", "SUBMIT_BATCH", 1, 12.0, 73.0, 5.0, 30.0, prov=M1_JWM1_PROV),
    ChipProfile("m1pro", "t6000", "h13", "SUBMIT_BATCH", 1, 13.0, 60.0, 5.0, 30.0, prov=M1_PROV),
    ChipProfile("m1max", "t6001", "h13", "SUBMIT_BATCH", 1, 13.0, 60.0, 5.0, 30.0, prov=M1_PROV),
    ChipProfile("m1ultra", "t6002", "h13", "SUBMIT_BATCH", 2, 13.0, 60.0, 5.0, 30.0, prov=M1_PROV),
    ChipProfile("m2", "t8112", "h14", "SUBMIT_BATCH", 1, 11.0, 55.0, 4.5, 38.0, prov=LATER_PROV),
    ChipProfile("m2ultra", "t6021", "h18", "EXEC_LIST", 2, 10.0, 55.0, 4.0, 45.0, prov=H18G_PROV),
    ChipProfile("m3", "t8122", "h15", "SUBMIT_BATCH", 1, 11.0, 50.0, 4.5, 45.0, prov=LATER_PROV),
    ChipProfile("m4", "t8132", "h16", "SUBMIT_BATCH", 1, 10.0, 45.0, 4.0, 55.0, prov=LATER_PROV),
    ChipProfile("m5", "t8140", "h17", "SUBMIT_BATCH", 1, 9.0, 40.0, 3.5, 70.0, prov=LATER_PROV),
    ChipProfile("m6", "t8152", "h18g", "EXEC_LIST", 2, 10.0, 50.0, 4.0, 70.0, prov=H18G_PROV),
]


@dataclass(frozen=True)
class Member:
    program: str
    exec_us: float
    io_kib: float          # bytes this member emits to the next member

    def __post_init__(self):
        if not isinstance(self.exec_us, (int, float)) or not math.isfinite(self.exec_us) or self.exec_us < 0:
            raise ValueError(f"exec_us must be a finite non-negative number, got {self.exec_us!r}")
        if not isinstance(self.io_kib, (int, float)) or not math.isfinite(self.io_kib) or self.io_kib < 0:
            raise ValueError(f"io_kib must be a finite non-negative number, got {self.io_kib!r}")


@dataclass(frozen=True)
class Chain:
    members: tuple
    links: frozenset       # (i, j): member i's output feeds member j device-side

    def __post_init__(self):
        n = len(self.members)
        for i, j in self.links:
            if j != i + 1 or not (0 <= i < n - 1):
                raise ValueError(f"link ({i}, {j}) is not an adjacent edge; "
                                 f"intermediates move between consecutive members")

    @property
    def distinct_programs(self):
        return len({m.program for m in self.members})


def list_eligible(chain, chip):
    """The session's list path applies to chains of 2..list_members_max
    members in which no program repeats; anything else runs serial inside
    the session and shows a ratio of ~1."""
    return (
        2 <= len(chain.members) <= chip.list_members_max
        and chain.distinct_programs == len(chain.members)
    )


def _io_us(kib, dma_gbps):
    return kib * 1024 / (dma_gbps * 1e9) * 1e6


def simulate(chain, chip, *, driver="repo", link_edges=None):
    """One serial and one list timeline over `chain` on `chip`.

    driver="intree" applies the per-member dart_confine remap to serial and
    unions it once under the list; "repo" is the persistent-iova driver.
    link_edges overrides chain.links when given.
    """
    links = chain.links if link_edges is None else frozenset(link_edges)
    n = len(chain.members)
    confine = chip.confine_us if driver == "intree" else 0.0

    # Serial: per member the full submission tax (gap) plus confine on the
    # in-tree driver; between members the intermediate also round-trips
    # userspace (writeback + repin) while the engine idles.
    serial = n * (chip.serial_gap_us + confine) + sum(m.exec_us for m in chain.members)
    serial_dma = 0.0
    for i in range(n - 1):
        if (i, i + 1) in links:
            continue
        io = _io_us(chain.members[i].io_kib, chip.dma_gbps)
        serial_dma += 2 * io  # writeback + repin through userspace
    serial += serial_dma

    # List: one submit for the whole chain; between members only the engine
    # switch plus the unlinked staging that member i's exec could not cover.
    # The in-tree driver's unioned batch confine is already inside the
    # measured list figure, so no confine term applies here.
    listed = list_eligible(chain, chip)
    bubbles_list = 0.0
    list_wall = None
    if listed:
        list_wall = SUBMIT_US + sum(m.exec_us for m in chain.members)
        for i in range(n - 1):
            staging = 0.0 if (i, i + 1) in links else _io_us(chain.members[i].io_kib, chip.dma_gbps)
            residual = max(0.0, staging - chain.members[i].exec_us)
            bubbles_list += chip.list_switch_us + residual
        list_wall += bubbles_list

    exec_sum = sum(m.exec_us for m in chain.members)
    bubble_serial = serial - exec_sum
    return {
        "chip": chip.chip,
        "soc": chip.soc,
        "gen": chip.gen,
        "verb": chip.verb,
        "engines": chip.engines,
        "driver": driver,
        "members": n,
        "exec_sum_us": sum(m.exec_us for m in chain.members),
        "list_eligible": listed,
        "serial_wall_us": serial,
        "list_wall_us": list_wall,
        "serial_bubble_us": bubble_serial,
        "list_bubble_us": (list_wall - exec_sum) if listed else None,
        "saving_pct": (1 - list_wall / serial) * 100 if listed and serial else None,
    }


# Bench presets ------------------------------------------------------------

def _chain(spec):
    members = tuple(
        Member(m["program"], m["exec_us"], m.get("io_kib", 0.0)) for m in spec["members"]
    )
    links = frozenset(tuple(e) for e in spec.get("links", []))
    return Chain(members, links)


def preset(name):
    if name == "mlp-pass":
        # The jw16 20-member MLP block-pass: busy/job 0.049-0.058 ms measured.
        # 15 distinct programs over 20 members -> the session list rule
        # (2..16 members, no repeats) refuses it and every arm runs serial:
        # exactly the workload where the measured idle is the wall.
        return _chain({"members": [
            {"program": "mlp-%02d" % (i % 15), "exec_us": 52.5, "io_kib": 256}
            for i in range(20)
        ]})
    if name == "mlp-block8":
        # An 8-member distinct-program block: inside the list rule.
        return _chain({"members": [
            {"program": "blk-%02d" % i, "exec_us": 52.5, "io_kib": 256}
            for i in range(8)
        ]})
    if name == "fixture-chain":
        # The h13-anec add -> matvec 2-member chain of the #870 A/B.
        return _chain({"members": [
            {"program": "add", "exec_us": 45.0, "io_kib": 64},
            {"program": "matvec", "exec_us": 50.0, "io_kib": 0},
        ]})
    if name == "gemma-block":
        # 35 attention layers of the Gemma-4-E2B block shape (modeled exec);
        # over the list cap, so it is the chunked-list question made visible.
        return _chain({"members": [
            {"program": "attn-%02d" % i, "exec_us": 80.0, "io_kib": 128}
            for i in range(35)
        ]})
    raise ValueError(f"unknown preset {name!r}")


def bench(chain, chips=CHIPS, drivers=("intree", "repo")):
    rows = []
    for chip in chips:
        for driver in drivers:
            rows.append(simulate(chain, chip, driver=driver))
    return {
        "schema": SCHEMA,
        "members": len(chain.members),
        "distinct_programs": chain.distinct_programs,
        "list_members_cap": 16,
        "rows": rows,
    }


def _fmt_us(v):
    return "-" if v is None else f"{v:,.0f}"


def print_table(report):
    print(f"{'chip':8s} {'gen':6s} {'drv':7s} {'verb':13s} {'serial us':>10s} {'list us':>10s} "
          f"{'bubble serial':>13s} {'bubble list':>12s} {'saving':>7s}")
    for r in report["rows"]:
        saving = "-" if r["saving_pct"] is None else f"{r['saving_pct']:6.1f}%"
        eligible = "" if r["list_eligible"] else " (serial fallback)"
        print(f"{r['chip']:8s} {r['gen']:6s} {r['driver']:7s} {r['verb']:13s} "
              f"{_fmt_us(r['serial_wall_us']):>10s} {_fmt_us(r['list_wall_us']):>10s} "
              f"{_fmt_us(r['serial_bubble_us']):>13s} {_fmt_us(r['list_bubble_us']):>12s} "
              f"{saving:>7s}{eligible}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sim", help="simulate one chain spec")
    s.add_argument("--chain", required=True)
    s.add_argument("--chip", default="all")
    s.add_argument("--driver", default="repo", choices=["repo", "intree"])
    s.add_argument("--json")
    b = sub.add_parser("bench", help="per-chip sweep of a preset chain")
    b.add_argument("--preset", default="mlp-pass",
                   choices=["mlp-pass", "mlp-block8", "fixture-chain", "gemma-block"])
    b.add_argument("--json")
    a = ap.parse_args(argv)

    if a.cmd == "sim":
        spec = json.loads(open(a.chain).read())
        chain = _chain(spec)
        chips = CHIPS if a.chip == "all" else [c for c in CHIPS if c.chip == a.chip]
        if not chips:
            ap.error(f"unknown chip {a.chip!r}")
        report = {
            "schema": SCHEMA,
            "chain": spec,
            "driver": a.driver,
            "rows": [simulate(chain, c, driver=a.driver) for c in chips],
        }
    else:
        report = bench(preset(a.preset))
    if a.json:
        with open(a.json, "w") as f:
            json.dump(report, f, indent=2)
    print_table(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
