# M6 dual-ANE wavefront: reusable worker pool, cached sysfs/callm probes, and multi-batch serial fix

An M6 Mac mini (T8152, 12 CPUs: 2 Super at capacity 1024 / 4.788 GHz, 4 Performance at capacity 819 / 4.788 GHz, 6 Efficiency at capacity 491 / 2.940 GHz; dual H18 ANE engines `/dev/accel/accel0` and `/dev/accel/accel1`), kernel `7.3.0-m6-union+`, boot `c2c2f25a-61cf-4b67-adbd-203faaad1998`.

## Why

Profiling `parallel_wavefront()` in `tools/ane_wavefront.py` on M6 after `#876` (`01b18766`) surfaced three host-side overheads plus one latent serial-fallback bug:

1. **Per-call sysfs rescan (`~109.1 us/call`)**: `pcore_mask.pin_fast_cluster()` re-read `/sys/devices/system/cpu/cpu*/cpufreq/cpuinfo_max_freq` for all 12 CPUs on every `parallel_wavefront()` call.
2. **Per-call thread spawn & tail spikes**: `parallel_wavefront()` spawned two fresh OS threads (`threading.Thread().start()` + `.join()`) on every wavefront burst. On M6, freshly spawned threads occasionally co-scheduled onto the same CPU while `ane_h18`'s in-kernel busy-poll ran, doubling dual-engine wall time (`max = 10,848.6 us` vs `5,025.1 us` median; pinning both engines to the same core reproduced `11,422.8 us` median).
3. **Uncached `callm` EINVAL probe + multi-batch serial truncation bug**: On kernels without the `callm` ioctl/verb, `wavefront_calls()` re-probed `session.callm()` on every call, and its early `return WavefrontResult("serial", ...)` inside the `for bi, batch in enumerate(batches)` loop dropped batches `1..k-1` whenever `len(handles) > ANE_H18_RES_CALLM_MAX` (16).

## Changes

- `tools/pcore_mask.py`: cache `fast_cluster_cpus()` for the default `/sys/devices/system/cpu` tree (`_fast_cluster_cached`, keeping custom test roots uncached).
- `tools/ane_wavefront.py`:
  - Run session 0 on the calling thread and dispatch sessions `1..N-1` onto a reusable daemon worker pool (`_WavefrontWorker`, gated by `ANE_WAVEFRONT_POOL=0` kill switch).
  - Cache per-session `callm`-unsupported status in `_CALLM_UNSUPPORTED_SESSIONS` (`weakref.WeakSet`) and fix the multi-batch serial fallback loop so every batch executes in order.
- `tests/test_ane_wavefront.py`: unit coverage for cached `callm`-unsupported probing, multi-batch (`19` handles) serial fallback completeness, worker pool reuse, single/empty session handling, and `ANE_WAVEFRONT_POOL=0` opt-out.

## Live M6 Dual-ANE H18 Measurement (24 interleaved rounds, reversed order on alternating rounds)

Platform: `/dev/accel/accel0` + `/dev/accel/accel1`, 16+16 resident programs from `spec32.json` (same fixture as `#876`), fast-cluster pinned `{0, 7, 8, 9, 10, 11}`, 3 warmups followed by 24 interleaved rounds comparing the exact `origin/main` dispatch path (`M0_main`: uncached sysfs + uncached `callm` probe + 2 spawned threads), 1-thread cached (`M1_cached_1thr`), and caller-runs-0 + persistent worker pool (`M2_cached_pool`):

| Arm | Median (us) | Mean (us) | Range (us) | Median delta | Mean delta |
|---|---:|---:|---|---:|---:|
| `M0_main` (`origin/main` `01b18766`) | `5,025.1` | `5,288.6` | `4,636.7 – 10,848.6` | baseline | baseline |
| `M1_cached_1thr` | `4,818.6` | `4,788.6` | `4,453.2 – 5,404.3` | **−4.11%** | **−9.45%** |
| **`M2_cached_pool` (shipped default)** | **`4,793.2`** | **`4,726.2`** | **`4,413.3 – 5,242.7`** | **−4.62% (+4.84% thru)** | **−10.63% (+11.90% thru)** |

- Worst-case tail latency dropped **−51.7%** (`10,848.6 -> 5,242.7 us`), eliminating the 10 ms single-core collision spikes.
- Arithmetic and kernel submissions are unchanged; reference XOR digests verified identical on both engines (`eng0 = 0xf84e14c64a115d6c`, `eng1 = 0x9697d10d49c01310`).

### Falsified Alternative (Not Shipped)

Restricting the two workers strictly to disjoint non-CPU0 Performance cores (`[10, 11]`, excluding the 2 Super cores `0, 7` at capacity 1024) was tested in a 12-leg `ane_wavefront_bench.py` ABBA against the shared fast cluster `{0, 7-11}` and regressed **+4.01%** (`6,107.2` vs `5,871.5 us`). Keeping the full fast cluster (`{0, 7-11}`) with the cached pool preserves Super-core access and wins cleanly.

## Verification

- `python3 tools/test_pcore_mask.py`: 23/23 ok
- `pytest -q tests/test_ane_wavefront.py tests/test_ane_wavefront_bench.py`: 23 passed
- `python3 scripts/privacy_check.py origin/main..HEAD`: clean
