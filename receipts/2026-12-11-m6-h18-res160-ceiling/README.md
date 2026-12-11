# t8152 H18 resident ceiling and union-kernel module ABI receipt

Date: 2026-12-11. Host: m6 (T8152, H18, `419600000.ane` +
`481600000.ane`), kernel `7.3.0-m6-union+`, driver source
`ane/h18` at PR head, module loaded with `optin=t8152` and
`max_resident=160`.

## Firmware resident ceiling

A disjoint fixed-IOVA retain sweep over the fused shared-expert packs
retained 144 programs on each engine and refused retain 145 with a
deterministic `EIO`. Every retained program executed after the sweep;
dmesg stayed clean. The earlier 16- and 116-program bounds were
layout bounds (same-IOVA-window collisions), not the firmware table.

`ANE_H18_RES_HARD_MAX` is 160: above the measured firmware bound, with
headroom for another H18 firmware revision. The default remains 16.

## Full 41-layer shared-expert result

The fused gate+up 4-call topology uses four programs per layer and
splits them two-per-engine. All 41 layers therefore need 164 slots
total, 82 per engine, and fit fully resident:

| rows/call | resident | streaming | p50 pass | tok/s |
|---:|---:|---:|---:|---:|
| S=1 | 41 | 0 | 49.98 ms | 20.01 |
| S=8 | 41 | 0 | 71.89 ms | 111.27 |
| S=1 | 36 | 5 | 4517.8 ms | 0.22 |
| S=8 | 36 | 5 | 4585.4 ms | 1.74 |

The streaming rows measure explicit `free` + `retain` churn for five
layers inside each pass, not a firmware requirement: at the measured
144-program/engine ceiling the full model already fits with 62 spare
slots per engine. Free+retain costs about 0.9 s per streamed layer, so
keeping all 41 layers resident is the only useful operating point.

## Union-kernel module ABI receipt

The packaged union kernel uses the hardened kmalloc calling
convention. A module built against a generic `.config` emits the
four-argument `__kvmalloc_node_noprof(size, align, flags, node)` call;
the union kernel exports the six-argument form
`(size, kmem_buckets *, kmalloc_token, align, flags, node)`. Passing
`x1=1` as the buckets pointer faults at `kvmalloc` with FAR `0x59`.

Module ABI match needs the kernel output `.config` below, then
`make O=<kout> syncconfig`, then a clean module rebuild with
`ARCH=arm64 CROSS_COMPILE=aarch64-linux-gnu-`:

```text
CONFIG_NR_CPUS=4096
CONFIG_DEBUG_INFO_BTF_MODULES=y
CONFIG_SLAB_BUCKETS=y
CONFIG_KMALLOC_PARTITION_CACHES=y
CONFIG_KMALLOC_PARTITION_RANDOM=y
# CONFIG_MEM_ALLOC_PROFILING is not set
# CONFIG_STACKPROTECTOR is not set
```

`MEM_ALLOC_PROFILING` must remain off: `mem_alloc_profiling_key` is not
exported by the union kernel. With the flags above, the emitted
`__kvmalloc_node_noprof` call site is byte-identical to the packaged
module: `x1=0`, `x2=adr _CODE_LOCATION_`, `x3=1`, `w4=flags`,
`w5=node`. Verified module sha256:

```text
95c5f3bd9b546cb6616268ec6c8ad73f44251a68c1be7283ffbd14fcf54c9d2b
```

The boot loader comparison must pin the complete 64-character sha256.
A `CAP64_SHA` prefix silently mismatches the copied module, leaves the
packaged `.ko` in place, and the boot comes up at the old resident cap
with no loader error beyond the mismatch log.

## Three-call topology probe

A true three-program layer needs either a dual-input
`y = x0@W0^T + x1@W1^T` gate+up program or a two-output down program.
The H18 parity compiler does not emit either as one resident program:

- `slice_by_size` input splitting is outside the H18 parity envelope.
- `K=2048` zero-padded matmuls are outside the envelope (`K <= 1024`).
- Two-input `x0`/`x1` MIL compiles, but lowers to a three-program
  dispatch (`matmul`, `matmul`, `add`), not one HWX program.

The current four-call topology is therefore still the smallest proven
shape. Its 164 resident programs fit because the driver splits the
programs two-per-engine (82/engine), well under 144.

## Reproduce

```sh
sudo python3 ~/scratch/w91-s-batch/ceiling.py
sudo python3 ~/scratch/w91-s-batch/shexp_fused.py \
  '~/scratch/w91-s-batch/multi-f1/l*/spec-q4fw1.json' --rounds 10
sudo python3 ~/scratch/w91-s-batch/shexp_fused.py \
  '~/scratch/w91-s-batch/multi-f8/l*/spec-q4fw8.json' --rounds 10
sudo python3 ~/scratch/w91-s-batch/shexp_stream.py \
  '~/scratch/w91-s-batch/multi-f1/l*/spec-q4fw1.json' \
  --rounds 10 --resident 36
```
