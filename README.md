# omarchy-ane

Linux driver and tools for the Apple Neural Engine (ANE), packaged for M1 and
M2 Macs, with experimental work on M3 through M6. It ships DRM kernel modules
and `libane`, the userspace library. Based on [eiln/ane](https://github.com/eiln/ane),
which reverse engineered the M1; this fork adds the other chips, packaging,
device-tree overlays and verification tools.

## The projects

Part of the Omarchy on Apple Silicon ecosystem:

- [omarchy-mlx](https://github.com/joshuaswarren/omarchy-mlx) — MLX on the Apple GPU under Linux, and Core ML models on the Neural Engine.
- [mil-hwx-compiler](https://github.com/joshuaswarren/mil-hwx-compiler) — compiles Core ML MIL into ANE programs on Linux (M1/M2 targets).
- [metal2vk](https://github.com/joshuaswarren/metal2vk) — translates Metal compute kernels to Vulkan SPIR-V with open tools.
- [mesa-1](https://github.com/joshuaswarren/mesa-1) — Mesa fork carrying the Honeykrisp Vulkan driver work for Apple silicon.
- [omarchy-cluster](https://github.com/joshuaswarren/omarchy-cluster) — one local model split across Macs on macOS and Omarchy Linux.
- [omarchy-apple-dev](https://github.com/joshuaswarren/omarchy-apple-dev) — build and ship iOS apps from Omarchy Linux, no Xcode or Mac.
- [omarchy-egpu](https://github.com/joshuaswarren/omarchy-egpu) — eGPU setup, diagnostics and measured local-inference results on Omarchy Linux.
- [ane-linux-experiments](https://github.com/joshuaswarren/ane-linux-experiments) — Neural Engine on Linux: verified primitives, receipt-backed macOS parity.
- [ane-baremetal](https://github.com/joshuaswarren/ane-baremetal) — runs a Neural Engine program on bare metal, loaded over the m1n1 debug USB, no OS.
- [coreglass](https://github.com/joshuaswarren/coreglass) — profiler that shows where local inference loses speed on Apple Silicon Linux.
- [omarchy-inference-fleet](https://github.com/joshuaswarren/omarchy-inference-fleet) — reproducible, pinned single-node MLX inference baselines.
- [remnic](https://github.com/joshuaswarren/remnic) — local-first memory and context for AI agents.
- Platform upstream: [omarchy-mac](https://github.com/omacom/omarchy-mac) — Omarchy on Apple Silicon Macs.

<a id="chip-coverage"></a>

## Support at a glance

- Enabled by default: M1, M1 Pro, M1 Max, M1 Ultra (die 0 and die 1), M2, M2 Pro,
  M2 Max and M2 Ultra (die 0). Each has run a bit-exact fp16 smoke test on
  hardware. This still requires an applicable overlay or a kernel device tree
  that already carries the node, plus the firmware fetch on the M2 family.
- This repo does not package a driver for M3 or later. The table distinguishes
  opt-in bring-up from tests on a separate experimental kernel. A device-tree
  probe or a smoke pass does not establish model support.
  See [newer chip data](docs/ane-soc-data.md).

| Mac | SoC | Internal | Linux `compatible` | Driver (module parameter) | State | Overlay opt-in key | Measured result | Receipt |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| M1 | T8103 | H13 | `apple,t8103-ane` | `ane` | on by default | none | 20/20 fp16 add calls bit-exact; Parakeet encoder also checked. | [0.5.11 hardware smoke](https://github.com/joshuaswarren/omarchy-ane/pull/388) |
| M1 Pro | T6000 | H13 | `apple,t6000-ane` | `ane` | on by default | none | Passing fp16 smoke row `6eb94f49985b`; driver 0.4.3. | [Promotion receipt](https://github.com/joshuaswarren/omarchy-ane/commit/0477f725208fed1d3d4ff8949951f0fc96d6385e) |
| M1 Max | T6001 | H13 | `apple,t6000-ane` | `ane` | on by default | none | 20/20 fp16 add calls bit-exact; 9,000 bit-exact Parakeet encoder calls in a 30-minute soak. | [0.5.11 hardware smoke](https://github.com/joshuaswarren/omarchy-ane/pull/388), [soak](receipts/2026-10-30-ane-level5-soak/README.md) |
| M1 Ultra | T6002 | H13 | `apple,t6000-ane` | `ane` | on by default | none | row 0846cbcc5337; dkms; community pass (mijuny, #304) on driver 0.5.13: 220/220 + 20/20 smoke bit-exact, 171,023-call stress, one boot; die 1 also passes bit-exact add tests (0.5.13 module + the die-1 overlay fixes shipped in 0.5.14) | [Die 0 community receipt](receipts/2026-11-22-t6002-die0-community/README.md), [die-1 pass, #460](https://github.com/joshuaswarren/omarchy-ane/pull/460) |
| M2 | T8112 | H14 | `apple,t8112-ane` | `ane_t6021` | on by default | none | community row 8daf7f3eae06 by rjianwei: intree, linux-aurora 7.3.0, check ready, 20/20 bit-exact; in-house J415 (MacBook Air 15) verified libane ABI-2/H14 live (`abi=2`, `chip_family=14`), `ane-selfcheck` PASS, and measured the first H14 S-row amortization win (0.178 → 0.0223 ms per row, ~8x per-row throughput) | [20/20 qualification report](https://github.com/joshuaswarren/omarchy-ane/issues/304#issuecomment-7515857472), [J415 H14 row](receipts/2026-12-12-m2air15-h14-s8-rowbatch/README.md) |
| M2 Pro | T6020 | H14 | `apple,t6020-ane` | `ane_t6021` | on by default | none | row 3c9389040f51,02ba4b462a7d; dkms,intree; driver 0.5.9 | [20/20 bit-exact add calls, #333](https://github.com/joshuaswarren/omarchy-ane/pull/333) |
| M2 Max | T6021 | H14 | `apple,t6021-ane` | `ane_t6021` | on by default | none | 20/20 fp16 add calls bit-exact; eight operations and a 1024 × 1024 matvec passed. | [0.5.11 hardware smoke](https://github.com/joshuaswarren/omarchy-ane/pull/388) |
| M2 Ultra | T6022 | H14 | `apple,t6022-ane` | `ane_t6021` | on by default | none | row 316ea37e17f0; dkms; die 0 only on driver 0.5.6; kernel 7.1.13 with the ANE DART power-domain change (#278) | [20/20 bit-exact add calls, #278](https://github.com/joshuaswarren/omarchy-ane/pull/278); die 1 not yet qualified |
| M3 | T8122 | 0xb0 (ADT) | `apple,t8122-ane` | `ane_h15` (`optin=t8122`) | experimental | `ane-h15-experimental` | Aurora's shared driver ran bit-exact add and multiply on J615. Our H15 kit passed r1 and r2 on J615; the kit has no verified program yet. J613 stage 2 found the gate closed. | [Aurora driver](https://github.com/aurora-silicon/linux/pull/3082), [Stage 2 handoff](https://github.com/aurora-silicon/aura/pull/505), [J615 kit reports](https://gist.github.com/RyanTheTide/b696da2dd6881c6009df65ef502ab46d), [J613 H15 record](ane/h15/README-bringup.md#what-it-does) |
| M3 Pro | T6030 | 0xc0 (ADT) | `apple,t6030-ane` (linux #2331, disabled) | `ane_h15` (`optin=t6030`); Aurora in-tree on the shared H16 backend ([aurora-silicon/linux#4342](https://github.com/aurora-silicon/linux/pull/4342)) | experimental | `ane-h15-experimental` | J516S (16-inch) stages 0 and 1 passed; stage 5 ended with no mailbox message. On J514S (14-inch) stages 0, 1, 2 and 4 passed and a 2026-12-03 stage-5 overlay sweep exited 0 on two variants and kernel-panicked or refused on the rest; the device then wedged (kernel Oops, power cycle pending). No Linux ANE program yet. | [Stages 0–1](https://github.com/joshuaswarren/omarchy-ane/pull/173), [stage 5](ane/h15/README-bringup.md#not-verified-honest-limits), [ladder receipt](receipts/2026-12-18-j514s-t6030-h15-ladder/README.md), [T6030 data](data/ane-soc/t6030.json) |
| M3 Max | T6031 | 0xe0 (ADT) | `apple,t6031-ane` (linux #2331, disabled) | `ane_h15` (`optin=t6031`) | experimental | `ane-h15-experimental` | J516C passed MacLab stages 0–2 and a separate read-only DART probe. Later bring-up runs crashed; no Linux ANE program yet. | [Stages 0–2](https://github.com/joshuaswarren/omarchy-ane/issues/176#issuecomment-6478824656), [DART probe](https://github.com/joshuaswarren/omarchy-ane/issues/176#issuecomment-6480074143), [crashes](https://github.com/joshuaswarren/omarchy-ane/pull/354) |
| M3 Max | T6034 | 0xe0 (ADT) | `apple,t6034-ane` | `ane_h15` (`optin=t6034`) | data-only record; experimental driver match | no overlay supplied | Shares the T6031 ADT layout, not its hardware run results. No Linux ANE program yet. | [T6034 data](data/ane-soc/t6034.json), [H15 device tree](ane/h15/README-bringup.md#device-tree-one-overlay-per-soc) |
| M4 | T8132 | H16 | `apple,t8132-ane` | `ane_h16` (`optin=t8132`) | experimental | `ane-h16-experimental` | J773g Mac mini passed device-tree and status probes; all five power domains on. J604 MacBook Pro 14-inch passed `ane_h16` ladder stages 0 and 1 (preload identity accepted, all five power domains at ACTUAL=0xf, RVBAR latched) and the in-tree `ane_t6021` driver bound, refusing the stage program before RUN as designed. Firmware boot and ANE computation not yet run. | [T8132 receipt](ane/h16/README-bringup.md#measured-on-a-t8132), [J604 stages 0–1](receipts/2026-12-12-j604-h16-verify/README.md) |
| M4 Pro | T6040 | H16 | `apple,t6041-ane` (the T6041 compatible, in the aurora device tree) | Aurora in-tree `ane_t6021` (ABI 3, chip family 16) | experimental, not packaged here | — | Fedora Aurora kernel 7.3.0-47.2 (J614s, vane `5d9e6f9`): six vane `h16` programs ran on the in-tree driver. Each repeated byte-identically over 8 runs and passed its reference tolerance; three matched the reference byte for byte. Median run times were 0.11 to 0.15 ms. linux-aurora 7.3.0.aurora5 (J614s, 2026-12-03): `ane_t6021` bound the node and accepted the preloaded firmware. The node reported ABI 3, family 16. The H15 add fixture was refused at load (`ENOEXEC`, `jobs 0`), and omarchy-ane has no H16 program, so `omarchy-ane-smoke` reports unavailable. | [aurora-silicon/vane#27](https://github.com/aurora-silicon/vane/issues/27), [vane#28](https://github.com/aurora-silicon/vane/pull/28), [T6040 data](data/ane-soc/t6040.json) |
| M4 Max | T6041 | H16 | `apple,t6041-ane` | Aurora in-tree `ane_t6021` | experimental | — | J616C on kernel 7.3.0-21-1-ARCH (2026-12-20): `ane_t6021` bound the loader-enabled node, accepted the H16 preload (expected layout), and brought up `/dev/accel/accel0` at ABI 3; debugfs shows one program ran with zero refusals/errors (the apple_isp peer endpoint at boot). `omarchy-ane-smoke` exits 2 — no packaged H16 program, the repo-wide T604X gap. | [J616C ladder](receipts/2026-12-20-j616c-t6041-h16-ladder/README.md), [earlier report](https://github.com/joshuaswarren/omarchy-ane/pull/473) |
| M5 | T8142 | H17 | `apple,t8142-ane` | Aurora in-tree `ane_t6021` (ABI 3) | experimental, not packaged here | — | J704 (MacBook Pro 14-inch, M5) on kernel 7.3.0-1-61-ARCH (2026-12-21): `ane_t6021` bound the kernel DTB node `/soc/ane@420000000`, verified loader firmware hand-off (code pin matched), and brought up `/dev/accel/accel0` at ABI 3 (`ane_stats`: `jobs 0`, `firmware_stage`: `probe`, `wedged`: `0`). `omarchy-ane-smoke` exits 2 — no packaged H17 program for `t8142`. | [J704 ladder](receipts/2026-12-21-j704-t8142-h17-ladder/README.md), [T8142 record](data/ane-soc/t8142.json) |
| M5 Pro / Max | T6050 | H17 | `apple,t6050-ane` | Aurora in-tree `ane_t6021` (ABI 3) | experimental, not packaged here | — | On M5 Max, one Qwen3-4B layer ran with eight ANE programs and host-side work. Its output had cosine similarity 0.999999 to the FP32 reference. G529 ran eight layers independently on the same one-token input. ANE execution totaled 84.3 ms across those runs. | [Layer receipt](https://github.com/joshuaswarren/omarchy-ane/pull/410), [device receipt](https://github.com/joshuaswarren/omarchy-ane/pull/463), [G529 run](https://github.com/joshuaswarren/omarchy-ane/pull/479#issuecomment-7149393701) |
| Mac mini M6 | T8152 | H18 | `apple,t8152-ane` | `ane_h18` (`optin=t8152`) | experimental, not packaged here | — (board DTB) | Three interleaved fixture programs ran bit-exact on both engines in one boot. On boot ae2a6878 (2026-11-30, `m3-ane-kit-r6`) the restored `t8152` overlay created `ane@419600000` and the stage ladder ran power, boot, handshake and hs_prog; the run ended `verdict=FAIL reason=core-not-stopped` (AbortTQ TQ(1), sequence -110) on both a known-good weighted-matvec pack and the H14-anec mul pack — an engine-path fault under investigation, not a program defect. The post-#667 resident path ran bit-exact on both engines (digest `b93a0c83ce3b6325`) on kernel `7.3.0-m6-union+`: a 6,563.1 calls/s dual aggregate, 2.31x single-engine scaling; post-#797 dual `parallel_wavefront` ran 2.131x on 16-program deep bursts, bit-identical (digest `21680b7297cefd21`); a resident-ABI smoke ran 20/20 identical output digests on the parakeet-whole program on 2026-12-11 (median 116.5 ms/call, submitted record) — the first H18 qualification row; mil-hwxc `h18g`-emitted matvec programs ran dual `parallel_wavefront` at 2.139x, bit-identical. | [Nov 24 keep-alive and AN-23 runs](https://github.com/joshuaswarren/omarchy-ane/pull/479#issuecomment-7149393701), [m3-ane-kit-r6](https://github.com/joshuaswarren/omarchy-ane/releases/tag/m3-ane-kit-r6), [dual-ANE resident result](receipts/2026-12-06-t8152-dual-ane-backoff/README.md), [wavefront ABBA](receipts/2026-12-15-w7s-m6-dual-wavefront/README.md), [H18 qualification smoke](receipts/2026-12-11-m6-h18-ane-qual/README.md), [h18g wavefront](receipts/2026-12-15-w7r-m6-h18g-wavefront/README.md) |

Driver and kit commits are named per row: the module and version ship in the overlay or package each row names, and the kit or driver revision for each run is recorded in its linked receipt or release (current kit [`m3-ane-kit-r7`](https://github.com/joshuaswarren/omarchy-ane/releases/tag/m3-ane-kit-r7); driver versions in [CHANGELOG.md](CHANGELOG.md)).

### Overlay opt-in

An overlay key is not an `optin=<soc>` module parameter. Experimental boot
overlays are not installed by the package; see the
[H15](ane/h15/README-bringup.md#device-tree-one-overlay-per-soc) and
[H16](ane/h16/README-bringup.md) bring-up guides before using their keys.

The M2 Pro, M2 Max, M2 Ultra and base M2 (T8112) fetch firmware automatically
at install.

On the base M2 (T8112) the driver stops at a closed power gate and says so in
the log (`PWGATE closed (word 0x30000000 ...)`). The module parameter
`pwgate_open=1` lets it write the gate word once, only when the word reads
exactly 0x30000000, then wait up to 100 ms for the gate to open. Any other
word refuses without a write. The default is off. It is the same write the
macOS kext does, in a different order: the kext opens the gate before it writes
the power-state words, and Linux gets here after the power domain is already on.
The chip has passed a full ANE qualification run on base M2 silicon
([issue #304](https://github.com/joshuaswarren/omarchy-ane/issues/304)); where
a machine's log still reports the closed word, this parameter is the documented
write. A hang or reset is possible. A reboot undoes it.

For a packaged overlay, append the key as one line to
`/etc/omarchy-mac-boot/dtb-overlays.opt-in`, then:

```sh
sudo omarchy-ane-dt apply
sudo update-m1n1
sudo reboot
```

Some installers set `DTBS=` in `/etc/default/update-m1n1` so m1n1 boots the
kernel's own device trees. On such a system overlay opt-in has no effect
(`omarchy-ane-check` prints `dtbs_source=kernel`), and `omarchy-ane-dt apply`
refuses. The chip is then enabled only by its node in the kernel's device
tree.

## Measured speed

The workload is the whole Parakeet TDT 0.6B v3 encoder (24 layers), run as
the shipped Apple-compiled ANE program on one fixed utterance. The macOS
column is CoreML `cpuAndNeuralEngine` on the same Mac
([docs/parakeet-encoder-pairs.md](docs/parakeet-encoder-pairs.md)). Every
Linux row matched the gold output bit for bit.

| Mac | Linux | macOS | Linux takes | Linux throughput | Driver | Measured | Source |
|---|---:|---:|---:|---:|---|---|---|
| 13-inch M1 MacBook Pro | 137.914 ms (median of five 20-call medians) | 111.56 ms | 1.24 times | 80.9 percent | kernel 7.1.12-2-12.6-sep in-tree `ane` module, `ane-run` from `75c8829` | 2026-10-11 | [receipt](receipts/2026-10-11-m1-parakeet-operating-point/README.md) |
| 16-inch M1 Max MacBook Pro, clock level 5 | 199.04 ms | 137.39 ms | 1.45 times | 69.0 percent | test build of the level 5 change, released in 0.5.7 | 2026-10-30 | [receipt](receipts/2026-10-30-ane-level5-soak/README.md) |
| 16-inch M1 Max MacBook Pro, packaged build | 439.77 ms (median of 249 warm repeats) | 137.39 ms | 3.20 times | 31.3 percent | in-tree `ane` 1.0.0/1.1.0 on kernel 7.3.0-6-2-egpu-ARCH; firmware picks the level | 2026-12-18 | [receipt](receipts/2026-12-18-jw16-encoder-packaged-build/README.md) |
| 14-inch M2 Max MacBook Pro | 254.387 ms (median of 20 block medians, 16 calls each) | not measured | | | release module 0.4.0, userspace `9f37b47` | 2026-10-01 | [receipt](receipts/2026-10-01-t6021-dart-tunables/README.md) |

Two later 13-inch runs have no driver commit or no gold check, so the table
does not use them. [#317](https://github.com/joshuaswarren/omarchy-ane/issues/317)
records 137.02 ms over 109 bit-exact calls on 2026-11-02, with no driver
commit. A 2026-11-30 run on a kernel 7.3.0 lab build read 137.844 ms, and its
[receipt](receipts/2026-11-30-parakeet-submit-overhead/README.md) does not
verify the output.

## Install

### Omarchy

```sh
sudo pacman -S omarchy-ane-dkms
```

or pick the Install menu's "MLX + Core ML (Apple Silicon)" row, which installs
it with the rest of the MLX stack. The package:

- builds `ane.ko` (M1 family) and `ane_t6021.ko` (M2 family) with DKMS for
  every kernel that has headers, and rebuilds after each kernel update.
  Install the headers for the kernel you run (`linux-aurora-headers`,
  `linux-asahi-headers`). A kernel that ships its own ANE driver
  (`CONFIG_DRM_ACCEL_ANE`) keeps its own modules; DKMS skips that kernel.
- installs the device-tree overlays to
  `/usr/lib/omarchy-mac-boot/dtb-overlays` and re-applies them after kernel
  updates.
- fetches the M2-family ANE firmware at install and upgrade.
- ships the tools: `omarchy-ane-check`, `omarchy-ane-dt`,
  `omarchy-ane-firmware-fetch`, `omarchy-ane-probe`
  ([docs/ane-probe.md](docs/ane-probe.md)), `omarchy-ane-smoke` and
  `omarchy-ane-run`.

On M1, M1 Max and M2 Max the package does the rest: omarchy-mac-boot applies
package-owned overlays (support merged in omacom/omarchy-mac-pkgs#3, the port
of omacom/omarchy-mac#677). The overlay applies at install and the driver
binds at boot. With an omarchy-mac-boot old enough to predate that support,
`omarchy-ane-dt` refuses and the ANE node is absent unless the kernel's own
device tree has it; update omarchy-mac-boot first. The package adds no udev
rule: systemd's default rule makes `/dev/accel/*` mode `0666`, so every user
can open the ANE node.

### Arch Linux ARM (asahi-alarm)

```sh
sudo omarchy-ane-dt apply
sudo update-m1n1
sudo reboot
```

`omarchy-ane-dt apply` finds this Mac's board device tree, applies the
overlays to a checked copy per installed kernel under
`/var/lib/omarchy-ane/dtbs/`, and points `/etc/default/update-m1n1` at the
copies. It never edits a package-owned file, and a second run changes
nothing. Removing the package takes the line and the copies out; run
`sudo update-m1n1` afterwards. When the kernel's own device tree already has
the ANE node enabled, the overlay steps aside.

### From source

```sh
make -C ane            # ane.ko        (M1 family)
make -C ane/t6021      # ane_t6021.ko  (M2 family)
make -C libane && make -C bindings/python/dylib
```

The smoke userspace also ships in the `omarchy-ane` and `omarchy-ane-tools`
pacman packages. On an Omarchy host use the package; the source install is
for hosts that have no package, such as the Fedora lab images. Where the
package is installed, the source install replaces the package-owned copies:
`pacman -Qkk` then reports mismatches, the next package upgrade silently
restores the packaged files, and removing the package deletes the
source-installed copies with them. To make that replacement non-silent,
`install-smoke` refuses when pacman owns `/usr/bin/omarchy-ane-smoke`;
`FORCE=1` overrides the refusal.

Install the userspace with `sudo make install`. That installs libane, the
Python bindings, and the ANE smoke userspace: `omarchy-ane-smoke` in
`/usr/bin`, `omarchy-ane-run` beside it, and the add fixtures under
`/usr/share/omarchy-ane/fixtures`. To install only the ANE smoke userspace,
run `sudo make install-smoke`; it does not depend on the Python bindings.
The qualification kit calls
`omarchy-ane-smoke` by name, so a source install without it leaves the kit's
`ane` step at exit 127 (command missing, reported as unavailable) instead of
a measured exit 0 or an honest exit 2.

Build against the headers of the kernel you run. `dkms.conf` at the repo root
builds the same two modules through DKMS. The overlays install with
`packaging/build-dtbo /`.

## Firmware

M1-family chips need no firmware from Linux; iBoot preloads it before the
kernel boots. The M2 family is the other way: Linux starts the ANE's ASC
firmware, and the driver takes one image only: the selene payload from the
macOS 13.5 (22G74) stub every Omarchy M1 and M2 install boots.
`omarchy-ane-firmware-fetch` reads the stub version from the device tree,
range-fetches only the ANE member (about 5 MB of a ~13 GB IPSW) from a pinned
Apple CDN URL, and installs it under `/usr/lib/firmware/apple/ane/` only when
size and SHA-256 match the pin stored in the driver. It refuses and writes
nothing when the stub version is unknown, the network is down, or the hash
differs. Apple firmware is never shared; each Mac fetches its own copy. The
tool needs nothing but Python 3's standard library.

## Clock level (M1 Max)

Linux used to leave the M1 Max ANE at its lowest clock level. Since 0.5.2 the
`ane` driver asks the platform's power manager for clock level 1 when the ANE
partition comes up and releases it before the partition goes down. On one
16-inch M1 Max this cut a full Qwen decode step from 0.2009 s to 0.1158 s
(4.98 to 8.64 tokens per second) with bit-identical logits.

Since 0.5.7 the driver asks for level 5, the top of the power manager's
six levels (300 to 1500 MHz), by default. The Parakeet encoder takes 289.7 ms at
level 1, 240.6 ms at level 2 and 199.0 ms at level 5, bit-exact at every
level. The Qwen decode step depends on the package. With the fp16 packages it
does not follow the clock (0.1200 s at level 1, then 0.1189, 0.1185, 0.1185
and 0.1184 s at levels 2 to 5). With the S1-GPTQ packages it does, up to level 3
(0.1010 s at level 1, then 0.0836, 0.0790, 0.0788 and 0.0787 s at levels 2 to 5).
The level 1 values are the later of two arms; the first arms read 0.1226 s and
0.1035 s. The decode logits are identical at every level. A 30 minute soak at
level 5 ran 9,000 encoder calls, all bit-exact, with block medians within 0.05
percent of each other and a highest sensor reading of 49 C. A 31 minute decode
soak at level 5 (four arms) held the step time and the logits, with a highest
sensor reading of 51 C
([receipts/2026-10-30-ane-level5-soak](receipts/2026-10-30-ane-level5-soak/README.md)).
Levels 3 and 4 ran for 5 minutes each on the encoder, and once on the decode,
not soaked.

The module parameter `ane.dvfs_level` opts down: `1` to `4` ask for that
level, and `0` asks for nothing and leaves the boot level. Only the T6001
overlays carry the clock windows, so the M1, M1 Pro, M2 Pro and M2 Max are
unchanged.

The driver maps the two clock windows from the bound
`apple,t6000-pmp-v2-report` node on device trees that carry them there
(#698), so on the shipped linux-aurora trees no engine-node resources are
added. The remaining device-tree need is the PMP coprocessor itself: the
shipped T6001 trees disable `pmp@28e700000`, and without the firmware the
level request reports `pmp-not-running` and stays at the boot level.

- `omarchy-ane-pmp-dt` is an Arch package built from this checkout. Its
  overlay (`packaging/dt/t6001-pmp-enable.dts`) sets `status="okay"` on the
  PMP node the kernels already carry, so `apple_pmp` binds and starts the
  firmware at boot:

  ```sh
  cd packaging/arch/omarchy-ane-pmp-dt && makepkg -f
  sudo pacman -U ./omarchy-ane-pmp-dt-*.pkg.tar.zst
  ```

  It installs the overlay where omarchy-mac-boot applies package-owned
  overlays. At install and after kernel updates, `omarchy-ane-pmp-check`
  verifies the node and its compatible are still there; if they are not,
  the guard removes the overlay so the next m1n1 build runs without it.
  Two host prerequisites decide whether the overlay actually reaches the
  boot device tree: `dtb_overlays_update_m1n1` must not return early —
  `/etc/default/update-m1n1` sets `DTBS=` before the overlay call on some
  installs, and the function is a no-op then — and the running kernel's
  modules dir must carry `dtbs/` for its DTB glob. Check both before
  trusting an install; the receipt in
  `receipts/2026-12-18-m1max-pmp-enable-level5/` names the edits on the one
  machine this was run on (J316c, 16-inch M1 Max — other T6001 boards are
  untested). If you also run GPU work on the machine, prefer the on-demand
  loader below: no run has GPU work alongside the PMP started at boot, and
  this run did not sample temperature.
- `omarchy-ane-level-dt` (older kernels) is an Arch package built from this
  checkout. It adds the clock windows and the PMS SRAM power domain to the
  engine node for kernels whose `pmp_report` node does not carry them. Build
  and install it:

  ```sh
  cd packaging/arch/omarchy-ane-level-dt && makepkg -f
  sudo pacman -U ./omarchy-ane-level-dt-*.pkg.tar.zst
  ```

  It installs the overlay where omarchy-mac-boot applies package-owned
  overlays. At install and after kernel updates, `omarchy-ane-level-check`
  compares the installed linux-aurora T6001 device trees against the exact
  values the overlay was written for; if they differ, the guard removes the
  overlay so the next m1n1 build runs without it.
- a driver build that contains the clock-level code. DKMS builds of
  `omarchy-ane-dkms` include it. On a kernel that ships its own ANE driver,
  the package `omarchy-ane-modules-aurora-12.6` installs an `ane.ko` under
  `updates/` for the one kernel version it names, where depmod prefers it to
  the kernel's copy. Build and install it the same way from
  `packaging/arch/omarchy-ane-modules-aurora-12.6`; its dependency on the
  kernel's modules package means `pacman -U` needs that package already
  installed. A loaded module is replaced only by the next boot. Neither
  package is in a binary repository.

To undo the clock level, remove the packages and rebuild the boot files
before you reboot:

```sh
sudo pacman -R omarchy-ane-modules-aurora-12.6 omarchy-ane-level-dt omarchy-ane-pmp-dt
sudo update-m1n1
```

Removing `omarchy-ane-level-dt` deletes its overlay. Rebuilding m1n1 leaves
out that clock-level overlay; other installed overlays are not removed.
Removing the modules package runs depmod again, so the next boot returns to
the kernel's own `ane.ko`.

The level request also needs the PMP firmware running. `omarchy-ane-pmp-dt`
(above) starts it at boot through the device tree. For on-demand starts
instead — when GPU work on the same machine should not have the PMP on —
`tools/ane-pmp-load.sh` loads a PMP-overlay module from a path you give and
waits for the ready line. The module cannot be unloaded: after it loads,
the PMP stays on until
the next reboot. `perf_state` in the device's sysfs directory reports
what happened, including the reason when the driver stayed at level 0; after
three failed handshakes the driver stops retrying until it is reloaded.
Sequence and measurements:
[receipts/2026-10-24-ane-level-driver/README.md](receipts/2026-10-24-ane-level-driver/README.md).

## Verifying it works

```sh
omarchy-ane-check            # read-only: SoC, device-tree node, module, firmware pin
omarchy-ane-check --installed   # after a kernel update: both modules rebuilt for every kernel
omarchy-ane-check --smoke    # runs the add program 20 times, bit-exact or fail
```

For [issue #304](https://github.com/joshuaswarren/omarchy-ane/issues/304) the
board probe wraps the three checks — ANE device-tree presence, driver version,
and one model run attempt — into one paste-ready report:

```sh
packaging/omarchy-ane-report  # read-only, no privileges; paste the block into #304
```

On a board with no packaged driver it still prints the device-tree and driver
lines with the reason no run happened.

`ready` (exit 0) means the driver is built, loaded, bound, and the
`/dev/accel` node is open. On the M2 family the check also verifies the
installed firmware against the pin. `omarchy-ane-check --smoke` exits 0 only
when all 20 calls produce the exact fp16 sum, bit for bit; exit 2 means this
Mac has no smoke program. It prints one JSON line suitable for the community
collector. M1-family chips run the H13 add program, M2-family chips the H14
add program.

One separate opt-in overlay, `t6021-uboot-serial-stdin` (key
`uboot-serial-stdin-t6021`), exists for M2 Max laptops that stop at the
U-Boot prompt on every disk boot. It is off by default and unrelated to the
ANE.

## How it fits

- **DRM accel device.** Each module is a DRM accelerator driver; the ANE
  appears as `/dev/accel/accel0`. The DRM version ioctl's major is the ABI:
  `1` for `ane` (M1 family), `2` for `ane_t6021` (M2 family). Clients must
  match it.
- **libane.** The userspace loader and submission library (C, with Python
  bindings under `bindings/python/`). Contract on both ABIs: a completed
  submit guarantees terminal completion and CPU-visible outputs.
- **[mil-hwx-compiler](https://github.com/joshuaswarren/mil-hwx-compiler).**
  The Linux ANE compiler: textual MIL in, H13/H14 ANEC (or HWX) packages out.
  Nothing in this repo compiles a model.
- **[omarchy-mlx](https://github.com/joshuaswarren/omarchy-mlx).** MLX for
  Apple Silicon, installed with `bash install.sh --ane`. Its ANE runtime runs
  a worker that owns the device while a model executes; compiled programs
  ship in the wheel.

## Contributing

The most useful contribution is a capture of your machine. From an
[omarchy-mlx](https://github.com/joshuaswarren/omarchy-mlx) checkout:

```sh
python3 scripts/collect_quick.py --submit \
  https://mlx-omarchy-community-data.joshua-s-warren.workers.dev
```

No driver and no install needed; it finishes in seconds and fills in a row of
the chip table above. Run it under macOS and Omarchy on the same machine and
submit both. What gets collected and how redaction works:
[omarchy-mlx docs/contribute-data.md](https://github.com/joshuaswarren/omarchy-mlx/blob/main/docs/contribute-data.md).
The deep collector adds benchmarks and smoke rows.

An opt-in chip is promoted to "enabled by default" by passing community
smoke rows; a default-on chip can also drop back to opt-in when its latest
rows are not clean. The exact rules, how to submit a judged row, and how the
promotion automation works:
[docs/promotion.md](docs/promotion.md).

Bringing up a new chip takes more than a capture. Its overlay goes in
`packaging/dt/`, with a cited source for every value, and
`tools/test_ane_overlays.py` must pass. Expect PMGR, DART and SET offset
work, netconsole, and reboots. Do not write SET `0xf` from userspace.

## Newer chip data

These chips have data records, not a packaged inference driver.
The table is generated from `data/ane-soc/` and the data-only overlays.

<!-- BEGIN DATA-ONLY TABLE -->
| SoC | Internal | Boards | Overlay |
| --- | --- | --- | --- |
| T6030 | H15J | 2 | yes |
| T6031 | H15J | 5 | yes |
| T6034 | H15J | 2 | no |
| T6040 | H16 | 3 | yes |
| T6041 | H16 | 3 | yes |
| T6050 | H17 | 7 | no |
| T8122 | H15G | 5 | yes |
| T8132 | H16 | 6 | yes |
| T8140 | H17 | 1 | yes |
| T8142 | H17 | 3 | no |
| T8150 | H18 | 5 | no |
| T8152 | H18 | 1 | yes |
<!-- END DATA-ONLY TABLE -->

## Contributors

Everyone credited so far: [CONTRIBUTORS.md](CONTRIBUTORS.md).
