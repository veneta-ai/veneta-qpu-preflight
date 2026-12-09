# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 VENETA Inc.
"""The queue warning.  Synthetic values only."""
import unittest

from veneta_qpu_preflight import PASS, WARN, Thresholds, check_properties, queue_warning

from . import synthetic as syn


class QueueWarning(unittest.TestCase):
    def test_defaults(self):
        t = Thresholds()
        self.assertEqual((t.queue_wait_warn_hours, t.queue_pending_jobs_warn), (12.0, 100))

    def test_count_alone(self):
        below = queue_warning(99)
        self.assertEqual((below.verdict, below.basis, below.expected_wait_hours), (PASS, "count", None))
        self.assertIn("based on the count alone", below.reason)
        at = queue_warning(100)
        self.assertEqual(at.verdict, WARN)
        self.assertIn("based on the count alone", at.reason)
        self.assertIn("embed the probe", at.reason)
        self.assertEqual(queue_warning(40, pending_jobs_warn=40).verdict, WARN)
        self.assertEqual(queue_warning(0).verdict, PASS)

    def test_with_an_estimate(self):
        # 200 jobs x 180 s = 10 h, under the 12 h default
        r = queue_warning(200, 180)
        self.assertEqual((r.verdict, r.basis), (PASS, "estimate"))
        self.assertAlmostEqual(r.expected_wait_hours, 10.0)
        # 300 jobs x 180 s = 15 h
        r = queue_warning(300, 180)
        self.assertEqual(r.verdict, WARN)
        self.assertIn("15.0 h", r.reason)
        self.assertIn("your estimate", r.reason)
        self.assertEqual(queue_warning(300, 180, wait_warn_hours=24).verdict, PASS)
        # exactly at the limit is not above it
        self.assertEqual(queue_warning(240, 180).verdict, PASS)
        # an estimate overrides the count rule: many short jobs
        self.assertEqual(queue_warning(5000, 1).verdict, PASS)
        self.assertEqual(r.to_dict()["expected_wait_hours"], 15.0)

    def test_bad_input(self):
        for bad in (-1, 1.5, None, True):
            with self.assertRaises(ValueError):
                queue_warning(bad)
        with self.assertRaises(ValueError):
            queue_warning(10, -5)
        with self.assertRaises(ValueError):
            queue_warning(10, wait_warn_hours=0)

    def test_in_the_plan_check(self):
        plain = check_properties(syn.properties(), syn.plan(), now=syn.FRESH_NOW)
        self.assertEqual(plain.verdict, PASS)
        self.assertNotIn("queue", plain.to_dict())
        busy = check_properties(syn.properties(), syn.plan(), now=syn.FRESH_NOW, pending_jobs=250)
        self.assertEqual(busy.verdict, WARN)
        self.assertTrue(busy.passed)
        self.assertIn("queue: 250 pending jobs", busy.format_text())
        self.assertEqual(busy.to_dict()["queue"]["verdict"], WARN)
        quiet = check_properties(syn.properties(), syn.plan(), now=syn.FRESH_NOW, pending_jobs=3, seconds_per_job=60)
        self.assertEqual(quiet.verdict, PASS)
        self.assertIn("queue: expected wait 0.1 h", quiet.format_text())
        th = Thresholds(queue_wait_warn_hours=0.01)
        self.assertEqual(
            check_properties(syn.properties(), syn.plan(), now=syn.FRESH_NOW, pending_jobs=3, seconds_per_job=60, thresholds=th).verdict,
            WARN,
        )
        with self.assertRaises(ValueError):
            check_properties(syn.properties(), syn.plan(), now=syn.FRESH_NOW, seconds_per_job=60)


if __name__ == "__main__":
    unittest.main()
