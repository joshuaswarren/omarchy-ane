#!/usr/bin/env python3
"""Self-test for ane/h17/diagnostic_preflight.py — the publication
identity gate.

build_id over synthetic GNU ELF notes, sha(), and check() against
a synthetic filesystem root: full MATCHED, then each refusal
(manifest fields/schema/digests, boot id, osrelease, build-id
mismatch, param off, wrong board, ane module loaded, vermagic
mismatch, file digest differs). Host-run.
"""
import hashlib
import importlib.util
import struct
import sys
import tempfile
import uuid
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "diag", REPO / "ane/h17/diagnostic_preflight.py")
dp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dp)


def gnu_note(build_hex):
    desc = bytes.fromhex(build_hex)
    namesz, descsz = 4, len(desc)
    return (struct.pack("<III", namesz, descsz, 3) + b"GNU\0" +
            bytes(-4 % 4) + desc + bytes(-descsz % 4))


def boot_uuid():
    return str(uuid.uuid4())


def build_root(root, *, boot_id=None, osrelease=None, notes=None,
               param="Y", compat=b"apple,j700\0apple,t8140\0",
               modules="sunrpc 1 0 - Live 0x0\n", files=None):
    def put(rel, data):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, str):
            p.write_text(data)
        else:
            p.write_bytes(data)

    put("proc/sys/kernel/random/boot_id",
        (boot_id or boot_uuid()) + "\n")
    put("proc/sys/kernel/osrelease", (osrelease or dp.RELEASE) + "\n")
    put("sys/kernel/notes",
        notes if notes is not None else gnu_note("ab" * 20))
    put("sys/module/apple_dart/parameters/h17_pub_diag", param + "\n")
    put("proc/device-tree/compatible", compat)
    put("proc/modules", modules)
    for rel, data in (files or {}).items():
        put(rel, data)


def manifest(root, module, *, build_hex="ab" * 20):
    return {
        "schema": "h17-publication-identity.v1",
        "source_commit": dp.SOURCE,
        "patch_sha256": dp.PATCH,
        "kernel_release": dp.RELEASE,
        "kernel_build_id": build_hex,
        "image_sha256": hashlib.sha256(
            (root / f"lib/modules/{dp.RELEASE}/vmlinuz")
            .read_bytes()).hexdigest(),
        "module_sha256": hashlib.sha256(
            Path(module).read_bytes()).hexdigest(),
        "firmware_sha256": hashlib.sha256(
            (root / dp.FIRMWARE).read_bytes()).hexdigest(),
    }


def main():
    fails = []

    def check(name, cond):
        if not cond:
            fails.append(name)

    # build_id over GNU notes
    check("build_id", dp.build_id(gnu_note("ab" * 20)) == "ab" * 20)
    two = gnu_note("ab" * 20) + gnu_note("cd" * 20)
    for name, blob, needle in (
            ("two ids", two, "exactly one"),
            ("short hdr", b"\0" * 5, "header"),
            ("trunc desc", struct.pack("<III", 4, 99, 3) + b"GNU\0",
             "note"),
            ("bad len", gnu_note("ab" * 4), "exactly one")):
        try:
            dp.build_id(blob)
            fails.append(f"build_id {name}")
        except ValueError as e:
            check(f"build_id {name} msg", needle in str(e))

    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "root"
        root.mkdir()
        module = Path(td) / "ane_h17.ko"
        module.write_bytes(b"fake module bytes")
        build_root(root, files={
            f"lib/modules/{dp.RELEASE}/vmlinuz": b"kernel image",
            dp.FIRMWARE: b"firmware blob",
        })
        expected = manifest(root, module)

        r = dp.check(expected, module, dp.RELEASE + " SMP", root)
        check("matched", r["identity"] == "MATCHED")
        check("armed", r["arms_rung"] is False)
        check("reason", "identity-only" in r["reason"])
        check("boot id", "boot_id" in r)

        def refuses(name, exp=None, mod=module, ver=dp.RELEASE + " SMP",
                    mutate=None):
            r2root = Path(td) / name.replace(" ", "_")
            r2root.mkdir(exist_ok=True)
            # fresh root per case unless mutate says otherwise
            build_root(r2root, files={
                f"lib/modules/{dp.RELEASE}/vmlinuz": b"kernel image",
                dp.FIRMWARE: b"firmware blob",
            })
            e = exp if exp is not None else manifest(r2root, mod)
            if mutate:
                mutate(r2root)
            r = dp.check(e, mod, ver, r2root)
            if r["identity"] == "REFUSED":
                return r["reason"]
            print(f"{name}: {r}", file=sys.stderr)
            fails.append(name)
            return None

        check("fields", "manifest fields" in refuses(
            "fields", exp={}))
        check("schema", "reviewed diagnostic" in refuses(
            "schema", exp=dict(expected, schema="x")))
        check("digest shape", "manifest digest" in refuses(
            "digest", exp=dict(expected, image_sha256="zz")))
        check("bad build id field", "manifest build ID" in refuses(
            "bidfield", exp=dict(expected, kernel_build_id="zz")))
        check("boot uuid", refuses(
            "boot", mutate=lambda r: (r / "proc/sys/kernel/random/"
                                     "boot_id").write_text("junk\n"))
            is not None)
        check("failed boot", "failed/pinned" in refuses(
            "fboot", mutate=lambda r: (r / "proc/sys/kernel/random/"
                                       "boot_id").write_text(
                                           dp.FAILED_BOOT + "\n")))
        check("osrelease", "kernel release" in refuses(
            "osrel", mutate=lambda r: (r / "proc/sys/kernel/"
                                       "osrelease").write_text(
                                           "0.0.0\n")))
        check("notes differ", "build ID differs" in refuses(
            "notes", mutate=lambda r: (r / "sys/kernel/notes")
            .write_bytes(gnu_note("cd" * 20))))
        check("param off", "not enabled" in refuses(
            "param", mutate=lambda r: (r / "sys/module/apple_dart/"
                                       "parameters/h17_pub_diag")
            .write_text("N\n")))
        check("board", "board/SoC" in refuses(
            "board", mutate=lambda r: (r / "proc/device-tree/"
                                       "compatible").write_bytes(
                                           b"apple,j313\0")))
        check("mod loaded", "fresh boot" in refuses(
            "modload", mutate=lambda r: (r / "proc/modules")
            .write_text("ane 1 0 - Live 0x0\n")))
        check("vermagic", "vermagic differs" in refuses(
            "verm", ver="9.9.9 SMP"))
        check("image sha", "image_sha256 differs" in refuses(
            "imgsha", mutate=lambda r: (
                r / f"lib/modules/{dp.RELEASE}/vmlinuz")
            .write_bytes(b"other")))

    if fails:
        print("\n".join(fails), file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
