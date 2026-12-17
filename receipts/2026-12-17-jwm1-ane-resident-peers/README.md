# A program switch costs 55-90 us on the M1 driver, and a linked program does not pay it (13-inch M1, T8103, ABI 1)

Host jwm1-linux, 13-inch M1 (T8103), `accel0`, in-tree `ane` driver, kernel 7.3.0-6-1-ARCH, boot 11a39461.
Code under test: libane at `c8726810` (this PR's first commit). Both result sets below were run by the
idle-guard from committed scripts against a tree built from that exact commit.

## What was found

The in-tree driver puts into the DART only the buffers a job names and takes every other buffer out before
the engine starts (`ane_dart_confine`, `drivers/accel/ane/ane_drv.c`: "every BO that is not part of this job
leaves the DART and every BO of the job is put in"; a buffer the next job names again stays mapped). So a loop
that alternates between programs unmaps one buffer set and maps the other on every call.

Wall time per call minus the driver's own `busy_ns/jobs` over the same loop (`data/switch`, three interleaved
rounds of 2000 calls, microseconds):

| pair | repeat one program | alternate (2 fds) | alternate (1 fd) | raw-ioctl keep-resident | libane `ane_resident_group` |
|---|---|---|---|---|---|
| matvec + add (about 30 us of device work) | 8.6 | 59.4 | 59.8 | 9.1 | 9.1 |
| gate16 + gu64 (about 235 us) | 9.1 | 87.6 | 86.8 | 9.8 | 10.3 |

Why it is the buffer set and not the program (`data/explore/interactive-notes.txt`): the same gate16 file loaded
twice, giving two buffer sets, costs the same as two different programs (83-93 us against 85-88 us), and the cost
scales with buffer size (55-60 us for the tiny pair, 85-90 us for the 235 us pair). The kernel timeline ring puts the
extra time between calls, not inside the device span: device busy p50 202.8 -> 214.0 us, host gap p50 7.5 -> 78.7
us. That fits the remap (the ring's own submit timestamp is taken after `ane_dart_confine`, so its "driver share"
reads 0 either way); it is not what proves the cause. The intervention is: naming the other program's buffers in
the job, nothing else changed, takes the alternating loop back to the repeating figure, with identical output
digests (`data/switch`, every alternate / 1-fd / keep-resident / libane row of a set carries the same digest).

An earlier receipt (#820, jw16) attributed the ~64 us/submit to `engine_lock`, enqueue and the completion poll and
concluded no userspace change could remove it. That profile alternated 20 programs. What I measured here on jwm1
is that the larger part of the per-call tax of an alternating loop (60-88 of 68-97 us) is the DART remap, and that
it can be removed from userspace. I did not re-measure jw16 with this change.

## The change

`ane_resident_link(nn, peer)` / `ane_resident_group(nns, n)` (libane, ABI 1 only). A linked program's SUBMIT also
names the peers' buffers, in tile slots its own descriptors do not use. Slot 0 (command buffer), slot 1 (the
kernel refuses a job that names it) and `btsp_handle` are never touched; the program's own slots do not move. The
peers must be on the same fd (handles are per file). More peers than free slots returns `-ENOSPC` and earlier
links stay. A peer must not be freed while another program links it (`ane_resident_clear` first): the driver refuses
the stale handle with `-EINVAL` and the call fails; libane does not retry.

Wired in: `tools/qwen4/session_wide_block.py` (both arms, through `ane_direct.Prog(share=...)` and
`link_resident`) links by default; `QWEN4_ANE_RESIDENT=0` is the old arm. `ane-session` links index-mode programs
only when `ANE_SESSION_RESIDENT=1` (see Limits).

## Result: S=128 Qwen4 MLP block, in-process pipelined arm (`data/wide`)

Twelve interleaved runs of 400 rounds, order `O R R O O R R O R O O R` (O = `QWEN4_ANE_RESIDENT=0`,
R = `=1`), every run dumps `y` and a different sha256 aborts the script.

| arm | mean block time per run (ms) | average |
|---|---|---|
| O | 0.513 0.481 0.497 0.498 0.565 0.529 | 0.514 |
| R | 0.304 0.365 0.332 0.340 0.323 0.360 | 0.337 |

R is 0.656x the time of O (34.4% less, 1.52x), the arms do not overlap (slowest R 0.365 ms, fastest O 0.481 ms),
all 12 `y` digests are identical (`588f6047...`), and the driver's device busy per job is equal between arms
(136.6 us against 136.9 us). Prediction filed with the ticket was 25-45% less; the falsifiers (under 10%,
a digest mismatch, busy per job differing by more than 5%, nonzero rc) did not occur.

Device busy per job is not always equal: in the isolated pairs above it rose 3-5% with linking on the 235 us
pair (236 -> 243-247 us) while wall still fell 20%. I do not know why; a larger DART working set is one candidate.

## Limits

- ABI 1 only (the in-tree M1-family driver). ABI 2 and 3 return `-EOPNOTSUPP`. Measured on a base M1 only.
- The benchmark repeats one gu/down pair. A loop that cycles through many distinct buffer sets (a different pair
  per layer) pays the remap as before; linking only removes it for sets that come back. Capacity is the free tile
  slots: these programs use 4 tiles plus a bootstrap buffer, so about five peers fit one program's free slots.
- A linked job can reach its peers' buffers. They belong to the same process and the same fd; the driver's per-job
  confinement between a process's own buffers is what this gives up, for linked programs only.
- `ane-session` stays opt-in. Replies are bit-identical (sha256 `4e8774e2...` in all 8 interleaved runs), but a CALL
  moves the program's whole input and output surfaces through a pipe, the pair takes 1.0-1.5 ms against 0.34 ms
  for the same block in-process, and the medians (1252 us off,
  1028 us on) sit inside each other's range. It needs a decoder loop that shows the win through the session.
- The proper fix is in the kernel (residency per file, or a SUBMIT_BATCH that confines to the union of its jobs).
  aurora-silicon/linux#5904 adds SUBMIT_BATCH with two-slot pipelining but its confine variant keeps only the
  in-flight sets mapped, so an alternating batch would still remap per job. I have not tested that, and did not
  load a module on jwm1.
- jw16 and the other M1-family chips were not run with this change.

## Test strength

`tools/test_libane_ioctl.c` drives the link against a fake driver (slot placement, own slots and slot 1/btsp untouched,
re-link idempotent, cross-fd and self refused, `-ENOSPC` with the slot invariant, a stale handle surfacing as one
failed submit with no retry, a borrowed peer output named once, group). `scripts/mutants.sh` applies six mutants to
`libane/ane.c`; five fail the test. The sixth counts slot 1 as free in the capacity check: that changes capacity by
one handle, which cannot show with peers that add five handles each, so it survives here.

A review (w71, same model family) found that the first version retried a refused submit once without the linked
handles and dropped the links. A refused `-EINVAL` can come after the engine started (the fault-drain path), so a
job could run twice, and a transient `-EINVAL` would silently turn the 1.52x into 1.0x. The retry is gone; a stale
handle now reaches the caller. The same review pointed out that a borrowed peer output was named twice (now once),
and that link time and submit time used two definitions of a free slot (now one predicate).

## Process notes

The first queued attempt of the wide ABBA carried the `holds-ane-lock` tag, so the guard held `ane-run.lock` and
`session_wide_block.py` waited on its own `flock` of the same file; I killed it after 80 s, no data from it is used,
and the re-queued row has no tag (the script takes the lock itself). The second ticket (`run-switch-cost.sh`) does
carry the tag because `ane-alt` does not take the lock.

## Reproduce

```
# build the tree on the host, then:
SRC=<tree with libane/libane.so and tools/ane-session> PACKS=~/qwen4-ane scripts/wide-abba.sh
python3 scripts/analyze-wide.py <output dir>
ALT=<ane-alt built from scripts/ane-alt.c against libane.a> FIX=<fixtures/h13-anec> scripts/run-switch-cost.sh
make -C tools test_libane_ioctl && tools/test_libane_ioctl fixtures/h14-anec   # fake-driver test of the link
```

`scripts/tax-sweep.sh` and `data/explore/*-repeat-tax.tsv` hold the repeat-only sweep (jwm1 7.6-11.2 us, jw16
12.0 us per call, programs of 14-230 us of device work).
