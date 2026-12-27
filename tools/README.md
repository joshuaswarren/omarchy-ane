# tools

Host-side helpers: `ane-run`, `ane-session` and `ane-selfcheck`, with their tests, run by `make check`.

The check builds an AddressSanitizer binary; on hosts with `vm.mmap_rnd_bits` above 28 (every Proxmox node in this fleet sets 32) ASan crashes at startup with exit 139 before any test runs - intermittent, so one green run proves little. The check runs the ASan binary under `setarch -R` (no ASLR, no root needed, also in a container), so it does not flake there. Other ASan binaries you build by hand need the same prefix, or lower the sysctl to 28.

## Core ML shard placement: `ane_int4_shard_audit.py`

Run this gate **before** benchmarking or deploying convolution-based Core ML
shards. [ane-book's INT4 shard investigation](https://github.com/videlalvaro/ane-book/blob/5daca989f8272e6c37860c69bdb4e61b74bd7768/research/INT4_SHARD_ANE_BUG.md)
found that, on a two-layer Qwen shard, linear blockwise INT4 put all eight
convs on CPU while INT8 per-tensor put all eight on ANE. Both compiled. That
finding does not apply to every INT4 layout or to palettization.

```sh
# On the deployment Apple-silicon Mac (macOS 14.4+, coremltools 9):
python3 tools/ane_int4_shard_audit.py shard-01.mlpackage shard-02.mlmodelc
# Optional source-only MIL triage; can also run without the macOS compute-plan API:
python3 tools/ane_int4_shard_audit.py --static-only shard-01.mlpackage
```

For a `.mlpackage`, the tool names conv weight edges fed by linear
`constexpr_blockwise_shift_scale` with INT4/UINT4 data, then checks a plan
from a temporary compile. It can check an existing `.mlmodelc` directly;
its plan does not expose the source MIL tensor dtypes. The gate uses
`CPU_AND_NE` and requires **every conv's preferred device** to be ANE, not
merely that ANE appears in the supported-device list. It returns 1 for a
non-ANE placement, or 2 for missing placement evidence or an unreadable
plan. Use the same OS, hardware, artifact and compute units for the actual
run. This is Core ML's anticipated placement, not an execution trace or
a check of non-conv operators.

`--static-only` returns 1 for a detected risk and 0 for no match; it never
certifies ANE placement. If a linear INT4 shard prefers CPU, export INT8
per-tensor and re-audit. Treat alternatives such as 4-bit palettization
as separate candidates: also check placement and numerical quality.

## Fused Q/K/V projection packs

`ane_qkv_projection.py` lowers a bias-free grouped/multi-head projection to
FP16 MIL and BLOBFILE weights. The fused arm packs logical Q, K and V output
columns consecutively, then pads the final tile. The matched control uses
the same row/K/N grid but aligns each Q/K/V projection separately. Every
N tile is a multiple of 32 FP16 channels (64 bytes); K and token tails are
zero-filled before the call. Shared input columns and K-slice accumulation
order are identical between arms. The consumer sees logical
`[tokens, heads, head_dim]` views without copying or reading padding at
role seams.

```sh
python3 tools/ane_qkv_projection.py build --weights qkv.npz \
  --query-heads Q --kv-heads KV --head-dim D --out qkv-packs \
  --compiler /path/to/mil-hwxc
python3 tools/ane_qkv_projection.py model qkv-packs/qkv.json \
  --tokens 4096 --io-bytes-per-s IO_RATE --gemm-flops-per-s GEMM_RATE --call-s CALL_COST
```

Supply `q`, `k`, `v` arrays in `[out_channels,input_channels]` order (and
`--value-dim` if V uses a different width). Omitting `--compiler` exports
MIL sources for the specified backend grid; it does not certify H16/H17/H18
execution. Native `--compiler` deliberately uses only the existing
[device-verified H18G dense multi-row cell](https://github.com/joshuaswarren/mil-hwx-compiler/blob/8fe39edc62f3793bee55d56e6afc5c1c5dff72ed/receipts/2026-12-21-w82-h18g-fused-matvec/README.md)
(m64/k1024/n512). `run qkv-packs/qkv.json --input x.npy --output qkv-out.npz
--device /dev/accel/accel0 --arm fused` retains one bank at a time and runs
the native packs with dynamic inputs. Follow the existing ANE lock and
device ownership rules when taking a measurement. Neither tool rewrites
the mandatory per-element 64-byte stride of legacy retargeted H18 packs.

The model compares padded multiply-adds, call count, and dense call-interface
I/O bytes under the same supplied effective rates. These are not DRAM
counters. This projection-only model excludes compilation, retain/free,
weight fetch, attention, and host accumulation; the runner reports call
wall time separately from engine time. When Q/K/V already fill whole tiles
there is no padding or call reduction, and the model reports no gain.
Use both arms with identical weights/activations for a device comparison.

## Blocked attention tiles for ANE prefill

`python3 tools/ane_blocked_attention.py config.json > attention-plan.json`
chooses Q rows, K/V rows and the number of Q tiles sharing a K/V load for
one attention layer and prompt. Use separate plans for distinct geometries,
for example Gemma's global and sliding-window layers. Qwen attention layers
can consume the same schedule format; it does not apply to recurrent or MLP
layers.

The JSON config has three fields:

- `workload`: `tokens`, `prefill_block`, `query_heads`, `kv_heads`,
  `head_dim`, `window` (`null` for global causal; otherwise the window
  length including self). Use the checkpoint's actual dimensions.
- `profile`: `target` (`H16`, `H17`, `H18` or `H18G`), `source` (calibration
  provenance), `sram_bytes`, `reserve_bytes`, `alignment_bytes`,
  `dram_bytes_per_s`, `gemm_flops_per_s`, `launch_s`, and `tile_s`. The
  profile must describe the backend's usable allocations and effective
  rates, not system-RAM bandwidth or an assumed per-chip SRAM capacity.
- `tiles`: backend-supported objects with integer `q`, `k`, `reuse`.
  The solver rejects combinations whose aligned live buffers plus reserve
  do not fit, then minimizes estimated attention time. Equal scores prefer
  lower traffic and smaller peak SRAM.

The lowering contract is one **fused region** per Q panel and KV-head group:
keep Q, FP32 running max/denominator/numerator and one reusable score tile
resident; stream one K/V tile at a time. For each Q row, update the three
online-softmax states using the old contribution rescaled to the new max,
then normalize only at the end. A wholly masked row leaves its state
unchanged. Apply the model's score transform and the absolute-position mask
before the update. `block_panels()` and `Panel.steps()` give real query and
key ranges; a backend must mask padded lanes and keep the oldest sliding
keys alive until their last use. This implements the IO schedule behind
[FlashAttention](https://arxiv.org/abs/2205.14135), without exposing a
score or softmax-state surface across dispatches.

The model counts real FP16 Q/output and K/V bytes, padded QK/PV work,
and calibrated launch/tile overhead. It sums identical block geometries
without materializing their schedules, including the clipped prefix of a
sliding window and the last partial block. This speeds plan selection;
`block_panels()` and `Panel.steps()` still emit the same execution schedule.
Its matched staged comparison adds
one padded FP32 score write plus read per executed tile and changes
nothing else. Its second comparison keeps the selected Q/K tile but
removes cross-Q-tile K/V reuse. These are **one-layer attention estimates**,
not measured end-to-end prefill rates. No engine SRAM limits or residency
measurements are shipped with the planner.

Pass the generated files to `gemma4_prefill_bench.py --attention-plan`
(repeat for each geometry) with an adapter that lowers them. A successful
benchmark still requires all attention layers to dispatch on ANE and
the captured logits to pass parity. The harness records the requested
plan digests; proving spill freedom requires checking the lowered
program or device traffic on the target. Existing adapters without such
lowering continue to run unchanged when the option is omitted.

## Gemma 4 E4B draft step (host side)

The [Core AI recipe](https://huggingface.co/KamilPyc/gemma-4-E4B-it-coreai/tree/main/recipe)
exports a decoder (128-token prefill, decode and four-token verify) and a
separate four-layer assistant for FP16 compilation. `gemma4_e4b_drafter.py`
implements the host boundaries for a **trimmed Linux graph**, not an executor
for the original LiteRT file. It does not change the E2B benchmark.

```python
from gemma4_e4b_drafter import DraftTable, draft_inputs

# Once: assistant embed_tokens.weight and masked_embedding.token_ordering.
table = DraftTable.pack(embeddings, token_ordering)
# Before each draft: use the decoder's valid token count and compiled context.
position, feeds = draft_inputs(kv_cache, time_step, context=4096)
# Adapter supplies RoPE at position and [1,1,5120] activations to the graph.
# After dispatch, retain projected_activations and select the draft token:
token_id = table.scan(outputs["centroid_logits"], outputs["last_hidden"])
```

The FP16 decoder cache uses `kv_cache_{k,v}_{0,1}` with time on K axis 2
and V axis 3. The graph borrows only layers 19 (local) and 3 (global);
finish reading before updating the cache. The q4_0 QAT assistant's floating
embedding rows become a 64 MiB INT8 table plus 2 MiB of FP32 scales and
INT32 IDs. Only 32 of 2,048 centroids (4,096 tokens) are scored per step.
Centroid ties prefer lower indices, which need not match a backend's `topk`.
Verification and cache acceptance remain the decoder's responsibility.

## Four-call S=8 shared-expert packs (H18G)

`ane_shexp_build.py --rows 8` now selects the four-program layout for
gate/up `[512,2048]` and down `[2048,512]`. It splits the fused gate/up
projection across the two ANE engines, then gives each engine half of
the down output. That takes two submissions per engine per layer,
instead of 24. The [same-boot M6 layer measurement](../receipts/2026-12-21-w70-m6-fused-4call/README.md)
reported 1.42 ms vs 7.4–7.7 ms for identical layer-0 weights (5.3×),
with fused relative L2 error 0.002507 against FP64. This is single-layer
latency, not full-model throughput.

For a fresh comparison, make two packs from the same layer and tools:

```sh
python3 tools/ane_shexp_build.py --rows 8 --npy "$NPY" \
  --milc "$MILC" --hwx2anep "$HWX2ANEP" --out fused
python3 tools/ane_shexp_build.py --rows 8 --npy "$NPY" \
  --milc "$MILC" --hwx2anep "$HWX2ANEP" --out legacy --legacy-tiles
```

Stage the generated `.anep` files from both directories in `/lib/firmware`
on the authorized dual-ANE bench host, then run:

```sh
python3 tools/ane_shexp_layout_abba.py --npy "$NPY" \
  --legacy legacy/spec-q4sx8.json --fused fused/spec-q4sx8-fused.json \
  --engines 0,1
```

The harness checks the recorded weights and build tools match, checks
both arms against the FP64 reference, and then runs warmup plus timed
passes in ABBA order. It reports each leg and the ratio of the median
leg latencies without including pack retain. Existing specs remain
usable as-is; `--legacy-tiles` mints the old layout explicitly. If
retaining multiple layers concurrently instead, allocate disjoint
IOVA ranges and use distinct firmware basenames for every layer.

## `ANE_CPU_FLOOR` -- the opt-in CPU clock floor

With `ANE_CPU_FLOOR=<kHz>` set, `ane-run` holds the t6021 P cluster's minimum
clock (`cpu4/cpufreq/scaling_min_freq`, cpus 4-7) at `<kHz>` while it serves
and restores the value it found on every exit path: normal exit; SIGINT,
SIGTERM, SIGHUP, SIGQUIT, SIGPIPE and SIGALRM through a chained handler that
gives the signal back, so the exit status still says how the run died (the
handler restores errno in whatever frame the signal interrupted and blocks
the chained set while it runs; an inherited SIG_IGN, for example from a
background job, is put back untouched and the floor survives the delivery;
the restore takes the state lock non-blocking with a bounded retry, because
the frame the signal interrupted may hold the lock itself, and if it never
frees, the SIG_DFL raise kills the run while the watchdog restores at
death; a previous real handler is reinstated and receives the delivery);
SIGKILL and crashes through a forked watchdog child; and a stale state file
under `/run/ane-run` that the next run reconciles before it raises again.
The watchdog runs detached in its own session with SIGHUP, SIGINT, SIGQUIT
and SIGTERM ignored, so a process-group kill that takes the run - a
terminal or ssh hangup, a group `^\`, a pkill sweep over the group -
leaves the watchdog alive to restore; that closes issue #413 for
process-group kills. The watchdog stays in the run's control group: a
systemd kill that takes the whole cgroup (`KillMode=control-group`, the
final SIGKILL stage of `mixed`, `memory.oom.group`) kills the watchdog
with the run. What still strands the floor until the next `ANE_CPU_FLOOR`
run reconciles it: a SIGKILL aimed at the watchdog itself, a cgroup kill
(above), or a run killed in the fork-to-setsid window - a few scheduling
steps at begin; the sync handoff only orders the run's own signals behind
the detach, an external group kill in that window takes both. The
watchdog restores only once the dying
holder is really gone: the dying process releases its file descriptors (the
watchdog's pipe among them) before it becomes a zombie, so one reconcile at
pipe close can still see it alive and would leave the floor raised. A holder
counts as dead from `/proc/<pid>/stat` alone - gone, zombie, or a start time
that no longer matches - because `kill()` alone answers for a pid reused by
another user. Concurrent
instances share the raise under a lock; the first raises and the last
restores. No begin ever lowers the file: a fresh raise sits out when the file
already sits at or above the floor, a joiner raises only above the file's
current content (another holder's raise, or an administrator change, wins),
and a stale record is adopted: a following raise starts from the recorded
saved value with a single write (the file never dips through the baseline),
and a sit-out begin still restores the recorded saved value with its one
undo write.
`ANE_CPU_FLOOR=1968000` is the value the measurement rows use. With the
variable unset, zero, or not a number -- trailing junk included,
`1968000kHz` is not a number -- nothing is read or written under sysfs.
The floor needs write access to the sysfs file (a run under sudo or a root
service); the package grants and installs no such privilege. On any SoC
whose device tree does not name t6021, or without policy4, it is a silent
no-op even when set. policy4 is the first P cluster: the M2 Max's second P
cluster (policy8, cpus 8-11) is not floored, so work the scheduler places
there runs ungated. The host-test overrides (`ANE_RUN_CPUFREQ_ROOT`,
`ANE_RUN_STATE_DIR`) are compiled out of the production `ane-run`: it is
built without `-DANE_CPU_FLOOR_TESTING` and ignores both variables, so even
a run with a preserved environment (sudo -E, env_keep) cannot have its
sysfs writes or state directory pointed anywhere but the real paths; only
the test binaries honor them.

## `caldav_sync.py` -- two-way Calendar sync against CalDAV

`tools/caldav_sync.py` keeps a vdir (a directory of `.ics` files, the layout
vdirsyncer's filesystem storage uses) and one CalDAV calendar collection in
two-way sync, using only the Python standard library. Profiles are read, never
written, from three sources:

- **vdirsyncer** `~/.config/vdirsyncer/config`: `[storage X] type = "caldav"`
  plus `[storage Y] type = "filesystem"` and `[pair P]`; an explicit
  `collections = ["work", ...]` expands to one profile per collection
  (`url+<collection>`, `path/<collection>`), `["from a"]` / `["from b"]` is
  marked `discover` and expanded through calendar discovery at sync time;
  `password.fetch = ["command", ...]` is run on demand.
- **Thunderbird** `~/.thunderbird/profiles.ini` -> `<profile>/prefs.js`:
  `calendar.registry.<id>.{type,uri,name,username}` where `type` is `caldav`.
  The local vdir defaults to `~/.local/share/caldav-sync/thunderbird/<id>/`.
- **Evolution** `~/.config/evolution/sources/*.source`: `[Calendar]
  BackendName = caldav`, `[Authentication] Host/Port/User/Protocol` and
  `[CalDAV] RelativeUri`. The local vdir defaults to
  `~/.local/share/caldav-sync/evolution/<uid>/`.

CalDAV is spoken over HTTP with PROPFIND discovery
(`current-user-principal` -> `calendar-home-set` -> calendar collections,
falling back to depth 1), `REPORT calendar-query` for the href/etag listing
(PROPFIND Depth 1 fallback), GET, PUT and DELETE. PUT/DELETE carry the stored
ETag in `If-Match` (a concurrent change answers 412 instead of being
overwritten); new items use `If-None-Match: *`.

`sync` keeps `.caldav-sync-state.json` in the vdir mapping
`href -> {etag, file, sha256}` and propagates each side's changes to the other:
local edits push with If-Match, remote edits pull over an unmodified local
file, deletions go both ways. When both sides changed (or an untracked local
file collides with a remote item) `--conflict newer|local|remote` picks the
winner (`newer` compares LAST-MODIFIED, then DTSTAMP; ties go to remote) and a
losing local edit is kept under `.conflicts/<timestamp>-<name>.ics`.
`--dry-run` prints the plan (`--json` for machines) and writes nothing.

```
caldav_sync.py profiles   [--home DIR] [--json]
caldav_sync.py calendars  --url URL [--create]
caldav_sync.py list       --url URL
caldav_sync.py get        --url URL HREF
caldav_sync.py create     --url URL --summary S --start DT --end DT [--uid UID]
caldav_sync.py update     --url URL HREF [--summary S ...] [--ics FILE]
caldav_sync.py delete     --url URL HREF
caldav_sync.py sync       --profile NAME | --url URL --vdir DIR [--dry-run] [--conflict POLICY]
```

`tests/test_caldav_sync.py` holds the unit tests and the integration tests
against a real Radicale test CalDAV instance (spawned per module, or the
server named by `CALDAV_TEST_URL`); the `caldav-sync` workflow starts Radicale
and runs the suite against it.
