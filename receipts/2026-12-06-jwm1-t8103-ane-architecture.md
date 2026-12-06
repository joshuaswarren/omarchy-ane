# 13-inch M1 (T8103) ANE: why omarchy-ane takes no native t8103 row

**Date:** 2026-12-06
**Lane:** w73
**Decision context:** Main #9685 follow-up — evaluate a native `apple,t8103-ane`
OF match + SoC row in omarchy-ane so a stock-booted M1 can bind omarchy-ane
without DTB spoofing. Verdict: **no** — the T8103 belongs in its own driver
(the aurora kernel already carries one); document and hold the 13-inch ANE
supply at 0 on the stock boot.

## What the two sides look like

### The device (13-inch M1, stock 7.3.0-6-1-ARCH boot)

`/sys/bus/platform/devices/26bc04000.ane/of_node`:

- compatible: exactly one entry, `apple,t8103-ane`
- reg/reg-names: a single window, `engine` @ `0x26bc04000`, size `0x2000000`
- no `apple,ane-type`, no `msgbox-mailbox-num`
- power-domains, iommus, interrupts present (pmgr/DART1 wiring)

The stock kernel's in-tree driver (`drivers/accel/ane`, `ane_drv.c`) binds it:

- `ane_of_match[]` = `apple,t8103-ane` → `ane_soc_t8103` (ps_base `0x23b70c000`)
- everything the probe needs comes from the device tree by design; the one
  compiled-in exception is the SET block, which must never be guessed
  ("a guessed SET base is not a bug but a brick")
- userspace surface today: `/dev/accel/accel0` (drm accel minor 0);
  `ane_stats` debugfs reads `unsupported` — no resident/submit ABI is wired

### The module (omarchy-ane, `ane/h18/`)

- `ane_h18_of_match[]` = `apple,t8152-ane`, `apple,t8132-ane` only
  (`ane_h18_main.c:5196-5198`)
- `ane_h18_soc.c` rows: T8152 ANE0 (row_complete), T8152 ANE1, T8132
  (row_complete=false, inferred windows)
- probe validates BY NAME: `ane_h18_window()` resolves `asc`, `rvbar`,
  `mbox`, `psd0..N` from the platform resources — the T8103 node has none of
  those names
- `ane_h18_check_props()` requires `apple,ane-type` and
  `msgbox-mailbox-num` to exist and equal the row — the T8103 node has neither
- boot model: RTKit resident boot, PSD slots, owned_fw/IOVA staging,
  `keep_alive` session. The T8103's power/boot model is the cold-boot
  firmware path with pmgr domains and DART1 PTEs (the in-tree
  `ane_fw_cold`/`ane_dart`)

## Why the overnight H13 rows still ran on the 13-inch

Every 13-inch row tonight ran under the USB-fed union boot
(7.3.0-m6-union+, fed DTB). The fed DTB presented the M6's device shape to
the host: the t8152-style named windows, `apple,ane-type`,
`msgbox-mailbox-num`, the t8152-compatible identity. omarchy-ane then probed
believing it sat on a T8152, and the T8152/H-family register layout happened
to be shared enough on the T8103 die that the H13 packs ran and produced
physically consistent medians all night (the depth/thermal/immunity receipts
under the lane's `w73-tf-ab` scratch on the 13-inch). That is a spoofed
environment by construction — exactly what Main's decision rules out for the
stock boot.

## The three hard blockers for a native t8103 row inside ane_h18

1. **Named-window shape.** `ane_h18_window()` requires `asc`/`rvbar`/`mbox`/
   `psdN` platform resources. The t8103 node exposes one unnamed-role
   `engine` window. Satisfying the checks means synthesizing a fake DT shape
   — the thing this decision rules out.
2. **Numeric properties.** `ane_h18_check_props()` demands `apple,ane-type`
   and `msgbox-mailbox-num`. The t8103 node has neither; a skip/fallback flag
   would work mechanically, but only after the window problem above is
   solved by the same kind of spoofing.
3. **Boot/power model.** ane_h18 drives the RTKit resident boot (PSD slots,
   owned_fw IOVA staging, `keep_alive`). The T8103 firmware boots cold with
   pmgr domains and DART1 PTEs — a different loader, DART format and power
   wiring, already implemented in the in-tree `drivers/accel/ane` driver
   (`ane_fw_cold.c`, `ane_dart.c`, `ane_soc_t8103`).

Reusing the T8132 descriptor as the t8103 row (`.data = &ane_t8132_soc`)
would add a match that can never satisfy the window/property checks on a
real t8103 node, and would advertise T8132 (M5 Max) addresses as if they
belonged to M1 hardware. Rejected.

## State after the evaluation

- 13-inch host: restored stock boot is clean; limine.conf restored
  byte-identical after the one-shot evaluation entry was removed (backup
  kept at `limine.conf.pre-ane-oneshot`); the locally built test module was
  rmmod'd and left no residue. The 13-inch ANE supply holds at 0 on the
  stock boot per this verdict.
- 13-inch GPU: `/dev/dri/renderD128` live; the GPU supply queue (the owning
  lane's GPU queue on the host) holds 25 class=perf rows — not starved.
- 16-inch M1 Max: the supply program continues (families consolidated,
  immunity flat 16M-40M, churn-driven stall verdict, depth-independence set
  complete).
- The T8103/H13 silicon knowledge from tonight (subtarget retarget story,
  state oscillation, immunity curves) lives in this repo's napkin and the
  lane's scratch receipts — usable the day a native M1-class driver grows a
  submit ABI, without any DTB spoofing.
