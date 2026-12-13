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

- 2026-12-12 w7Y: stacking rebases for this repo: NEVER rely on env vars
  surviving between agent exec calls — capture branch heads with
  `git rev-parse` into the SAME command that consumes them (an empty
  $VAR made `git rebase --onto 6077e5da` silently no-op onto the old
  parent). Also `git rebase --abort` can leave a stale rebase-merge dir
  + wedged index: `rm -fr .git/worktrees/<wt>/rebase-merge` then
  `git reset --hard` before retrying.
- 2026-12-12 w7Y: host-side FNV-1a preimages are cheap. The digest gate
  (PG_OUT_DIGEST, u32 words, prime 0x100000001b3) is satisfiable: prime
  is odd => invertible mod 2^64; fix all-but-last-two words at 0, brute
  the penultimate u32 until high32((h^w)*P)==high32(T*Pinv) (~seconds
  in C, /tmp/fnvsolve2.c pattern), last word = h^X. The fake firmware
  then writes a real output buffer that digests to the pinned value —
  the success path is fully exercised.
- 2026-12-12 w7Y: the leaf PTE's DART_PTE_PADDR truncates to device-PA
  width — on host, a va CANNOT be recovered from dart_l1_pg (segfaults
  >2^40). Resolve surfaces by replaying the pg_arena bump sequence
  (sec_off/kern_off/io_off) instead.
- 2026-12-12 w7Y: fake firmware reply contract for pg_cmd_body:
  slot[2] MUST be zeroed (ack) and slot[0]=dma|1; the slot's len echo
  (slot[1]) must be left as posted.
- 2026-12-12 w7Y: Forgejo host (192.168.2.240:2222) sshd wedges on the
  shared ControlMaster mux — "mux_client_request_session" hangs with
  TCP still connecting. Bypass per-command:
  GIT_SSH_COMMAND="ssh -o ControlPath=none -o ControlMaster=no".
  Fetch+push need it too; retry loop handles lanes racing main.

## w7Y rtk_step harness + Forgejo API (2026-12-12)

- `check(int cond, ...)`: passing a u64 flag expression (`tx_log[i] & (1ULL<<51)`)
  truncates to int's low 32 bits -> 0 -> false FAIL. Always compare: `!= 0`.
- Header-extraction seam order for a header that owns its own constants:
  forward-declare the stub seam, `#include` the header, then DEFINE the stubs —
  the header's private names (po_cand, POFFICE_BASE, PO_STRIDE) are visible to
  the stub bodies that way.
- Forgejo API token: `~/.config/homelab-secrets/forgejo-token`; repo path is
  `joshuaswarren/omarchy-mplus-private` (`main/...` -> "user redirect does not
  exist"). Reviews endpoint for verdict posts (issue-comment scope is absent).
- Rebase verification for a verdicted-then-rebased PR: diff the PR's OWN files
  old-head..new-head. Byte-identical-to-main files mean the rebase was faithful;
  a suite failure on files with 0 diff vs main is a pre-existing main failure,
  not the PR's (found on #594: main's spec file outran the tool contract).
- Next card candidate: rung5_handshake's SCRATCH channel-table parse (8-entry
  table decode into ch[]) — pure-RAM once scratch[] reads are stubbed; the last
  sizeable unharnessed block in payload.c.
