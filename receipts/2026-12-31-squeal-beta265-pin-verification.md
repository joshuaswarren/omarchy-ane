# Squeal CI pin -> 0.2.0-beta.265: source archive verification

**Date:** 2026-12-31 (UTC)
**Lane:** G62 fleet Squeal alignment, omarchy-ane leg
**Host:** dev box, node v24.24.0, curl 8.x

## What was verified

- Newest published beta: hearsay-tools/squeal `squeal--v0.2.0-beta.265`
  (release 2026-12-31T23:05:25Z; also the newest `squeal--v*` tag on the
  remote, re-checked 2027-01-01T01:58Z).
- Tag -> commit `086b7e19895e4450ca7ebb4d4553e66f570934d2`: exactly the
  commit the release notes name under "What we checked on this build".
- Source archive downloaded twice from independent endpoints
  (`github.com/hearsay-tools/squeal/archive/refs/tags/...` and
  `codeload.github.com/hearsay-tools/squeal/tar.gz/refs/tags/...`):
  byte-identical (`cmp`), 211515621 bytes.
- SHA-256
  `b9db7c723dd6f49a408eeb1c8bde285d344c1a12326ef4d56aa896479745d91d` -
  the value now pinned as `SQUEAL_PIN_SHA256` in
  `.github/workflows/squeal-share.yml`. Upstream publishes checksums only
  for its per-platform Rust packages, not for the source archive, so the
  pin's hash is derived and cross-checked by the double download above.
- Archive layout unchanged vs 0.1.812: top dir
  `squeal-squeal-v0.2.0-beta.265`, plugin CLI at
  `plugins/claude-code/dist/cli/squeal.mjs`, package.json version
  `0.2.0-beta.265`.
- End-to-end smoke of `tools/ci/ci-squeal-install.sh` with real curl and
  node from a scratch repo: fresh download, `squeal.tar.gz: OK` against
  the new pin, `--version` prints `0.2.0-beta.265`, git-dir relocation
  and `GITHUB_ENV` writes intact. `tests/test_ci_squeal_install.py`
  passes.
- Full local suite on the pinned tree: 1917 passed, 38 skipped. The one
  failure (`tests/test_libane_bind_safety.py`, `drm.h: No such file or
  directory`) reproduces identically on pristine main: this box lacks
  the libdrm/kernel headers the harness compiles against; CI runners
  provide them, and it is untouched by this change.

## Upstream caveat, recorded deliberately

The beta release notes mark 0.2.0-beta.* as an opt-in prerelease
("stable stays on 0.1.812"). The G62 fleet program pins the beta train
in CI on purpose; this receipt records that the choice is deliberate.
Safety evidence from the release notes themselves: version-dependent
tests, packages, installer tests and all Rust tests green on this exact
commit, including on Node 24 - the Node version this workflow uses.
