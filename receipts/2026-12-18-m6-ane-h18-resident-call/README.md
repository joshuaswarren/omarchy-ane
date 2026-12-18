# M6 ane_h18 resident call: libane drives both engines through ane-run / ane-session, dual-ANE 1.95x

On the M6 Mac mini (T8152, two ANE engines), kernel 7.3.0-m6-union+, boot 5e39515a, `ane_h18.ko` sha256 prefix
`95c5f3bd` (no callm verb), governor `performance`. Stacks on the ABI-0 enumeration fix (receipt
`2026-12-18-m6-ane-h18-abi0-handshake`, PR #863).

**Result.** `ane-run --anec <pack.anep> --dev N` and `ane-session --dev N` (LOADIDX/CALL) now execute resident packs
end-to-end on `accel0` AND `accel1` where every path previously stopped at the resident-ABI refusal. Outputs are
bit-identical across engines (sha256 `4a01d362…b0e94d23` through ane-run, `ee832c13…` through ane-session), and two
concurrent tool processes — one per engine — measure **1.95x** (ane-run) and **1.96x** (ane-session) single-engine
throughput. `ls-worker-ane` drives `ane-session` over the same LOADIDX/CALL protocol, so the whole tool chain reaches
both engines.

## What changed

- `libane/ane_h18res.[ch]` (new): the ABI-0 backend. Parses the ANEP pack header + io table, derives the retain
  layout (kern slot from sec2 size, `text_const = sec3 <= 0x140 ? 0x140 : align_up(sec3, 0x80)` — the kernel appends
  the 0x4000 const window inside the text surface, proven live by ioctl bisect and matching all 64 staged q4sx
  specs), retains by firmware name when the staged `/lib/firmware` file is byte-identical (unprivileged,
  DRM_RENDER_ALLOW) else `RETAIN_MEM` with embedded surfaces un-embedded (CAP_SYS_ADMIN), and maps the index path
  onto staged send + `CALL_MULTI_IO` + staged read. Kernel contract honored: embedded-input programs refuse every
  call upstream (a send to an embedded surface EINVALs and wedges the domain, so `__ane_send` refuses embedded srcs
  early).
- `libane/ane.c`: `nn->h18` dispatch through `__ane_send`/`__ane_read`/`ane_exec`/`__ane_src_size`/`__ane_dst_size`/
  `__ane_free`; `ane_init_common` takes the `abi_major == 0` branch into `ane_h18res_open`; `ane_model_init` refuses
  ANEP magic explicitly (the anec parser used to segfault on it — the refusal keeps that path clean on every other
  ABI).
- `libane/ane.c` `device_open`: accel nodes are globally exclusive — a second `open()` on a held node returns EBUSY,
  which used to drop the node out of the dev_id count so no second session could ever find dev 1. The scan now
  counts a held node when `/sys/class/accel/accelN/device/uevent` binds it to an `ane`/`ane_*` driver.
- `tools/ane-run.c`: ANEP containers pass the input-magic check to `__ane_init` — valid on h18 nodes, cleanly refused
  by libane on every other ABI. The .anec/.hwx mismatch reject is unchanged.
- `tools/test_ane_h18res.c` (new): `#include`s `ane.c` + `ane_h18res.c` over fake ioctls — retain-by-name,
  RETAIN_MEM un-embed, staged send/read, CALL_MULTI_IO dispatch, embedded refusal. Failing-first verified (aborts on
  `nn != NULL` against the pre-change refusal). `test_ane_devname` and `test_input_magic` still green.

## On-hardware proof, same machine and boot

`anerun-dual.txt`: `ane-run --anec /lib/firmware/q4sx-l00-down-n0-k0.anep --dev 0|1 --in 0=<16384B> --repeat 8
--time` — median exec 0.266 ms both engines, output sha256 `4a01d362a4b4eaacc54467e48219ee8d47787dc97b03b68b815281
07b0e94d23` identical dev0/dev1.

`anerun-throughput.txt`: serial 2000 calls 571 ms (dev0) / 572 ms (dev1); two concurrent `ane-run` processes, 2000
calls each on dev0+dev1: 587 ms combined → **1.95x**.

`session-dual.txt`: two concurrent `ane-session` processes (LOADIDX + 50 CALLs each) — 100 calls in 14 ms vs 50 in
14 ms serial → **1.963x**, per-engine digests `ee832c13a123964f` identical.

`env.txt`: kernel release, accel node list, bound drivers (`DRIVER=ane_h18` on both).

During the concurrent runs each process held its accel node exclusively while the other enumerated — the
EBUSY-count fix is what let the second session find dev 1 at all.

## Notes

- Module has no callm verb; CALL_ONE/CALL_MULTI_IO serialize inside one process anyway. The scaling here is
  engine-level concurrency across two sessions, matching the 1.89–2.06x wavefront receipts on the same build.
- `RETAIN` (firmware name) needs the pack staged at a byte-identical `/lib/firmware` path — true for the q4sx
  fleet. Non-staged packs fall back to `RETAIN_MEM`, which needs CAP_SYS_ADMIN.
- exec ~0.25–0.30 ms/call is the resident-domain dispatch cost on this build; digests are the correctness gate.
