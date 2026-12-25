#!/usr/bin/env python3
"""ingest.py: check a T8112 or T6021 kit result against the driver's per-SoC data.

  ingest.py RESULT_DIR --archive IMAGE.macho
  ingest.py --macos t8112-macos-*.tar.gz

RESULT_DIR is the --out directory of collect-m1n1.py (live or replay). Every
field is computed again from the raw segments and the archive; a result whose
JSON, files or cross-checks disagree is refused (exit 1). Then the values
iBoot wrote are compared with ane_t6021's data for that SoC
(ane/t6021/ane_t6021_fwload.c, ane/t6021/ane_fw_validate.h): the ASC
tunables block, the pmgr page, RTK_soc_revision (T8112: the driver reads it
from the eFuse window, so the result only shows it), and on T6021 the
t602x-ane.dtsi alias IOVA. A difference is refused: the capture wins and the
driver data needs a fix. --macos reads a collect-macos.sh tarball.
"""
import argparse
import hashlib
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import json
from pathlib import Path
import plistlib
import re
import struct
import sys
import tarfile

sys.dont_write_bytecode = True
KIT = Path(__file__).resolve().parent
REPO = KIT.parents[1]
_spec = spec_from_loader("collect", SourceFileLoader("collect", str(KIT / "collect-m1n1.py")))
collect = module_from_spec(_spec)
_spec.loader.exec_module(collect)

HEADER = "ane/t6021/ane_fw_validate.h"
RVBAR_ADDR_MASK = 0xFF7EFFFFFFFFF800  # ane/t6021/ane_t6021_boot.h ANE_T6021_RVBAR_ADDR_MASK
PAGE = 0x4000


class Bad(Exception):
    pass


def check(ok, msg):
    if not ok:
        raise Bad(msg)


def _fields(obj, *keys):
    """Required keys of a result object; a missing key or a non-object is
    malformed capture data, refused by name instead of a KeyError/TypeError."""
    if not isinstance(obj, dict):
        raise Bad(f"expected an object, got {type(obj).__name__}")
    missing = [k for k in keys if k not in obj]
    check(not missing, f"missing field(s): {', '.join(repr(k) for k in missing)}")
    return obj


def _hex(value, what):
    """A hex-integer field of the capture; a non-string or non-hex value is
    malformed data, refused by name instead of a ValueError/TypeError."""
    try:
        return int(value, 16)
    except (TypeError, ValueError):
        raise Bad(f"{what} is not a hex integer: {value!r}") from None


def _inside(rdir, name):
    """A file name from the capture must resolve inside the result directory:
    an absolute path or one with '..' would read or vouch for a file outside
    the directory the SHA256SUMS manifest claims to cover, and a name that
    passes those checks but is a symlink out of it must not either."""
    if (not isinstance(name, str) or not name or Path(name).is_absolute()
            or ".." in Path(name).parts):
        raise Bad(f"{name!r} is not a file name inside the result directory")
    resolved = (rdir / name).resolve()
    if not resolved.is_relative_to(rdir.resolve()):
        raise Bad(f"{name!r} resolves outside the result directory")
    return resolved


def sha(data):
    return hashlib.sha256(data).hexdigest()


def load(rdir):
    """The result JSON and its two segments, after the file checks."""
    try:
        result = json.loads((rdir / "t8112-result.json").read_text())
    except ValueError as exc:
        raise Bad(f"t8112-result.json is not JSON: {exc}") from None
    check(isinstance(result, dict) and result.get("schema") == collect.SCHEMA,
          f"schema {result.get('schema') if isinstance(result, dict) else result!r} != {collect.SCHEMA!r}")
    soc = _hex(_fields(result, "soc")["soc"], "soc")
    check(soc in collect.IMAGES, f"soc {soc:#x} has no image in collect-m1n1.py")
    sums = {}
    for line in (rdir / "SHA256SUMS").read_text().splitlines():
        parts = line.split("  ", 1)
        check(len(parts) == 2 and parts[0] and parts[1], f"SHA256SUMS: malformed line {line!r}")
        sums[parts[1]] = parts[0]
    check("t8112-result.json" in sums, "SHA256SUMS does not cover t8112-result.json")
    for name, digest in sums.items():
        check(sha(_inside(rdir, name).read_bytes()) == digest, f"SHA256SUMS: {name} changed")
    segs = {}
    segments = _fields(result, "segments")["segments"]
    check(isinstance(segments, list), "segments is not a list")
    for s in segments:
        _fields(s, "file", "sha256", "size", "name")
        data = _inside(rdir, s["file"]).read_bytes()
        check(sha(data) == s["sha256"] and hex(len(data)) == s["size"], f"{s['file']}: size or sha256 != the JSON")
        segs[s["name"]] = data
    return result, soc, segs


def verify(result, soc, segs, archive):
    """Recompute the decode and cross-check the entry IOVA sources; return (fields, sources)."""
    img = collect.IMAGES[soc]
    d = _fields(result, "decode")["decode"]
    check(isinstance(d, dict), "decode is not an object")
    check("error" not in d, f"collect-m1n1 reported: {d.get('error')}")
    check(_fields(result, "archive")["archive"] == sha(archive), "the result was decoded against another archive")
    check(collect.decode(soc, archive, segs["text-segment"], segs["data-segment"]) == d,
          "the JSON decode != a fresh decode of its own segment files")
    outside = [r for r in _fields(d, "ranges")["ranges"] if not _fields(r, "field")["field"]]
    check(not outside, f"{len(outside)} differing ranges outside the iBoot fields: {outside[:3]}")
    f = _fields(d, "fields")["fields"]
    check(_hex(_fields(f, "soc")["soc"], "fields.soc") == soc, f"RTK_soc {f['soc']} != {soc:#x}")
    check(_hex(_fields(f, "cpu_pa")["cpu_pa"], "fields.cpu_pa") == img.engine + 0x1000000
          and _hex(_fields(f, "wrapper_pa")["wrapper_pa"], "fields.wrapper_pa") == img.engine + 0x1400000,
          f"cpu/wrapper {f['cpu_pa']}/{f['wrapper_pa']} != engine {img.engine:#x} + 0x1000000/0x1400000")
    check(f["pmu_base"] is not None, f"no mov/movk/movk at the SetPMUBaseAddress site {img.pmu_site:#x}")
    if result.get("engine") or result.get("darts"):
        power = _fields(result, "power")["power"]
        check(isinstance(power, dict), "power is not an object")
        check(all(_hex(power.get(n), f"power.{n}") & 0xFF == 0xFF for n in collect.GATE),
              "engine or DART registers were read while a PS word was not on")

    entry = _hex(_fields(f, "entry_iova")["entry_iova"], "fields.entry_iova")
    sources = {"DATA base - DATA vmaddr": entry}
    dvm, dvs = img.segs[1][:2]
    sr = result.get("segment_ranges") or []
    if sr:
        check(len(sr) == 2, f"{len(sr)} segment-ranges records")
        text, data = ({k: _hex(v, f"segment_ranges.{k}") for k, v in
                       _fields(r, "iova", "remap", "size").items()} for r in sr)
        check((text["iova"], text["size"], data["iova"], data["size"]) == (0, img.segs[0][1], dvm, dvs),
              f"segment-ranges iova/size {sr} != the 13.5 image layout")
        sources["segment-ranges TEXT remap"] = text["remap"]
        sources["segment-ranges DATA remap - DATA iova"] = data["remap"] - data["iova"]
    if result.get("engine"):
        rvbar = _hex(_fields(result["engine"], "rvbar")["rvbar"], "engine.rvbar")
        if rvbar & 1:
            sources["RVBAR (latched)"] = rvbar & RVBAR_ADDR_MASK
    check(len(set(sources.values())) == 1, "entry IOVA sources disagree: "
          + ", ".join(f"{k} {v:#x}" for k, v in sources.items()))
    return f, sources


SOC_DATA = {0x6021: "ane_t6021_soc", 0x8112: "ane_t8112_soc"}


def driver_data(soc):
    """(soc_revision or None for the fuse read, tunables keys, records, pmu_pa) of the driver."""
    fwload = (REPO / "ane/t6021/ane_t6021_fwload.c").read_text()
    hdr = (REPO / HEADER).read_text()
    try:
        body = fwload.split(f"const struct ane_t602x_soc {SOC_DATA[soc]} = {{", 1)[1].split("};", 1)[0]
        rev = re.search(r"\.soc_revision = (0x[0-9a-f]+)", body)
        table = re.search(r"\.tunables = &(\w+)", body).group(1)
        tun = hdr.split(f"static const struct ane_asc_tunables {table} = {{", 1)[1].split("\n};", 1)[0]
        keys = [int(k, 16) for k in re.findall(r"0x[0-9a-f]+", re.search(r"\.keys = \{([^}]*)\}", tun).group(1))]
        recs = [tuple(int(x, 16) for x in r)
                for r in re.findall(r"\{ (0x[0-9a-f]+), (0x[0-9a-f]+), (0x[0-9a-f]+) \}", tun.split(".r = {", 1)[1])]
        pmu = int(re.search(r"\.pmu_pa = (0x[0-9a-f]+)", body).group(1), 16)
        ret = (None if ".revision_fuse = true" in body else int(rev.group(1), 16)), keys, recs, pmu
    except (AttributeError, IndexError, KeyError, ValueError):
        raise Bad(f"{HEADER}/ane_t6021_fwload.c: the {SOC_DATA.get(soc)} table no longer parses") from None
    return ret


def driver_block(soc, rev):
    """The type-1 tunables block the driver writes for chip revision REV."""
    _, keys, recs, _ = driver_data(soc)
    key = next((k for k in keys if k <= rev), None)
    check(key is not None, f"the driver has no ASC tunables entry for revision {rev:#x}")
    return bytes([1, 3, 0x24, len(recs)]) + struct.pack("<I", key) + b"".join(
        struct.pack("<IQQ", *r) for r in recs)


def check_driver(f, soc):
    """A result must reproduce the per-SoC data the driver carries."""
    rev_driver, _, _, pmu = driver_data(soc)
    rev = _hex(_fields(f, "soc_revision")["soc_revision"], "fields.soc_revision")
    try:
        tun = bytes.fromhex(_fields(f, "tunables_hex")["tunables_hex"])
    except (TypeError, ValueError):
        raise Bad(f"fields.tunables_hex is not hex text: {f['tunables_hex']!r}") from None
    want = driver_block(soc, rev)
    checks = [("ASC tunables block vs the driver's table",
               (tun[:len(want)], any(tun[len(want):])), (want, False)),
              ("pmgr page vs pmu_pa", _hex(_fields(f, "pmu_base")["pmu_base"], "fields.pmu_base") & ~(PAGE - 1), pmu)]
    if rev_driver is None:
        print(f"  RTK_soc_revision {rev:#x}: the driver reads it from the eFuse window at load")
    else:
        checks.append(("RTK_soc_revision vs soc_revision", rev, rev_driver))
    if soc == 0x6021:
        alias = re.search(r"iommu-addresses = <&ane (0x[0-9a-f]+) (0x[0-9a-f]+)",
                          (REPO / "packaging/dt/t602x-ane.dtsi").read_text())
        check(alias is not None, "t602x-ane.dtsi carries no iommu-addresses alias for &ane")
        checks.append(("entry IOVA vs the t602x-ane.dtsi alias reservation", _hex(_fields(f, "entry_iova")["entry_iova"], "fields.entry_iova"),
                       int(alias.group(1), 16) << 32 | int(alias.group(2), 16)))
    for what, got, wanted in checks:
        check(got == wanted, f"{what}: differs")
        print(f"  matches the driver: {what}")


def macos(tarball):
    try:
        with tarfile.open(tarball) as t:
            files = {m.name.split("/", 1)[-1]: t.extractfile(m).read() for m in t.getmembers() if m.isfile()}
    except (tarfile.TarError, AttributeError) as exc:
        raise Bad(f"{tarball}: not a readable tarball: {exc}") from None
    _fields(files, "SHA256SUMS")
    try:
        sums_text = files["SHA256SUMS"].decode()
    except ValueError:
        raise Bad("SHA256SUMS is not UTF-8 text") from None
    for line in sums_text.splitlines():
        parts = line.split(maxsplit=1)
        check(len(parts) == 2, f"SHA256SUMS: malformed line {line!r}")
        digest, name = parts
        check(name in files, f"SHA256SUMS names {name}, which is not in the tarball")
        check(sha(files[name]) == digest, f"SHA256SUMS: {name} changed")
    for name in ("sw_vers.txt", "hw.model.txt", "hardware.txt", "chosen.txt", "arm-io.txt"):
        _fields(files, name)
        print(f"--- {name}\n{files[name].decode().strip()}")
    try:
        node = plistlib.loads(_fields(files, "ioreg-ane.plist")["ioreg-ane.plist"])
    except ValueError:
        raise Bad("ioreg-ane.plist is not a plist") from None
    node = node[0] if isinstance(node, list) else node
    check(isinstance(node, dict), "ioreg-ane.plist's root is not an object")
    seg = node.get("segment-ranges", b"")
    check(isinstance(seg, (bytes, bytearray)), "segment-ranges is not a data value")
    check(len(seg) == 64, f"the ane node has no 2-record segment-ranges ({len(seg)} bytes)")
    (tp, ti, tr, ts, tf), (dp, di, dr, ds, df) = struct.iter_unpack("<QQQII", seg)
    print(f"--- segment-ranges\n  TEXT phys {tp:#x} iova {ti:#x} remap {tr:#x} size {ts:#x} flags {tf:#x}\n"
          f"  DATA phys {dp:#x} iova {di:#x} remap {dr:#x} size {ds:#x} flags {df:#x}")
    check(tr - ti == dr - di, "TEXT and DATA remaps give different entry IOVAs")
    print(f"entry IOVA {tr - ti:#x}: the IOVA of vm 0 for the image macOS booted. On T6021 the TEXT remap\n"
          "was 0x10000000000 under both the reference boot (ioreg) and the 13.5 stub (m1n1 ADT), the latched RVBAR entry.")
    rev = re.search(rb'"chip-revision" = <([0-9a-f]{8})>', files["arm-io.txt"])
    if rev:
        print(f"/arm-io chip-revision {int.from_bytes(bytes.fromhex(rev.group(1).decode()), 'little'):#x}: "
              "a candidate for RTK_soc_revision only (on T6001 both are 0x11; no T6021 record links them).")
    print("Not from macOS: the ASC tunables (iBoot's own table) and a 13.5 preload; run collect-m1n1.py.")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("result", nargs="?", type=Path, help="collect-m1n1.py --out directory")
    ap.add_argument("--archive", help="the pinned 13.5 image of the result's SoC; fetched here when absent")
    ap.add_argument("--macos", type=Path, help="collect-macos.sh tarball")
    args = ap.parse_args(argv)
    try:
        if args.macos:
            macos(args.macos)
            return 0
        check(args.result and args.archive, "give RESULT_DIR and --archive (or --macos TARBALL)")
        result, soc, segs = load(args.result)
        f, sources = verify(result, soc, segs, collect.load_archive(soc, args.archive))
        tag = sha((args.result / "t8112-result.json").read_bytes())[:12]
        print(f"{args.result}: ok ({result['mode']}, soc {soc:#x}, result sha256 {tag}...)")
        for k in ("soc", "soc_revision", "cpu_pa", "wrapper_pa", "data_base", "entry_iova", "pmu_base",
                  "stack_guard"):
            print(f"  {k:13} {f[k]}")
        print(f"  tunables      {len(f['tunables'])} records, header {f['tunables_hex'][:16]}")
        for k, v in sources.items():
            print(f"  entry source  {k}: {v:#x}")
        if result.get("power"):
            print("  power        ", " ".join(f"{k}={v}" for k, v in result["power"].items()),
                  "| engine", result.get("engine"))
        check_driver(f, soc)
    except (Bad, collect.Refuse, OSError, KeyError, IndexError, TypeError, ValueError,
            AttributeError, RecursionError) as e:
        print(f"ingest: REFUSED: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
