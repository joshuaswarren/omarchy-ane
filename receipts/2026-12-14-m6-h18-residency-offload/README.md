# G709 (m6): H18 residency budget + host-offload boundary

Row: G709. Mirrors `G507`/`G513` on M5. Host: m6 (T8152, dual H18),
kernel `7.3.0-m6-union+`, boot `c2ed7c3e-2957-4c7b-8cb1-efc7be05b299`
(booted 2026-12-13 19:52 CST). Measured after `G614`'s finish event.

## Boot caveat: engine 1 is dead this boot

`481600000.ane` is driver-bound (`/sys/bus/platform/drivers/ane_h18/`)
but silent: zero dmesg lines since boot, `/dev/accel/accel1` and
`/sys/kernel/debug/ane1/resident` both open with `ESHUTDOWN` (108), and
driver unbind/bind is refused (EPERM). All fresh numbers below are
**engine 0 only**; the fleet resident budget this boot is half of the
measured ceiling. Prior dual-engine figures (2026-12-11/12 receipts,
same kernel tree) are cited for the dual-engine column.

## Residency budget

| bound | value | evidence |
|---|---|---|
| max resident programs / engine | **144** (145th retain -> `-EIO`) | fresh this boot: `ane_resident_sweep.py`, 150-pack spec, 144 retained + 144 calls ok, `q4sx-l03-down-n0-k0` refused; matches `receipts/2026-12-11-m6-h18-res160-ceiling` (144/eng, EIO at 145) |
| host-side count cap | 160 (`ANE_H18_RES_HARD_MAX`, above firmware bound) | `ane/h18/ane_h18_progtab.h` |
| max resident program size, proven | >= 428 MiB (`ane_h18_prog-parakeet-whole.bin`, 448,727,408 B — retains on this boot, `handle=...195 slot=0`; executed 20/20 calls 2026-12-11) | this boot's dmesg + `receipts/2026-12-11-m6-h18-ane-qual` |
| host-side size caps | 640 MiB/program (`PROG_MAX_BYTES`), 160 MiB/buffer (`PROG_MAX_BUF`), 4 GiB host iospace | `ane/h18/ane_h18_main.c` |
| retain / free cycle | ~6 ms retain, ~25 ms free per program | `receipts/2026-12-11-m6-h18-res160-ceiling` |

## Per-layer timings (fused 4-call shexp layer, real weight layout)

| mode | ms/layer | tok/s @ 41 layers | evidence |
|---|---|---|---|
| resident, dual-ANE, S=8 | 1.772 | 92.5 | `receipts/2026-12-11-m6-h18-fused-multilayer` |
| resident, dual-ANE, S=1 | 1.187 | 34.5 | same |
| resident, **single eng0, S=8 (this boot)** | **2.049** | **95.2** | fresh: `ane_shexp_layer.py --spec multi-f8/l00/spec-q4fw8.json --engines 0 --rounds 8` (p50 2.049, min 1.863) |
| streamed (free+retain per call) | ~110 | ~0.4 | `receipts/2026-12-11-m6-h18-res160-ceiling` (4517.8 ms vs 111.27 ms per 41-layer pass) |
| host baseline | — | 12.72 | SME2 reference cited by the 12-11 receipts |

Streamed residency is not competitive (~31 ms program churn vs ~0.5-2 ms
resident call); residency is the only useful mode.

## Host-offload boundary

Per layer, the m6 h18 envelope admits plain matmuls only. Placement:

| op | where | why |
|---|---|---|
| gate+up fused `[S,1024]x[1024,2048]` | ANE, 2 calls (gu K-tiles) | matmul envelope |
| down `[S,512]x[1024,512]` halves | ANE, 2 calls (disjoint N-tiles) | matmul envelope |
| gu K-tile partial-sum | host | `acc += np.frombuffer(...)` in `tools/ane_shexp_layer.py` |
| `SiLU(gate) * up` | host (fp32 -> fp16) | `silu(g)*u` in the layer tool |
| embed / norms / attention / RoPE / KV / lm_head | host | no envelope support |

Boundary triggers (when an op falls off the ANE):
- **count**: >144 resident programs/engine -> stream or host
- **size**: >640 MiB program or >160 MiB buffer -> driver `-EINVAL` at
  parse, host only (nothing this large is runnable)
- **engine loss**: engine down -> its share is host only (observed this
  boot: eng1 ESHUTDOWN)
- **embedded inputs**: resident call refused by design
  (`ane_h18_res_resolve -EINVAL`, issue #731 rule)

## Reproduce

```
# count bound (144 -> EIO at 145), eng0:
sudo -n tools/ane_resident_sweep.py --engine /sys/kernel/debug/ane/resident \
  --spec ~/scratch/w91-res-sweep/spec-g709-150.json --calls 1
# fused layer timing, eng0:
sudo -n tools/ane_shexp_layer.py \
  --spec ~/scratch/w91-s-batch/multi-f8/l00/spec-q4fw8.json \
  --engines 0 --rounds 8
```
