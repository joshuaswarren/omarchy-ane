#!/usr/bin/env python3
"""Run the H15 add HWX on an M3-family ANE (base M3 T8122 / J615, M3 Pro
T6030 / J514s-J516s) through the in-tree aurora-silicon/linux ANE driver
(/dev/accel/accelN, DRM ABI 3) and check the output against the shared
add golden.

Route gates, in order:

  1. The live device tree's ANE node matches a SoC row the in-tree driver
     is qualified to serve (the SoC's node path, apple,<soc>-ane
     compatible, apple,ane-type, DART stream count, and -- on parts whose
     binding admits them -- the loader-injected memory-region plus the
     preload properties the in-tree preflight requires: on T6030
     apple,firmware-preloaded, the static apple,firmware-iovas pair,
     apple,dapf-ranges, and /chosen/apple,ane-cold-boot ownership
     evidence). --soc forces one row; without it the node's compatible
     picks the row.
  2. /dev/accel/accelN is bound to the in-tree driver, whose platform
     driver name is ane_t6021 on every SoC it serves. An ane_h15 binding
     is the out-of-tree module claiming the device and is refused as a
     collision.
  3. The HWX is an H15 program (magic 0xbeefface, cpu type 0x80,
     hwx_subtype 6): fixtures/h15-hwx/add/model.hwx by default.
  4. The output digests to the shared golden
     94041b7cc10a66dfd76ecfd469728ad9d66f68b508f4a9744ce41208d6a4de0b.
     The input generator, the 512-lane surface packing and the valid-plane
     check are the omarchy-ane-smoke ones, so the expected bytes are the
     H14 add golden the fixture README pins for the M3 family.

This tool runs on the target. --self-test exercises the gates offline
against a synthetic root and never touches a device.
"""
from __future__ import annotations
import argparse
import hashlib
import os
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
DT = "sys/firmware/devicetree/base"
INTREE_DRIVER = "ane_t6021"
OUT_OF_TREE = "ane_h15"

# SoC rows the in-tree driver is qualified to serve (its of_match binds
# every listed compatible, but only qualified platform rows reach probe).
# T8122: memory-region carries the loader's preload reservations.
# T6030 (in-tree support merged in aurora-silicon/linux#4342): the preload
# layout is the static firmware-iovas pair, memory-region stays optional
# in the binding, and the in-tree preflight additionally requires
# apple,firmware-preloaded, >=5 DAPF records and /chosen cold-boot
# ownership evidence; memory-region is still checked when present.
SOCS = (
    {
        "soc": "t8122",
        "node": "soc/ane@310000000",
        "compatible": b"apple,t8122-ane",
        "ane_type": 0xB0,
        "dart_streams": 3,
        "need_memory_region": True,
        "preload": None,
    },
    {
        "soc": "t6030",
        "node": "soc/ane@308000000",
        "compatible": b"apple,t6030-ane",
        "ane_type": 0xC0,
        "dart_streams": 3,
        "need_memory_region": False,
        "preload": {
            "iovas": (0x10000000000, 0x100000C8000),
            "dapf_min": 5,
            "cold_boot_prop": "apple,ane-cold-boot",
        },
    },
)
H15_ADD = "h15-hwx/add/model.hwx"
GOLDEN = "94041b7cc10a66dfd76ecfd469728ad9d66f68b508f4a9744ce41208d6a4de0b"
LANES, PLANE = 512, 64
REPEAT = 20


class Refuse(Exception):
    """A route gate that cannot pass: report and exit 2."""


def read_prop(node: Path, name: str) -> bytes:
    try:
        return (node / name).read_bytes()
    except OSError as e:
        raise Refuse(f"{node}: cannot read {name}: {e.strerror}") from e


def find_soc(root: Path, forced: str | None) -> dict:
    """Pick the SoC row the live device tree's ANE node belongs to."""
    rows = {r["soc"]: r for r in SOCS}
    if forced:
        if forced not in rows:
            raise Refuse(f"--soc {forced}: no row; known SoCs are "
                         + ", ".join(sorted(rows)))
        row = rows[forced]
        node = root / DT / row["node"]
        if not node.is_dir():
            raise Refuse(f"{node}: --soc {forced} but the node is absent")
        compatible = read_prop(node, "compatible").split(b"\0")
        if row["compatible"] not in compatible:
            raise Refuse(f"{node}: --soc {forced} but compatible is "
                         f"{[c.decode(errors='replace') for c in compatible]}, "
                         f"expected {row['compatible'].decode()}")
        return row
    soc_dir = root / DT / "soc"
    seen = []
    try:
        seen = sorted(p.name for p in soc_dir.iterdir() if p.name.startswith("ane@"))
    except OSError:
        pass
    for row in SOCS:
        node = root / DT / row["node"]
        if not node.is_dir():
            continue
        compatible = read_prop(node, "compatible").split(b"\0")
        if row["compatible"] in compatible:
            return row
    if seen:
        raise Refuse(f"{soc_dir}: ANE node(s) {seen} matched no served SoC; "
                     "the in-tree driver is not qualified on this part")
    raise Refuse(f"{soc_dir}: no ane@ node; the device tree must describe "
                 "one of " + ", ".join("/" + r["node"] for r in SOCS))


def validate_dt(root: Path, soc: str | None = None) -> str:
    """Gate 1: the live ANE node has its preload evidence, type and DARTs."""
    row = find_soc(root, soc)
    node = root / DT / row["node"]
    memory_region = read_prop(node, "memory-region") if (
        node / "memory-region").exists() else b""
    if row["need_memory_region"]:
        if not memory_region or len(memory_region) % 4:
            raise Refuse(f"{node}: missing memory-region; the loader must inject the two "
                         "no-map reserved-memory regions")
    elif memory_region and len(memory_region) % 4:
        raise Refuse(f"{node}: memory-region is {len(memory_region)} B, "
                     "not an array of 32-bit phandles")
    raw = read_prop(node, "apple,ane-type")
    if len(raw) != 4:
        raise Refuse(f"{node}: apple,ane-type is {len(raw)} B, expected 4")
    ane_type = struct.unpack(">I", raw)[0]
    if ane_type != row["ane_type"]:
        raise Refuse(f"{node}: apple,ane-type {ane_type:#x} != {row['ane_type']:#x} "
                     f"({row['soc']}); this device is not the M3 ANE this route covers")
    iommus = read_prop(node, "iommus")
    if len(iommus) != row["dart_streams"] * 8:
        raise Refuse(f"{node}: iommus lists {len(iommus) // 8} DART stream(s), "
                     f"expected {row['dart_streams']} (each <phandle, stream> pair is 8 B)")
    pre = row["preload"]
    if pre:
        if not (node / "apple,firmware-preloaded").exists():
            raise Refuse(f"{node}: missing apple,firmware-preloaded; the in-tree "
                         "preflight only boots a bootloader-preloaded engine")
        raw = read_prop(node, "apple,firmware-iovas")
        iovas = struct.unpack(f">{len(raw) // 8}Q", raw) if len(raw) % 8 == 0 else ()
        if tuple(iovas) != pre["iovas"]:
            raise Refuse(f"{node}: apple,firmware-iovas "
                         f"{tuple(hex(i) for i in iovas)} != "
                         f"{tuple(hex(i) for i in pre['iovas'])}; "
                         "the preload layout the in-tree row pins differs")
        dapf = read_prop(node, "apple,dapf-ranges")
        if len(dapf) % 16 or len(dapf) // 16 < pre["dapf_min"]:
            raise Refuse(f"{node}: apple,dapf-ranges is {len(dapf)} B, expected "
                         f"at least {pre['dapf_min']} 16-byte records")
        chosen = root / DT / "chosen" / pre["cold_boot_prop"]
        if not chosen.exists():
            raise Refuse(f"{chosen}: missing cold-boot ownership evidence; "
                         "the in-tree preflight refuses preload boot without it")
    got = f"memory-region {len(memory_region)} B" if memory_region else "static preload iovas"
    return f"{row['soc']}: {got}, ane-type {ane_type:#x}, {row['dart_streams']} DART streams"


def accel_device(root: Path, index: int) -> Path:
    """Gate 2: accelN is bound to the in-tree driver, never to ane_h15."""
    device = root / f"sys/class/accel/accel{index}/device"
    if not device.exists():
        raise Refuse(f"{device}: no accel device; is the in-tree ANE driver "
                     "(CONFIG_DRM_ACCEL_ANE) loaded?")
    try:
        target = os.readlink(device / "driver")
    except OSError:
        raise Refuse(f"{device}: no driver bound; check journalctl -k -g ane")
    name = target.rsplit("/", 1)[-1]
    if name == OUT_OF_TREE:
        raise Refuse(f"{device}: bound to {OUT_OF_TREE}; the in-tree route needs "
                     f"{INTREE_DRIVER} — unload the out-of-tree module")
    if name != INTREE_DRIVER:
        raise Refuse(f"{device}: bound to {name!r}, expected in-tree {INTREE_DRIVER!r}")
    return device


def check_hwx(path: Path) -> None:
    """Gate 3: the program is an H15 (hwx_subtype 6) HWX."""
    try:
        head = path.read_bytes()[:32]
    except OSError as e:
        raise Refuse(f"HWX {path}: {e.strerror}") from e
    if len(head) < 32:
        raise Refuse(f"HWX {path}: {len(head)} B; an H15 HWX header is 32 B")
    magic, cputype, subtype = struct.unpack_from("<3I", head)
    if (magic, cputype, subtype) != (0xBEEFFACE, 0x80, 6):
        raise Refuse(f"HWX {path}: magic {magic:#x} cputype {cputype:#x} subtype {subtype:#x}; "
                     "expected an H15 HWX (0xbeefface, 0x80, hwx_subtype 6)")


# The shared 512-lane add generator, packing and valid-plane check from
# packaging/omarchy-ane-smoke: the H15 fixture's golden is the H14 add golden
# (fixtures/h15-hwx/add/README.md).
def inputs(tag: str) -> list[int]:
    bits = []
    for j in range(LANES):
        r = int.from_bytes(hashlib.sha256(f"{tag}{j}".encode()).digest()[:4], "little")
        bits.append((r >> 31) << 15 | (11 + (r >> 10) % 7) << 10 | (r & 0x3FF))
    return bits


def fp16_units(bits: int) -> int:
    sign, exp, frac = bits >> 15, (bits >> 10) & 31, bits & 1023
    value = frac if exp == 0 else (1024 + frac) << (exp - 1)
    return -value if sign else value


def round_fp16_units(value: int) -> int:
    """Encode exact 2^-24 units, rounding to nearest and ties away from zero."""
    sign = 0x8000 if value < 0 else 0
    n = abs(value)
    if n < 1024:
        return sign | n
    shift = max(n.bit_length() - 11, 0)
    quantum = 1 << shift
    n = ((n + quantum // 2) // quantum) * quantum
    exponent = n.bit_length() - 10
    significand = n >> (exponent - 1)
    if significand == 2048:
        exponent += 1
        significand = 1024
    return sign | (exponent << 10) | (significand - 1024)


def add_fp16(a: int, b: int) -> int:
    return round_fp16_units(fp16_units(a) + fp16_units(b))


def surface(bits: list[int]) -> bytes:
    buf = bytearray(LANES * PLANE)
    for j, v in enumerate(bits):
        struct.pack_into("<H", buf, j * PLANE, v)
    return bytes(buf)


def valid(data: bytes) -> bytes:
    return b"".join(data[j * PLANE:j * PLANE + 2] for j in range(LANES))


def golden_digest() -> str:
    """Recompute the golden from the generator instead of trusting the constant."""
    a, b = inputs("a"), inputs("b")
    return hashlib.sha256(valid(surface([add_fp16(x, y) for x, y in zip(a, b)]))).hexdigest()


def find_runner(explicit: str | None) -> Path:
    for cand in (explicit, HERE / "ane-run", REPO / "packaging/omarchy-ane-run"):
        if cand and Path(cand).is_file() and os.access(cand, os.X_OK):
            return Path(cand)
    raise Refuse("no ane-run; build tools/ane-run (make -C tools ane-run) or pass --runner")


def submit(runner: Path, hwx: Path, accel_index: int, repeat: int) -> str:
    """Gate 4: run the add and digest the valid planes against the golden."""
    work = Path(tempfile.mkdtemp(prefix="m3-intree-ane."))
    try:
        a, b, y = work / "a.fp16", work / "b.fp16", work / "y.fp16"
        a.write_bytes(surface(inputs("a")))
        b.write_bytes(surface(inputs("b")))
        cmd = [str(runner), "--hwx", str(hwx), "--dev", str(accel_index),
               "--in", f"0={a}", "--in", f"1={b}", "--out", f"0={y}",
               "--repeat", str(repeat), "--check", "add", "--time"]
        p = subprocess.run(cmd, capture_output=True, text=True)
        if p.stdout.strip():
            print(p.stdout.strip())
        if p.returncode:
            raise Refuse(f"{runner.name} exited {p.returncode}: {p.stderr.strip().splitlines()[-1] if p.stderr.strip() else 'no stderr'}")
        data = y.read_bytes() if y.exists() else b""
        if len(data) != LANES * PLANE:
            raise Refuse(f"output surface has {len(data)} B, expected {LANES * PLANE} B")
        digest = hashlib.sha256(valid(data)).hexdigest()
        if digest != GOLDEN:
            raise Refuse(f"output digest {digest[:16]}… != golden {GOLDEN[:16]}…: "
                         "the add output differs from the shared reference")
        return digest
    finally:
        import shutil
        shutil.rmtree(work, ignore_errors=True)


def _ane_node(root: Path, row: dict, darts: int = 3) -> Path:
    """Materialize a synthetic live-DT ane node for a SoC row."""
    node = root / DT / row["node"]
    node.mkdir(parents=True)
    (node / "compatible").write_bytes(row["compatible"] + b"\0apple,ane\0")
    (node / "apple,ane-type").write_bytes(struct.pack(">I", row["ane_type"]))
    (node / "iommus").write_bytes(b"\x00" * (darts * 8))
    return node


def _t6030_props(root: Path, node: Path, row: dict) -> None:
    pre = row["preload"]
    (node / "apple,firmware-preloaded").touch()
    (node / "apple,firmware-iovas").write_bytes(
        struct.pack(">2Q", *pre["iovas"]))
    (node / "apple,dapf-ranges").write_bytes(b"\x00" * (pre["dapf_min"] * 16))
    chosen = root / DT / "chosen"
    chosen.mkdir(parents=True, exist_ok=True)
    (chosen / pre["cold_boot_prop"]).touch()


def self_test() -> None:
    """Exercise every gate against a synthetic root; never touches a device."""
    import shutil
    root = Path(tempfile.mkdtemp(prefix="m3-intree-selftest."))
    try:
        t8122 = next(r for r in SOCS if r["soc"] == "t8122")
        t6030 = next(r for r in SOCS if r["soc"] == "t6030")
        node = _ane_node(root, t8122)
        (node / "memory-region").write_bytes(b"\x00\x00\x00\x01\x00\x00\x00\x02")
        device = root / "sys/class/accel/accel0/device"
        device.mkdir(parents=True)
        (device / "driver").symlink_to(f"../../../../bus/platform/drivers/{INTREE_DRIVER}")

        validate_dt(root)
        accel_device(root, 0)
        check_hwx(REPO / "fixtures" / H15_ADD)
        assert golden_digest() == GOLDEN, "generator no longer produces the pinned golden"

        (node / "memory-region").unlink()
        try:
            validate_dt(root)
        except Refuse as e:
            assert "memory-region" in str(e), e
        else:
            raise AssertionError("missing memory-region accepted")
        (node / "memory-region").write_bytes(b"\x00\x00\x00\x01\x00\x00\x00\x02")

        (node / "apple,ane-type").write_bytes(struct.pack(">I", 0xC0))
        try:
            validate_dt(root)
        except Refuse as e:
            assert "ane-type" in str(e), e
        else:
            raise AssertionError("wrong ane-type accepted")
        (node / "apple,ane-type").write_bytes(struct.pack(">I", t8122["ane_type"]))

        (node / "iommus").write_bytes(b"\x00" * 8)
        try:
            validate_dt(root)
        except Refuse as e:
            assert "DART" in str(e), e
        else:
            raise AssertionError("wrong DART stream count accepted")
        (node / "iommus").write_bytes(b"\x00" * (t8122["dart_streams"] * 8))

        (device / "driver").unlink()
        (device / "driver").symlink_to(f"../../../../bus/platform/drivers/{OUT_OF_TREE}")
        try:
            accel_device(root, 0)
        except Refuse as e:
            assert OUT_OF_TREE in str(e), e
        else:
            raise AssertionError("ane_h15 collision accepted")

        (device / "driver").unlink()
        (device / "driver").symlink_to("../../../../bus/platform/drivers/ane_upstream_v1")
        try:
            accel_device(root, 0)
        except Refuse as e:
            assert INTREE_DRIVER in str(e), e
        else:
            raise AssertionError("non-intree driver accepted")

        (device / "driver").unlink()
        try:
            accel_device(root, 0)
        except Refuse as e:
            assert "no driver bound" in str(e), e
        else:
            raise AssertionError("unbound accel device accepted")

        # T6030 (in-tree since aurora-silicon/linux#4342): the preload
        # evidence set is static firmware-iovas + firmware-preloaded +
        # dapf-ranges + /chosen cold-boot, no memory-region required.
        r2 = root / "t6030"
        n2 = _ane_node(r2, t6030)
        _t6030_props(r2, n2, t6030)
        assert "t6030" in validate_dt(r2), "T6030 row did not pass its own gates"
        (n2 / "memory-region").write_bytes(b"\x00\x00\x00\x01\x00\x00\x00\x02")
        validate_dt(r2)  # optional memory-region present stays a pass
        (n2 / "memory-region").write_bytes(b"\x00\x01")
        try:
            validate_dt(r2)
        except Refuse as e:
            assert "phandles" in str(e), e
        else:
            raise AssertionError("misaligned memory-region accepted")
        (n2 / "memory-region").unlink()

        pre = t6030["preload"]
        for prop, needle, restore in (
            ("apple,firmware-preloaded", "firmware-preloaded",
             lambda p: p.touch()),
            ("apple,firmware-iovas", "firmware-iovas",
             lambda p: p.write_bytes(struct.pack(">2Q", *pre["iovas"]))),
            ("apple,dapf-ranges", "dapf-ranges",
             lambda p: p.write_bytes(b"\x00" * (pre["dapf_min"] * 16))),
        ):
            (n2 / prop).unlink()
            try:
                validate_dt(r2)
            except Refuse as e:
                assert needle in str(e), (needle, e)
            else:
                raise AssertionError(f"missing {prop} accepted")
            restore(n2 / prop)

        # Wrong firmware-iovas contents refuse too, not just absence.
        (n2 / "apple,firmware-iovas").write_bytes(
            struct.pack(">2Q", pre["iovas"][0], 0xDEAD0000))
        try:
            validate_dt(r2)
        except Refuse as e:
            assert "firmware-iovas" in str(e), e
        else:
            raise AssertionError("wrong firmware-iovas accepted")
        (n2 / "apple,firmware-iovas").write_bytes(
            struct.pack(">2Q", *pre["iovas"]))
        (r2 / DT / "chosen" / t6030["preload"]["cold_boot_prop"]).unlink()
        try:
            validate_dt(r2)
        except Refuse as e:
            assert "cold-boot" in str(e), e
        else:
            raise AssertionError("missing cold-boot evidence accepted")
        _t6030_props(r2, n2, t6030)

        # An ANE node whose compatible matches no served SoC (e.g. T6031)
        # refuses as unqualified, and a wrong forced row refuses too.
        r3 = root / "t6031"
        n3 = _ane_node(r3, {**t6030, "node": "soc/ane@299999999",
                            "compatible": b"apple,t6031-ane",
                            "ane_type": 0xE0})
        try:
            validate_dt(r3)
        except Refuse as e:
            assert "no served SoC" in str(e), e
        else:
            raise AssertionError("T6031 node accepted")
        try:
            validate_dt(r3, "t6030")
        except Refuse:
            pass
        else:
            raise AssertionError("forced wrong SoC row accepted")
        # A node at the row's own address with a different compatible
        # must still refuse under --soc (the forced row is not a
        # compatible skip).
        r4 = root / "t6031-at-t6030"
        n4 = _ane_node(r4, {**t6030, "compatible": b"apple,t6031-ane"})
        try:
            validate_dt(r4, "t6030")
        except Refuse as e:
            assert "compatible" in str(e), e
        else:
            raise AssertionError("forced row skipped the compatible check")
        try:
            validate_dt(r3, "t9000")
        except Refuse as e:
            assert "no row" in str(e), e
        else:
            raise AssertionError("unknown --soc accepted")

        print("self-test: dt pass, memory-region refusal, ane-type refusal, "
              "DART-count refusal, ane_h15 collision refusal, wrong-driver "
              "refusal, unbound-device refusal, T6030 preload gates and "
              "refusals, unserved-SoC and forced-row refusals, fixture "
              "header, golden recompute — all ok")
    finally:
        shutil.rmtree(root, ignore_errors=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", type=Path, default=Path("/"), help="system root (tests)")
    ap.add_argument("--soc", type=str, default=None,
                    help="force one SoC row (" + ", ".join(r["soc"] for r in SOCS) +
                    "); default auto-detects from the live DT compatible")
    ap.add_argument("--accel", type=int, default=0, help="/dev/accel/accelN index")
    ap.add_argument("--hwx", type=Path, default=None, help=f"program (default fixtures/{H15_ADD})")
    ap.add_argument("--repeat", type=int, default=REPEAT, help=f"executions per submit (default {REPEAT})")
    ap.add_argument("--runner", type=str, default=None, help="ane-run path (default tools/ane-run)")
    ap.add_argument("--self-test", action="store_true", help="exercise the gates offline and exit")
    args = ap.parse_args(argv)

    if args.self_test:
        self_test()
        return 0
    hwx = args.hwx or REPO / "fixtures" / H15_ADD
    try:
        print(f"GATE dt: {validate_dt(args.root, args.soc)}")
        accel_device(args.root, args.accel)
        print(f"GATE accel: /dev/accel/accel{args.accel} bound to {INTREE_DRIVER}")
        check_hwx(hwx)
        print(f"GATE hwx: {hwx} is an H15 (hwx_subtype 6) program")
        runner = find_runner(args.runner)
        digest = submit(runner, hwx, args.accel, args.repeat)
    except Refuse as e:
        print(f"m3-intree-ane-run: refused: {e}", file=sys.stderr)
        return 2
    print(f"PASS: in-tree ANE route verified, repeat={args.repeat} sha256={digest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
