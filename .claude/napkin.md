# napkin — omarchy-ane

Working notes. Mistakes first, then conventions that cost time to learn.

## Mistakes made (2026-12-04, w7Z LOADIDX session)

- `strlen(cmds)` to write a test command file that embeds a binary CALL
  payload: truncates at the first NUL byte inside the payload (k&0x5a==0
  at k=0). Tests driving `ane-session` must track command-byte length
  explicitly.
- Building the LOADIDX cache key by snprintf'ing the csv strings after
  `parse_idx_csv` had zeroed their commas: "5,6" keyed as "5". Build
  canonical keys from the parsed arrays.
- Sized the key buffer for 8 binds; `ANE_M2_MAX_BINDS` is 64 and a
  64-entry csv needs ~1.4 KB. `kp += snprintf(...)` overshoots the
  buffer when the return value exceeds remaining space — bound the
  array by the real constant, not by what the test used.
- A refused command sets `s->failed` and the session exits nonzero —
  a bad-input scenario cannot be asserted inline before a CALL; it
  needs its own session run.
- A bad LOADIDX position can't be refused before `__ane_init` (channel
  sizes come from the device), so "refusal does zero device work" is
  not assertable; init→refuse→free does transient work by design.

## Conventions that cost time

- `check:` fakes drift with the driver: #638 added unconditional
  `DRM_IOCTL_ANE_PROG_RELEASE` in `ane_m2_close`; fakes without a case
  for it `refuse("unknown ioctl")` and count a failure. Fake ioctl
  tables must ack every ioctl teardown can issue. CI can pass while
  local fails because teardown ioctls land on stale fds (ENOTTY is
  uncounted) — green CI does not prove the fake is right.
- Test/tool ELFs: `make` rebuilds them; root `.gitignore` line ~91
  lists the artifacts ("never recommit", w7X audit). `ane-session`,
  `ane-run`, `test_ane_session_state` are ignored; a few old binaries
  (`test_ane_session_cache`) are still tracked from before the audit —
  don't "fix" that by committing your own rebuild.
- Local libane full-build fails on `ane_h18_resident.c` (`<drm/drm.h>`
  — this host's libdrm is flat under /usr/include/libdrm). Test
  binaries compile `LIBANE_SRC` directly and build fine; `ane-session`
  itself needs a host with the drm/ subdir (jw16 builds it).
- `--in N`/`--out N` in ane-run index mode are bind-table positions
  (bind positions on ABI-1, m2 io positions on ABI-2), NOT manifest
  channel ids. `__ane_init` on an ABI-2 node routes through
  `ane_m2_open`; `__ane_send`/`__ane_read` on m2 are pure memcpy, and
  `ane_m2_exec` uses `io[].buffer_id` = bind position.
- jw16's `~/src/omarchy-ane` is a sparse rsync, not a git repo; live
  work tree is `~/src/omarchy-ane-w7z` (jw16) / `~/src/omarchy-ane`
  (this host). jw16 SSH alias: `jw16mbp1-linux`.
- idle-guard lives on `omp-studio-local`, queues at
  `~/.local/share/idle-guard/<host>-<class>.queue`; submit via
  `~/.local/bin/append_ticket.py jw16 ane <tsv> <sha8> --requires <json>`
  (requires: files+cards+target H13/H14/H18; anec required in files
  for H13). Rejected rows land in `<queue>.rejected`.

## idle-guard (learned the hard way, 2026-12-04)

- `holds-ane-lock` on a queue row means THE GUARD holds
  `/var/tmp/ane-run.lock` for the whole ticket. A job whose inner
  script re-flocks the same file self-deadlocks: every `flock -w 60`
  burns its 60s and the row dies at `max=10m` with no DONE line.
  Tickets that manage their own locking must not carry the tag.
- `append_ticket.py` refuses a re-append while the live ticket's
  ~16-min claim window is open, even after the job died — wait it out.
- Guard-run rows don't echo their command output into the queue log;
  receipts live wherever the row's own log path points on the target.

## LINK bring-up (w7Z, 2026-12-04)

- GEM BO handles are namespaced per open file (drm_gem_object_lookup(file,...)). A foreign handle under a second fd silently aliases a consumer BO → deterministic zeros, no error. No PRIME/dma-buf in the ane driver → share ONE fd across all session programs (`ane_device_info` + `__ane_init_on`/`ane_m2_init_ports_on`).
- Self-flock AGAIN: `session_block.py` uses `ane-session --lock /var/tmp/ane-run.lock` internally — wrapping it in an outer `flock` deadlocks. Never outer-flock a command that self-locks.
- append_ticket.py: ticket arg and --requires are FILE PATHS, not inline text. Row = `cap\tlabel\tdir\tcommand\n`, cap ≤30 (else longcap=), label needs `lane=` and `class=`, exactly one ` ;; ` (space BOTH sides). Requires JSON: {files:[abs host paths incl .anec], cards:{}, target:H13}.
- rsync to jw16: deploy with explicit per-dir rsync; `rsync a/ b/ file dst/` flattens into the repo root — caused a stale-binary deploy that reproduced the old zero-read bug.
- LINK A/B on jw16: bit-exact on mm_gate/mm_up/mm_down; wall ~0.53-0.56ms vs 0.55-0.57 no-link (~1.02-1.08x). Guard ticket `w7z-session-block-abba` queued pos 3.

## CHAIN batched dispatch (2026-12-05, #647)
- `CHAIN n1...nk` = all CALLs in one round-trip; payload is wire-ins concatenated in name order. Intermediates can't round-trip inside a batch — CHAIN needs every edge LINKed.
- Refactor pattern: extracted `call_one` (send/exec/read/carry) + `wire_bytes` so CALL and CHAIN share the device half. CHAIN output offsets need their own running sum, not the total.
- Direct ABBA on jw16: chain ≈ parity-1.03× vs per-call link — pipe overhead is ~0.01ms/call here, far below the 0.15ms estimate. LINK stays the transport win.
- No H13 SiLU/elementwise-mul anec exists in jw16's pack dir — full silu(gate)*up chaining blocked on packing one.
- Guard queue/tool live on `omp-studio-local`: `append_ticket.py jw16 ane <tkt-file> <sha> --requires <json>`; ticket = 4-field TSV (cap, label w/ lane= + quiet-ane, out path, `preflight: ... ;; cmd`). Requires JSON needs .anec files + `target: H13`.

## Shared-key output-BO aliasing + private dir=out BOs (2026-12-05, #649)
- Byte-identical .anecs share ONE session_key/ctx and therefore ONE output BO (g4/5/6 + u4/5/6 = same add prog 6x). Intra-pack sequential aliasing is benign; cross-pack LINK dir=out read the shared BO AFTER a sibling exec overwrote it. Symptom: every seam individually link-exact, full graph wrong; `--link-skip` bisected it to `s0:0`.
- Probes that feed identical inputs to both sides of a seam MASK aliasing bugs — feed distinguishable data per producer.
- A "hang" was my probe's bug: LINK takes the producer output off the wire; expecting its bytes deadlocks on stdin. Always recompute expected wire bytes after linking.
- Fix: LINK always privatizes dir=out sources (private BO per name+pos, bound into producer exec via output-side borrow `handles[dst_bdx]`). One BO per linked output; order-proof, no key-share check needed.
- Full MLP on jw16: 20 progs, 19 links, wire 655KB→131KB/pass; chain+link bit-exact, 1.35-1.43x wall vs no-link; device identical. CPU fp32 = 0.28ms — ANE wins on offload, not latency at this size.
- Guard live append is N-owned since 10/30 — `append_ticket.refusal-stub` says hand over frozen artifacts, do not retry. Bundle = row file + requires file on omp-studio-local:/tmp/ + verified runner script on the target.
- lane-send.sh lives in omarchy-mplus-private/tools/, not the omarchy-ane repo.

## Review fixes on #649 (2026-12-05)
- priv_out_get: realloc-then-fail freed the grown array while p->priv_out still pointed at it (dangling + double-free in session_prog_free). Pattern: acquire the dependent resource BEFORE the container growth; on container failure, unwind the resource.
- session_mlp.py compare-prefix bug: concatenated wire `out` differs per mode (no-link carries intermediates). Always select the final product explicitly by (name,pos) keys in BOTH modes; comparing `ref[:len(out)]` to a mode-dependent blob was vacuous.
- jw16's real build tree is `~/src/omarchy-ane-w7z` (has tools/Makefile); `~/src/omarchy-ane` is a partial rsync sink with NO Makefile. Deploy there. Its uapi/h15/h18 headers + libane Makefile had drifted — sync libane/*.{c,h,Makefile} AND ane/**/*.h together.
- lane-send host-down filter: the word "down pack"/"down-tile" trips it — write "mm_down pack".
- lane-send.sh usage: `lane-send.sh <lane> "<msg>"` — forgetting the lane arg poisons the filename with the whole message (File name too long).

## m6 union-boot module/kernel ops (w7S, 2026-12-15)

- A .ko built against wrong headers (7.3.0-11-1-ARCH vs 7.3.0-m6-union+)
  boots, loads, and even probes PASS — then Oopses on the first path that
  bakes a config constant. NR_CPUS=64 `schedule_delayed_work` in
  `pmc_work_end` killed on the FIRST resident call and wedged both
  engines (dead task held `ane_h18_pmc_lock`; mutexes don't release on
  death). `pmc_floor=0` at modprobe keeps `pmc_attach` from running →
  `pmc_attached=false` → work_begin/end never touch the lock. Always
  verify the build tree's .config (NR_CPUS=4096, SLAB_BUCKETS,
  KMALLOC_PARTITION_CACHES+RANDOM, MEM_ALLOC_PROFILING=n,
  STACKPROTECTOR=n) before loading on m6; vermagic match is NOT enough.
- `wake_sleeping=1` alone cannot hot-reload after rmmod: rmmod's
  rtkit_stop leaves the power domain where the wake handshake can't
  reach → "core-not-stopped" preflight fail, and a failed probe
  PERMANENTLY pins the module (can't rmmod a failed bind). Only a fresh
  boot reloads cleanly.
- The union boot restores the rootfs from a snapshot-ish path AND drops
  uncommitted btrfs writes on VDM hard reset: after writing under /usr/
  or /etc/, `sync` + wait ~60s before `tuxvdmtool reboot` or the writes
  silently revert. Installing via `m6-load-ane.sh` preference order
  (`updates/ane_h18-callm-w7s.ko`) survives boots.
- amdgpu dc_fpu_begin OOPSed every union boot (RX 7600), corrupting FPU
  state → watchdog hard-reset 5-15 min in. Fix: `options amdgpu dc=0`
  in modprobe.d works because the union boot binds amdgpu post-rootfs
  via a dedicated unit (not initramfs).
- callm digest bug fixed in #797: on a partial burst the digest loop
  hashed n slots (incl. unsubmitted) — iterate `submitted`.
- parallel_wavefront DOES win at depth: 16-prog bursts = 2.131x dual vs
  single; w91's falsification was shallow-arm (1 prog/engine) where the
  host-poll drain dominates. Rule: dual pays when burst wall >> drain.

## w7s jw16 S=144 rung (#798)
- mil-hwxc build on jw16: clone joshuaswarren/mil-hwx-compiler, `make build/mil-hwxc` — Makefile already points at ~/.local/mil-hwx-gnustep. No bootstrap needed. ~/src/mil-hwx-compiler there is a stub (research/tools only), ~/scratch/w7W-par2-mhc is gone.
- TRAP: ~/qwen4-ane/envpack_exp{gu,down}144 and envpack_{gu,down}_t0e*_144 are another lane's sweep packs with synthetic weights — PARITY-FAIL ~7.4 under the guN144/mm_downK144 names. Always check model/weights.bin payload vs gate.npy/up.npy/mm_down.npy before trusting an envpack dir.
- verify_batch_k deploy = ~/qwen4-ane/verify_batch_k.py on jw16 (scp); ANE_LIBANE=~/scratch/w7s-ane2/libane/libane.so. run as `python3 verify_batch_k.py K . . [S|auto]` from ~/qwen4-ane.
- git stash pop on this repo: "theirs" = the STASH, not upstream. To keep upstream during a pop conflict use `git checkout origin/main -- <file>` after.

## w7s pipelined dispatch (#803)
- h13 ABI-1 has NO async submit: SUBMIT_SYNC's out-fence is guaranteed already-signaled on return (ane/src/uapi/drm/ane_accel.h). But concurrent exec ioctls on SEPARATE Prog handles queue in the driver and serialize on-engine -- SubmitWorker (per-Prog thread) is the async mechanism. Double-buffer gu+dn, submit order gu0,gu1,dn0,gu2,dn1,... -> bridge hides under execs. -5..8% jw16 at S>=256; S=144 LOSES ~3% (prologue dominates). Under host CPU load the threads starve and it can invert (jwm1).
- SUBMIT_BATCH on h13 works but identical-submit-only gains are 0.5-1.8% -- per-job turnaround is small. Hetero submits in one batch (different tsk/td/handles per element) is legal by the uapi but UNPROBED.
- ane_nn struct offsets (libane/ane.h): anec embedded at nn+16; tsk_size=+32, td_size=+24, td_count=+28; chans[i].handle at nn+1720+i*32+16; btsp_chan.handle at nn+2760; bind src/dst at 2776/2808.
- verify_batch_k loop-var trap: `for wd in (...)` shadows the down.npy weight matrix `wd` -- use wdt.
- jw16 ssh alias is `jw16mbp1-linux` (not jw16); jwm1 libane at ~/w7s-ane-build/libane/libane.so, jw16 at ~/scratch/w7s-ane2/libane/libane.so.

## w70 t6021 EXEC_LIST (hetero batched exec)
- ane-session session_key dedups by raw (anec bytes, ports bytes): two LOAD names of the same files share ONE ane_nn + one BO set. CHAIN repeating a program is only correct serially (input write -> exec -> read per call). exec-list CHAIN MUST gate on all member nns distinct -- same-key members read the last writer's input.
- Distinct ports.json byte variants (trailing spaces) force distinct session keys with identical layout -- how the n>2 ABBA gets distinct nns.
- m2 ssh alias: m2-linux-lan (LAN 192.168.10.218; tailnet alias may not resolve). Bootloader is Limine (/boot/efi/limine.conf, default_entry), NOT grub. kexec fails on Apple SMP ("CPUs are stuck in the kernel").
- ane_t6021 firmware pins the module once booted: rmmod impossible, only reboot unloads. Patched .ko goes in /usr/lib/modules/<kver>/updates/ (depmod); needs a matching-kernel boot to test.
- Lease before ANY m2 reboot/kexec: python3 ~/src/omarchy-mplus-private/tools/host-lease.py acquire m2 <lane>.
