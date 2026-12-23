#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""ANE_SESSION_CPUS confines the session child, and only the child (tools/ane_session_cpus.py).

A fake session prints the CPUs it may run on. No device.
"""
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS / "qwen4"))

from ane_session_cpus import ENV, parse_cpu_list, requested_cpus, spawn_mask  # noqa: E402
from qwen_prog_run import ResidentSession  # noqa: E402
from session_mlp import Session  # noqa: E402

FAKE = "#!/usr/bin/env python3\nimport os\nprint(' '.join(str(c) for c in sorted(os.sched_getaffinity(0))), flush=True)\n"


class ParseCpuList(unittest.TestCase):
    def test_lists_and_ranges(self):
        self.assertEqual(parse_cpu_list("2-5"), frozenset({2, 3, 4, 5}))
        self.assertEqual(parse_cpu_list("4,5"), frozenset({4, 5}))
        self.assertEqual(parse_cpu_list("2-3,8"), frozenset({2, 3, 8}))
        self.assertEqual(parse_cpu_list("7"), frozenset({7}))
        self.assertEqual(parse_cpu_list("3-3"), frozenset({3}))

    def test_malformed_text_is_refused(self):
        for text in ("", "a", "2-", "-2", "2--3", "5-2", "2,", ",2", "2 3", " 2", "2-3-4", "+2", "0x2", "\u00b2", "\u0669"):
            with self.assertRaises(ValueError, msg=repr(text)):
                parse_cpu_list(text)

    def test_unset_and_empty_ask_for_nothing(self):
        self.assertIsNone(requested_cpus({}))
        self.assertIsNone(requested_cpus({ENV: ""}))
        self.assertEqual(requested_cpus({ENV: "2-3"}), frozenset({2, 3}))


@unittest.skipUnless(hasattr(os, "sched_getaffinity"), "needs sched_getaffinity")
class SpawnedSessionMask(unittest.TestCase):
    def setUp(self):
        self.have = os.sched_getaffinity(0)
        self.old = os.environ.pop(ENV, None)
        self.tmp = tempfile.TemporaryDirectory()
        self.fake = Path(self.tmp.name) / "fake-session"
        self.fake.write_text(FAKE)
        self.fake.chmod(self.fake.stat().st_mode | stat.S_IXUSR)

    def tearDown(self):
        os.environ.pop(ENV, None)
        if self.old is not None:
            os.environ[ENV] = self.old
        os.sched_setaffinity(0, self.have)
        self.tmp.cleanup()

    def child_cpus(self, launcher):
        if launcher == "qwen4":
            session = Session(str(self.fake), lock=str(Path(self.tmp.name) / "lock"))
        else:
            session = ResidentSession(self.fake, Path(self.tmp.name) / "work", 10)
        try:
            line = session.proc.stdout.readline().decode().strip()
            session.proc.wait(timeout=10)
        finally:
            session.proc.stdin.close()
            session.proc.stdout.close()
            if launcher != "qwen4":
                session.log.close()
        return {int(c) for c in line.split()}

    def pair(self):
        if len(self.have) < 2:
            self.skipTest("needs two allowed CPUs")
        return sorted(self.have)[-2:]

    def test_unset_leaves_the_child_on_the_callers_mask(self):
        for launcher in ("qwen4", "resident"):
            self.assertEqual(self.child_cpus(launcher), set(self.have), launcher)

    def test_the_child_gets_the_named_cpus_and_the_caller_keeps_its_own(self):
        a, b = self.pair()
        os.environ[ENV] = f"{a},{b}"
        for launcher in ("qwen4", "resident"):
            self.assertEqual(self.child_cpus(launcher), {a, b}, launcher)
            self.assertEqual(os.sched_getaffinity(0), self.have, launcher)

    def test_one_cpu(self):
        a = sorted(self.have)[0]
        os.environ[ENV] = str(a)
        self.assertEqual(self.child_cpus("qwen4"), {a})
        self.assertEqual(os.sched_getaffinity(0), self.have)

    def test_a_cpu_outside_the_callers_mask_stops_the_launch(self):
        outside = next(c for c in range(4096) if c not in self.have)
        os.environ[ENV] = f"{sorted(self.have)[0]},{outside}"
        for launcher in ("qwen4", "resident"):
            with self.assertRaises(SystemExit, msg=launcher) as caught:
                self.child_cpus(launcher)
            self.assertIn(str(outside), str(caught.exception))
            self.assertEqual(os.sched_getaffinity(0), self.have, launcher)

    def test_a_malformed_list_stops_the_launch(self):
        for text in ("2-", "cpus", "5-2"):
            os.environ[ENV] = text
            with self.assertRaises(SystemExit, msg=text):
                self.child_cpus("qwen4")
            self.assertEqual(os.sched_getaffinity(0), self.have, text)

    def test_the_callers_mask_comes_back_when_the_spawn_fails(self):
        a, b = self.pair()
        with self.assertRaises(RuntimeError):
            with spawn_mask({ENV: f"{a},{b}"}) as cpus:
                self.assertEqual(cpus, frozenset({a, b}))
                self.assertEqual(os.sched_getaffinity(0), {a, b})
                raise RuntimeError("spawn failed")
        self.assertEqual(os.sched_getaffinity(0), self.have)


if __name__ == "__main__":
    unittest.main()
