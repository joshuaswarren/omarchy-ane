# 13-inch M1 lab host: default-on fast stream fill + pin

**Date:** 2026-12-19. **Host:** 13-inch M1 (T8103), kernel 7.3.0-6-1-ARCH,
stock in-tree ane driver, accel0 present.
**m5-linux:** not probed from w73 lane (ssh-guard).

## Measured

Fill microbench 6.9 MiB x200: scalar 0.850 ms/fill, fast 0.835 ms/fill (~1.8%).
ane-stream envpack_down128 200x zpd: parity 200/200 all arms.

See CHANGELOG Unreleased for code pointers.
