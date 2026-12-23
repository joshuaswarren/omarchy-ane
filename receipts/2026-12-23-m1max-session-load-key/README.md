# ane-session on the M1 Max: opening a program set takes 72 to 89% less time, the calls are unchanged

`tools/ane-session` keys its program cache on file content. For every `LOAD` and `LOADIDX` it read the whole file into a
heap buffer and hashed it one byte at a time (FNV-1a), and only then asked libane to load the file. A cache hit paid the
same: `session_mlp --blocks 8` loads 20 files under 160 names, so 140 of its loads did nothing but hash.

This receipt is for #923 as merged. Its mapping of the file could kill the session and is gone again:
`receipts/2026-12-23-m1max-session-key-read` has the fix, what it costs, and a mutant script for the new code.
`scripts/key_mutants.py` here matches the source of #923 only.

The key is now XXH64 over a mapping of the file. It is still a content key, so the same files share a program as before.

## Profile before the change

20 programs of one MLP block (6.5 MB, 15 distinct), three runs each (`scripts/load_profile.py`):

| | main | this change |
|---|---|---|
| first load of all 20 | 12.6 to 13.2 ms | 3.7 to 3.8 ms |
| of that, inside libane | 2.1 to 2.3 ms | 2.0 to 2.2 ms |
| of that, ane-session itself | 10.4 to 10.9 ms | 1.6 ms |
| loading the same 20 again, median per load | 0.77 to 0.78 ms | 0.060 to 0.063 ms |

About 83% of the load time was the read and the hash, not the device.

## Matched before and after

16-inch M1 Max (T6001), kernel 7.3.0-6-2-egpu-ARCH, in-tree `ane` driver, boot `0c66412c`. Order A B B A. A is main
(`0c9abce9`), B is this change; both arms run the same `session_mlp` load plan, links and CHAIN payload. Medians over
legs in ms, range in brackets.

| run | blocks | loads | legs per arm | open, main | open, this change | change |
|---|---|---|---|---|---|---|
| 2 | 1 | 20 | 20 | 12.32 [11.48, 13.31] | 3.24 [2.96, 3.50] | -73.7% |
| 2 | 2 | 40 | 20 | 21.99 [21.19, 23.32] | 4.40 [3.77, 5.13] | -80.0% |
| 2 | 8 | 160 | 20 | 81.25 [77.11, 87.68] | 9.04 [8.35, 10.67] | -88.9% |
| 3 | 1 | 20 | 120 | 11.89 [11.41, 15.61] | 3.28 [2.85, 4.06] | -72.4% |

From the first load to the first output (loads, links, first CHAIN), run 2: 15.3 to 6.1 ms (-60.0%), 27.9 to 10.2 ms
(-63.3%) and 109.3 to 30.4 ms (-72.2%).

Run 1 is kept in `data/run1.json` and is not in the table. Another job was compiling on the machine during it. Its
medians say the same (-63.9%, -72.5%, -82.1%), but at 8 blocks one leg of this change (86.2 ms) was slower than the
fastest leg of main (85.9 ms).

## Checks

- **Output.** Every reply of every round is hashed: one digest per block count across all 432 legs and both arms.
- **Finite.** One and two blocks have no non-finite value. Eight blocks have 221 non-finite of 2048 lanes on main and
  the same 221 here: that benchmark chains the block with no norm in between and overflows fp16. It is not a new effect.
- **Sharing.** 56 loads of 7 files issue the same 55 device ioctls in both arms (`scripts/ioctl_census.py`).
- **Calls.** The change must not touch them. Run 2 read +5.1% exec at one block, past the 2% limit set beforehand.
  The legs fall in two groups, near 2.21 and 2.47 ms, in both arms (11 and 9 of 20 on main, 10 and 10 here), and the two
  medians landed in different groups (permutation p = 0.97). Run 3 repeated it with 120 legs per arm: -0.09%, p = 0.84.
- **Tests.** The hash matches the reference xxHash library for every length from 0 to 256 and an unaligned start. A
  byte-identical copy at another path shares the program; one changed byte, mid-file or last, does not. The sharing
  tests also pass on the old code. 11 mutants of the key code are all killed (`scripts/key_mutants.py`).

## Where a call's time goes, and why this does not change it

Run 3, per program in a 20-program CHAIN: 110.6 us inside the blocking submit ioctl, of which the driver counts 50 us as
device busy, and 2.7 us in the session and the pipe. The other 60 us are in the kernel driver. That matches
`receipts/2026-12-16-jw16-ane-submit-tax-falsification`, which found no way to remove it from userspace.

## Limits

- Load time only. A long decode in one session gains the open time once.
- Measured on the M1 Max through `LOADIDX`. `LOAD`, the M2 path, uses the same key function but was not measured. It
  also builds each program's sections twice, which this does not change.
- The packs were in the page cache. A first read from disk adds the same time to both arms.
- The M6 was not measured. Its per-call cost is the output hash inside the driver, which #904 addresses.
- XXH64 is not a cryptographic hash, and neither was FNV-1a. The key separates files within one process.

## Reproduce

```
make -C tools ane-session          # in both trees
python3 scripts/load_profile.py SESSION_BIN PACK_DIR...
python3 scripts/session_load_abba.py TREE BASE_BIN NEW_BIN PACK_BASE X_NPY OUT.json --cycles 10
python3 scripts/exec_modes.py data/run3.json 1 2.35
python3 scripts/ioctl_census.py PACK_DIR/out 7 8 BASE_BIN NEW_BIN
python3 scripts/key_mutants.py TREE
```

`data/run1.json` to `run3.json` hold every leg, with the sha256 of both binaries.
