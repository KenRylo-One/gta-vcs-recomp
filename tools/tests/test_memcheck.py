"""memcheck.py's verdict (GitHub issue 115; docs/ANDROID.md "Speed and memory"): the trend over the second half of the
samples, between the first and the last - not from 0 s, which on a phone with minutes of start-up put the filling
recordings into the "second half".

    python -m unittest discover tools/tests
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import memcheck  # noqa: E402


class Verdict(unittest.TestCase):
    def test_trend(self):
        self.assertAlmostEqual(memcheck.trend([(0, 100), (1, 102), (2, 104), (3, 106)]), 2.0)
        self.assertIsNone(memcheck.trend([(0, 1), (1, 2)]))

    def test_second_half_from_the_first_sample(self):
        # samples from 200 s to 500 s: the half is at 350 s, not at 250
        times = list(range(200, 501, 10))
        self.assertEqual(memcheck.second_half(times), [t for t in times if t >= 350])

    def test_second_half_empty(self):
        self.assertEqual(memcheck.second_half([]), [])


if __name__ == "__main__":
    unittest.main()
