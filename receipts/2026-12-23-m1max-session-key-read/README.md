# ane-session: hash the program file by reading it, not mapping it

#923 made `tools/ane-session` hash each program file through a mapping. A review after the merge found two problems, and
both are right:

1. If another process cuts the file short while it is hashed, the session dies with SIGBUS. The code before #923 read a
   copy and could not. A file rewritten in place is the case a content key exists for.
2. No test pinned the port file's half of the `LOAD` key. Without it, two programs that differ only in their port file
   share one, and calls are answered with the first file's ports.

The file is now read in 64 KiB pieces into a streaming XXH64. Checking the size again after the hash, as the review
suggested, would not help: the signal arrives during the hash.

## The crash

`scripts/truncate_while_loading.py` loads a file again and again while a second thread truncates and restores it. The key
cache is full, so an unknown key is refused before the loader, and only the hash touches the file.

| build | three runs |
|---|---|
| main after #923 | killed by SIGBUS after 3, 1 and 0 answers |
| this change | 3000 answers in each run |

`libane` still maps a file while it loads a program that is new to the session, as it did before #923. This change does
not cover that.

## What it costs

16-inch M1 Max (T6001), kernel 7.3.0-6-2-egpu-ARCH, boot `0c66412c`, the harness of
`receipts/2026-12-23-m1max-session-load-key`, A B B A, 20 legs per arm. Open time in ms, median and range.

| blocks | loads | main after #923 | this change | change |
|---|---|---|---|---|
| 1 | 20 | 3.20 [2.98, 3.85] | 3.85 [3.42, 4.66] | +20.3% |
| 2 | 40 | 4.36 [3.85, 7.67] | 5.24 [4.81, 5.79] | +20.2% |
| 8 | 160 | 9.23 [8.59, 10.61] | 11.04 [10.16, 13.55] | +19.6% |

| blocks | loads | before #923 | this change | change |
|---|---|---|---|---|
| 1 | 20 | 11.93 [11.53, 12.89] | 3.77 [3.36, 4.41] | -68.4% |
| 2 | 40 | 21.56 [20.97, 22.92] | 5.11 [4.53, 5.72] | -76.3% |
| 8 | 160 | 80.67 [76.89, 88.24] | 10.90 [10.41, 13.42] | -86.5% |

The bound set beforehand was at most 10% above main, and it was missed. The entry said the fix ships in that case and the
cost is reported, because it removes a crash. The cost is the copy out of the page cache. Piece sizes from 16 KiB to
1 MiB made no difference for these files.

- One output digest per block count over all 240 legs, the same digests as in #923.
- Exec per call against main: +0.0, +0.1 and +0.3%.
- An earlier run with a 256 KiB piece is in `data/disturbed-256k-vs-main.json`. The machine was busy: device time per job
  was about three times normal in both arms. It is not used.

## Tests

- `test_ane_session_idx`: a load that finds its program in the cache maps no file. This fails on main. The key of files of
  0 to 200003 bytes, around the piece size too, is the key of all their bytes.
- `test_ane_session_cache`: the same program with a byte-different port file does not share.
- `test_ane_content_key`: every whole-block split of an input gives the key of the whole.
- `scripts/key_mutants.py`: 11 mutants, all killed, the missing port file among them.

## Reproduce

```
python3 scripts/truncate_while_loading.py SESSION_BIN ANEC OTHER_ANEC WORKDIR
python3 scripts/key_mutants.py TREE   # like the script above, exits nonzero on a failure
python3 ../2026-12-23-m1max-session-load-key/scripts/session_load_abba.py TREE A_BIN B_BIN PACK_BASE X_NPY OUT.json --cycles 10
```
