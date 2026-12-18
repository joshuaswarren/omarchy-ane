# jwm1 (M1 T8103) ANE: chained zero-copy edge vs staged, counterbalanced ABBA

**Date:** 2026-12-17
**Lane:** wG1
**Host:** jwm1-linux, 13-inch M1 (`apple,t8103`), kernel `7.3.0-6-1-ARCH`,
stock in-tree `ane` platform driver, `/dev/accel/accel0`
**Fixture:** `fixtures/h13-anec/matvec/program-0.anec`, edge 32768 B

## What was measured

`tools/ane-chain` self-chain: the zero-copy arm borrows the previous hop's
`dst[0]` as the next hop's `src[0]`; the staged arm does the classic
read-out / send-back host copy per hop. Both arms run the same seeded aux
inputs and must agree on every per-hop digest.

The tool always ran **staged first**, so the first arm paid the warm-up cost
and the reported delta was biased *against* the zero-copy arm. This change
adds `ANE_CHAIN_ORDER=zs` (zero-copy first) so a caller can counterbalance
the order across runs. Default behaviour is unchanged.

## Matched, counterbalanced ABBA (64 hops, 8 runs: sz zs zs sz sz zs zs sz)

```
sz: delta 0.002 ms/hop (3.5%)   parity 64/64
zs: delta 0.007 ms/hop (12.5%)  parity 64/64
zs: delta 0.005 ms/hop (8.4%)   parity 64/64
sz: delta 0.007 ms/hop (13.6%)  parity 64/64
sz: delta 0.002 ms/hop (4.9%)   parity 64/64
zs: delta 0.007 ms/hop (14.7%)  parity 64/64
zs: delta 0.002 ms/hop (4.4%)   parity 64/64
sz: delta 0.002 ms/hop (3.6%)   parity 64/64
```

All 8 deltas favour the zero-copy arm; median **6.65%** (mean 8.2%), digest
parity 64/64 in every run. The four `zs` runs average 10.0% against 6.4% for
the four `sz` runs - the order bias is real and the fixed staged-first order
understates the win.

Longer run, 256 hops, both orders:

```
order staged-first: staged 0.051 ms/hop (edge 0.010 + rest 0.040)
                    zero-copy 0.048 (edge 0.008 + rest 0.039)  delta 6.3%  parity 256/256
order zc-first:     staged 0.043 ms/hop (edge 0.007 + rest 0.036)
                    zero-copy 0.042 (edge 0.006 + rest 0.036)  delta 2.2%  parity 256/256
```

## What limits this box

The host edge is **not** the bottleneck: `rest` (ANE exec + submit round trip)
is 0.035-0.047 ms/hop against a 0.006-0.011 ms edge. Removing the copy
entirely therefore buys single-digit percent, not multiples.

Two userspace levers are closed on this ABI:

- **dma-buf surfaces:** `ane-pingpong --mode dmabuf` fails with
  `export out channel failed: Inappropriate ioctl for device` (ENOTTY) - the
  stock driver exposes no PRIME export for ANE channels.
- **submit batching:** `ane_exec_batch(nn, batch > 1)` returns `-ENOSYS` on
  ABI-1, and `ane_exec_loop()` is a host-side loop of submits with a state
  swap, not a device-side loop - so the per-hop ioctl cannot be amortised
  from userspace here.

## Reproduce

```
make -C libane && make -C tools ane-chain
for o in sz zs zs sz sz zs zs sz; do
  ANE_CHAIN_ORDER=$o ./tools/ane-chain fixtures/h13-anec/matvec/program-0.anec 64
done
```

`ANE_CHAIN_ORDER` unset (or any value other than `zs`) keeps the historical
staged-first order.
