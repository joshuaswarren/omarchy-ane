#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Start an ane-session child on the CPUs named by ANE_SESSION_CPUS.

ane-session pins itself to every cpufreq policy that shares the top maximum
(tools/ane_cpu_affinity.h); on the M1 Max that is two clusters, CPUs 2-5 and
6-9, and the scheduler moves the submitting thread between them every few
milliseconds. Measured on the 16-inch M1 Max
(receipts/2026-12-23-m1max-submitter-cluster): a 20-program chain pass takes
1.17 to 1.19 ms of device time while the submitting thread runs in a cluster
whose other cores are quiet, 1.32 to 1.33 ms beside the other work that ran
on that Mac that afternoon, and 1.39 to 1.54 ms beside a process of the test
that copies memory in the same cluster. The same process in the other cluster
changes nothing. Confining the session to the quiet cluster took 8.9 percent
off the wall time of a pass against the eight-CPU mask.

Which cluster is quiet depends on what else runs, so nothing here chooses for
the caller: ANE_SESSION_CPUS is a CPU list (`2-5`, `4,5`, `2-3,8`) and the
session child, with every thread it starts, runs on those CPUs only. The
launching process keeps its own mask. Unset or empty, nothing changes.

The mask is applied to the calling thread for the duration of the spawn and
restored afterwards; the child inherits it, and the session's own pin leaves
a narrower mask alone. A list that is malformed, or that names a CPU outside
the caller's mask, stops the launch with SystemExit: a session that silently
ran somewhere else would spoil the measurement the variable was set for.
"""
from __future__ import annotations

import contextlib
import os

ENV = "ANE_SESSION_CPUS"


def parse_cpu_list(text):
    """`2-5`, `4,5` or `2-3,8` as a frozenset of CPU numbers; ValueError otherwise."""
    cpus = set()
    for part in text.split(","):
        lo, dash, hi = part.partition("-")
        if not (lo.isascii() and lo.isdigit()) or (dash and not (hi.isascii() and hi.isdigit())):
            raise ValueError(f"not a CPU list: {text!r}")
        first, last = int(lo), int(hi) if dash else int(lo)
        if last < first:
            raise ValueError(f"descending range in CPU list: {text!r}")
        cpus.update(range(first, last + 1))
    return frozenset(cpus)


def requested_cpus(environ=None):
    """The CPUs ANE_SESSION_CPUS names, or None when it is unset or empty."""
    text = (os.environ if environ is None else environ).get(ENV, "")
    if not text:
        return None
    return parse_cpu_list(text)


@contextlib.contextmanager
def spawn_mask(environ=None):
    """Hold the calling thread on the requested CPUs while a child is spawned.

    Yields the CPU set, or None when the variable asks for nothing.
    """
    try:
        cpus = requested_cpus(environ)
    except ValueError as error:
        raise SystemExit(f"{ENV}: {error}") from None
    if cpus is None:
        yield None
        return
    if not hasattr(os, "sched_setaffinity"):
        raise SystemExit(f"{ENV} is set and this platform has no sched_setaffinity")
    have = os.sched_getaffinity(0)
    if not cpus <= have:
        raise SystemExit(f"{ENV}: CPUs {sorted(cpus - have)} are outside this process's mask {sorted(have)}")
    os.sched_setaffinity(0, cpus)
    try:
        yield cpus
    finally:
        os.sched_setaffinity(0, have)
