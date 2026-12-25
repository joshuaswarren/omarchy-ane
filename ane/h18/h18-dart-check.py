#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only OR MIT
"""Check the ANE DART nodes of a built T8152 DTB against the live ADT.

Usage: h18-dart-check.py ADT.bin DTB

For /arm-io/dart-ane instances 0 to 3 (the ADT reg windows 0 to 3, plus the 0x200000000 translation of the board
device tree) the script requires in the DTB: a node at that address with the same size, the ADT interrupt, and, where the
node has apple,tunable (the driver refuses a node without it), exactly the ADT dart-tunables-instance-N records (24 byte records: u32 offset, u32 size,
u64 mask, u64 value). It also requires that the ane node's iommus names every instance with stream 0, and that any
other stream is a stream of the ADT iommu-parent of the ane node (mapper-ane reg 0, mapper-ane-mpm reg 11) on every
instance. It needs dtc on the PATH and prints one line per check; the exit status is 1 on the first mismatch. Nothing is written.
Checked: the DTBs built from t8152-j873-ane-dart.dts and t8152-j873-ane-dart-full.dts against the saved M6 ADT.
"""
import re
import struct
import subprocess
import sys

TRANSLATION = 0x200000000


def parse(b, off=0):
    nprops, nchild = struct.unpack_from('<II', b, off)
    off += 8
    props = {}
    for _ in range(nprops):
        name = b[off:off + 32].split(b'\0')[0].decode('latin1')
        size = struct.unpack_from('<I', b, off + 32)[0] & 0x7fffffff
        off += 36
        props[name] = b[off:off + size]
        off += (size + 3) & ~3
    kids = []
    for _ in range(nchild):
        kid, off = parse(b, off)
        kids.append(kid)
    return {'props': props, 'kids': kids}, off


def nm(n):
    return n['props'].get('name', b'').split(b'\0')[0].decode()


def find(node, *path):
    for want in path:
        node = next((k for k in node['kids'] if nm(k) == want), None)
        if node is None:
            return None
    return node


def adt_view(path):
    with open(path, 'rb') as f:
        try:
            root, _ = parse(f.read())
        except (struct.error, IndexError, UnicodeDecodeError, RecursionError, MemoryError):
            sys.exit('this file is not an ADT dump')
    dart = find(root, 'arm-io', 'dart-ane')
    ane = find(root, 'arm-io', 'ane')
    if dart is None or ane is None:
        sys.exit('no /arm-io/dart-ane or /arm-io/ane in the ADT')
    if not dart['props'].get('reg') or len(dart['props']['reg']) % 16 or len(dart['props']['reg']) < 64:
        sys.exit('dart-ane reg is absent, empty, not 16-byte records, or shorter than the 4 instances')
    reg = [struct.unpack_from('<QQ', dart['props']['reg'], 16 * i) for i in range(len(dart['props']['reg']) // 16)]
    tun = []
    for i in range(4):
        b = dart['props'].get('dart-tunables-instance-%d' % i)
        if b is None:
            sys.exit('the ADT has no dart-tunables-instance-%d' % i)
        if not b or len(b) % 24:
            sys.exit(f'dart-tunables-instance-{i} is absent, empty, or not 24-byte records ({len(b)} bytes)')
        tun.append([struct.unpack_from('<IIQQ', b, o) for o in range(0, len(b), 24)])
    phandle = {}
    for m in dart['kids']:
        if 'reg' not in m['props']:
            continue
        ph = m['props'].get('AAPL,phandle')
        if ph is None or len(ph) != 4:
            sys.exit('a dart-ane child with reg has no 4-byte AAPL,phandle')
        if len(m['props']['reg']) < 4:
            sys.exit('a dart-ane child reg is shorter than one address cell')
        phandle[struct.unpack('<I', ph)[0]] = struct.unpack_from('<I', m['props']['reg'])[0]
    ipb = ane['props'].get('iommu-parent')
    if ipb is None or len(ipb) != 8:
        sys.exit('the ane node has no 8-byte iommu-parent')
    ip = struct.unpack('<Q', ipb)[0]
    for half in (ip & 0xffffffff, ip >> 32):
        if half not in phandle:
            sys.exit('iommu-parent phandle %#x is not a dart-ane child' % half)
    streams = {phandle[ip & 0xffffffff], phandle[ip >> 32]}
    irq = dart['props'].get('interrupts')
    if irq is None or len(irq) < 4:
        sys.exit('dart-ane interrupts is absent or shorter than one word')
    return reg, struct.unpack_from('<I', irq)[0], tun, streams


def dtb_nodes(path):
    txt = subprocess.run(['dtc', '-I', 'dtb', '-O', 'dts', path], capture_output=True, text=True, check=True).stdout
    nodes = {}
    for m in re.finditer(r'\n\t\t(iommu@[0-9a-f]+) \{\n(.*?)\n\t\t\};', txt, re.S):
        nodes[m.group(1)] = m.group(2)
    ane = re.search(r'\n\t\tane@419600000 \{\n(.*?)\n\t\t\};', txt, re.S)
    return nodes, ane.group(1) if ane else ''


def cells(body, prop):
    m = re.search(r'\b' + re.escape(prop) + r' = <(.*?)>;', body, re.S)
    return [int(x, 16) for x in m.group(1).split()] if m else None


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    reg, irq, tun, streams = adt_view(sys.argv[1])
    nodes, ane = dtb_nodes(sys.argv[2])
    bad = 0

    def say(ok, msg):
        nonlocal bad
        bad += not ok
        print(('ok   ' if ok else 'FAIL ') + msg)

    phand = {}
    for i in range(4):
        addr = reg[i][0] + TRANSLATION
        body = nodes.get('iommu@%x' % addr)
        if body is None:
            say(False, 'instance %d: no node at %#x' % (i, addr))
            continue
        r = cells(body, 'reg') or []
        say(r[:4] == [addr >> 32, addr & 0xffffffff, 0, reg[i][1]], 'instance %d: reg %#x size %#x' % (i, addr, reg[i][1]))
        irq_cells = cells(body, 'interrupts')
        if irq_cells is None or len(irq_cells) < 2:
            say(False, 'instance %d: the DTB node has no interrupts property' % i)
        else:
            say(irq_cells[1] == irq, 'instance %d: interrupt %d' % (i, irq))
        t = cells(body, 'apple,tunable')
        want = [x for rec in tun[i] for x in (rec[0], rec[2], rec[3])]
        say(t == want, 'instance %d: %s' % (i, 'no tunables in the node (the driver refuses such a node)' if t is None else
                                                          '%d tunable records equal the ADT' % len(tun[i])))
        ph = cells(body, 'phandle')
        if ph is None or not ph:
            say(False, 'instance %d: the DTB node has no phandle (iommus cannot reference it)' % i)
        else:
            phand[ph[0]] = i
    iom = cells(ane, 'iommus') or []
    pairs = list(zip(iom[0::2], iom[1::2]))
    for i in range(4):
        have = {s for p, s in pairs if phand.get(p) == i}
        say(0 in have and have <= streams, 'ane iommus: instance %d has streams %s (ADT iommu-parent streams %s)' %
            (i, sorted(have), sorted(streams)))
    say(len({tuple(sorted(s for p, s in pairs if phand.get(p) == i)) for i in range(4)}) == 1,
        'ane iommus: the same streams on every instance')
    sys.exit(1 if bad else 0)


main()
