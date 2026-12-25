#!/usr/bin/env python3
"""Self-test for tools/t8112-kit/ingest.py — the kit verifier.

Builds a synthetic 13.5-image archive plus preload (TEXT+DATA with
the __rtk_patch record headers, the DATA-base pointer, the ASC
tunables block and the mov/movk/movk pmu site that the real driver
carries), then checks load()/verify()/check_driver() against it and
the refusal paths. macos() gets a synthetic tarball. Host-run.
"""
import hashlib
import io
import json
import os
import plistlib
import struct
import sys
import tarfile
import tempfile
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path

KIT = Path(__file__).resolve().parent


def load_mod(name, path):
    spec = spec_from_loader(name, SourceFileLoader(name, str(path)))
    mod = module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


collect = load_mod("collect", KIT / "collect-m1n1.py")
ingest = load_mod("ingest", KIT / "ingest.py")

SOC = 0x8112
IMG = collect.IMAGES[SOC]
TUN_LEN = collect.TUNABLES_LEN
(_, TVS, TFO, TFS), (DVM, DVS, DFO, DFS) = IMG.segs
ENTRY = 0x10000000000
PMU = 0x23B70C000
REV = 0x10


def movz_movk_enc(rd, value):
    """movz xRD,#a; movk xRD,#b,lsl#16; movk xRD,#c,lsl#32."""
    ws = []
    for i, hw in enumerate((0, 1, 2)):
        op = 0xD2800000 if i == 0 else 0xF2800000
        ws.append(op | (hw << 21) | (((value >> (16 * hw)) & 0xFFFF) << 5) | rd)
    return struct.pack("<3I", *ws)


def build():
    """(archive, text, data) — a preload whose diffs all sit in fields."""
    rng = iter(((i * 2654435761) & 0xFF) for i in range(10**8))
    archive = bytes(next(rng) for _ in range(DFO + DFS))
    ref = (archive[TFO:TFO + TFS] + bytes(TVS - TFS) +
           archive[DFO:DFO + DFS] + bytes(DVS - DFS))
    live = bytearray(ref)
    # __rtk_patch record headers must match ref byte-for-byte
    values = {"stack_guard": 0xDEADBEEFCAFEF00D, "soc": SOC,
              "soc_revision": REV, "cpu_pa": IMG.engine + 0x1000000,
              "wrapper_pa": IMG.engine + 0x1400000}
    for (name, tag, n), vm in zip(collect.RECORDS, IMG.patch):
        hdr = tag + struct.pack("<I", n)
        live[vm:vm + 8] = hdr
        ref = ref[:vm] + hdr + ref[vm + 8:]
        live[vm + 8:vm + 8 + n] = values[name].to_bytes(n, "little")
    live[collect.DATA_BASE_VM:collect.DATA_BASE_VM + 8] = (
        DVM + ENTRY).to_bytes(8, "little")
    insn = movz_movk_enc(9, PMU)
    live[IMG.pmu_site:IMG.pmu_site + 12] = insn
    # the pmu site is no iBoot field: ref must already carry it
    ref = ref[:IMG.pmu_site] + insn + ref[IMG.pmu_site + 12:]
    tun = ingest.driver_block(SOC, REV)
    live[IMG.tunables:IMG.tunables + TUN_LEN] = (
        tun + bytes(TUN_LEN - len(tun)))
    # decode() recomputes ref from the archive: write the patched
    # parts (record headers, pmu site) back at their file offsets
    archive = (archive[:TFO] + ref[:TFS] + archive[TFO + TFS:DFO] +
               ref[TVS:TVS + DFS] + archive[DFO + DFS:])
    text = bytes(live[:TVS])
    data = bytes(live[TVS:TVS + DVS])
    return archive, text, data


def result_dir(root, archive, text, data, *, mutate=None,
               post_mutate=None):
    rdir = root / "result"
    rdir.mkdir(parents=True)
    (rdir / "text.bin").write_bytes(text)
    (rdir / "data.bin").write_bytes(data)
    decode = collect.decode(SOC, archive, text, data)
    result = {
        "schema": collect.SCHEMA, "soc": hex(SOC),
        "archive": hashlib.sha256(archive).hexdigest(),
        "decode": decode,
        "segments": [
            collect.segment_record("text-segment", IMG.segs[0][0], text,
                                   "text.bin"),
            collect.segment_record("data-segment", IMG.segs[1][0], data,
                                   "data.bin"),
        ],
        "segment_ranges": [
            {"phys": "0x0", "iova": "0x0", "remap": hex(ENTRY),
             "size": hex(IMG.segs[0][1])},
            {"phys": hex(DVM), "iova": hex(DVM),
             "remap": hex(DVM + ENTRY), "size": hex(DVS)},
        ],
    }
    if mutate:
        mutate(result, rdir)
    (rdir / "t8112-result.json").write_text(
        json.dumps(result, indent=1) + "\n")
    names = sorted(p.name for p in rdir.iterdir())
    (rdir / "SHA256SUMS").write_text("".join(
        f"{hashlib.sha256((rdir / n).read_bytes()).hexdigest()}  {n}\n"
        for n in names))
    if post_mutate:
        post_mutate(result, rdir)
    return rdir


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)

    def refuses(name, fn, needle=None):
        try:
            fn()
            fails.append(name)
            return ""
        except ingest.Bad as e:
            if needle and needle not in str(e):
                fails.append(f"{name} msg: {e}")
            return str(e)

    archive, text, data = build()

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        outside = root / "outside.bin"
        outside.write_bytes(b"not in the result dir")

        # happy path: load + verify + check_driver
        rdir = result_dir(root / "good", archive, text, data)
        result, soc, segs = ingest.load(rdir)
        check("soc", soc == SOC)
        check("segs", set(segs) == {"text-segment", "data-segment"})
        f, sources = ingest.verify(result, soc, segs, archive)
        check("sources", set(sources.values()) == {ENTRY})
        check("fields", int(f["soc"], 16) == SOC and
              int(f["entry_iova"], 16) == ENTRY and
              int(f["pmu_base"], 16) == PMU)
        ingest.check_driver(f, soc)  # raises on mismatch

        # load refusals
        refuses("schema", lambda: ingest.load(result_dir(
            root / "badschema", archive, text, data,
            mutate=lambda r, d: r.update(schema="x"))))
        refuses("sums missing", lambda: ingest.load(result_dir(
            root / "badsums", archive, text, data,
            post_mutate=lambda r, d: (d / "SHA256SUMS").write_text(
                ""))))
        refuses("tampered seg", lambda: ingest.load(result_dir(
            root / "tampered", archive, text, data,
            mutate=lambda r, d: (d / "data.bin").write_bytes(
                data[:100] + b"\xff" + data[101:]))))
        refuses("sums escape", lambda: ingest.load(result_dir(
            root / "escape", archive, text, data,
            post_mutate=lambda r, d: (d / "SHA256SUMS").write_text(
                (d / "SHA256SUMS").read_text() + "deadbeef  ../outside\n"))),
            "inside the result directory")
        refuses("sums abs", lambda: ingest.load(result_dir(
            root / "abs", archive, text, data,
            post_mutate=lambda r, d: (d / "SHA256SUMS").write_text(
                (d / "SHA256SUMS").read_text() + "deadbeef  /etc/passwd\n"))),
            "inside the result directory")
        refuses("sums bad line", lambda: ingest.load(result_dir(
            root / "badline", archive, text, data,
            post_mutate=lambda r, d: (d / "SHA256SUMS").write_text(
                (d / "SHA256SUMS").read_text() + "noseparator\n"))),
            "malformed line")
        refuses("seg escape", lambda: ingest.load(result_dir(
            root / "segesc", archive, text, data,
            mutate=lambda r, d: r["segments"][0].update(file="../outside"))),
            "inside the result directory")
        refuses("seg symlink", lambda: ingest.load(result_dir(
            root / "segsym", archive, text, data,
            post_mutate=lambda r, d: (
                (d / "data.bin").unlink(),
                os.symlink(outside, d / "data.bin")))),
            "resolves outside")
        refuses("soc not hex", lambda: ingest.load(result_dir(
            root / "sochex", archive, text, data,
            mutate=lambda r, d: r.update(soc={"bad": 1}))), "not a hex integer")
        refuses("no segments", lambda: ingest.load(result_dir(
            root / "nosegs", archive, text, data,
            mutate=lambda r, d: r.pop("segments"))), "missing field")
        refuses("result not object", lambda: ingest.load(result_dir(
            root / "notdict", archive, text, data,
            post_mutate=lambda r, d: (d / "t8112-result.json").write_text("[1]"))),
            "schema")

        # verify refusals
        def v(mut):
            rd = result_dir(root / ("v" + mut), archive, text, data)
            r, s, g = ingest.load(rd)
            if mut == "outside":
                bad = bytearray(g["text-segment"])
                bad[0x100] ^= 0xFF
                g["text-segment"] = bytes(bad)
            elif mut == "soc":
                # _COS value at vm 0xBA7FB lives in the DATA seg
                bad = bytearray(g["data-segment"])
                bad[0xBA7FB - DVM:0xBA7FB - DVM + 4] = (
                    0x6021).to_bytes(4, "little")
                g["data-segment"] = bytes(bad)
            if mut in ("outside", "soc"):
                r["decode"] = collect.decode(
                    SOC, archive, g["text-segment"],
                    g["data-segment"])
            if mut == "ranges":
                r["segment_ranges"][1]["remap"] = hex(
                    int(r["segment_ranges"][1]["remap"], 16) + 0x4000)
            elif mut == "engine":
                r["engine"] = {"rvbar": hex(ENTRY | 1)}
            ingest.verify(r, s, g, archive)

        refuses("outside field", lambda: v("outside"),
                "outside the iBoot fields")
        refuses("soc field", lambda: v("soc"), "RTK_soc")
        refuses("sources disagree", lambda: v("ranges"),
                "sources disagree")

        # check_driver refusal: tunables tail not zero
        f_bad = dict(f)
        tun = bytearray.fromhex(f["tunables_hex"])
        want = ingest.driver_block(SOC, REV)
        tun[len(want)] = 1
        f_bad["tunables_hex"] = tun.hex()
        refuses("driver tunables",
                lambda: ingest.check_driver(f_bad, soc), "tunables")
        f_bad2 = dict(f)
        f_bad2["pmu_base"] = hex(PMU + 0x8000)
        refuses("driver pmu", lambda: ingest.check_driver(f_bad2, soc),
                "pmgr")
        f_bad3 = dict(f)
        f_bad3["pmu_base"] = {"x": 1}
        refuses("pmu not hex", lambda: ingest.check_driver(f_bad3, soc),
                "not a hex integer")
        f_bad4 = dict(f)
        f_bad4["tunables_hex"] = "zz"
        refuses("tunables not hex", lambda: ingest.check_driver(f_bad4, soc),
                "not hex text")
        f_bad5 = dict(f)
        f_bad5["soc_revision"] = None
        refuses("rev not hex", lambda: ingest.check_driver(f_bad5, soc),
                "not a hex integer")
        refuses("no decode", lambda: ingest.verify(
            {k: v for k, v in result.items() if k != "decode"}, soc, segs, archive),
            "missing field")

        # macos(): a synthetic tarball
        seg = struct.pack("<QQQII", 0x800000000, 0, ENTRY, 0xB4000, 0)
        seg += struct.pack("<QQQII", 0x8000B4000, DVM, DVM + ENTRY,
                           DVS, 0)
        node = {"segment-ranges": seg, "name": "ane"}
        files = {
            "sw_vers.txt": b"ProductName: macOS\n",
            "hw.model.txt": b"Mac14,7\n",
            "hardware.txt": b"hw\n",
            "chosen.txt": b"chosen\n",
            "arm-io.txt": b'"chip-revision" = <10000000>\n',
            "ioreg-ane.plist": plistlib.dumps(node),
        }
        sums = "".join(
            f"{hashlib.sha256(b).hexdigest()}  {n}\n"
            for n, b in files.items())
        files["SHA256SUMS"] = sums.encode()
        tarball = root / "macos.tar"
        with tarfile.open(tarball, "w") as t:
            for n, b in files.items():
                ti = tarfile.TarInfo(n)
                ti.size = len(b)
                t.addfile(ti, io.BytesIO(b))
        ingest.macos(tarball)  # raises on mismatch

        # macos refusal: tampered file vs SHA256SUMS
        files["sw_vers.txt"] = b"changed\n"
        tarball2 = root / "macos2.tar"
        with tarfile.open(tarball2, "w") as t:
            for n, b in files.items():
                ti = tarfile.TarInfo(n)
                ti.size = len(b)
                t.addfile(ti, io.BytesIO(b))
        refuses("macos sums", lambda: ingest.macos(tarball2),
                "changed")

        # macos refusal: the manifest names a file the tarball does not carry
        base = {
            "sw_vers.txt": b"ProductName: macOS\n",
            "hw.model.txt": b"Mac14,7\n",
            "hardware.txt": b"hw\n",
            "chosen.txt": b"chosen\n",
            "arm-io.txt": b'"chip-revision" = <10000000>\n',
            "ioreg-ane.plist": plistlib.dumps(node),
        }
        sums3 = "".join(f"{hashlib.sha256(b).hexdigest()}  {n}\n"
                        for n, b in base.items())
        tar3 = {n: b for n, b in base.items() if n != "sw_vers.txt"}
        tar3["SHA256SUMS"] = sums3.encode()
        tarball3 = root / "macos3.tar"
        with tarfile.open(tarball3, "w") as t:
            for n, b in tar3.items():
                ti = tarfile.TarInfo(n)
                ti.size = len(b)
                t.addfile(ti, io.BytesIO(b))
        refuses("macos missing member", lambda: ingest.macos(tarball3),
                "not in the tarball")

        # macos refusal: a plist root that is not an object
        base["ioreg-ane.plist"] = plistlib.dumps(["x"])
        base["SHA256SUMS"] = "".join(
            f"{hashlib.sha256(b).hexdigest()}  {n}\n"
            for n, b in base.items()).encode()
        tarball4 = root / "macos4.tar"
        with tarfile.open(tarball4, "w") as t:
            for n, b in base.items():
                ti = tarfile.TarInfo(n)
                ti.size = len(b)
                t.addfile(ti, io.BytesIO(b))
        refuses("macos plist root", lambda: ingest.macos(tarball4),
                "root is not an object")

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
