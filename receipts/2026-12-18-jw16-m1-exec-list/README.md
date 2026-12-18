# jw16 (t6001, M1 Max) — hetero CHAIN serial vs SUBMIT_BATCH exec-list

ABBA measurement for omarchy-ane#870. Chain: `add -> matvec` (two distinct
LOADIDX programs, h13-anec fixtures) via `tools/ane-session` `CHAIN`, which
takes the exec-list path when both members are idx_mode.

## Environment

- Host: jw16, `7.3.0-6-2-egpu-ARCH` (aarch64), ANE = H13/t6001
- Fixtures: `fixtures/h13-anec/{add,matvec}` (in-repo)
- Harness: `w70-jw16-chain-abba.py` — REPEATS=18 per arm, ROUNDS=4, ABBA
  order; per-chain median is reported (session `OK CHAIN <us>` timing field)
- Both runs taken back-to-back on 2026-12-18 UTC; only the loaded `ane.ko`
  differs.

## Results

| driver build | serial median/chain | list median/chain | delta |
|---|---|---|---|
| in-tree (patched, /tmp/ane-batch.ko) | 252.0 us (p10 247, p90 259) | 115.0 us (p10 112, p90 118) | **-54%** |
| ane/src (this PR, /tmp/ane-repo.ko) | 116.0 us (p10 112, p90 121) | 113.0 us (p10 110, p90 116) | ~3% |

Raw per-round output: `w70-abba-intree-driver.log`, `w70-abba-repo-driver.log`.
Two earlier same-day in-tree runs are separate measurements: 242.5 vs 102.5 us
(n=72, the first PR text) and 238.0 vs 107.0 us (n=144). All three in-tree
runs show the same ~55% shape; drift across runs is ambient.

## Interpretation

- The in-tree driver pays a per-submit `dart_confine` remap; serial CHAIN is
  ~125us/member there. Unioning the batch into one confine removes it —
  this is where the ~55% lives.
- The ane/src driver uses a persistent-iova model: its serial chain is
  already ~58us/member, so SUBMIT_BATCH there saves only N-1 ioctl
  round-trips (~3% on this 2-member chain).
- Cross-check: in-tree list arm (115 us) lands on the repo driver's baseline
  (113-116 us) — consistent with confine cost being the difference.
- Parity: serial vs list output payloads verified bit-exact on the in-tree
  run (deterministic nonzero inputs, byte-for-byte compare).

## Kernel-build evidence for the ane/src port (w71 ask)

- Tree: aurora 7.3.0 source (`linux-5197` snapshot on offload-build),
  `.config` = jw16 `/proc/config.gz`, `CONFIG_LOCALVERSION="-6-2-egpu-ARCH"`,
  `CONFIG_RUST=n` (bindings don't compile under available rustc; no effect
  on C ABI/vermagic). `Module.symvers`/`System.map` from jw16's
  `linux-aurora-headers` package.
- Build: `make -C <tree> M=$PWD/ane ARCH=arm64 LLVM=-22 modules` — clean, zero
  warnings. Full log: `w70-ane-src-build.log`.
- vermagic of the artifact: `7.3.0-6-2-egpu-ARCH` (exact match to the
  running kernel); `insmod` on jw16: loads clean.
- Functional: `ane-run` serial ~40us/call; `--repeat 4 --batch 4` issues
  exactly one `0x4c` (SUBMIT_BATCH) ioctl in strace, `--batch 2` two.
- ioctl dispatch probe: `ioctl(0x4c, count=0)` returns EINVAL (handler
  reached) not ENOTTY.
