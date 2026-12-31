# Chip promotion and community rows

How an opt-in chip in the README table becomes "enabled by default", how a
default-on chip can drop back to opt-in, and how to submit a row.

## Judged rows

`omarchy-ane-check --smoke` produces one JSON line per run: `name`, `chip`,
`die`, `sha256`, `golden_sha256`, `errors`, `min_ms`, `median_ms`. The `die`
field is the bound device's ANE die index, 0 except on an Ultra board's
second device ([docs/collector-die-field.md](collector-die-field.md)).

Each row also records `driver_source`: `intree` when the kernel's own ANE
driver ran (aurora-silicon/linux builds it under `kernel/drivers/accel/ane`),
`dkms` when the omarchy-ane DKMS module ran, and `none` when the kernel has
no ANE driver. A row without the field counts as `dkms`.

## Submitting a judged row for an untested chip

1. Install `omarchy-ane-dkms`.
2. Add the chip's opt-in key from the README table to
   `/etc/omarchy-mac-boot/dtb-overlays.opt-in`. For T8112, run
   `sudo omarchy-ane-firmware-fetch` first.
3. `sudo omarchy-ane-dt apply`, then reboot.
4. From an [omarchy-mlx](https://github.com/joshuaswarren/omarchy-mlx)
   checkout, run `python3 scripts/collect_deep.py --ane-smoke --submit`.

The collector runs the smoke when the chip is idle (load < 0.5, PSI 0). Rows
without an installed driver or smoke attempt are not judged. On a kernel
that ships the ANE driver itself, do not install omarchy-ane-dkms:
`omarchy-ane-check` says so, and you build the userspace from source instead.

## Promotion

One passing community row promotes an untested chip. A passing row has:

- a ready `omarchy-ane-check`,
- the chip's driver loaded,
- 20 smoke calls (`add-fixture`) that match the golden bit for bit,
- no ANE, ANE-DART or ANE-mailbox fault.

The collector drops the runtime section of a row when it is over its byte
budget (the row says `runtime:over_budget`; an Ultra's many DARTs can do it).
The checker then reads the same facts from the row's `ane_linux` section, and
takes the die from the engine base in the check output ("bound to
284000000.ane" is die 0, a base of 0x20_0000_0000 or more is die 1). A row
that lost its runtime section and has no bound-device line is not judged. The
kernel's notice that an out-of-tree module is unsigned ("module verification
failed: signature and/or required key missing - tainting kernel") is not a
fault line.

A row from a machine without omarchy-ane installed is not judged and counts
neither for nor against promotion. If an opt-in chip has both passing and
failing rows, the result is `CONFLICT`; it does not promote until the failing
row is explained or superseded. H13 chips (T8103, T6000, T6001, T6002) use
the H13 smoke golden; H14 chips use the H14 golden. The Parakeet encoder hash
is a developer check, not a collector field.

`tools/promotion_check.py --remote` prints the live verdict. When it says
`PROMOTE`, a PR sets that chip's line in `packaging/dt/overlays` to
`enabled`.

## Regression

A chip that is on by default goes back to opt-in when its latest judged row
is not clean: `omarchy-ane-check` not ready, or the row has a fault line. The
chip stays opt-in until a clean row lands. `promotion_check.py` prints
`REVERT` for such a chip, and a PR sets its line back to `opt-in`.

In-tree and dkms rows are judged the same way; the `CONFLICT` and `REVERT`
rules do not change, and a `none` row is not judged. A chip that is on by
default and has a passing in-tree row gets the aurora device-tree change
described below on its own. On an in-tree kernel the chip runs only when
aurora's device tree enables its node.

## The aurora device-tree change

Promotion normally flips the overlay only. When a passing row is in-tree,
the chip also needs its ANE node enabled in the kernel's device trees, and
`.github/workflows/promotion.yml` makes that change in two jobs:

- `aurora-plan` builds the chip's board device trees from aurora-silicon/linux
  `aurora-wip` with `tools/aurora_dt.py`, which finds each disabled node the
  ANE node uses and removes the chip's `APPLE_ANE_UNTESTED` define when the
  tree has one, otherwise adds `status = "okay"`. This job runs code from the
  aurora tree, so it holds no credential.
- `aurora-pr` runs on a fresh runner and builds nothing. It checks that
  `aurora-wip` is still at the commit the plan used, redoes the change from
  the file at that commit, and stops before any write if the result differs
  from the plan. Only then does it push to the joshuaswarren fork, open a PR
  to aurora-silicon/linux, and comment once per PR on the in-tree tracking
  issue, the one step that uses the repository secret `AURORA_PR_TOKEN`. The
  token needs three permissions and no others: push to the fork, open a PR on
  aurora-silicon/linux, and comment there. Without the secret, and on a
  `dry_run` or `synthetic` dispatch, the step runs with `DRY_RUN=1` and only
  prints the diff, the PR text and the comment.

The gate judges a promotion PR on the base branch, where its flip is not
merged yet, and merges while the verdict and the targets stay the same, every
judged row keeps its outcome, and no new judged row fails. New passing rows
and rows that are not judged do not hold it back. Each run closes its own
open promotion PR (labeled `auto-promotion`, from this repository) when it no
longer proposes that chip.

## The release manifest

Every run of the promotion workflow uploads `release-manifest.json`
(`tools/release_manifest.py`), and a release carries the same file. It says
for each chip family whether it is on by default (`default_on`), read from
`packaging/dt/overlays`. The workflow's `release-families` job passes only when
M1, M2, M3 and M6 are all true. It runs after a release, on the file attached
to that release, and on a manual dispatch. It reports and does not hold a
release back, so a chip can still go back to opt-in while a family is off.

## Chip landscape (M3 and later)

The macOS 27.0 ADTs give four shapes. The M3 family (H15) ANE is an ASC IOP
(`iop,ascwrap-v6`). The M4 family (H16) keeps `ane,t8020`. The MacBook Neo,
the M5 MacBook and T6050 (H17) use `ane,t8132exclave`, which the macOS kernel
binds to the same `H11ANEIn` class as `ane,t8020`, so `ane_t6021` is the
closer model for H16 and H17.
The M6 Mac mini (T8152, H18) is an ASC IOP again, `iop-ane,ascwrap-v8`.
The experimental bring-up modules for these live in `ane/h15`, `ane/h16` and
`ane/h18`; each directory's README-bringup.md says what its stages read,
write and refuse.

## Promotion readiness audit (M3-M6, 2026-12-16)

What stands between each chip family and a default-on row, judged by the
rules above. No family below is promotable today: the promotion rule needs
one passing in-tree judged row, and none of these chips has any judged row.

| Chips | Driver that serves it | Device tree | Missing for a judged row |
|---|---|---|---|
| T6020/T6021/T6022, T8112 | ane_t6021 | enabled overlay | shipped, default-on |
| T8122, T8132, T8140, T8142, T6050 | aurora in-tree ane_t6021 (`ane_rtclient_of_match` binds all five compatibles) | nodes enabled in-tree (T8122 in t8122-peripherals.dtsi, T8132 in t8132-peripherals.dtsi, T8142 in t8142-peripherals.dtsi — its `apple,t8142-ane` match entry has existed since aurora 79e1e9f8 — and T6050 on its boards). T8140's node carries `apple,firmware-preloaded` (the loader fills the reservations and the cold-boot flag) and is enabled unconditionally by `t8140-j700.dts` — no m1n1 flip involved. | a smoke fixture the in-tree driver accepts. H13/H14 programs get ENOEXEC at ABI 3; H16-class chips need an H16 program, T6050/T8140/T8142 need an H17/exclave program. T6050's G529 used eight ad-hoc programs, none packaged. |
| T6030, T6031, T6032, T6034 | aurora in-tree ane_t6021 (T6034 binds the literally shared node — t6034.dtsi includes t6031.dtsi; T6032's own `ultra_ane0`/`ultra_ane1` nodes carry the shared `apple,t6031-ane` compatible — two engines on M3 Ultra to qualify, not one; `ane_h15 optin=SOC` is this repo's opt-in DKMS bring-up, not the bound driver) | T6030's node is `status="okay"` in-tree; T6031/T6032 ship `firmware-preloaded` nodes; T6034 inherits the T6031 node | a verified H15 program on the kit (J615 kit passed r1/r2; J613 stage 2 found the gate closed; T6031 J516C later crashed) |
| T6040/T6041 | aurora in-tree ane_t6021 (ABI 3, family 16) | node declared in shared `t604x.dtsi` (`status="disabled"`, loader-handoff); `t6040-j773s.dts` flips it okay — j614s/j616s boards leave it to the loader | the same H16 program gap (smoke exits 2 honestly on T604X) |
| T8152 (M6) | aurora in-tree ane_t6021 binds `apple,t8152-ane`; `ane_h18 optin=t8152` is this repo's opt-in DKMS bring-up (the module bound on m6's union kernel today) | `t8152-j873-ane.dtsi` sets `&ane0` + 4 darts okay; included by the j873g/j804 board dts | judged rows exist but are the two m6 FAILs (`core-not-stopped` engine fault); needs a green run after the fault is fixed |

`packaging/omarchy-ane-check` now names `ane_t6021` — the module a stock
aurora kernel actually binds — on the `driver_source` line for every
post-M1 chip above, so a host's "which driver bound" answer is no longer
the M1-only `ane` guess. (T8150 is the iPhone SoC — out of Mac scope.)

Next concrete steps, in order: (1) package one H16 program for the smoke so
T8132/T6041 earn their first judged rows on machines that already bind;
(2) flip `packaging/dt/overlays` rows only after the first clean judged row
exists, per the promotion rule — the overlay state is the last step, never
the first; (3) keep `*-ane-experimental.dts` out of the install table until
their in-tree nodes stop being present; (4) land the Kconfig help refresh
(aurora fork branch `wG2/ane-kconfig-help`) so `DRM_ACCEL_ANE` documents the
full M1-M6 coverage instead of M1/M2 only.
