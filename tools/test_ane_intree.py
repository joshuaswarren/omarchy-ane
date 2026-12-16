#!/usr/bin/env python3
"""Offline checks for the in-tree setup (aurora-silicon/linux#155): the
dtbs_source that omarchy-ane-dt reads from /etc/default/update-m1n1, apply's
refusal and status's node source when DTBS= is set, and the dtbs_source and
driver_source lines of omarchy-ane-check in both modes. A fake root, a uname
stub, and a modinfo stub that resolves updates/ before kernel/ like depmod.
Chips are derived from packaging/dt/overlays, so a promotion flip
(tools/promote_chip.py) keeps this suite green. No network, no module loads;
needs dtc."""
from contextlib import redirect_stderr, redirect_stdout
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from io import StringIO
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
repo = Path(__file__).resolve().parents[1]
spec = spec_from_loader('oadt', SourceFileLoader('oadt', str(repo / 'packaging/omarchy-ane-dt')))
oadt = module_from_spec(spec)
spec.loader.exec_module(oadt)

KVER = '7.1.12-aurora-test'
KERNEL_DTBS = 'DTBS="/usr/lib/modules/*/dtbs/*.dtb"\n'
KERNEL_LINE = f'  dtbs_source=kernel: {oadt.KERNEL_DT}'
INTREE = 'in-tree kernel: userspace + smoke + firmware fetch only; do not install omarchy-ane-dkms'
BOARD = {'t8103': 'j293', 't6000': 'j314s', 't6001': 'j316c', 't6002': 'j375d',
         't6020': 'j414s', 't6021': 'j414c', 't6022': 'j180d', 't8112': 'j413',
         't6030': 'j516s', 't6031': 'j516c', 't6034': 'j514m',
         't6040': 'j614s', 't6041': 'j616c', 't6050': 'j714c',
         't8122': 'j613', 't8132': 'j773g', 't8140': 'j700', 't8142': 'j813',
         't8152': 'j873g'}
COMPAT = {'t6001': 't6000', 't6002': 't6000', 't6040': 't6041'}
rows = [l.split() for l in (repo / 'packaging/dt/overlays').read_text().splitlines() if l and l[0] != '#']
STATE = {p: state for p, src, state in rows if src == f'{p}-ane.dts'}
OPT = sorted(p for p, s in STATE.items() if s == 'opt-in')
ON = sorted(p for p, s in STATE.items() if s == 'enabled')
# OPT may be empty: since the T8112 promotion every DRIVER chip is enabled. The 4a loop
# below covers whichever chips are opt-in when the table next has one.
assert ON, STATE


def mod_of(soc):
    # Mirror of packaging/omarchy-ane-check's family map: every post-M1 Mac
    # SoC is served by the in-tree ane_t6021 module on a stock aurora kernel.
    if soc == 't8103':
        return 'ane'
    if (soc.startswith(('t602', 't603', 't604', 't605'))
            or soc in ('t8112', 't8122', 't8132', 't8152')
            or soc.startswith('t814')):
        return 'ane_t6021'
    return 'ane'


# 1. dtbs_source: the last DTBS= line of /etc/default/update-m1n1 decides.
for config, want in ((None, 'unknown'), ('export LC_ALL=C\n', 'overlay'), ('DTBS=\n', 'overlay'),
                     ('DTBS=""\n', 'overlay'), ('# DTBS=/boot/x.dtb\n', 'overlay'), (KERNEL_DTBS, 'kernel'),
                     ('export DTBS=/boot/dtbs/t8103-j293.dtb\n', 'kernel'),
                     (KERNEL_DTBS + 'DTBS=\n', 'overlay'), ('DTBS=\n' + KERNEL_DTBS, 'kernel')):
    r = Path(tempfile.mkdtemp())
    if config is not None:
        (r / oadt.CONFIG).parent.mkdir(parents=True)
        (r / oadt.CONFIG).write_text(config)
    assert oadt.dtbs_source(r) == want, (config, oadt.dtbs_source(r), want)


def dt_run(root, *args):
    out, err = StringIO(), StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = oadt.main([*args, '--root', str(root), '--kver', KVER])
    return rc, out.getvalue(), err.getvalue()


def ane_dtb(path, soc):
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(['dtc', '-q', '-I', 'dts', '-O', 'dtb', '-o', str(path), '-'], check=True, input=(
        '/dts-v1/; / { compatible = "apple,%s", "apple,%s"; soc { ane@1 { compatible = "apple,%s-ane"; }; }; };'
        % (BOARD[soc], soc, COMPAT.get(soc, soc))).encode())


# 2. apply refuses when DTBS= is set, and takes out its own line and copies:
#    they can never reach m1n1. The installer's DTBS= line stays. The pacman
#    hook gets a note and exit 0.
r = Path(tempfile.mkdtemp())
(r / oadt.CONFIG).parent.mkdir(parents=True)
(r / oadt.CONFIG).write_text(KERNEL_DTBS + oadt.LINE + '\n')
ane_dtb(r / 'var/lib/omarchy-ane/dtbs' / KVER / 't8103-j293.dtb', 't8103')
rc, out, err = dt_run(r, 'apply')
assert rc == 1 and oadt.KERNEL_DT in err and 'DTBS=' in err, (rc, out, err)
assert (r / oadt.CONFIG).read_text() == KERNEL_DTBS and not (r / 'var/lib/omarchy-ane').exists()
hook = subprocess.run([str(repo / 'packaging/omarchy-ane-dt'), 'apply', '--hook', '--root', str(r)],
                      input='', capture_output=True, text=True)
assert hook.returncode == 0 and oadt.KERNEL_DT in hook.stderr, hook

# 3. status: an old copy with the node is no "overlay" source when DTBS= is
#    set; the line after the node line carries dtbs_source.
for config, source, mode in ((KERNEL_DTBS, 'other', f'dtbs_source=kernel: {oadt.KERNEL_DT}'),
                             ('export LC_ALL=C\n', 'overlay', 'dtbs_source=overlay')):
    r = Path(tempfile.mkdtemp())
    base = r / 'sys/firmware/devicetree/base'
    (base / 'soc/ane@1').mkdir(parents=True)
    (base / 'compatible').write_bytes(b'apple,j293\0apple,t8103\0')
    (base / 'soc/ane@1/compatible').write_bytes(b'apple,t8103-ane\0')
    ane_dtb(r / 'var/lib/omarchy-ane/dtbs' / KVER / 't8103-j293.dtb', 't8103')
    (r / oadt.CONFIG).parent.mkdir(parents=True)
    (r / oadt.CONFIG).write_text(config)
    rc, out, err = dt_run(r, 'status')
    lines = out.splitlines()
    assert rc == 0 and f' source={source} ' in lines[0] and lines[1] == mode, (config, out, err)

# 4. omarchy-ane-check on a fake running system.
MODINFO = '''#!/usr/bin/env python3
import glob, os, sys
a = sys.argv[1:]
base = a[a.index('-b') + 1] if '-b' in a else os.environ.get('MODULE_DIR', '')
kver = a[a.index('-k') + 1] if '-k' in a else ''
field, target = a[a.index('-F') + 1], a[-1]
# -b DIR: DIR/usr/lib/modules/KVER (the tests' --root layout). MODULE_DIR:
# the tree itself (as on NixOS, /run/booted-system/kernel-modules), any kernel
# when -k is absent. Plain modinfo with neither -b nor MODULE_DIR: /usr/lib/modules.
trees = [os.path.join(base, 'usr/lib/modules')] if base and '-b' in a else ([base] if base else ['/usr/lib/modules'])
mods = [os.path.join(t, kver) if kver else t for t in trees]
if not target.startswith('/'):
    for m in mods:
        try:
            if f'kernel/drivers/accel/ane/{target}.ko' in open(os.path.join(m, 'modules.builtin')).read().split():
                print('(builtin)' if field == 'filename' else '')
                sys.exit(0)
        except OSError:
            pass
    hits = []
    for m in mods:
        hits = sorted(glob.glob(f'{m}/updates/**/{target}.ko*', recursive=True)) or \\
               sorted(glob.glob(f'{m}/kernel/**/{target}.ko*', recursive=True))
        if hits:
            break
    if not hits:
        sys.exit(1)
    target = hits[0]
print(target if field == 'filename' else dict(w.split('=', 1) for w in open(target).read().split())[field])
'''


def stub(path, body):
    path.write_text(body)
    path.chmod(0o755)


def check(soc, *, config=None, node=True, files=(), loaded=None, builtin=False):
    """files: (path under usr/lib/modules/KVER, srcversion); loaded: the
    srcversion of the running module, which is then bound to ane.1."""
    mod = mod_of(soc)
    root = Path(tempfile.mkdtemp())
    base = root / 'sys/firmware/devicetree/base'
    base.mkdir(parents=True)
    (base / 'compatible').write_bytes(f'apple,{BOARD[soc]}\0apple,{soc}\0'.encode())
    if node:
        (base / 'soc/ane@1').mkdir(parents=True)
        (base / 'soc/ane@1/compatible').write_bytes(f'apple,{COMPAT.get(soc, soc)}-ane\0'.encode())
    if config is not None:
        (root / oadt.CONFIG).parent.mkdir(parents=True)
        (root / oadt.CONFIG).write_text(config)
    mods = root / 'usr/lib/modules' / KVER
    mods.mkdir(parents=True)
    for rel, srcversion in files:
        (mods / rel).parent.mkdir(parents=True, exist_ok=True)
        (mods / rel).write_text(f'srcversion={srcversion} version=0.4.0\n')
    if builtin:
        (mods / 'modules.builtin').write_text(f'kernel/drivers/accel/ane/{mod}.ko\n')
    if loaded is not None:
        (root / 'sys/module' / mod).mkdir(parents=True)
        (root / 'sys/module' / mod / 'srcversion').write_text(f'{loaded}\n')
        drivers = root / 'sys/bus/platform/drivers' / mod
        drivers.mkdir(parents=True)
        (drivers / 'ane.1').symlink_to('../../../../devices/platform/ane.1')
        (root / 'sys/class/accel/accel0/device').mkdir(parents=True)
        (root / 'sys/class/accel/accel0/device/driver').symlink_to(f'../../../../bus/platform/drivers/{mod}')
        (root / 'dev/accel').mkdir(parents=True)
        (root / 'dev/accel/accel0').symlink_to('/dev/null')
    bin_dir = root / 'bin'
    bin_dir.mkdir()
    shutil.copy(repo / 'packaging/omarchy-ane-check', bin_dir)
    (bin_dir / 'omarchy-ane-dt').symlink_to(repo / 'packaging/omarchy-ane-dt')
    stub(bin_dir / 'omarchy-ane-firmware-fetch', '#!/bin/sh\necho "/usr/lib/firmware/x matches the pin"\n')
    stub(bin_dir / 'uname', f'#!/bin/sh\necho {KVER}\n')
    stub(bin_dir / 'modinfo', MODINFO)
    p = subprocess.run([str(bin_dir / 'omarchy-ane-check'), '--root', str(root)], capture_output=True, text=True,
                       env={**os.environ, 'PATH': f'{bin_dir}:{os.environ["PATH"]}'})
    return p.returncode, p.stdout + p.stderr, root / 'usr/lib/modules' / KVER


OWN = 'kernel/drivers/accel/ane/{}.ko.zst'
DKMS = 'updates/dkms/{}.ko.zst'

# 4a. DTBS= set, untested chip, no node: the kernel-DT statement replaces the
#     opt-in steps, and nothing names an opt-in key or omarchy-ane-dt apply.
for soc in OPT:
    mod = mod_of(soc)
    rc, out, _ = check(soc, config=KERNEL_DTBS, node=False)
    assert rc == 1 and KERNEL_LINE in out.splitlines(), out
    assert f'UNTESTED SoC: {soc}. {mod} has not run on it. {oadt.KERNEL_DT}.' in out, out
    assert f'boot a kernel whose own device tree enables the {soc} ANE node' in out, out
    assert f'  FAIL  no ANE node in the running device tree, and {oadt.KERNEL_DT}' in out, out
    for opt_in in ('dtb-overlays.opt-in', f'ane-{soc}', 'omarchy-ane-dt apply'):
        assert opt_in not in out, (soc, opt_in, out)
    # The same chip without DTBS=: the opt-in steps as before.
    rc, out, _ = check(soc, config='export LC_ALL=C\n', node=False)
    assert '  dtbs_source=overlay' in out.splitlines(), out
    assert f'    1. echo ane-{soc} | sudo tee -a /etc/omarchy-mac-boot/dtb-overlays.opt-in' in out, out
    assert 'Run: sudo omarchy-ane-dt apply' in out and oadt.KERNEL_DT not in out, out

# 4b. The in-tree driver from the kernel's own device tree: ready.
soc = ON[0]
mod = mod_of(soc)
rc, out, mods = check(soc, config=KERNEL_DTBS, files=[(OWN.format(mod), 'I')], loaded='I')
assert rc == 0 and out.endswith('omarchy-ane-check: ready\n'), out
assert f'  driver_source=intree ({mod}: {mods / OWN.format(mod)}); {INTREE}' in out.splitlines(), out

# 4c. omarchy-ane-dkms installed over the loaded in-tree driver: the bound
#     module is still the kernel's own until the reboot; after it, dkms. Both
#     say not to install omarchy-ane-dkms on this kernel.
both = [(OWN.format(mod), 'I'), (DKMS.format(mod), 'D')]
rc, out, mods = check(soc, files=both, loaded='I')
assert f'  driver_source=intree ({mod}: {mods / OWN.format(mod)}); {INTREE}' in out.splitlines(), out
assert f'the loaded {mod} differs from the installed {mod}.ko' in out, out
rc, out, mods = check(soc, files=both, loaded='D')
assert f'  driver_source=dkms ({mod}: {mods / DKMS.format(mod)}); {INTREE}' in out.splitlines(), out

# 4d. DKMS on a kernel without the driver: dkms, no in-tree statement.
rc, out, mods = check(soc, files=[(DKMS.format(mod), 'D')], loaded='D')
assert rc == 0 and f'  driver_source=dkms ({mod}: {mods / DKMS.format(mod)})' in out.splitlines(), out

# 4e. Built in: intree. 4f. No module at all: none.
rc, out, _ = check(soc, builtin=True, loaded='')
assert f'  driver_source=intree ({mod}: (builtin)); {INTREE}' in out.splitlines(), out
rc, out, _ = check(soc)
assert rc == 1 and '  driver_source=none' in out.splitlines(), out

# 4h. Chips on a kernel whose in-tree module binds the node: the
#     driver_source line names ane_t6021 (the module stock aurora binds on
#     every post-M1 SoC, not the M1-only ane), and the check as a whole still
#     fails, because omarchy-ane ships no production driver for these chips.
for soc, want in (('t6040', 'ane_t6021'), ('t6041', 'ane_t6021'),
                  ('t8122', 'ane_t6021'), ('t8132', 'ane_t6021'),
                  ('t8140', 'ane_t6021'), ('t8142', 'ane_t6021'),
                  ('t6030', 'ane_t6021'), ('t6031', 'ane_t6021'),
                  ('t6034', 'ane_t6021'), ('t8152', 'ane_t6021')):
    own = OWN.format(want)
    rc, out, mods = check(soc, files=[(own, 'I')], loaded='I')
    assert f'  driver_source=intree ({want}: {mods / own}); {INTREE}' in out.splitlines(), (soc, out)
    assert rc == 1 and f'  FAIL  no omarchy-ane driver supports the {soc} ANE' in out.splitlines(), (soc, out)

# 4g. The running system without --root: modinfo gets no -b, so MODULE_DIR
#     decides (NixOS keeps the booted kernel's tree there). A plain lookup
#     without -k is the fallback for a loaded module. The host's real /sys
#     gives no SoC here, which the check tolerates; only the module lines are
#     asserted.
host_bin = Path(tempfile.mkdtemp())
shutil.copy(repo / 'packaging/omarchy-ane-check', host_bin)
stub(host_bin / 'modinfo', MODINFO)
stub(host_bin / 'uname', f'#!/bin/sh\necho {KVER}\n')
stub(host_bin / 'omarchy-ane-dt', '#!/bin/sh\necho "dtbs_source line not read here"\n')
stub(host_bin / 'omarchy-ane-firmware-fetch', '#!/bin/sh\necho "/usr/lib/firmware/x matches the pin"\n')
# The check picks the module from the host's own SoC when it has one (an
# T602x, T8112, T6040 or T6041 test host runs ane_t6021), so the stub follows the same rule.
try:
    host_soc = next((c.split(',')[1] for c in Path('/sys/firmware/devicetree/base/compatible')
                     .read_bytes().decode('ascii', 'replace').split('\0')
                     if c.startswith('apple,t') and '-' not in c), None)
except OSError:
    host_soc = None
mod = mod_of(host_soc) if host_soc else mod
nix = Path(tempfile.mkdtemp()) / 'kernel-modules'
(nix / KVER / 'kernel/drivers/accel/ane').mkdir(parents=True)
(nix / KVER / 'kernel/drivers/accel/ane' / f'{mod}.ko.zst').write_text(f'srcversion=N version=0.4.0\n')
p = subprocess.run([str(host_bin / 'omarchy-ane-check')], capture_output=True, text=True,
                   env={**os.environ, 'PATH': f'{host_bin}:{os.environ["PATH"]}',
                        'MODULE_DIR': str(nix)})
assert f'  driver_source=intree ({mod}: {nix / KVER / "kernel/drivers/accel/ane" / f"{mod}.ko.zst"})' in p.stdout, p.stdout
assert p.stdout.splitlines()[1].startswith('  driver_source=intree'), p.stdout  # printed before the host's DT stop
assert '  dtbs_source=unknown' in out.splitlines(), 'no /etc/default/update-m1n1: unknown'
print('test_ane_intree: ok')
