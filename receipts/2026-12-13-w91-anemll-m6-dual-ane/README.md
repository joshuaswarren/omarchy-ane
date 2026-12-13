# anemll Dual-ANE on M6 — parakeet-program parallel dispatch receipt

Lane: w91. Date: 2026-12-13. Host: Mac mini M6 (T8152, H18, accel0 + accel1).
Boot `2a83914e`, kernel `7.3.0-11-1-ARCH` (UNMODIFIED stock boot — no
chainload, no loader patch), driver `ane_h18` built from omarchy-ane main
(`~/scratch/w7w-aneh18-main/h18-main/ane_h18.ko`), loaded with
`keep_alive=1 owned_fw=1 fw_path=h18_ane0_fw_kirkland_j8xx.payload.bin
fw_path1=h18_ane1_fw_kirkland_j8xx.payload.bin` (per-engine pinned
firmware, #670 semantics). Resident sessions on
`/sys/kernel/debug/ane/resident` + `ane1/resident`.

Harness: `wAY-m6/w8G-parakeet-m6-dual-ane.py` (parakeet whole program,
400-file LibriSpeech slice, 4 TDT workers). Worker fix this session: the
worker binary hardcoded `/sys/kernel/debug/ane/resident`, so the "ane1"
and dual legs either measured ane0 or died EBUSY; patched to honor argv
(`w8G-h18-parakeet-worker.c.w91bak` backup on the host) and rebuilt.

## Parallel dual-engine dispatch (delivered)

400 clips, matched commands, same boot:

| leg | engines | wall s | rtfx | ane p50 ms | per-chunk ms |
|---|---|---:|---:|---:|---:|
| before | ane0 | 42.05 | 76.63 | 104.6 | 103.3 |
| before | ane1 | 38.88 | 82.87 | 104.4 | 95.3 |
| after | ane0+ane1 (201/200 split) | 26.83 | 120.10 | 132.5 | 131.3 / 131.6 |

Dual is **1.45x over the faster single engine** (26.83 s vs 38.88 s;
rtfx 82.9 -> 120.1). Arithmetic on the contention: the ideal two-engine
wall is half the faster single leg, 19.44 s; the measured 26.83 s is
**38.0% above that ideal**, and per-chunk p50 rises ~26.8% under pair
load (104.5 -> 132.5 ms). That is a larger contention regime than the
2026-12-11 pool-ABBA finding (~12%) — different shape, not a match;
this test does not isolate the mechanism. `nan_chunks=0` everywhere,
both workers `WORKER_DONE ... free_rc=0`.

20-file spot check: single 1.41 s vs dual 0.99 s wall (1.43x).

Concurrent-with-GPU datapoint (added after the receipt run): with the
RX 7600 simultaneously running Qwen4-35B-A3B llama.cpp/Vulkan prefill
(pp512 120.95 ± 2.66 t/s, GPU busy 58-72%), the same dual ANE harness
ran FASTER (20.49 s / 20.62 s, rtfx 156.3-157.2, two consecutive
runs) — consistent with cpufreq boost lifting the CPU-side TDT stage
during GPU load; mechanism noted, not proven. Artifacts
`m6:~/scratch/w91-anemll-m6/concurrent{2,3,4}` + `/tmp/w91-q4-gpu-bench*.log`.

## Same-clip output digest (both engines, single vs dual)

The earlier scoped claim (ane0 first-call digest only) is superseded by
a direct measurement: the worker protocol returns a 64-bit output
digest per call, and a `CALLDIGEST <engine> <digest>` line now logs
every call. Six-clip A/B, same boot, same program, same corpus order —
one ane1-only run (clips processed 1..6 on ane1) against one dual run
(clips round-robined: odd -> ane0, even -> ane1):

| clip | ane1-only run | dual run |
|---|---|---|
| 1 | `8e2112abb5acb103` (ane1) | `8e2112abb5acb103` (ane0) |
| 2 | `caafcbb889c3af9a` (ane1) | `caafcbb889c3af9a` (ane1) |
| 3 | `a1a083141fe7c1d1` (ane1) | `a1a083141fe7c1d1` (ane0) |
| 4 | `1226ba3b0cdeb398` (ane1) | `1226ba3b0cdeb398` (ane1) |
| 5 | `6f071616cb01b19b` (ane1) | `6f071616cb01b19b` (ane0) |
| 6 | `cb28ec4c74bd8619` (ane1) | `cb28ec4c74bd8619` (ane1) |

Every clip's digest is identical across single-engine and dual-engine
modes and across both engines — including the odd clips where the dual
run's ane0 output must equal the single run's ane1 output for the same
file. `nan_chunks=0` everywhere; `transcript_digest` identical across
all legs.

Scope note (honest): the Parakeet text decode is currently EMPTY on
every leg — the retained program blob predates the 7.3.0 firmware
format, so decoded text is empty and text-level WER is 1.0 by
construction. The measured claim is therefore ANE-resident encode
throughput and output-digest parity at the ANE surface, NOT
end-to-end ASR accuracy. End-to-end text numbers land when the blob
is rebuilt for the 7.3.0 format (separate task, Main-tracked).

## Wavefront prefill (blocked, named)

The `callm` verb that `wavefront_calls` batches on is NOT in
omarchy-ane main (zero hits in `ane/h18/ane_h18_main.c` on
origin/main; no `w91/h18-callm` branch on the remote; no open PR).
On the main-built kmod every wavefront run reports `mode="serial"`
and single-vs-dual degenerates to the dispatch test above. Unblock:
merge the `75a4a40b` callm kernel work, rebuild the m6 kmod, re-run
`wavefront_calls` vs serial control. Recovery note: the `75a4a40b`
commit is unrecoverable from every reachable object DB this session
(origin remote, omarchy-ane-h18fix, jwm1 and M6 checkouts, and a
`git fsck --lost-found` scan of all 117 dangling commits) — the verb
needs a fresh implementation (design already written down in the
2026-12-12 w82 wavefront receipt: per-handle PROCEDURE_CALL submit
front-loaded, one finish drain; ≤16 handles per burst).

## Batch-K decode verify (LIVE — real outputs, bit-exact)

`ane_verify.py` + `test_ane_verify.py` are upstream (#755, 14 units).
The live M6 number landed this session after w82's three-patch
root-cause chain on the old fixture: (1) `hwx2anep` only retargets the
PE-scatter word when the HWX subtype is H18G(11), and `build.py`
compiles `--target H18` (subtype 10), so the gate never fires — the
same defect poisons every w7r shexp tile (batch-patched on the M6,
durable fixer `m6:~/scratch/w82-reemit/fix_pack.py`); (2) old-gen sec4
BAR binds (1,2),(4,5),(5,4) instead of the current (6,io),(7,io),(8,sec2);
(3) the stream's 0x80049240 NE record at 0x208 needs the +1 retarget to
0x80049241 for word11=7 multi-task 64-row matvec — without it the call
"returns success but the engine writes nothing" (observed: first fixed
pack ran the full sweep with all-zero outputs; the intermediate
0x80021242 guess produced the same silence). The final pack
(`l00-gate0-h18g-fixed3.anep`, studio mil-hwxc 19697fc4 + all three
patches, sha e3c56329…, deployed under that NEW name — the stale
`l00-gate0-h18g.anep` symlink and the Dec-11 `l00-gate0.anep` are
untouched) writes real data: 16384/16384 output fp16 lanes nonzero,
and batch rows equal serial rows element-for-element (`numpy
array_equal` true per row; identical input rows give the identical
digest 0xe351d480e07eb69a).

| K | serial (K calls) | batch (1 call) | per-token batch | speedup |
|---:|---:|---:|---:|---:|
| 4 | 2541.1 us | 353.6 us | 88.4 us | **7.19x** |
| 6 | 3704.1 us | 351.1 us | 58.5 us | **10.55x** |
| 8 | 5018.1 us | 362.1 us | 45.3 us | **13.86x** |

Single-call cost is ~flat (~350-370 us regardless of K) — the ~300 us
PROCEDURE_CALL firmware-ack floor amortized exactly as the wavefront
analysis predicted, and real stores barely move it. `accept_prefix`
exercised every rep; no oops or fault during any fixed3 call (the
`-bigio` expansion pack stayed undeployed insurance). Bench:
`m6:~/scratch/w82-wave/w82_verify_bench.py` (NAME `l00-gate0-h18g-fixed3`,
backups `.w91b2`–`.w91b4`).

## Boot hygiene found on the way

`ane-keepwarm.service` retained `l00-*.anep` at 0x30000000 at every
boot; on the main kmod that collides with the owned_fw ladder aliases,
the LOAD_PROGRAM gets no answer, and the retain path sets
`live_broken` + pins the module — both engines quarantined until
reboot. Both `ane-keepwarm.service` and `w82-ane-bench.service` are
masked on the M6 (unit backups `.w91bak`); re-enable only after the
keepwarm layout is rebased on main's IOVA map. Also fixed this
session: `h18_parakeet_worker` argv bug above (receipts earlier than
this one labeled the ane1 leg while the worker rode ane0).

## Reproduce

```
ssh root@<m6>   # or sudo
insmod ~/scratch/w7w-aneh18-main/h18-main/ane_h18.ko optin=t8152 stage=boot \
  keep_alive=1 owned_fw=1 fw_path=h18_ane0_fw_kirkland_j8xx.payload.bin \
  fw_path1=h18_ane1_fw_kirkland_j8xx.payload.bin map_fw=1 confirm_power=1 \
  confirm_boot=1 psd_state=0 psd_slots=2 boot_wait_ms=300 alias_mbox=1 \
  read_dart=1 read_scratch=1 handshake=1 hs_wait_ms=5000 hs_cfg_size=0x380000 \
  hs_chan=1 hs_cmds=1 hs_start=1 rtkit_hello=1 rtkit_start=1 rtkit_stop=1
P=/usr/lib/omarchy-mlx/venv/bin/python
S=~/scratch/wAY-m6/w8G-parakeet-m6-dual-ane.py
C=~/scratch/w8G-ane/parakeet-testset/corpus
$P $S --ane-only --engines ane0   --corpus $C --out .../b-ane0 --max-files 400
$P $S --ane-only --engines ane1   --corpus $C --out .../b-ane1 --max-files 400
$P $S --ane-only --engines ane0,ane1 --corpus $C --out .../a-dual --max-files 400
```

Artifacts on the M6: `~/scratch/w91-anemll-m6/{b-ane0,b-ane1,a-dual,p-ane0,p-dual}`
(per-file.jsonl + summary.json each), patched sources with `.w91bak`
backups, keepwarm journal evidence in `journalctl -b`.
