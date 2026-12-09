# M1 Ultra (T6002) Dual-Die ANE DVFS (Levels 0-5), 2026-12-06

Hardware verification on Mac Studio M1 Ultra (`apple,j375d`, `apple,t6002`, dual `H13J` ANEs, `linux-asahi 7.2.12-3-1-ARCH`, `m1n1 v1.9.9` with `aurora-silicon/m1n1#63` PMP FDT headroom fix).

## 1. Hardware Constants (Live `apple,t6002` PMP Tables)

M1 Ultra has one shared PMP (`pmp@28e700000`, PTD window `0x28e3c0000`) on Die 0 serving both dies. Decoded directly from `/sys/firmware/devicetree/base/soc@200000000/pmp@28e700000/apple,tunable-*` (92 properties, 23,876 raw value bytes):

| Parameter | Die 0 (`ANE0`, `/soc@200000000/ane@284000000`) | Die 1 (`ANE2`, `/soc@2200000000/ane@284000000`) | Evidence |
| :--- | :--- | :--- | :--- |
| Engine base PA | `0x285c04000` | `0x2285c04000` | `+0x20_0000_0000` Die-1 bus translation |
| pmgr DVFS block PA (`0x4000`) | `0x285868000` | `0x2285868000` | Live read-only MMIO while Die 0 at L5 / Die 1 at L0: Die 0 `+0xa00=0x80000055, +0x2000=0x1`; Die 1 `+0xa00=0x80000000, +0x2000=0x0` |
| PMP PTD window (`0x20000`) | `0x28e3c0000` | `0x28e3c0000` (shared Die 0) | Mapped via `apple,t6000-pmp-v2-report` (`of_iomap`, nonposted); `/soc@2200000000` `ranges` cannot address Die 0 directly |
| `PS-REQ` (`0x0f8`) / `PS-ACK` (`0x100`) bit | `10` (`0x0a`, `BIT_ULL(10)`) | `43` (`0x2b`, `BIT_ULL(43)`) | `soc-device[43]` = `ANE2` (`id=0x4b`), `soc-device-ps-group` (`0x0ffff803f1fffe00`) has bit 43 set; PMP ACKs immediately |
| `PTD_REG_ANE_LEVEL` | `0x10c` (`0x108 + 4`) | `0x120` (`0x108 + 24`) | 25th `dvfs != 0` entry in `soc-device` (`SOC1_ANE_SYS`, DVFS domain 18) |

Note on `m1n1`: stock `m1n1 v1.9.9` only allocates 96 KiB of FDT headroom and fails (`FDT: failed to transfer pmp tunable`) on `t6002`'s 23,876 bytes of PMP tunables. Applying `aurora-silicon/m1n1#63` lets `m1n1` transfer all 92 PMP tunables cleanly and boot PMP (`RTKit protocol version 12`, `PMP started`).

## 2. Dual-Die 6-Level DVFS Sweep (`dvfs_level=0..5`)

Workload: `Qwen/Qwen4-35B-A3B` Layer-0 shared-expert SwiGLU (`gate+up` `[S, 2048] x [1024, 2048]^T` -> SiLU*up -> `down` `[S, 512] x [2048, 512]^T`), compiled with `mil-hwxc fdc8c07` into 2-eval envelope-subset `.anec` packs and run via `libane.so` (`30` timed iterations per level after `8` warmup).

| `dvfs_level` | Die 0 `S=512` `dev_ms` | Die 1 `S=512` `dev_ms` | Die 0 `S=512` Speedup | Die 1 `S=512` Speedup | Die 0 `S=256` `dev_ms` | Die 1 `S=256` `dev_ms` | Die 0 vs Die 1 |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | :--- |
| 0 (`level-0-by-parameter`) | `1.7476 ms` | `1.7582 ms` | `1.00x` | `1.00x` | `0.8682 ms` | `0.8351 ms` | `0.0` (bit-exact) |
| 1 (`level-1`) | `1.1789 ms` | `1.1809 ms` | `1.48x` | `1.49x` | `0.5621 ms` | `0.5554 ms` | `0.0` (bit-exact) |
| 2 (`level-2`) | `0.9836 ms` | `1.0371 ms` | `1.78x` | `1.70x` | `0.4386 ms` | `0.9991 ms` | `0.0` (bit-exact) |
| 3 (`level-3`) | `0.9405 ms` | `0.9556 ms` | `1.86x` | `1.84x` | `0.4360 ms` | `0.4268 ms` | `0.0` (bit-exact) |
| 4 (`level-4`) | `0.9276 ms` | `0.9303 ms` | `1.88x` | `1.89x` | `0.3933 ms` | `0.4172 ms` | `0.0` (bit-exact) |
| **5 (`level-5`)** | **`0.8985 ms`** | **`0.8903 ms`** | **`1.94x`** | **`1.97x`** | **`0.3897 ms`** (**2.23x**) | **`0.3729 ms`** (**2.24x**) | **`0.0` (bit-exact)** |

## 3. Concurrent Multi-Process Dual-ANE Level-5 Benchmark & 30s Soak

Two independent Python worker processes pinned to `accel0` (Die 0) and `accel1` (Die 1) concurrently (no GIL contention), compared against the same workload on M1 Ultra's 64-core GPU (fp16):

| Seq Len `S` (per die) | M1 Ultra 64-core GPU | Dual-ANE Level 0 (`2*S` wall) | Dual-ANE Level 5 (`2*S` wall) | Dual-ANE Level 5 (`2*S` device) | L5 Wall vs GPU | fp64 MaxAbs | Die 0 vs Die 1 |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | :--- |
| `S=256` (512 dual) | `1.431 ms` (`178.9k tok/s`) | `1.413 ms` (`362.3k tok/s`) | **`1.201 ms` (`426.3k tok/s`)** | **`0.394 ms` (`1,300.5k tok/s`)** | **`2.38x`** | `0.00075-0.00087` | `0.0` (bit-exact) |
| `S=512` (1,024 dual) | `1.744 ms` (`293.6k tok/s`) | `2.953 ms` (`346.7k tok/s`) | **`2.156 ms` (`475.0k tok/s`)** | **`0.945 ms` (`1,083.1k tok/s`)** | **`1.62x`** | `0.00086-0.00109` | `0.0` (bit-exact) |

- **30-second concurrent dual-die level-5 soak (`S=512`):**
  - Die 0: `7,887` iterations (`15,774` ANE jobs, avg `0.9291 ms` device time).
  - Die 1: `7,889` iterations (`15,778` ANE jobs, avg `0.9196 ms` device time).
  - Total: **`31,552` ANE jobs, `0` mismatches** (bit-identical output hash `21894043771` on both dies).
  - Both `/sys/class/accel/accel0/device/perf_state` and `/sys/class/accel/accel1/device/perf_state` held `level-5` throughout the soak and returned cleanly to `level-0` after 6 s idle autosuspend.
  - Zero `dmesg` warnings, DART/RTKit faults, or PS-ACK timeouts across all module reloads and the soak.

## 4. Concurrent Dual-Die Wake-Race, Suspend `PS-ACK` & Edge-Retry Fixes, 2026-12-09

Sustained idle/wake testing on Mac Studio M1 Ultra (`apple,j375d`, `autosuspend_ms=200`, `agx_vote_idle_ms=50`) uncovered three PMP PTD interaction bugs on kernels without `apple_pmp_report_set_request` exported:

1. **Stale `PS-REQ` readback race (`ps_req_lock`):** releasing the short spinlock immediately after `writeq()` to `PTD_UPDATE_OFF` allowed the second die to read a stale `PS-REQ` word and clobber the first die's bit back to `0` (`50 ms` `PS-ACK` timeout on cycle 1; permanent `disabled-after-ps-ack-timeouts` lock at `level-0` by cycle 7). Fixed by replacing `ps_req_lock` with `ps_req_mutex` held across the full `ptd_read -> ptd_write -> PS-ACK` transaction.
2. **Missing `PS-ACK == 0` wait on suspend (`ane_dvfs_release`):** clearing `PS-REQ` with `no_ack = true` let `ane_runtime_suspend()` cut `ANE_SYS` power while PMP was still stepping ANE DVFS (`0x2000000000000002`), causing PMP to read `0xb0bed0ff` from `0x28590c000` and crash with an SError (`ESR=0xbe000000`). Fixed by passing `no_ack = false` in `ane_dvfs_release()` so Linux waits for PMP to drop `PS-ACK` to `0` before cutting `ANE_SYS` power.
3. **Swallowed back-to-back `PTD_UPDATE_OFF` edge:** even under `ps_req_mutex` (with `PS-REQ` intact and unclobbered), back-to-back writes across Die 0, Die 1, and AGX occasionally had their update notification swallowed by PMP (`PS-REQ` bit set, `PS-ACK` bit `0` for the full 50 ms). Fixed by re-writing `PTD_UPDATE_OFF` every 10 ms within the same 50 ms budget (`5 x 10 ms`), logging `dev_warn()` on true timeout, and resetting `ack_timeouts = 0` on a successful level-up.

Verified on Mac Studio M1 Ultra (`apple,j375d`, `autosuspend_ms=200`, `agx_vote_idle_ms=50`):

| Test (`[256, 2048] x [4096, 2048]^T`, `.anec`) | Before (`ps_req_lock`, `no_ack=true`, single write) | After (`ps_req_mutex`, `PS-ACK==0` on down, `5x10 ms` retry) |
| :--- | :--- | :--- |
| Isolated `accel0` vs `accel1` at `level-5` | `0.695 ms` vs `0.694 ms` (`1.910 ms` when latched at `level-0`) | **`0.687 ms` (`6.25 TFLOP/s`) vs `0.687 ms` (`6.26 TFLOP/s`)** |
| Solo `accel0` wake/sleep (30 cycles) | `0 / 30` anomalies | `0 / 30` anomalies |
| Simultaneous `accel0` + `accel1` wake/sleep | **Failed on cycle 1** (`60.67 ms`), permanently disabled by cycle 7 | **`0 / 50` anomalies**, both dies `level-5` every cycle |
| Simultaneous `accel0` + `accel1` + GPU (`agx_vote`) | PMP crashed (`FAR=0x28590c000`, `0xb0bed0ff`) without `PS-ACK==0` | **`0 / 50` anomalies**, `0` PMP crashes (`28/28` swallowed edges ACKed on retry 1), post-stress `membw` `687–706 GB/s` |
