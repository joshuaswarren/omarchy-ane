"""wavefront_calls: the callm queued-count n is validated, never trusted.

n is the kernel's report of how many submissions of a burst actually
queued. wavefront_calls sliced batch[n:] with it and multiplied results
by it, so a garbage n broke both core contracts at once:

- negative n: batch[n:] slices from the FRONT, so the tail of an
  already-queued burst re-ran serially — a program executing twice,
  which the docstring rules out ("fatal rather than a re-run, so no
  program executes twice"); the corruption then surfaced as an
  unrelated TypeError inside WavefrontResult's ns sum.
- over-count n (n > len(batch)): fabricated (ns, digest) results for
  handles that never existed, with no serial suffix ever running.
"""

import importlib.util
import unittest
from pathlib import Path

TOOL = Path(__file__).resolve().parent.parent / "tools/ane_wavefront.py"
_spec = importlib.util.spec_from_file_location("ane_wavefront_under_test", TOOL)
wf = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wf)


class LyingSession:
    def __init__(self, n):
        self.n = n
        self.serial = []

    def callm(self, batch):
        return (1000, "d", self.n)

    def call(self, h):
        self.serial.append(h)
        return (7, "serial:" + h)


class WavefrontNGuard(unittest.TestCase):
    HANDLES = ["h1", "h2", "h3"]

    def test_negative_n_raises_by_name_and_never_reruns_a_handle(self):
        sess = LyingSession(-1)
        with self.assertRaises(wf.WavefrontError) as caught:
            wf.wavefront_calls(sess, self.HANDLES)
        self.assertIn("n=-1", str(caught.exception))
        self.assertIn("batch of 3", str(caught.exception))
        self.assertEqual(sess.serial, [])  # nothing re-ran serially

    def test_over_count_n_raises_by_name_and_fabricates_nothing(self):
        sess = LyingSession(5)  # 3-handle batch, claims 5 queued
        with self.assertRaises(wf.WavefrontError) as caught:
            wf.wavefront_calls(sess, self.HANDLES)
        self.assertIn("n=5", str(caught.exception))
        self.assertNotIsInstance(caught.exception, TypeError)

    def test_a_bool_n_is_refused_like_any_other_garbage(self):
        sess = LyingSession(True)  # True is an int 1; a bool is still garbage
        with self.assertRaises(wf.WavefrontError):
            wf.wavefront_calls(sess, self.HANDLES)

    def test_full_count_n_reports_every_handle_exactly_once(self):
        sess = LyingSession(3)
        result = wf.wavefront_calls(sess, self.HANDLES)
        self.assertEqual(result.results, [(1000, "d")] * 3)
        self.assertEqual(sess.serial, [])

    def test_partial_count_n_reruns_exactly_the_suffix(self):
        sess = LyingSession(2)
        result = wf.wavefront_calls(sess, self.HANDLES)
        self.assertEqual(result.results[:2], [(1000, "d"), (1000, "d")])
        self.assertEqual(result.results[2], (7, "serial:h3"))
        self.assertEqual(sess.serial, ["h3"])

    def test_zero_count_n_reruns_the_whole_batch_serially(self):
        sess = LyingSession(0)
        result = wf.wavefront_calls(sess, self.HANDLES)
        self.assertEqual(result.results, [(7, "serial:h1"),
                                          (7, "serial:h2"),
                                          (7, "serial:h3")])
        self.assertEqual(sess.serial, self.HANDLES)

    def test_unsupported_probe_path_still_goes_serial(self):
        class NoCallm:
            def call(self, h):
                return (1, "serial:" + h)

        result = wf.wavefront_calls(NoCallm(), ["h1", "h2"])
        self.assertEqual(result.mode, "serial")
        self.assertEqual(len(result.results), 2)


if __name__ == "__main__":
    unittest.main()
