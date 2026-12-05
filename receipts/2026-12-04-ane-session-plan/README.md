# ane-session PLAN: wiring a chain plan's edges as session borrows

Date: 2026-12-04. Owner lane: w70. Host-only work: every check below runs
on the fake-DRM session harness, no ANE device. Commit under test is this
PR's head; run: `make -C tools test_ane_session_plan test_chain_plan
test_ane_session_link && tools/test_ane_session_plan && tools/test_chain_plan
&& tools/test_ane_session_link`.

`ane-session PLAN <file>` reads a verified ANCP chain-plan image (the
fixed-layout image `tools/ane_chain_plan.py -o` and
`ane_chain_plan.h`'s `ancp_emit_image` produce) and records every edge
the plan binds as a LINK borrow, so a multi-program chain executes with
no host copies on internal edges and no per-edge remap.

## Edge rules

For each slot the plan binds, the binding table gives its producer step
(if any) and its consumer steps in step order:

- **Produced, not emitted**: every consumer's input links `dir "out"`
  to the producer's output. The producer's reply drops the carried
  output; every consumer's CALL leaves the input off the wire.
- **Host-supplied, or produced-but-emitted** (an emitted value's bytes
  must still answer to the host): the first consumer's CALL wires the
  input once and each later consumer links `dir "in"` on it.
- Emitted slots are identified by their arena offset appearing in the
  image's bank-2 handle table (bank 2 is the host-visible set; the
  builder gives each emitted slot its own offset).

## Wire shape, verified by test_ane_session_plan

Scenario: names a,b,c over one cached `add` program (inputs at bind
positions 0,1; output at 0), plan `x,w -> a -> mid -> b -> out` with
`w` also feeding b, `out` emitted:

- `OK PLAN <file> 2` -- two borrows: `b in0 <- a out0` (the mid edge)
  and `b in1 <- a in1` (the w broadcast).
- `CALL a` wires both input tiles, answers 0 bytes (mid carried).
- `CALL b` wires no input, answers the emitted tile.
- Every BO_INIT is matched by exactly one BO_FREE at QUIT -- PLAN
  borrows, never allocates.

A second scenario emits `v` (produced and consumed twice): `a`'s reply
still answers the v tile, `b`'s CALL wires it once, `c` borrows `b`'s
input; three borrows total.

## Refusals (each marks the session failed, records nothing)

- `bad-image`: not a verified ANCP image (wrong size, magic, CRC).
- `not-loaded`: an image program name was never LOADed.
- `bad-surface`: a binding's surface matches no port buffer_id in the
  loaded program -- surfaces resolve as buffer_ids on both load paths
  (the ports.json buffer_id on the m2 path, the bind position on the
  M1-family index path).

## Which bytes are which

As in receipts/2026-12-04-ane-chain-plan-abi: the ANCP image is this
project's own format; the borrow mechanism is the session's LINK
device-carry (zero host copy per edge), and the plan arithmetic is
liveness packing over the spec's value graph.
