# session_prefill on the base M1: linked gu/down programs cut layer time 15 to 31%

`tools/qwen4/session_prefill.py` runs each envelope block as two programs, gu and down, one after the other. The in-tree
M1 driver takes every buffer a job does not name out of the DART, so each switch between them unmaps one buffer set and
maps the other. `receipts/2026-12-17-jwm1-ane-resident-peers` measured that at 55 to 90 us per switch and removed it in
`session_wide_block.py` with `ane_resident_link`. `session_prefill.py` still paid it on every exec.

This change puts all envelope programs on the first one's fd and links them before the first exec. The fd's owner is
freed last. `QWEN4_ANE_RESIDENT=0` keeps the old behavior.

## Result

13-inch M1 MacBook Pro (T8103, one ANE), kernel 7.3.0-6-1-ARCH, in-tree `ane` driver, boot `11a39461`. Wall time per
layer in ms, median over legs, with the range of the leg medians in brackets. Four chained layers per round.

| rows | blocks | main | linked | change | linked code, `QWEN4_ANE_RESIDENT=0` |
|---|---|---|---|---|---|
| 128 | 128 | 0.466 [0.453, 0.475] | 0.321 [0.312, 0.328] | -31.1% | 0.487 |
| 300 | 256+64 | 0.894 [0.877, 0.978] | 0.677 [0.635, 0.705] | -24.2% | 0.897 |
| 1024 | 512+512 | 1.869 [1.845, 1.962] | 1.584 [1.552, 1.623] | -15.3% | 1.893 |

The saving is 54 to 73 us per exec at all three sizes, inside the range measured for one program switch. The percentage
falls with the row count because the device time per exec grows.

## Checks

- Main and the change do not overlap at any row count: the slowest linked leg is faster than the fastest main leg.
- The final products are byte-identical across all 20 legs of each row count (sha256), finite and not zero.
- The driver's `jobs` counter rose by exactly the expected number of execs in every leg.
- The driver's busy time per job is level between main and linked: 103.2 and 100.9 us at 128 rows, 125.9 and 126.6 us at
  300, 304.1 and 301.7 us at 1024. The device does the same work; the time between jobs is what fell.
- With the kill switch set, the new code runs at main's speed. The link is the cause.
- `tests/test_session_prefill.py`: 29 pass. The new test checks that all programs share the first one's fd, that the link
  comes before any exec, and that the owner is freed last. Three mutants, one per rule, each fail it.

## Method

`scripts/prefill_link_abba.py`, order A B B A K repeated 4 times per row count (A main at `cfc32360`, B this change at
`e85ff47d`, K this change with the kill switch). 60 rounds of 4 layers per leg. The first round is dropped. A leg's figure
is the median round divided by 4, because the tool rounds each layer to 10 us. Both trees built the same `libane.so`
(sha256 `ffd8468f...`). Every leg took `/var/tmp/ane-run.lock`. Criteria were written down before the first leg: at least
3% faster, no overlap, identical digests, exact job counts, busy time per job within 10%.

## Limits

- Real layer-0 weights with random input. One layer's weights stand in for all four layers of a round, so the same
  programs come back every layer. A model with separate packs per layer switches between more buffer sets than the free
  tile slots hold (about five peers for these programs), and `link_resident` then leaves the later pairs unlinked.
- A desktop session was running on the machine (load average 3 to 4) in all arms.
- Base M1 only. The link is ABI 1; on the M2 and M6 drivers it returns `-EOPNOTSUPP`.
- The fused-gu engine split and the engine pool from #901 and #903 do not apply here. Both spread one layer over two
  engines, and this chip has one.

## Reproduce

```
make -C libane libane.so        # in both trees
python3 scripts/prefill_link_abba.py BASE_TREE NEW_TREE PACK_DIR OUT_DIR
```

`data/legs.json` holds every leg.
