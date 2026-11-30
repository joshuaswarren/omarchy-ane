# R100 — ANE memory budget probe receipt (2026-11-30)

The row: the max model size that fits the ANE workspace per Mac. The probe
tool: `tools/ane-bo-probe` (BO_INIT/BO_FREE only — no firmware command is
sent, safe next to a live workload; every allocation is freed and the
pool counter returns to zero, `net-delta=0` on every run below), plus
`tools/ane_memory_budget.py` for the device-tree and driver facts.

## Measured (the ladder run on the host)

| Host | Model | SoC | Largest allocatable ANE BO | Bound |
|---|---|---|---:|---|
| the 16-inch M1 Max lane host | MacBook Pro 16-inch M1 Max 2021 | t6000 (H13) | **4095 MiB** | the dma32 IOVA class ceiling: 4095 ok, 4096 fails ENOSPC |
| the 13-inch M1 lane host | MacBook Pro 13-inch M1 2020 (16 GB) | t6000 (H13) | **3500 MiB** | free DRAM at probe time (3600 fails; 15 GB total, ~11 available) |

Every failed step reports "No space left on device" and every run ends
`net-delta=0` — the probes leak nothing.

## Blocked this pass (recorded, not measured)

- **The two M2 lane hosts (14-inch M2 Max, t6021, and its sibling)**: their
  guard accepts literal read probes only; a BO ladder needs Main's matching
  `m2.go`. Expected bound: the same dma32 ceiling with more free DRAM.
- **The M6 (t8152, H18)**: `ane_h18` binds no device on the current boot
  (the 2026-11-30 verified state in docs/backlog-ranked.md) — no ANE device
  to probe.
- **The M5 Max**: `m5max.local` does not resolve; the host is off the
  network.

## Reading the numbers

The ANE driver (ane 0.5.13) allocates model buffers as normal pages mapped
through the ANE DARTs into the dma32 IOVA class, so the workspace ceiling is
the 4 GiB dma32 address space, not a firmware carve: the device trees of both
machines declare no `memory-region` reservation for the ANE (0 carves probed)
and the probe tops out at 4095 MiB — one page under the 4 GiB class — on the
M1 Max. A model whose largest ANE buffer fits 4095 MiB fits the workspace on
any H13 Mac with the RAM free; the H14/H18 generations are expected to match
or exceed the same dma32 bound, to be measured when their hosts unblock.
