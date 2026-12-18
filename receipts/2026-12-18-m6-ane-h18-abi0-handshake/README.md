# M6 ane_h18 handshake: libane now enumerates the ABI-0 resident nodes, and a serial dual-ANE run on that build measures 1.89x

On the M6 Mac mini (T8152, two ANE engines), kernel 7.3.0-m6-union+, boot 5e39515a, `ane_h18.ko` sha256 prefix `95c5f3bd`
(no callm verb), governor `performance`.

**Result.** `ane_device_info` opens `/dev/accel/accel0` and `/dev/accel/accel1` where it used to refuse them, and
`ane_init` now fails such a node with a named error instead of falling into the ABI-1 M1 channel path. A serial-mode
dual-ANE wavefront on this build ran dual 4888 us against 9241 us single, **1.891x**, every digest equal.

## The mismatch

`ane/h18/ane_h18_main.c` registers the accel driver with `.name = "ane_h18"` and no `.major`/`.minor`, so
`DRM_IOCTL_VERSION` reports `ane_h18 0.0`. #829 taught `is_ane_device` to match `ane`-prefixed names but kept the ABI
gate at major in {1, 2, 3}; its review thread left `ane_h18` at ABI 0 rejected until this bring-up. The h18 module is a
resident-call driver: it registers its own ioctls on the accel node and versions each request struct with
`ANE_H18_RES_ABI_VERSION`, so 0.0 is a legitimate version, not a missing one.

The cost of the gate: `ane-run`, `ane-session` and `ls-worker-ane` all reach the node through `ane_device_info`, so each
died at enumeration. `ane_h18_resident_open()` already bypassed it (raw `open()` on the path), which is why the
resident-path tools kept working.

## What changed

- `libane/ane.c` `is_ane_device`: admits `version_major == 0` for `ane`/`ane_`-named drivers — resident-call modules
  legitimately report 0.0. Name matching is unchanged; a non-ANE name is still refused before the version read.
- `libane/ane.c` `ane_init_common`: an explicit `abi_major == 0` branch refuses with "accel node declares no submit
  ABI (resident-call module); drive it with the resident ioctls, not __ane_init" instead of taking the ABI-1 path.
- `tools/test_ane_devname.c`: `ane_h18`/`ane_t6021`/`ane` at major 0 now assert open; unknown ABIs (4, 9) and non-ANE
  names still refuse. Failing-first verified — the new asserts abort against the pre-change gate.
- `tools/ane-abi0-probe.c`: scratch probe calling `ane_device_info` for dev 0..3, not wired into the default build.

## On-hardware A/B, same machine and boot

`data/probe-before.txt` (pristine libane): dev 0 and 1 `ane_device_info rc=-19` ("failed to find device"). dev 2/3
correctly `-22` — only two nodes exist.

`data/probe-after.txt`: `dev 0: fd=3 abi_major=0`, `dev 1: fd=3 abi_major=0`, dev 2/3 still `-22`.

`data/anerun-before.txt`: `ane-run --anec /nonexistent.anec --dev 0` dies at enumeration ("failed to find device with
dev_id 0"). `data/anerun-after-dev0.txt` / `-dev1.txt`: the node opens and `ane_init` refuses with the named
resident-ABI error — the open path works; the init path tells the caller what this node is.

## Dual-ANE measurement on this build

`tools/ane_wavefront_bench.py --spec <32 q4sx resident programs> --engines 0,1 --n 16 --pairs 6`: the module has no
callm, so the bench ran serial mode (plain calls both arms) with the per-pair digest parity gate. `data/wavefront.json`:

| pair | dual (us) | single (us) |
|---|---|---|
| 0 | 5158 | 9426 |
| 1 | 5033 | 9227 |
| 2 | 4905 | 9255 |
| 3 | 4789 | 9162 |
| 4 | 4871 | 9308 |
| 5 | 4841 | 9226 |
| median | **4888** | **9241** |

Ratio of medians **1.891x** (per-pair 1.79 to 1.92). Dual-arm xor digest equals each engine's own solo serial xor in
every pair (`"identical": true` both engines), rc 0. A 256 MiB DRAM busy-loop ran alongside per the lane rule.
Post-run health: one program retained, called and freed on each engine, digests `b93a0c83ce3b6325` identical across
engines (`data/health.txt`).

Against the 12-17 serial receipt on this machine (2.057x, boot 64fcdda3, same module, no busy-loop): 1.891x is lower,
consistent with DRAM-contention cost on a serial submission path; it does not change the scaling claim.

## What this does not show

- **A handshake win for submit-path tools.** `ane-run`/`ane-session` now enumerate h18 nodes but still cannot drive
  them — the named refusal is the correct failure until a submit ABI exists on this module. What this PR fixes is the
  enumeration contract, so resident-aware callers (and the resident tools' own enumeration) can see the devices.
- **Per-engine programs.** The dual arm used programs 0-15 on engine 0 and 16-31 on engine 1 (disjoint, MoE-shaped);
  per-call times are not compared with the 12-17 receipt's same-16-programs arrangement.
- **The busy-loop companion** adds DRAM pressure versus the 12-17 run; per-pair ratios (1.79-1.92) sit under its
  1.96-2.16 range. One run, one boot, six pairs.
- **Kernel state.** Same unresolved caveats as the 12-17 receipt: the slab-oops report is unanswered, and this boot
  has no `slub_debug`. The run touched only resident `call` for a fraction of a second; kernel log not captured this
  run (dmesg delta from the 12-17 run on this module was empty).

## Reproduce

```
make -C tools test_ane_devname   # unit gate, any host
# on the m6 host:
gcc -Ilibane -Iane/src/uapi/drm -Wall -Werror -O3 -std=gnu99 -o tools/ane-abi0-probe tools/ane-abi0-probe.c libane/libane.a -lm
./tools/ane-abi0-probe
./tools/ane-run --anec /nonexistent.anec --dev 0
sudo python3 tools/ane_wavefront_bench.py --spec <spec> --engines 0,1 --n 16 --pairs 6 --json out.json
```

Data: `data/probe-{before,after}.txt`, `data/anerun-{before,after-dev0,after-dev1}.txt`, `data/wavefront.json`,
`data/health.txt`. No kernel module was loaded or changed and the host was not rebooted.
