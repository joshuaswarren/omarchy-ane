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
without callm - accel kernels predating the CALLM ioctl, and debugfs
kernels predating the verb - fall back to serialized call() per handle
and report mode="serial" so receipts name the path honestly.

    from ane_wavefront import wavefront_calls, parallel_wavefront
    res = wavefront_calls(session, [h1, h2, h3])  # one callm burst
    res.mode      # "callm" or "serial"
    res.ns        # submit-to-last-drain time across the run
"""

import errno
import os
import threading
import weakref

import pcore_mask
from ane_chain import ANE_H18_RES_CALLM_MAX, ChainError

_CALLM_UNSUPPORTED_SESSIONS: weakref.WeakSet = weakref.WeakSet()
_POOL_LOCK = threading.Lock()
_POOL_IDLE: list = []


class _WavefrontWorker:
    """Reusable daemon worker thread for parallel_wavefront engine slots."""

    def __init__(self):
        self._go = threading.Event()
        self._done = threading.Event()
        self._fn = None
        self._args = ()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        while True:
            self._go.wait()
            self._go.clear()
            fn, args = self._fn, self._args
            self._fn, self._args = None, ()
            try:
                fn(*args)
            finally:
                self._done.set()

    def submit(self, fn, *args):
        self._fn = fn
        self._args = args
        self._done.clear()
        self._go.set()

    def wait(self):
        self._done.wait()


def _pool_enabled(env=None):
    return (os.environ if env is None else env).get("ANE_WAVEFRONT_POOL") != "0"


def _acquire_worker():
    with _POOL_LOCK:
        if _POOL_IDLE:
            return _POOL_IDLE.pop()
    return _WavefrontWorker()


def _release_worker(worker):
    with _POOL_LOCK:
        if len(_POOL_IDLE) < 8:
            _POOL_IDLE.append(worker)


def run_paired(legs, parallel=None):
    """Two legs [(fn, args), (fn, args)] at once: the first on a pooled
    worker, the second inline on the calling thread. Exceptions from
    either leg collect and the first re-raises after both legs settle.
    parallel=False (or ANE_WAVEFRONT_POOL=0) runs both on fresh
    threads.

    The guard catches BaseException, not just Exception: a SystemExit
    or KeyboardInterrupt escaping the worker's fn kills its daemon
    thread, _done still sets in the worker's finally, and releasing
    that corpse deadlocks the next acquire on wait()."""
    if parallel is None:
        parallel = _pool_enabled()
    errors = []

    def guard(fn, args):
        try:
            fn(*args)
        except BaseException as exc:
            errors.append(exc)

    if parallel:
        worker = _acquire_worker()
        try:
            worker.submit(guard, *legs[0])
            guard(*legs[1])
            worker.wait()
        finally:
            if worker._done.is_set():
                _release_worker(worker)
    else:
        threads = [threading.Thread(target=guard, args=leg)
                   for leg in legs]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    if errors:
        raise errors[0]


def parallel_retain_enabled(env=None):
    """On unless ANE_PARALLEL_RETAIN is exactly "0"."""
    return (os.environ if env is None else env).get("ANE_PARALLEL_RETAIN") != "0"


def parallel_retain(engines, jobs, retain_fn, parallel=None):
    """Retain jobs [(key, engine_index, item), ...] with one thread per distinct engine session, each retaining its own jobs in
    their original order, so every engine hands out the same handles as a plain loop would. engines[i] is the session for engine
    index i; the same session behind two indices (a single-engine run) is one thread. Returns {key: (engine_index, handle)}.
    A failure on any engine frees every handle retained so far on every engine, newest first, and raises the first error.
    parallel=False (or ANE_PARALLEL_RETAIN=0) retains one after the other in job order."""
    if parallel is None:
        parallel = parallel_retain_enabled()
    groups = {}
    for key, idx, item in jobs:
        groups.setdefault(id(engines[idx]), []).append((key, idx, item))
    got, retained, errors = {}, {}, []

    def work(gid, group):
        for key, idx, item in group:
            handle = retain_fn(engines[idx], item)
            retained.setdefault(gid, []).append((engines[idx], handle))
            got[key] = (idx, handle)

    def guarded(gid, group):
        try:
            work(gid, group)
        except Exception as exc:
            errors.append(exc)
    if parallel and len(groups) > 1:
        threads = [threading.Thread(target=guarded, args=(g, grp)) for g, grp in groups.items()]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    else:
        for key, idx, item in jobs:
            try:
                work(id(engines[idx]), [(key, idx, item)])
            except Exception as exc:
                errors.append(exc)
                break
    if errors:
        for pairs in retained.values():
            for eng, handle in reversed(pairs):
                try:
                    eng.free(handle)
                except Exception:   # noqa: S110  best effort; the retain error is the one to report
                    pass
        raise errors[0]
    return got


def parallel_free(engines, handles_per_engine, parallel=None):
    """Free handles_per_engine[i] on engines[i], newest first, one thread per distinct engine session (the same session behind two
    indices is one thread), so teardown costs the slower engine's frees and not the sum. Every handle is attempted whatever fails:
    a failed free never leaves the rest behind. Raises the first error after all engines have finished. parallel=False (or
    ANE_PARALLEL_RETAIN=0, the same switch as the loader) frees one engine after the other."""
    if len(engines) != len(handles_per_engine):
        raise ChainError("engines and handle lists must line up")
    if parallel is None:
        parallel = parallel_retain_enabled()
    groups = {}
    for eng, handles in zip(engines, handles_per_engine):
        groups.setdefault(id(eng), (eng, []))[1].extend(handles)
    errors = []

    def work(eng, handles):
        for h in reversed(handles):
            try:
                eng.free(h)
            except Exception as exc:
                errors.append(exc)
    if parallel and len(groups) > 1:
        threads = [threading.Thread(target=work, args=g) for g in groups.values()]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    else:
        for eng, handles in groups.values():
            work(eng, handles)
    if errors:
        raise errors[0]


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
    submit, so a partial burst is not silently dropped). Once a session
    reports callm unsupported, subsequent calls on that session skip
    the failing probe and go straight to serial calls. Any failure
    after submissions have landed - mid-run callm, or a serial call on
    a partial burst's suffix - is fatal rather than a re-run, so no
    program executes twice."""
    results = []
    batches = plan_wavefront(handles, max_batch)
    try_callm = hasattr(session, "callm") and session not in _CALLM_UNSUPPORTED_SESSIONS
    for bi, batch in enumerate(batches):
        if try_callm:
            try:
                ns, digest, n = session.callm(batch)
            except Exception as exc:
                if bi != 0 or not _callm_unsupported(exc):
                    raise
                try:
                    _CALLM_UNSUPPORTED_SESSIONS.add(session)
                except TypeError:
                    pass
                try_callm = False
            else:
                if not isinstance(n, int) or isinstance(n, bool) \
                        or not 0 <= n <= len(batch):
                    # n is the kernel's count of submissions actually queued.
                    # A negative n would slice batch[n:] from the front and
                    # re-run already-queued handles serially (a program
                    # executing twice); an over-count n would fabricate
                    # results for handles that never existed. Both are
                    # fatal by name, never trusted.
                    # ChainError, not a pre-boxed WavefrontError: this piece
                    # does not know its engine index, and a hard-coded 0 made
                    # a two-engine run blame engine 0 from engine 1's guard.
                    # parallel_wavefront wraps it with the right index; a
                    # direct call reports the refusal without an engine claim.
                    raise ChainError(
                        f"callm returned n={n!r} for a batch of "
                        f"{len(batch)} handles")
                results += [(ns, digest)] * n
                # Partial batch: only the suffix past n never queued -
                # run exactly it serially. A failure here is
                # post-submission and propagates.
                for h in batch[n:]:
                    results.append(session.call(h))
                continue
        for h in batch:
            results.append(session.call(h))
    return WavefrontResult("callm" if try_callm else "serial", results, len(batches))


class WavefrontError(ChainError):
    """parallel_wavefront failure. engine is the first failing index,
    errors holds every (index, original_exception) pair, and results is
    the per-engine outcome list: a WavefrontResult where an engine
    finished, None where it failed. Callers can retry only the dead
    side instead of blindly re-running every engine and duplicating the
    completed engine's submissions."""

    def __init__(self, errors, results):
        self.errors = errors
        self.results = results
        self.engine = errors[0][0]
        super().__init__("wavefront on engine %d failed: %s"
                         % (self.engine, errors[0][1]))


def parallel_wavefront(sessions, handles_per_engine,
                      max_batch=ANE_H18_RES_CALLM_MAX):
    """One wavefront per session on its own thread. Per-device
    engine_locks mean two minors really do submit and execute in
    parallel; the tail cost is the slower engine's burst chain.
    handles_per_engine[e] may be empty. Returns [WavefrontResult].
    On failure raises WavefrontError, whose .results shows which
    engines completed."""
    if len(sessions) != len(handles_per_engine):
        raise ChainError("sessions and handle lists must line up")
    if not sessions:
        return []
    pcore_mask.pin_fast_cluster()
    out = [None] * len(sessions)
    errors = []

    def work(i):
        try:
            out[i] = wavefront_calls(sessions[i],
                                     handles_per_engine[i], max_batch)
        except BaseException as exc:   # a corpse released to the pool
            errors.append((i, exc))    # deadlocks the next acquire

    if len(sessions) == 1:
        work(0)
    elif _pool_enabled():
        workers = [_acquire_worker() for _ in range(len(sessions) - 1)]
        try:
            for idx, w in enumerate(workers, start=1):
                w.submit(work, idx)
            work(0)
            for w in workers:
                w.wait()
        finally:
            for w in workers:
                if w._done.is_set():
                    _release_worker(w)
    else:
        threads = [threading.Thread(target=work, args=(i,))
                   for i in range(len(sessions))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    if errors:
        errors.sort(key=lambda pair: pair[0])
        raise WavefrontError(errors, out)
    return out
