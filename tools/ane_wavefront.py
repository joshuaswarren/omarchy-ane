#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""Prefill wavefront submission: overlap call submission with in-flight
ANE execution so the per-call launch latency stops gating every program
in a layer.

Today one resident call costs a full serialized round trip (the h18
batched-prefill receipt measured ~300us of firmware-ack floor per
PROCEDURE_CALL regardless of batching). A layer's programs already run
back to back on device-carried LINK borrows, so the host only needs them
submitted: the kernel `callm` verb writes every PROCEDURE_CALL to the
command queue up front and drains the finish events in one wait, which
is exactly "dispatch the wavefront, then collect".

wavefront_calls is the per-engine piece; parallel_wavefront runs one
wavefront per session so a dual-ANE pair keeps dispatching truly in
parallel (each accel minor carries its own engine_lock). Sessions
without callm - every /dev/accel ioctl session today, and debugfs
kernels predating the verb - fall back to serialized call() per handle
and report mode="serial" so receipts name the path honestly.

    from ane_wavefront import wavefront_calls, parallel_wavefront
    res = wavefront_calls(session, [h1, h2, h3])  # one callm burst
    res.mode      # "callm" or "serial"
    res.ns        # submit-to-last-drain time across the run
"""

import errno
import threading

from ane_chain import ANE_H18_RES_CALLM_MAX, ChainError


class WavefrontResult:
    """mode: "callm" (batched) or "serial" (fallback). results: one
    (ns, digest) entry per submitted handle - batched mode spreads the
    burst's aggregate ns over its members and stamps each with the
    batch's xor digest, since the verb returns one digest for all."""

    def __init__(self, mode, results, bursts):
        self.mode = mode
        self.results = results
        self.bursts = bursts
        self.ns = sum(ns for ns, _d in results)


def plan_wavefront(handles, max_batch=ANE_H18_RES_CALLM_MAX):
    """Slice a handle run into callm-sized bursts in order. Order is the
    contract: a wavefront is a FIFO of dependent programs, never a
    re-ordering."""
    if not 1 <= max_batch <= ANE_H18_RES_CALLM_MAX:
        raise ChainError("max_batch must be 1..%d"
                         % ANE_H18_RES_CALLM_MAX)
    return [list(handles[i:i + max_batch])
            for i in range(0, len(handles), max_batch)]


def _callm_unsupported(exc):
    return ((isinstance(exc, OSError)
             and exc.errno in (errno.EINVAL, errno.ENOTTY, errno.ENOSYS))
            or isinstance(exc, AttributeError))


def wavefront_calls(session, handles, max_batch=ANE_H18_RES_CALLM_MAX):
    """Submit every handle in order as callm bursts of <= max_batch.
    The first burst doubles as the support probe: a kernel without the
    verb EINVALs the write and the whole run re-submits serially (the
    refused burst queued nothing - cmd_body reports the refusal per
    submit, so a partial burst is not silently dropped)."""
    results = []
    batches = plan_wavefront(handles, max_batch)
    for bi, batch in enumerate(batches):
        if hasattr(session, "callm"):
            try:
                ns, digest, n = session.callm(batch)
                results += [(ns, digest)] * n
                if n < len(batch):
                    # Partial batch: the rest never queued, run them
                    # serially so every handle is accounted for.
                    for h in batch[n:]:
                        results.append(session.call(h))
                continue
            except Exception as exc:
                if bi != 0 or not _callm_unsupported(exc):
                    raise
        for h in batch:
            results.append(session.call(h))
        return WavefrontResult("serial", results, len(batches))
    return WavefrontResult("callm", results, len(batches))


def parallel_wavefront(sessions, handles_per_engine,
                      max_batch=ANE_H18_RES_CALLM_MAX):
    """One wavefront per session on its own thread. Per-device
    engine_locks mean two minors really do submit and execute in
    parallel; the tail cost is the slower engine's burst chain.
    handles_per_engine[e] may be empty. Returns [WavefrontResult]."""
    if len(sessions) != len(handles_per_engine):
        raise ChainError("sessions and handle lists must line up")
    out = [None] * len(sessions)
    errors = []

    def work(i):
        try:
            out[i] = wavefront_calls(sessions[i],
                                     handles_per_engine[i], max_batch)
        except Exception as exc:
            errors.append((i, exc))

    threads = [threading.Thread(target=work, args=(i,))
               for i in range(len(sessions))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if errors:
        i, exc = errors[0]
        raise ChainError("wavefront on engine %d failed: %s" % (i, exc))
    return out
