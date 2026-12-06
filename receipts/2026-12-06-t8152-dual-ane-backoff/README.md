# M6 (T8152, H18G) Dual-ANE Resident-Call Throughput: spin->usleep Backoff (#667), 2026-12-06

Hardware verification on Mac Studio M6 Pro (`apple,t8152`, dual H18 ANEs,
`7.3.0-m6-union+` kernel + graft-v6.dtb). Module `ane_h18.ko` built from
`origin/main 09b8719b` carrying #611 (clean rmmod), #665
(`FOP_UNSIGNED_OFFSET`), #667 (busy-poll -> `usleep` backoff), and #670
(`fw_path1` + gated reprobe); sha256
`4307fab8434fbb083bc3f60ed1eb95f2dd39b319e4c4f222e1e5257e338dc9ba`.
Loaded via `/etc/modprobe.d/ane-union.conf` (`owned_fw=1`, per-engine
`fw_path`/`fw_path1`, `keep_alive=1`, `stage=boot`); both engines handshake
PASS (`core-live-ready`), `/dev/accel/accel0` + `/dev/accel/accel1`.

## Protocol

`w82-bench.py` (this dir) drives the debugfs resident path
(`/sys/kernel/debug/ane/resident` + `/sys/kernel/debug/ane1/resident`):
retains h18q `w82-q0.anep` (256-col matvec, `bufs=0x30000000
text=0x30010000 text_const=0x280 kern=0x30020000 kern_slot=1`) then loops
`call` for a fixed wall window, hashing each output tile. Baseline is the
identical script/protocol run on boot `3f5734d3` (pre-#667 module,
receipts `2026-12-06-m6-dualane-graft-v6` in omarchy-mplus-private).

## Results

| config | pre-#667 (boot 3f5734d3) | post-#667 (boot d5978571) | delta |
| :--- | ---: | ---: | ---: |
| ane0 only, 5 s | 1,771.1 calls/s (275349 ns mean) | 2,835.8 calls/s (342038 ns) | +60.1% |
| ane1 only, 5 s | 1,778.8 (272762) | 2,838.4 (342898) | +59.6% |
| dual 5 s aggregate | 1,704.8 + 1,383.6 = 3,088.4 | 3,317.1 + 3,317.1 = 6,634.2 | +114.8% |
| dual 10 s aggregate | 1,610.0 + 1,429.0 = 3,039.0 | 3,281.6 + 3,281.5 = **6,563.1** | **+116.0%** |

- Dual scaling vs single-engine: **2.31x** (was **1.72x**).
- The baseline's asymmetric dip (ane1 ~1,429 calls/s) is gone: dual legs
  are now perfectly symmetric (3,281.6 vs 3,281.5).
- Both engines run at ~97% firmware duty (round-trip ~305 us vs mean
  call ~296 us): the #667 backoff freed the core that busy-polling was
  burning between submit and completion.
- Bit-exact parity: every call on both engines returns digest
  `b93a0c83ce3b6325`.

## Safety counters

- `dart-ane1` fault IRQ (AIC2 hwirq 66373 / IRQ 71): 0 before, 0 after.
- `dmesg` across all legs: zero WARNING / cut-here / Oops; the PMC idle
  floor-drop re-arm (`pmc_work_end` -> `schedule_delayed_work`) executed
  ~66k times clean.
- `pmc floor armed` logged once per engine at modprobe only.

## Files

- `w82-bench.py` - the resident-call driver (ane1 path `ane1/resident`)
- `w82-bench-post670.sh` - the runbook (IRQ + fault counters around legs)
- `results.txt` - raw per-run output
