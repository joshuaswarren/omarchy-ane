#!/usr/bin/env python3
"""Promotion rule, fault scoping, and real community-row classification."""
import copy
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import promotion_check as pc  # noqa: E402


# The specimen: an ane_t6021 chip. Since the T8112 promotion every DRIVER chip is on by
# default, so the opt-in scenarios run the specimen as it stood before its flip —
# pc.ON is restored before the on-set scenario below. t8112 keeps 'ane' as a real
# other-driver name for the module check.
OPT = 't8112'
ON = pc.ON
pc.ON = pc.ON - {(OPT, 0)}


def row(n, soc=OPT, at=None):
    return {
        'content_sha256': f'{n:02x}' + '0' * 62, 'chip': f'apple,{soc}',
        'received_at': at or f'2026-10-0{n % 9 + 1}T00:00:00.000Z',
        'summary': {'ane_port_detail': {
            'runtime': {'omarchy_ane': {
                'check': {'available': True, 'exit': 0, 'status': 'ready'},
                'module': {'name': pc.DRIVER[soc]},
                'smoke': {'requested': True, 'available': True,
                          'sha256': [pc.GOLDEN[soc]] * 20, 'errors': 0},
                'dmesg': [], 'dmesg_faults': [],
            }}}}}


def oa(r):
    return r['summary']['ane_port_detail']['runtime']['omarchy_ane']


# The checker reads the same per-chip golden mapping that the smoke runner uses.
assert pc.GOLDEN is pc.SMOKE.GOLDEN

# One passing row is enough to promote an untested H14 or H13 chip.
good = row(1)
v = pc.verdict([good])[(OPT, 0)]
assert v['promote'] and not v['conflict'] and v['passing'] == ['010000000000'], v
assert pc.failures(good) == []
h13_good = row(7, soc='t6000')
assert pc.failures(h13_good) == []
assert pc.verdict([h13_good])[('t6000', 0)]['promote']

# Each part of the passing-row definition is enforced.
def broken(change):
    r = copy.deepcopy(good)
    change(oa(r))
    return pc.failures(r)

assert broken(lambda o: o['check'].update(exit=1, status='FAILED'))
assert broken(lambda o: o['module'].update(name='ane'))
assert broken(lambda o: o['smoke'].update(sha256=[pc.GOLDEN[OPT]] * 19))

# A helper-module pick (collect_deep.py caps the inspected /sys/module/ane* list at
# four) is not evidence either way; the ready check's bound line is the driver
# proof then. The row passes only when the chip's own driver is the one bound.
helper = copy.deepcopy(good)
helper_oa = oa(helper)
helper_oa['module']['name'] = 'ane_fw_pages'
helper_oa['check']['lines'] = ['omarchy-ane-check: kernel 7.1.13',
                               '  ok    ane_t6021 is bound to 26a000000.ane']
assert pc.failures(helper) == []
helper_oa['check']['lines'] = ['omarchy-ane-check: kernel 7.1.13',
                               '  ok    ane_t6021 is loaded (version ae18911)']
assert pc.failures(helper), 'a helper pick with no bound line is not a driver proof'
helper_oa['check']['lines'] = ['  ok    ane is bound to 26a000000.ane']
assert pc.failures(helper), 'a different driver bound to the ANE fails'
# The expected driver bound among others still proves it.
helper_oa['check']['lines'] = ['  ok    ane_t6021 is bound to 26a000000.ane',
                               '  ok    ane_fw_pages is loaded']
assert pc.failures(helper) == []
assert broken(lambda o: o['smoke'].update(sha256=[pc.GOLDEN[OPT]] * 21))
assert broken(lambda o: o['smoke']['sha256'].__setitem__(7, '0' * 64))
assert broken(lambda o: o['smoke'].update(errors=1))
assert broken(lambda o: o['dmesg'].append('[ 900.2] apple-dart 285800000.iommu: DART fault: STT_FAULT'))
assert broken(lambda o: o['dmesg_faults'].append('[ 9.0] ane_t6021: timeout'))

# Faults from another device do not count, including apple-dcp RTKit syslog
# lines in either collector list and DARTs outside the ANE address set.
dcp = '[ 9.0] apple-dcp 38bc00000.dcp: RTKit: syslog message: FBPropertyManager.h:189'
assert not broken(lambda o: o['dmesg'].append(dcp))
assert not broken(lambda o: o['dmesg_faults'].append(dcp))
assert not broken(lambda o: o['dmesg'].append('[ 2.0] apple-dart 581008000.iommu: DART fault'))
assert not broken(lambda o: o['dmesg'].append('[ 2.0] systemd[1]: ane.service: failed'))
# The kernel's notice that an out-of-tree module is unsigned names the module and says "failed",
# but it is not a device fault: an unsigned dkms build logs it on every signature-capable kernel.
taint = '[ 5.1] ane_t6021: module verification failed: signature and/or required key missing - tainting kernel'
assert not broken(lambda o: o['dmesg_faults'].append(taint))
assert not broken(lambda o: o['dmesg'].append(taint))
assert broken(lambda o: o['dmesg_faults'].append('[ 5.2] ane_t6021: module verification failed: bad key'))

# A clean installed row with no smoke attempt is not judged. Busy/explicitly
# unattempted rows are also skipped, but not-ready or fault rows still fail.
clean_skip = row(3)
oa(clean_skip)['smoke'] = {'requested': False}
assert not pc.judged(clean_skip)
assert dict(pc.unattempted([clean_skip])) == {(OPT, 0): 1}
assert pc.verdict([clean_skip]) == {}
busy = row(4)
oa(busy)['smoke'] = {'requested': True, 'attempted': False, 'busy': True}
assert not pc.judged(busy)
no_smoke_fault = copy.deepcopy(clean_skip)
oa(no_smoke_fault)['dmesg'].append('[ 900.2] apple-dart 285800000.iommu: translation fault')
assert pc.judged(no_smoke_fault) and pc.failures(no_smoke_fault)
no_smoke_not_ready = copy.deepcopy(clean_skip)
oa(no_smoke_not_ready)['check'].update(exit=1, status='FAILED')
assert pc.judged(no_smoke_not_ready) and pc.failures(no_smoke_not_ready)
unavailable_attempt = row(5)
oa(unavailable_attempt)['smoke'] = {'requested': True, 'available': False, 'sha256': [], 'errors': 0}
assert pc.judged(unavailable_attempt) and pc.failures(unavailable_attempt)

# One passing and one failing row on an opt-in chip is a conflict, not promotion.
failed = row(2, at='2026-10-09T00:00:00.000Z')
oa(failed)['smoke']['sha256'][0] = '0' * 64
v = pc.verdict([good, failed])[(OPT, 0)]
assert not v['promote'] and v['conflict'] and len(v['passing']) == len(v['failing']) == 1, v
v = pc.verdict([failed])[(OPT, 0)]
assert not v['promote'] and not v['conflict'] and v['needs'] == ['one passing row'], v

# Rows without an ANE block or without installation are not judged.
legacy = copy.deepcopy(good)
del legacy['summary']['ane_port_detail']['runtime']['omarchy_ane']
assert pc.verdict([legacy]) == {}

# Default-on chips revert when their latest judged row is unclean; a later
# clean judged row clears the regression. The on set is the overlays table's
# enabled rows (derived, so a promotion flip keeps this suite green); the
# scenario below runs against whatever default-on chip is on the tree.
pc.ON = ON
rows = [l.split() for l in (Path(__file__).resolve().parents[1] /
        'packaging/dt/overlays').read_text().splitlines() if l and l[0] != '#']
assert pc.ON == ({(p, 0) for p, src, state in rows
                  if src == f'{p}-ane.dts' and state == 'enabled'}
                 | {(p, 1) for p, src, state in rows
                    if src == f'{p}-ane-die1.dts' and state == 'enabled'}), pc.ON
assert pc.ON, 'the scenario below needs a default-on chip'
pc.ON = pc.ON - {(OPT, 0)}  # the specimen stays opt-in for the JSON-verdict scenarios below
spec = 't6021' if ('t6021', 0) in pc.ON else sorted(pc.ON)[0][0]
on = [row(i, soc=spec, at=f'2026-10-0{4 - i}T00:00:00.000Z') for i in (1, 2, 3)]
v = pc.verdict(on)[(spec, 0)]
assert v['on'] and v['latest'] == '010000000000' and v['revert'] == [], v
oa(on[0])['check'].update(exit=1, status='FAILED')
assert pc.verdict(on)[(spec, 0)]['revert'] == ['omarchy-ane-check not ready (exit 1, FAILED)']
oa(on[0])['check'].update(exit=0, status='ready')
oa(on[0])['dmesg_faults'] = ['[ 9.0] ane_t6021: call completion wait failed -110']
assert pc.verdict(on)[(spec, 0)]['revert'][0].startswith('1 ANE/DART/mailbox fault line(s)')
oa(on[1])['dmesg_faults'] = list(oa(on[0])['dmesg_faults'])
oa(on[0])['dmesg_faults'] = []
assert pc.verdict(on)[(spec, 0)]['revert'] == [], 'a clean latest judged row clears the revert'

# 'latest' is picked by a strict received_at parse: a stamp that cannot parse
# is oldest evidence, never the latest — before the fix it lexically outranked
# every real ISO stamp and a clean such row suppressed the revert.
ghost = row(9, soc=spec, at='9999-99-99T99:99:99Z')
oa(ghost)['smoke'] = {'attempted': True}  # judged by attempt alone; clean
oa(ghost)['dmesg_faults'] = []
faulting = row(5, soc=spec, at='2026-10-05T00:00:00.000Z')
oa(faulting)['dmesg_faults'] = ['[ 9.0] ane_t6021: call completion wait failed -110']
v = pc.verdict([ghost, faulting])[(spec, 0)]
assert v['latest'] == '050000000000' and v['revert'], v

# A fractional-second stamp is LATER than the same second whole; the string
# compare ordered it earlier ("Z" sorts after "."), so a clean whole-second
# row could suppress a faulting half-second row received moments later.
whole = row(10, soc=spec, at='2026-10-05T00:00:00Z')
frac = row(11, soc=spec, at='2026-10-05T00:00:00.500Z')
oa(frac)['dmesg_faults'] = ['[ 9.0] ane_t6021: call completion wait failed -110']
v = pc.verdict([whole, frac])[(spec, 0)]
assert v['latest'] == '0b0000000000' and v['revert'], v

# A numeric received_at used to crash max() on a str/int compare.
epoch_row = row(12, soc=spec)
epoch_row['received_at'] = 1730000000
v = pc.verdict([epoch_row, faulting])[(spec, 0)]
assert v['latest'] == '050000000000', v

# Four real rows from the live dataset reproduce both reported defects.
fixture_dir = Path(__file__).parent / 'fixtures' / 'promotion_check'
real = [json.loads(p.read_text()) for p in sorted(fixture_dir.glob('*.json'))]
real_by_id = {r['content_sha256'][:12]: r for r in real}
assert set(real_by_id) == {'66091f89cef6', 'b3d0b521403f', 'a994fe80c994', 'aec69f796113'}
t6001 = real_by_id['66091f89cef6']
assert pc.installed(oa(t6001)) and pc.unclean(oa(t6001)) == []
assert not pc.judged(t6001), 'clean T6001 row with requested:false smoke is not judged'
for sha in ('a994fe80c994', 'aec69f796113', 'b3d0b521403f'):
    assert not pc.installed(oa(real_by_id[sha]))
assert dict(pc.unattempted(real)) == {('t6000', 0): 2, ('t6001', 0): 1, ('t8112', 0): 1}
assert pc.verdict(real) == {}, 'none of the four real rows is a promotion attempt'

# Synthetic positive controls prove each real ANE fault source still counts.
def injected(line, base, field='dmesg'):
    r = copy.deepcopy(base)
    oa(r)[field].append(line)
    return r

assert pc.failures(injected('[ 900.2] apple-dart 285800000.iommu: translation fault: status:0x81000404', good))
t8112_attempt = row(42, soc='t8112')
assert pc.failures(injected('[ 900.3] apple-dart 26b800000.iommu: translation fault: status:0x81000404', t8112_attempt))
assert pc.failures(injected('[ 901.1] ane 285c04000.ane: command timed out', t6001))
assert pc.failures(injected('[ 901.2] apple-mailbox 285408000.mailbox: fifo error', good))
assert not pc.unclean(oa(injected(dcp, good)))
assert not pc.unclean(oa(injected(dcp, t6001, 'dmesg_faults')))
assert not pc.unclean(oa(injected('[ 903.1] apple-dart 581008000.iommu: translation fault: status:0x81000404', good)))
# The M1-family module refusing a T602x node is not a fault (row 02ba4b462a7d of 2026-11-01 failed on it); a real fault, even one that says "not binding", still is.
refusal = ('[ 6.0] ane 284000000.ane: apple,t6020-ane: unsupported ANE: no proven SET-block base '
           '(a guessed base external-aborts the SoC); not binding. To advance this port, run the quick collector')
assert not pc.unclean(oa(injected(refusal, good)))
assert not pc.unclean(oa(injected(refusal, good, 'dmesg_faults')))
truncated = refusal[:refusal.index('not binding') + 9]  # ends at 'not bindi', as the collector leaves it
assert not pc.unclean(oa(injected(truncated, good))), 'the collector cuts the line before "not binding"'
assert pc.unclean(oa(injected('[ 6.1] ane 284000000.ane: DART fault: not binding the stream', good)))
assert pc.unclean(oa(injected('[ 6.2] ane 284000000.ane: command timed out; not binding retries', good)))

# Not-installed rows stay unjudged even when the raw dmesg has unrelated faults.
not_installed = copy.deepcopy(real_by_id['a994fe80c994'])
assert dict(pc.unattempted([not_installed])) == {('t6000', 0): 1}
assert pc.verdict([not_installed]) == {}
# The machine verdict: one chip object per verdict class.
jv = pc.json_verdict([good, h13_good])
optj = next(c for c in jv['chips'] if c['chip'] == OPT)
assert optj == {'chip': OPT, 'die': 0, 'state': 'opt-in', 'verdict': 'PROMOTE', 'targets': ['overlay'],
                'rows': [{'row_sha': '010000000000', 'judged': True, 'driver_source': 'dkms', 'passed': True,
                          'reasons': []}]}, optj
jchips = pc.json_verdict(on)['chips']
specj = next(c for c in jchips if c['chip'] == spec)
assert specj['verdict'] == 'ON' and specj['state'] == 'on' and specj['targets'] == [], specj
oa(on[0])['check'].update(exit=1, status='FAILED')
specj = next(c for c in pc.json_verdict(on)['chips'] if c['chip'] == spec)
assert specj['verdict'] == 'REVERT' and specj['rows'][0]['passed'] is False, specj
assert specj['targets'] == ['overlay'], specj
conflict_row = copy.deepcopy(good)
oa(conflict_row)['smoke']['errors'] = 1
optj = next(c for c in pc.json_verdict([good, conflict_row])['chips'] if c['chip'] == OPT)
assert optj['verdict'] == 'CONFLICT' and optj['targets'] == [], optj
unjudged = next(c for c in pc.json_verdict([legacy])['chips'] if c['chip'] == OPT)
assert unjudged['verdict'] == 'STAY' and unjudged['targets'] == [] and unjudged['rows'] == [
    {'row_sha': '010000000000', 'judged': False, 'driver_source': None, 'passed': False, 'reasons': []}], unjudged
t6000 = next(c for c in pc.json_verdict([not_installed])['chips'] if c['chip'] == 't6000')
# an uninstalled row is never judged: on an on-by-default chip the chip verdict
# is ON (nothing judged, nothing to revert), elsewhere STAY
assert t6000['verdict'] == ('ON' if ('t6000', 0) in pc.ON else 'STAY'), t6000
assert t6000['rows'] == [{'row_sha': 'a994fe80c994', 'judged': False, 'driver_source': 'dkms',
                          'passed': False, 'reasons': []}], t6000

# In-tree rows (driver_source=intree: the kernel's own driver, aurora-silicon/
# linux#155) count exactly like dkms rows; a passing one adds the aurora-dt
# target to PROMOTE. A row without the field is a legacy dkms row, and
# driver_source none (no driver for the row's kernel) is not judged.
intree = row(11)
oa(intree)['driver_source'] = 'intree'
assert pc.driver_source(oa(intree)) == 'intree' and pc.driver_source(oa(good)) == 'dkms'
assert pc.judged(intree) and pc.failures(intree) == []
v = pc.verdict([intree])[(OPT, 0)]
assert v['promote'] and v['intree'] == ['0b0000000000'] and pc.targets(v) == ['overlay', 'aurora-dt'], v
assert pc.targets(pc.verdict([good, intree])[(OPT, 0)]) == ['overlay', 'aurora-dt']
bad_intree = copy.deepcopy(intree)
oa(bad_intree)['smoke']['sha256'][3] = '0' * 64
v = pc.verdict([good, bad_intree])[(OPT, 0)]
assert v['conflict'] and not v['promote'] and pc.targets(v) == [], v
v = pc.verdict([bad_intree])[(OPT, 0)]
assert not v['promote'] and v['needs'] == ['one passing row'] and pc.targets(v) == [], v
no_driver = row(12)
oa(no_driver)['driver_source'] = 'none'
oa(no_driver)['check'].update(exit=1, status='FAILED')
assert not pc.judged(no_driver) and dict(pc.unattempted([no_driver])) == {(OPT, 0): 1}
assert pc.verdict([no_driver, intree])[(OPT, 0)]['promote']
# A default-on chip with a passing in-tree row has the aurora-dt target alone:
# its overlay is already on, and aurora's device tree decides whether there is
# a node to enable (promote_from_verdict.py aurora-plan). Rows that ran the
# DKMS driver never add it. A default-on chip still reverts on its latest
# judged row, in-tree or not, and a revert changes the overlay only.
on_rows = [row(i, soc=spec, at=f'2026-10-0{4 - i}T00:00:00.000Z') for i in (1, 2)]
assert pc.targets(pc.verdict(on_rows)[(spec, 0)]) == [], 'dkms passing rows: no aurora-dt'
oa(on_rows[1])['driver_source'] = 'intree'
v = pc.verdict(on_rows)[(spec, 0)]
assert v['on'] and not v['revert'] and v['intree'] == ['020000000000'] and pc.targets(v) == ['aurora-dt'], v
specj = next(c for c in pc.json_verdict(on_rows)['chips'] if c['chip'] == spec)
assert specj['verdict'] == 'ON' and specj['targets'] == ['aurora-dt'], specj
oa(on_rows[1])['driver_source'] = 'dkms'
oa(on_rows[0])['driver_source'] = 'intree'
oa(on_rows[0])['dmesg_faults'] = ['[ 9.0] ane 26bc04000.ane: command timed out']
v = pc.verdict(on_rows)[(spec, 0)]
assert v['revert'] and pc.targets(v) == ['overlay'] and v['intree'] == [], v
oa(on_rows[1])['driver_source'] = 'intree'
assert pc.targets(pc.verdict(on_rows)[(spec, 0)]) == ['overlay'], 'a REVERT never adds aurora-dt'
optj = next(c for c in pc.json_verdict([intree])['chips'] if c['chip'] == OPT)
assert optj['verdict'] == 'PROMOTE' and optj['targets'] == ['overlay', 'aurora-dt'], optj
assert optj['rows'][0]['driver_source'] == 'intree', optj

# Per-die keys (docs/ultra-die1.md §7): a row without `die` counts as die 0;
# the die-1 key is its own verdict — a die-0 pass never flips it and a die-1
# failure never poisons the die-0 key. The die field is the collector's
# `die` in the omarchy_ane block (docs/collector-die-field.md).
assert pc.die_of(copy.deepcopy(good)) == 0, 'legacy rows count as die 0'
strdie = copy.deepcopy(good)
oa(strdie)['die'] = '1'
assert pc.die_of(strdie) == 0, 'a non-integer die is not a die index'
baddie = copy.deepcopy(good)
oa(baddie)['die'] = -1
assert pc.die_of(baddie) == 0, 'a negative die is not a die index'
d1 = row(11)
oa(d1)['die'] = 1
assert pc.die_of(d1) == 1
v = pc.verdict([good, d1])
assert v[(OPT, 0)]['passing'] == ['010000000000'] and v[(OPT, 0)]['promote'], v
assert v[(OPT, 1)]['passing'] == ['0b0000000000'] and v[(OPT, 1)]['promote'], v
d1_bad = copy.deepcopy(d1)
oa(d1_bad)['smoke']['sha256'][5] = '0' * 64
v = pc.verdict([good, d1_bad])
assert v[(OPT, 0)]['promote'] and v[(OPT, 0)]['conflict'] is False, v
assert v[(OPT, 1)]['promote'] is False and v[(OPT, 1)]['failing'], v
# ...and the other way: a die-0 failing row leaves a die-1 pass intact.
bad0 = copy.deepcopy(good)
oa(bad0)['smoke']['errors'] = 1
v = pc.verdict([bad0, d1])
assert v[(OPT, 0)]['promote'] is False and v[(OPT, 1)]['promote'], v
# Die-1 entries appear in ON only when their own die-1 overlay is enabled.
assert ('t6002', 1) in pc.ON
assert ('t8103', 1) not in pc.ON and ('t6022', 1) not in pc.ON
# Die-1 scoping of the ANE fault matcher: the die-1 DART and mailbox
# addresses decide a row, look-alikes from other devices still do not.
t6002_attempt = row(21, soc='t6002')
assert pc.failures(injected('[ 910.0] apple-dart 2285800000.iommu: translation fault: status:0x81000404', t6002_attempt))
assert pc.failures(injected('[ 910.1] apple-dart 2285820000.iommu: translation fault', t6002_attempt))
assert pc.failures(injected('[ 910.2] apple-mailbox 2285408000.mailbox: fifo error', t6002_attempt))
assert not pc.unclean(oa(injected('[ 911.0] apple-dart 2285900000.iommu: translation fault', t6002_attempt)))
assert not pc.unclean(oa(injected('[ 911.1] apple-dart 581008000.iommu: DART fault', t6002_attempt)))

# A row whose runtime block the collector dropped for its byte budget
# ('runtime:over_budget', an Ultra row) is read from summary.ane_linux, which
# carries the same check / module / smoke / fault fields. The die comes from
# the bound device ("bound to <engine base>.ane"), never from a default.
def fallback_row(n, soc=OPT, base='284000000', marked=True, bound=True):
    r = row(n, soc=soc)
    block = copy.deepcopy(oa(r))
    lines = ['omarchy-ane-check: kernel 7.1.13', '  ok    ane_t6021 is loaded (version ae18911)']
    if bound:
        lines.append(f'  ok    ane_t6021 is bound to {base}.ane')
    block['check']['lines'] = lines
    block['driver_source'] = 'dkms'
    r['summary']['ane_linux'] = block
    r['summary']['ane_port_detail'] = {'devicetree': {}, 'truncated': ['runtime:over_budget'] if marked else []}
    return r

fb = fallback_row(31)
assert pc.block(fb) is not None and pc.die_of(fb) == 0
assert pc.failures(fb) == [], pc.failures(fb)
assert pc.verdict([fb])[(OPT, 0)]['promote'], 'a passing truncated row promotes through ane_linux'
# A failing ane_linux fails the same way the runtime block does.
fb_bad = fallback_row(32)
fb_bad['summary']['ane_linux']['smoke']['errors'] = 1
assert pc.failures(fb_bad) and not pc.verdict([fb_bad])[(OPT, 0)]['promote']
fb_fault = fallback_row(33)
fb_fault['summary']['ane_linux']['dmesg_faults'].append('[ 9.0] apple-dart 285800000.iommu: DART fault: STT_FAULT')
assert pc.failures(fb_fault)
# No over_budget marker: ane_linux is not read (an older row without the runtime block stays unjudged).
assert pc.block(fallback_row(34, marked=False)) is None
assert (OPT, 0) not in pc.verdict([fallback_row(34, marked=False)])
# No bound device line: the die is unknown, so the row is not judged.
assert pc.block(fallback_row(35, bound=False)) is None
# A die-1 engine base (+0x20_0000_0000) keys the row as die 1, never as a die-0 pass.
fb1 = fallback_row(36, base='2284000000')
assert pc.die_of(fb1) == 1
v = pc.verdict([fb1])
assert (OPT, 1) in v and (OPT, 0) not in v, v
# When the runtime block is present it wins over ane_linux.
both = copy.deepcopy(good)
both['summary']['ane_linux'] = copy.deepcopy(oa(good))
both['summary']['ane_linux']['smoke']['errors'] = 1
assert pc.failures(both) == []

for chip, bases in (('t6002', ('285c04000', '2285c04000')),
                    ('t6022', ('284000000', '2284000000'))):
    for ordered_bases in (bases, bases[::-1]):
        bound_lines = [f'  ok    {pc.DRIVER[chip]} is bound to {base}.ane' for base in ordered_bases]
        for check_lines in (bound_lines, ['; '.join(bound_lines)]):
            for runtime_present in (False, True):
                for reported_die in (None, 0, 1):
                    ambiguous = fallback_row(40, soc=chip)
                    candidate = ambiguous['summary']['ane_linux']
                    candidate['check']['lines'] = check_lines
                    if reported_die is not None:
                        candidate['die'] = reported_die
                    if runtime_present:
                        ambiguous['summary']['ane_port_detail']['runtime'] = {'omarchy_ane': candidate}
                    assert not pc.judged(ambiguous), (chip, ordered_bases, runtime_present, reported_die)
                    assert pc.verdict([ambiguous]) == {}
                    report = pc.json_verdict([ambiguous])
                    assert all(not r['judged'] and not r['passed'] for c in report['chips'] for r in c['rows'])
                    assert all(not c['targets'] for c in report['chips'])
                    candidate['smoke']['errors'] = 1
                    candidate['dmesg_faults'] = [f'ane {bases[1]}.ane: command timed out']
                    assert not pc.judged(ambiguous) and pc.verdict([ambiguous]) == {}
    for die, base in enumerate(bases):
        single_die = fallback_row(41, soc=chip, base=base)
        candidate = single_die['summary']['ane_linux']
        candidate['check']['lines'] *= 2
        assert pc.die_of(single_die) == die
        assert pc.verdict([single_die])[(chip, die)]['passing'] == ['290000000000']

print('test_promotion_check: ok')
