# ane-chain: chained-exec edge A/B — staged copy vs exec_map borrows

Date: 2026-12-09. Bench hosts: m1-host (M1, kernel 7.3.0-6-1-ARCH,
gcc, aarch64) and m1max-host (M1 Max, kernel
7.3.0-2-20261110.1-lab-ARCH). Workload: `k01.anec` — a real 24 MB
prefix tile (2 srcs × 24,576,000 B + 1 dst × 24 MB) — plus a 128 KiB
1-src/1-dst fixture for the small-size edge.

## What

`tools/ane-chain` measures the cross-program zero-copy edge that
`ane-session`'s LINK mode wires for sessions: the producer's dst BO
borrowed as the consumer's src BO via `ane_exec_map`, versus the
staged `ane_read` → `ane_send` host round-trip between tiles.

- `self` mode: one program, the dst BO borrowed as the next submit's
  src[0], double-buffered via spare BOs (`BO_INIT` + `mmap(offset)`).
- `pair` mode: two programs, producer dst BO borrowed as consumer src
  via `ane_io_handle`.
- Both arms digest every dst; parity is counted per hop.

## Numbers — m1-host, 100 hops, seed 1

Self-chain on the 24 MB tile:

| arm | ms/hop | parity |
| --- | --- | --- |
| staged round-trip | 20.269 | — |
| exec_map borrow | 17.917 | 100/100 |

Borrow edge: **11.6% faster** at 24 MB.

Cross-program pair on the 128 KiB fixture: the borrow arm is ~22%
**slower** (10/10 parity) — per-submit borrow ioctl overhead exceeds
the memcpy at small sizes. The edge pays only once the staged copy is
large enough to amortize the borrow; both arms print per-hop timing
so the crossover is visible per workload.

## Companion numbers — ane-stream on the same tile (200 requests, seed 1)

m1-host:

```
classic:   16.876 ms/request (send 1.806 + exec 9.920 + read 5.150)
zero-copy: 14.390 ms/request (exec 10.044 + digest 4.346)
pipeline:  14.806 ms/request wall (exec 10.488 + read 4.276, fill overlapped)
fill:      6.347 classic / 6.557 zc / 6.783 pipeline ms/request (excluded)
parity:    200/200 both arms
```

m1max-host (same binary, same tile, same seed):

```
classic:   38.935 ms/request (send 1.934 + exec 32.153 + read 4.847)
zero-copy: 36.141 ms/request (exec 32.153 + digest 3.987)
pipeline:  36.192 ms/request wall (exec 32.152 + read 3.997, fill overlapped)
fill:      5.967 classic / 6.036 zc / 6.098 pipeline ms/request (excluded)
parity:    200/200 both arms
```

The M1 Max's ANE executes the identical tile ~3.2× slower than the
M1's (32.2 vs 9.9 ms exec), so the zero-copy win shrinks to 7.2%
there — host copy work is proportionally smaller when exec dominates.
Both hosts' timed-span deltas exclude the `fill:` line; end-to-end
totals (span + fill) are ~10% on m1-host and ~12% on m1max-host.

## Commands

```
tools/ane-stream <prog.anec> <requests> <seed>
tools/ane-chain  self <prog.anec> <hops> <seed>
tools/ane-chain  <producer.anec> <consumer.anec> <hops> <seed>
```

Every arm checks the exec rc per hop with the failing hop index in
the error, applies the stuck-surface digest guard, and reports parity
as `N/N digests equal`.
