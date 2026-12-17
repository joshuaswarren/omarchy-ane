# M6 ane_h18: kernel Oops in the multi-IO call path (kmalloc-8k freelist already corrupt)

Status: **unresolved, root cause not found.** This receipt records the evidence, what was
audited and ruled out, and the one test that can decide it. It is not a fix.

## What happened

An interleaved single-engine vs dual-engine Parakeet run on an M6 Mac mini (T8152, two ANE
engines) was started through the idle-guard queue. The first call after a clean retain took a
kernel Oops. The run aborted, nothing was left running, and ANE submissions on that boot were
stopped.

```
boot f77429ec, uptime 4700 s, kernel 7.3.0-m6-union+ (aarch64, 16K pages)
Unable to handle kernel NULL pointer dereference at virtual address 0000000000000069
pc : __kvmalloc_node_noprof+0x114/0x6a0
lr : ane_h18_res_call_kreq+0x124/0x3c4 [ane_h18]
    ane_h18_res_ioctl_multi+0x1dc/0x2c8 [ane_h18]
    ane_h18_res_ioctl+0x4c/0x84 [ane_h18]
x19 = 0x1770 (6000 B request, kmalloc-8k)   x22 = 66cb80007e7ad0d4
```

`x22` is not a kernel pointer. That is consistent with the allocator reading a corrupted
next-free pointer from a free kmalloc-8k object (not confirmed: the kernel's freelist
hardening setting was not checked), in which case the damage happened earlier and this
`kvmalloc` only tripped over it. The full trace is in `oops-4700s-boot-f77429ec.txt`.

## What was audited (origin/main 9765e6b4, `ane/h18/ane_h18_main.c`)

| Site | Result |
|---|---|
| `ane_h18_res_check_multi` | `in_count`/`out_count` in 1..`ANE_H18_RES_MAX_USER_IO` (8); unused slots must be zero. Bounded. |
| `ane_h18_res_resolve` | every `inputs[j].len` / `outputs[j].len` is rejected if larger than the matched program I/O size; duplicate surface ids rejected. Bounded. |
| `ane_h18_res_call_kreq` | `kvmalloc` sizes are the checked lengths; stack arrays sized `ANE_H18_RES_MAX_USER_IO`; frees on every exit. Bounded. |
| `ane_h18_res_call_exec` copies | `memcpy` lengths equal the checked lengths; page buffers are `ALIGN(size, 16K)`. Bounded. |
| PROCEDURE_CALL command build | `0x60 + nio*0x30` with `nio <= ANE_H18_PROG_MAX_IO` (16) is `0x360 <= ANE_H18_PROG_BLOCK` (0x400). Bounded. |
| `ane_h18_chan_get` / `ane_h18_prog_t2h` | slot count capped, ring must lie inside the table surface and be slot-aligned; `base` is `u64 *` so the record stride is right. Bounded. |
| `ane_h18_hs_buf_free` | rebuilds and unmaps the IOMMU window before freeing; on a short unmap it leaks the pages and pins the module instead of freeing. Ordered correctly. |

No CPU-side overrun was found on these paths. That does **not** show the module is clean: it
shows the writer is not in the code read above.

## Open hypothesis (not shown)

Something wrote into a freed kmalloc-8k object. The remaining candidates are a firmware DMA
write to an IOVA whose pages were already returned, and a writer outside the paths above
(including the out-of-tree `amdgpu` modules loaded on the same kernel). Earlier on the same
boot the driver logged `the event address ... is not in a buffer the firmware was given, slot
given back unread`, which means the firmware posted an event pointing outside the buffers the
driver had handed it. That is a correlation, not a cause.

## The test that decides it

Boot the same kernel with `slub_debug=FZP,kmalloc-8k` (red zones, poison, tracking) and repeat
one single-engine call sequence. SLUB then reports the corrupting object with the allocation
and free stacks and the first overwritten offset. A KASAN build of the same module gives the
exact writing instruction. Either result turns this into a failing-first fix. If the poisoned
run is clean over several hundred calls, the corruption came from outside this module.

Nothing in this change touches the driver or the host.
