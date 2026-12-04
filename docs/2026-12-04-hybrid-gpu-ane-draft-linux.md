# Hybrid GPU + ANE speculative drafting on Apple Silicon Linux, 2026-12-04

Status: measured and merged. This report records the three ANE results of
the week with their pull requests and receipts, and states the honest
boundary of each. Nothing here is projected; every number was measured on
hardware running Linux.

## 1. M5 Max: live Linux ANE matvec, exact outputs

The entry gate for every ANE result in this project is exactness: compile a
program, run it on the device under Linux, and compare every output element
against a reference computed off-device.

- Fused add-matvec probe on the M5 Max: 128/128 output elements exact
  (zero differing bits). Receipt: the 2026-11-13 cam1b session ledger
  entry (NOW.md line 25), restated in the workspace m5-features table.
- Real-layer probe: the layer-0 k_proj of Qwen3-4B-Instruct-2507-4bit
  (2560 -> 1024, fp16 weights), compiled by the Apple compiler for H17
  on macOS and executed on the device under Linux. Max absolute error 1.08e-3 against an fp32 CPU reference
  whose own maximum was 2.13; relative L2 4.2e-4; cosine 0.9999998; zero
  NaN; top-16 index overlap 16/16.

The near-tie survival matters for generation: sampled tokens are decided by
small margins, and the top-16 agreement shows those margins survive the ANE
path intact.

## 2. M6: dual-ANE enumeration under Linux

The M6 exposes two ANE devices. On a running Omarchy system both enumerate
together under the one ANE driver stack: `/dev/accel/accel0` and
`/dev/accel/accel1`.

Verified: driver bringup and simultaneous enumeration of both devices.
Not yet measured: full dual-ANE parallel saturation benchmarks (both
devices loaded to their ceilings concurrently). That is the next
measurement and the follow-up report; a saturation benchmark on an
unverified bringup would prove nothing.

## 3. Hybrid GPU + ANE speculative drafting (Qwen4-35B-A3B)

Speculative decoding drafts tokens with a small head and verifies them with
the large trunk. The new pipeline runs the draft head on the ANE, so the
GPU stays on generation work the whole time.

Merged pieces:

| Piece | PR | Function |
| --- | --- | --- |
| Shared-expert MLP overlap | omarchy-ane#635 (`b274410f6`) | shared expert computes while routed experts run |
| 116-program ANE MTP draft head | omarchy-ane#636 (`b175bd334dbd`), omarchy-ane#639 (`9334cc6d7e08`) | full MTP draft head compiled and resident on the ANE |
| Owner-voluntary program release | omarchy-ane#638 (`3417b5f9d7d8`) | `DRM_ANE_PROG_RELEASE` returns firmware table slots on program exit |
| ANE weight compiler fix | mil-hwx-compiler#75 (`9a0ab7cc6`) | absolute blob offsets in compiled weights |

Measured draft pass (Qwen4-35B-A3B draft head, base M1):

- ANE device compute: 4.49 ms per pass, about 3x faster than the
  13.47 ms of GPU compute for the same work.
- Wall time including the Python around the device: 14.905 ms per pass
  (committed persistent_mtp_results.json).
- Same draft work on the same box's GPU: 13.47 ms per pass.

On raw wall the two are near parity. The pipeline still wins because the GPU
spends its 13.47 ms on trunk generation instead of drafting.

The release call is what makes the head size fit. The ANE firmware carries
a finite program table; before `DRM_ANE_PROG_RELEASE`, an exited program
held its slot until its file descriptor closed (fd_close under the
unload-on-close path), stranding slots for as long as the owning process
stayed alive. With the release call the owner process returns each slot
the moment its program finishes, so a 116-program head coexists with a
desktop session.

## Ledger

Every number above has a receipt in the merged PRs named in the table, and
the exactness probes carry their own reference bounds in this document.
The follow-up items are the M6 dual-ANE saturation benchmarks and the
extended multi-depth (nd=2/3/4) acceptance-rate tables for the hybrid
pipeline.
