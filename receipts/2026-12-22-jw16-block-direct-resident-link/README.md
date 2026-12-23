# block_direct on the 16-inch M1 Max: linked gu/down programs cut block time 17 to 30%

`tools/qwen4/block_direct.py` runs each MLP block as two programs, gu then down, alternating every round. The in-tree
ABI-1 driver takes every buffer a job does not name out of the DART, so each switch unmaps one buffer set and maps the
other — measured at 60-100 us per switch on this chip in `receipts/2026-12-17-jw16-ane-resident-peers`. #919 removed the
same tax from `session_prefill.py` on the base M1; `block_direct.py` still paid it on every gu->down edge.

This change puts dn on gu's fd (`share=`) and calls `link_resident([gu, dn])` before the first exec, the same pattern as
`session_prefill`. The fd's owner is freed last. `QWEN4_ANE_RESIDENT=0` keeps the unlinked arm.

## Result

jw16, 16-inch M1 Max (T6001, one ANE, H13), kernel 7.3.0-6-2-egpu-ARCH, in-tree `ane` driver, ABI-1. Median block wall
in ms across 6 legs per arm (40 timed rounds per leg, 2 warmup execs), order A B B A A B B A A B B A. A = unlinked
(`QWEN4_ANE_RESIDENT=0`), B = linked.

| rows | unlinked | linked | change | unlinked device-sum | linked device-sum |
|---|---|---|---|---|---|
| 128 | 0.765 [0.68, 0.79] | 0.545 [0.53, 0.57] | **-29%** | 0.587 | 0.378 |
| 256 | 1.135 [1.07, 1.15] | 0.945 [0.91, 0.97] | **-17%** | 0.803 | 0.596 |

The device-side saving is ~0.20-0.22 ms per block (two execs), ~100-110 us per program switch — the top of the range
measured for one switch on this chip, consistent with two larger tile sets than the add/matvec pair of the 12-17
receipt. The percentage falls as S grows because the device time per exec grows.

## Checks

- The arms do not overlap at either size: the slowest linked leg (0.57 / 0.97) beats the fastest unlinked leg
  (0.68 / 1.07).
- Outputs are bit-exact across arms: the fp64-oracle maxdiff is identical per size (0.007935 at 128, 0.009158 at 256)
  and every leg prints PARITY-OK.
- Ambient load was 5-10 (a llama-server and an RSI loop run on this host); both arms share it and the ABBA interleave
  cancels drift.

## Method

`scripts/w70-blocklink-abba.sh`, run on jw16 with `ANE_LIBANE` pointed at a libane.so built from this tree (the host's
installed libane predates `ane_resident_group`). Every leg took `/var/tmp/ane-run.lock`. Raw per-leg output:
`data/S{128,256}-{A,B}*.log`.

## Limits

- One ANE (H13/T6001). The link is ABI-1; on the M2 and M6 drivers it returns -EOPNOTSUPP.
- This is the single-block benchmark path. `session_prefill`'s envelope path was linked in #919; `session_wide_block`
  already linked. `verify_batch_k.py` still loads per-program Progs unlinked.

## Reproduce

```
make -C libane libane.so
export ANE_LIBANE=$PWD/libane/libane.so
python3 tools/qwen4/block_direct.py 128 40 --weights <dir> --pack-base <dir>   # linked
QWEN4_ANE_RESIDENT=0 python3 tools/qwen4/block_direct.py 128 40 ...            # unlinked
```

Needs `envpack_guN<S>` and `envpack_downK<S>` packs plus gate/up/down.npy weights.
