#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren

"""tools/ane_wavefront.py: callm batches submit in order, batching falls
back to serial calls when the kernel lacks the verb, a partial burst
re-runs the rest serially, and parallel_wavefront keeps one burst chain
per engine on its own thread."""

import errno
import struct
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import ane_chain
import ane_wavefront
from ane_chain import AccelResident, ChainError, Resident
from ane_wavefront import plan_wavefront, parallel_wavefront, wavefront_calls


class CallmDev:
    """Debugfs dev that answers callm; records every verb written."""

    def __init__(self, callm_error=None, callm_n=None):
        self.writes = []
        self.callm_error = callm_error
        self.callm_n = callm_n
        self.ns = 100

    def open(self, path, flags):
        return 7

    def close(self, fd):
        pass

    def write(self, fd, data):
        self.writes.append(data.decode().strip())
        toks = data.decode().strip().split()
        if toks[0] == "callm":
            if self.callm_error is not None:
                raise self.callm_error
            n = self.callm_n if self.callm_n is not None \
                else len(toks) - 1
            self._reply = ("ns=%d digest=%016x n=%d\n"
                           % (self.ns, 0xAB, n)).encode()
        elif toks[0] == "call":
            self._reply = b"ns=10 digest=00000000000000ab\n"

    def read(self, fd, size):
        reply, self._reply = self._reply, b""
        return reply

    def pin(self, mem):
        return id(mem)


def _res(dev):
    return Resident("eng0", dev).open()


def test_plan_wavefront_chunks_in_order():
    hs = list(range(40))
    bursts = plan_wavefront(hs)
    assert [len(b) for b in bursts] == [16, 16, 8]
    assert [h for b in bursts for h in b] == hs
    assert plan_wavefront(hs, 4) == [hs[i:i + 4] for i in range(0, 40, 4)]
    with pytest.raises(ChainError):
        plan_wavefront(hs, 17)


def test_callm_verb_roundtrip():
    dev = CallmDev()
    res = _res(dev)
    ns, digest, n = res.callm([0x1111, 0x2222])
    assert (n, digest) == (2, 0xAB)
    assert dev.writes == ["callm 0000000000001111 0000000000002222"]
    with pytest.raises(ChainError):
        res.callm([])
    with pytest.raises(ChainError):
        res.callm(list(range(17)))


def test_wavefront_uses_callm_bursts():
    dev = CallmDev()
    res = _res(dev)
    out = wavefront_calls(res, list(range(1, 19)))
    assert out.mode == "callm"
    assert len(out.results) == 18
    assert sum(1 for w in dev.writes if w.startswith("callm")) == 2


def test_wavefront_serial_fallback_on_old_kernel():
    dev = CallmDev(callm_error=OSError(errno.EINVAL, "unknown verb"))
    res = _res(dev)
    out = wavefront_calls(res, [1, 2, 3])
    assert out.mode == "serial"
    assert len(out.results) == 3
    assert [w for w in dev.writes if w.startswith("call ")] == \
        ["call %016x" % h for h in (1, 2, 3)]


def test_wavefront_no_callm_attr_goes_serial():
    class PlainSession:
        def __init__(self):
            self.calls = []

        def call(self, h):
            self.calls.append(h)
            return (10, 0xAB)

    s = PlainSession()
    out = wavefront_calls(s, [1, 2])
    assert out.mode == "serial" and s.calls == [1, 2]


def test_wavefront_partial_burst_finishes_serially():
    dev = CallmDev(callm_n=1)
    res = _res(dev)
    out = wavefront_calls(res, [1, 2, 3])
    assert out.mode == "callm"
    assert len(out.results) == 3
    assert [w for w in dev.writes if w.startswith("call ")] == \
        ["call %016x" % h for h in (2, 3)]


def test_wavefront_mid_run_callm_failure_propagates():
    class Flaky(CallmDev):
        def write(self, fd, data):
            if sum(1 for w in self.writes if w.startswith("callm")) == 1:
                raise OSError(errno.EIO, "mid-run failure")
            super().write(fd, data)

    res = _res(Flaky())
    with pytest.raises(OSError):
        wavefront_calls(res, list(range(20)))


def test_wavefront_partial_then_serial_error_is_fatal():
    """A serial EINVAL on a partial burst's suffix is post-submission:
    it must propagate, not fall into the serial whole-batch re-run
    (which would execute the burst's members a second time)."""

    class PartialThenBadCall(CallmDev):
        def __init__(self):
            super().__init__(callm_n=1)
            self.executed = []

        def write(self, fd, data):
            toks = data.decode().split()
            if toks[0] == "callm":
                self.executed += [int(t, 16)
                                  for t in toks[1:1 + self.callm_n]]
            elif toks[0] == "call":
                self.executed.append(int(toks[1], 16))
                raise OSError(errno.EINVAL, "serial call refused")
            super().write(fd, data)

    dev = PartialThenBadCall()
    res = _res(dev)
    with pytest.raises(OSError):
        wavefront_calls(res, [1, 2, 3])
    # Handle 1 submitted inside the burst; handle 2's serial attempt is
    # the only serial submission - no member is executed twice.
    assert dev.executed == [1, 2]


def test_parallel_wavefront_reports_completed_engines():
    """One engine's failure must not hide the other's completion:
    WavefrontError names the dead engine and carries per-engine
    results so a caller retries only the failed side."""
    bad = CallmDev(callm_error=OSError(errno.EIO, "engine dead"))
    good = CallmDev()
    with pytest.raises(ane_wavefront.WavefrontError) as ei:
        parallel_wavefront([_res(bad), _res(good)], [[1, 2], [3, 4]])
    err = ei.value
    assert isinstance(err, ChainError)
    assert err.engine == 0
    assert isinstance(err.errors[0][1], OSError)
    assert err.results[0] is None
    assert isinstance(err.results[1], ane_wavefront.WavefrontResult)
    assert len(err.results[1].results) == 2


def test_parallel_wavefront_one_thread_per_engine():
    devs = [CallmDev(), CallmDev()]
    res = [_res(d) for d in devs]
    out = parallel_wavefront(res, [[1, 2], [3]])
    assert [o.mode for o in out] == ["callm", "callm"]
    assert devs[0].writes == ["callm 0000000000000001 0000000000000002"]
    assert devs[1].writes == ["callm 0000000000000003"]
    with pytest.raises(ChainError):
        parallel_wavefront(res, [[1]])


class AccelCallmDev:
    """A /dev/accel/accelN fake: the CALLM ioctl answers done=n with a
    packed latency/digest, CALL_ONE records the handle. callm_errno
    makes the CALLM ioctl fail like a pre-ioctl-6 kernel."""

    def __init__(self, callm_errno=None):
        self.ioctls = []
        self.calls = []
        self.callm_errno = callm_errno

    def open(self, path, flags):
        return 11

    def close(self, fd):
        pass

    def pin(self, mem):
        return id(mem)

    def ioctl(self, fd, req, buf):
        self.ioctls.append(req)
        if req == ane_chain.DRM_IOCTL_ACCEL_CALLM:
            if self.callm_errno is not None:
                raise OSError(self.callm_errno, "callm refused")
            n = struct.unpack_from("<I", buf, 8)[0]
            struct.pack_into("<QQII", buf, 144, 900 * n, 0xAB ^ n, n, 0)
        elif req == ane_chain.DRM_IOCTL_ACCEL_CALL_ONE:
            self.calls.append(struct.unpack_from("<Q", buf, 8)[0])
            struct.pack_into("<QQ", buf, 16, 50, 0xAB)


def _accel(dev):
    return AccelResident("/dev/accel/accel0", dev).open()


def test_wavefront_accel_uses_callm_ioctl():
    """An accel session with ioctl 6 batches through the kernel's
    front-loaded burst, chunked at ANE_H18_RES_CALLM_MAX."""
    dev = AccelCallmDev()
    out = wavefront_calls(_accel(dev), list(range(1, 19)))
    assert out.mode == "callm"
    assert len(out.results) == 18
    assert dev.ioctls == [ane_chain.DRM_IOCTL_ACCEL_CALLM] * 2
    assert dev.calls == []


def test_wavefront_accel_serial_fallback_on_old_kernel():
    """A kernel without ioctl 6 EINVALs the CALLM request; the run
    falls back to per-handle CALL_ONE ioctls and reports serial."""
    dev = AccelCallmDev(callm_errno=errno.EINVAL)
    out = wavefront_calls(_accel(dev), [1, 2, 3])
    assert out.mode == "serial"
    assert dev.calls == [1, 2, 3]


def test_parallel_wavefront_invokes_fast_cluster_pin(monkeypatch):
    """parallel_wavefront calls pin_fast_cluster before spawning engine threads."""
    calls = []
    monkeypatch.setattr(ane_wavefront.pcore_mask, "pin_fast_cluster",
                        lambda: calls.append(True) or [0, 7, 8, 9, 10, 11])
    devs = [CallmDev(), CallmDev()]
    out = parallel_wavefront([_res(devs[0]), _res(devs[1])], [[1, 2], [3, 4]])
    assert len(calls) == 1
    assert [w.mode for w in out] == ["callm", "callm"]


def test_wavefront_caches_callm_unsupported_and_runs_all_batches():
    """Once a session EINVALs callm, subsequent calls skip the failing probe,
    and multi-batch serial fallback executes every handle across all batches."""
    dev = AccelCallmDev(callm_errno=errno.EINVAL)
    sess = _accel(dev)
    handles = list(range(1, 20))
    out1 = wavefront_calls(sess, handles)
    assert out1.mode == "serial"
    assert dev.calls == handles
    assert dev.ioctls.count(ane_chain.DRM_IOCTL_ACCEL_CALLM) == 1

    dev.calls.clear()
    out2 = wavefront_calls(sess, [100, 101])
    assert out2.mode == "serial"
    assert dev.calls == [100, 101]
    assert dev.ioctls.count(ane_chain.DRM_IOCTL_ACCEL_CALLM) == 1


def test_parallel_wavefront_pool_reuse_and_opt_out(monkeypatch):
    """Pooled parallel_wavefront reuses its worker across calls and honors ANE_WAVEFRONT_POOL=0."""
    devs = [CallmDev(), CallmDev()]
    res = [_res(d) for d in devs]
    out1 = parallel_wavefront(res, [[1, 2], [3, 4]])
    out2 = parallel_wavefront(res, [[5], [6]])
    assert [o.mode for o in out1] == ["callm", "callm"]
    assert [o.mode for o in out2] == ["callm", "callm"]
    monkeypatch.setenv("ANE_WAVEFRONT_POOL", "0")
    out3 = parallel_wavefront(res, [[7], [8]])
    assert [o.mode for o in out3] == ["callm", "callm"]
    assert parallel_wavefront([], []) == []
    out_single = parallel_wavefront([res[0]], [[9]])
    assert len(out_single) == 1 and out_single[0].mode == "callm"


class LyingSession:
    """callm answers a fixed queued-count n; serial calls are recorded."""

    def __init__(self, n):
        self.n = n
        self.serial = []

    def callm(self, batch):
        return (1000, "d", self.n)

    def call(self, h):
        self.serial.append(h)
        return (7, "serial:" + h)


# --- wavefront_calls validates the callm queued-count n, never trusts it ---
# (moved here from tools/test_ane_wavefront_n.py: CI's pytest job runs tests/
# only, and the tools listing never included that file, so the guards were
# invisible to CI. The bad-n refusal raises ChainError directly — the piece
# does not know its engine index, and a hard-coded WavefrontError(0, ...)
# made a two-engine run blame engine 0 from engine 1's guard.)


def test_negative_n_raises_by_name_and_never_reruns_a_handle():
    sess = LyingSession(-1)
    with pytest.raises(ChainError) as caught:
        wavefront_calls(sess, ["h1", "h2", "h3"])
    assert "n=-1" in str(caught.value)
    assert "batch of 3" in str(caught.value)
    assert sess.serial == []  # nothing re-ran serially


def test_over_count_n_raises_by_name_and_fabricates_nothing():
    sess = LyingSession(5)  # 3-handle batch, claims 5 queued
    with pytest.raises(ChainError) as caught:
        wavefront_calls(sess, ["h1", "h2", "h3"])
    assert "n=5" in str(caught.value)
    assert sess.serial == []


def test_a_bool_n_is_refused_like_any_other_garbage():
    sess = LyingSession(True)  # True is an int 1; a bool is still garbage
    with pytest.raises(ChainError):
        wavefront_calls(sess, ["h1", "h2", "h3"])
    assert sess.serial == []


def test_full_count_n_reports_every_handle_exactly_once():
    sess = LyingSession(3)
    result = wavefront_calls(sess, ["h1", "h2", "h3"])
    assert result.results == [(1000, "d")] * 3
    assert sess.serial == []


def test_partial_count_n_reruns_exactly_the_suffix():
    sess = LyingSession(2)
    result = wavefront_calls(sess, ["h1", "h2", "h3"])
    assert result.results[:2] == [(1000, "d"), (1000, "d")]
    assert result.results[2] == (7, "serial:h3")
    assert sess.serial == ["h3"]


def test_zero_count_n_reruns_the_whole_batch_serially():
    sess = LyingSession(0)
    result = wavefront_calls(sess, ["h1", "h2", "h3"])
    assert result.results == [(7, "serial:h1"), (7, "serial:h2"),
                              (7, "serial:h3")]
    assert sess.serial == ["h1", "h2", "h3"]


def test_unsupported_probe_path_still_goes_serial():
    class NoCallm:
        def call(self, h):
            return (1, "serial:" + h)

    result = wavefront_calls(NoCallm(), ["h1", "h2"])
    assert result.mode == "serial"
    assert len(result.results) == 2


def test_parallel_bad_n_blames_the_right_engine_not_engine_zero():
    """The guard on engine 1 must not report engine 0 (w71's finding)."""
    good, bad = LyingSession(2), LyingSession(-1)
    with pytest.raises(ane_wavefront.WavefrontError) as caught:
        parallel_wavefront([good, bad], [["h1", "h2"], ["h3", "h4"]])
    assert caught.value.engine == 1
    assert "engine 1 failed: callm returned n=-1" in str(caught.value)
    assert "engine 0 failed" not in str(caught.value)
