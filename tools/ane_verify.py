#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""Decode multi-token verification: K candidate tokens through the
engine as one S-row batch, per-row picks compared against the draft.

The decode wall is per-call latency, not math: at S<=8 every row rides
the same PROCEDURE_CALL, so verifying K candidate continuations costs
one layer pass instead of K. The verifier packs each candidate's row,
runs one call, splits the output surface back into K rows, and takes a
per-row pick (greedy argmax by default); accepted tokens are the longest
prefix matching the draft, plus the verifier's own pick at the first
mismatch (the standard speculative-decode bonus token).

    v = Verifier(session, handle, in_sid, out_sid, pick=argmax_fp16)
    out = v.verify(draft_tokens, [row_bytes_t0, ..., row_bytes_tK])
    out.accepted   # draft tokens confirmed
    out.bonus      # verifier pick past the match point, or None
    out.accepted + [out.bonus]  # tokens to emit this step

Wiring point for the MTP/speculative driver (tools/qwen4-mtp): the
draft head proposes K tokens, Verifier batches them through the target
stack in one call, and the loop resumes drafting from accepted+bonus.
K is bounded 1..8 - the resident IO fan-in limit - and the caller sizes
the program's row pitch.
"""

import math
import struct

from ane_chain import ANE_H18_RES_MAX_USER_IO, ChainError

VERIFY_K_MAX = 8


def argmax_fp16(row):
    """Greedy pick over one row of little-endian fp16 logits."""
    if not row or len(row) % 2:
        # An empty row crashes max() instead of refusing like every
        # other malformed input here, and an odd length drops the last
        # byte and reads a wrong logits row.
        raise ChainError("verify row must be a non-empty even byte count, "
                         "got %d" % len(row))
    vals = struct.unpack("<%de" % (len(row) // 2), row)
    if any(math.isnan(v) for v in vals):
        # NaN logits are corrupted engine output, not a pick: a leading
        # NaN makes max() return NaN and index() raises a bare
        # ValueError (NaN != NaN), and a NaN anywhere else silently
        # biases the argmax.
        raise ChainError("verify row carries a NaN logit")
    return vals.index(max(vals))


def accept_prefix(draft, picks):
    """Longest prefix of picks matching draft, plus the bonus pick at
    the first mismatch. Returns (accepted, bonus): accepted is the list
    of confirmed draft tokens, bonus the verifier's pick right after
    them (None when every candidate matched - the next pick was never
    produced)."""
    n = 0
    for want, got in zip(draft, picks):
        if got != want:
            break
        n += 1
    bonus = picks[n] if n < len(picks) else None
    return list(draft[:n]), bonus


def rows_pack(rows):
    """K equal-length rows -> one S-row input payload."""
    if not rows:
        raise ChainError("verify needs at least one row")
    n = len(rows[0])
    if any(len(r) != n for r in rows):
        raise ChainError("all verify rows must be the same length")
    return b"".join(rows)


def rows_unpack(buf, k):
    """One S-row output -> k equal rows."""
    if k < 1 or len(buf) % k:
        raise ChainError("verify output of %d bytes does not split "
                         "into %d rows" % (len(buf), k))
    n = len(buf) // k
    return [buf[i * n:(i + 1) * n] for i in range(k)]


class VerifyOutcome:
    def __init__(self, accepted, bonus, picks, ns, digest):
        self.accepted = accepted
        self.bonus = bonus
        self.picks = picks
        self.ns = ns
        self.digest = digest


class Verifier:
    """Batch-K verify over one resident call: the program's input
    surface takes K rows, its output returns K rows."""

    def __init__(self, session, handle, in_sid, out_sid, out_len,
                 pick=argmax_fp16):
        self.session = session
        self.handle = handle
        self.in_sid = in_sid
        self.out_sid = out_sid
        self.out_len = out_len
        self.pick = pick

    def verify(self, draft, rows):
        """draft: K candidate token ids; rows: K input rows (one per
        candidate). Runs one call and returns VerifyOutcome."""
        k = len(draft)
        if not 1 <= k <= VERIFY_K_MAX or len(rows) != k:
            raise ChainError(
                "verify needs 1..%d candidates with one row each"
                % VERIFY_K_MAX)
        if k > ANE_H18_RES_MAX_USER_IO:
            raise ChainError("verify needs <= %d candidates"
                             % ANE_H18_RES_MAX_USER_IO)
        ns, digest, outs = self.session.call_multi(
            self.handle, [(self.in_sid, rows_pack(rows))],
            [(self.out_sid, self.out_len)])
        row_out = rows_unpack(outs[0], k)
        picks = [self.pick(r) for r in row_out]
        accepted, bonus = accept_prefix(draft, picks)
        return VerifyOutcome(accepted, bonus, picks, ns, digest)
