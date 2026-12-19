# M6 dual-ANE wavefront: default-on fast-cluster CPU pin (+11.9% dual throughput, 100% disjoint)

An M6 Mac mini (T8152, 12 CPUs: 2 Super at capacity 1024 / 4.788 GHz, 4 Performance at capacity 819 / 4.788 GHz, 6 Efficiency at capacity 491 / 2.940 GHz; two H18 ANE engines), kernel `7.3.0-m6-union+`, boot `7cbacafc-3883-4368-b7ad-a4a72f726042`.

## Why

`ane-run` and `ane-session` pin serving threads to the fast cpufreq cluster by default (`#868`, `tools/ane_cpu_affinity.h`), but `tools/ane_wavefront.py` (`parallel_wavefront`) and `tools/ane_wavefront_bench.py` ran unpinned. On M6, unpinned Python submitter threads land on the 2.940 GHz efficiency cores (`cpu1-6`). In addition, `pcore_mask.p_core_cpus()` selects only `cpu_capacity == max` (`0,7`, 2 Super cores on M6's 3-tier topology), leaving the 4 other 4.788 GHz Performance cores (`8-11`) unused and causing thread contention in dual-engine wavefronts.

`pcore_mask.fast_cluster_cpus()` and `pcore_mask.pin_fast_cluster()` mirror `ane_cpu_affinity.h`: select every CPU sharing the highest `cpufreq/cpuinfo_max_freq` (falling back to `p_core_cpus()` when cpufreq is uniform or absent), never widen a narrower caller mask, refuse kernel-narrowed partial pins, and honor both `ANE_PIN_FAST=0` and `OMARCHY_ANE_NO_PIN=1`.

## Matched 12-leg interleaved ABBA (`B A A B` x3)

Same patched `tools/ane_wavefront_bench.py` / `tools/ane_wavefront.py` / `tools/pcore_mask.py` on both arms; `B` = `ANE_PIN_FAST=0` (unpinned), `A` = default-on (`cpu_pin = [0, 7, 8, 9, 10, 11]`). Spec: `receipts/2026-12-15-w7r-m6-h18g-wavefront/spec32.json`, `--engines 0,1 --n 16 --pairs 6`, serial mode (`ane_h18` module without `callm`).

| leg | arm | `cpu_pin` | dual median (us) | single median (us) | ratio | parity (`eng0`/`eng1`) |
|---:|---|---|---:|---:|---:|---|
| 1 | `ANE_PIN_FAST=0` | none | 7175.0 | 10613.0 | 1.479x | identical / identical |
| 2 | default-on | `0,7-11` | 6321.0 | 11096.0 | 1.755x | identical / identical |
| 3 | default-on | `0,7-11` | 6318.0 | 10194.0 | 1.614x | identical / identical |
| 4 | `ANE_PIN_FAST=0` | none | 7084.0 | 10876.0 | 1.535x | identical / identical |
| 5 | `ANE_PIN_FAST=0` | none | 7039.0 | 11046.0 | 1.569x | identical / identical |
| 6 | default-on | `0,7-11` | 6425.0 | 11013.0 | 1.714x | identical / identical |
| 7 | default-on | `0,7-11` | 6256.0 | 10450.0 | 1.670x | identical / identical |
| 8 | `ANE_PIN_FAST=0` | none | 7035.0 | 11163.0 | 1.587x | identical / identical |
| 9 | `ANE_PIN_FAST=0` | none | 7201.0 | 10830.0 | 1.504x | identical / identical |
| 10 | default-on | `0,7-11` | 6352.0 | 10425.0 | 1.641x | identical / identical |
| 11 | default-on | `0,7-11` | 6414.0 | 10604.0 | 1.653x | identical / identical |
| 12 | `ANE_PIN_FAST=0` | none | 7102.0 | 11207.0 | 1.578x | identical / identical |

Summary across the 6 legs per arm:
- **Unpinned (`ANE_PIN_FAST=0`)**: dual median **7,093.1 us** (range 7,035.3–7,200.8 us), single median 10,960.7 us, ratio median **1.552x**.
- **Pinned (default-on, `0,7-11`)**: dual median **6,336.8 us** (range 6,256.4–6,424.7 us), single median 10,527.1 us, ratio median **1.662x**.
- **Delta**: **−10.66% dual wall time (+11.93% dual throughput)**, **100% disjoint** (610.6 us separation between max pinned 6,424.7 us and min unpinned 7,035.3 us).
- **Parity & health**: 12/12 legs matched solo serial XOR digests on both engines; zero `ane_h18` faults, timeouts, or oops in kernel log.

A separate 18-leg 3-arm screen on the same boot (`unpinned` vs `taskset -c 0,7` vs `taskset -c 0,7-11`, 6 legs each, `--pairs 4`) confirmed all-6 fast cores (`0,7-11`, median 6,167 us) also beat 2-core Super-only (`0,7`, median 6,331.5 us, range up to 6,993 us) and unpinned (median 7,088 us).

## Reproduce

```bash
# Default-on (pins fast cluster):
python3 tools/ane_wavefront_bench.py \
  --spec receipts/2026-12-15-w7r-m6-h18g-wavefront/spec32.json \
  --engines 0,1 --n 16 --pairs 6 --json pinned.json

# Opt-out control:
ANE_PIN_FAST=0 python3 tools/ane_wavefront_bench.py \
  --spec receipts/2026-12-15-w7r-m6-h18g-wavefront/spec32.json \
  --engines 0,1 --n 16 --pairs 6 --json unpinned.json
```

Raw per-leg JSONs live in `data/leg-*.json`.
