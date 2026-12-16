# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 VENETA Inc.
"""Dates after the moment of the check.  Synthetic values only.

The properties file is dated syn.LAST_UPDATE (2030-01-01 00:00 UTC).
"""
import contextlib
import copy
import datetime as dt
import io
import json
import os
import tempfile
import unittest

import numpy as np

from veneta_qpu_preflight import (
    FAIL,
    PASS,
    WARN,
    ProbeThresholds,
    Thresholds,
    build_probe_circuits,
    check_properties,
    post_check,
    read_probe,
)
from veneta_qpu_preflight.cli import main

from . import synthetic as syn

try:
    from qiskit.primitives import StatevectorSampler

    HAVE_QISKIT = True
except ImportError:  # pragma: no cover
    HAVE_QISKIT = False

BEFORE_26H = "2029-12-30T22:00:00+00:00"      # 26 h before the date of the file
BEFORE_3MIN = "2029-12-31T23:57:00+00:00"     # 3 min before it
FILE_REASON = (
    "the calibration is dated 2030-01-01 00:00+00:00, 26.0 h after the time of the check "
    "(2029-12-30 22:00+00:00); check the clock or the file"
)


def warns(result):
    return [(f.subject(), f.reason) for part in result.parts for f in part.of_level(WARN)]


def redate_entry(props, name, qubits, date):
    return syn.set_date(props, name, qubits, date)


class FutureDatedCalibration(unittest.TestCase):
    def test_file_dated_after_the_check_is_a_warn(self):
        r = check_properties(syn.properties(), syn.plan(), now=BEFORE_26H)
        self.assertAlmostEqual(r.calibration_age_hours, -26.0)
        self.assertEqual([(f.level, f.reason) for f in r.calibration_findings], [(WARN, FILE_REASON)])
        # entries dated with the file are covered by the finding about the file
        self.assertEqual(warns(r), [])
        self.assertEqual(r.verdict, WARN)
        self.assertTrue(r.passed)
        self.assertIn("WARN: " + FILE_REASON, r.format_text())

    def test_skew_within_the_tolerance_gives_no_finding(self):
        r = check_properties(syn.properties(), syn.plan(), now=BEFORE_3MIN)
        self.assertEqual((r.verdict, r.calibration_findings, warns(r)), (PASS, [], []))

    def test_tolerance_is_a_threshold(self):
        r = check_properties(syn.properties(), syn.plan(), now=BEFORE_3MIN,
                             thresholds=Thresholds(future_date_tolerance_minutes=1))
        self.assertEqual(r.verdict, WARN)
        self.assertEqual(
            r.calibration_findings[0].reason,
            "the calibration is dated 2030-01-01 00:00+00:00, 3 min after the time of the check "
            "(2029-12-31 23:57+00:00); check the clock or the file",
        )
        off = check_properties(syn.properties(), syn.plan(), now=BEFORE_26H,
                               thresholds=Thresholds(future_date_tolerance_minutes=None))
        self.assertEqual((off.verdict, off.calibration_findings), (PASS, []))
        self.assertEqual(Thresholds().future_date_tolerance_minutes, 5.0)

    def test_independent_of_the_age_limits_and_never_a_fail(self):
        th = Thresholds(max_calibration_age_hours=None, max_entry_age_hours=None, stale_is_failure=True)
        r = check_properties(syn.properties(), syn.plan(), now=BEFORE_26H, thresholds=th)
        self.assertEqual([(f.level, f.reason) for f in r.calibration_findings], [(WARN, FILE_REASON)])
        self.assertEqual(r.verdict, WARN)

    def test_entry_dated_after_the_check(self):
        props = redate_entry(syn.properties(), "rzz", [1, 2], "2030-01-01T08:00:00+00:00")
        r = check_properties(props, syn.plan(), now=syn.FRESH_NOW)      # the file is 6 h old
        self.assertEqual(r.calibration_findings, [])
        self.assertEqual(
            warns(r),
            [("coupler (1, 2)", "rzz gate_error dated 2030-01-01 08:00+00:00, 2.0 h after the time of the check "
                                "(2030-01-01 06:00+00:00); check the clock or the file")],
        )
        self.assertEqual(r.verdict, WARN)

    def test_entry_later_than_a_file_that_is_ahead_too(self):
        props = redate_entry(syn.properties(), "cz", [0, 1], "2030-01-01T02:00:00+00:00")
        r = check_properties(props, syn.plan(), now=BEFORE_26H)
        self.assertEqual([f.reason for f in r.calibration_findings], [FILE_REASON])
        self.assertEqual(
            warns(r),
            [("coupler (0, 1)", "cz gate_error dated 2030-01-01 02:00+00:00, 28.0 h after the time of the check "
                                "(2029-12-30 22:00+00:00); check the clock or the file")],
        )

    def test_qubit_entry_and_json(self):
        props = copy.deepcopy(syn.properties())
        for e in props["qubits"][3]:
            if e["name"] == "readout_error":
                e["date"] = "2030-01-01T07:00:00+00:00"
        r = check_properties(props, syn.plan(), now=syn.FRESH_NOW)
        self.assertEqual([s for s, _ in warns(r)], ["qubit 3"])
        record = r.to_dict()
        self.assertEqual(record["thresholds"]["future_date_tolerance_minutes"], 5.0)
        self.assertEqual(record["parts"][0]["warn"][0]["qubit"], 3)
        self.assertIn("60 min after the time of the check", record["parts"][0]["warn"][0]["reason"])

    def test_post_check_flags_execution_properties_dated_after_the_execution(self):
        r = post_check(syn.properties(), syn.properties(), syn.plan(), executed_at=BEFORE_26H)
        self.assertEqual(r.execution.verdict, WARN)
        self.assertEqual([f.reason for f in r.execution.calibration_findings], [FILE_REASON])


class CommandLine(unittest.TestCase):
    def test_flag(self):
        with tempfile.TemporaryDirectory() as d:
            paths = []
            for name, data in (("p.json", syn.properties()), ("plan.json", syn.plan())):
                path = os.path.join(d, name)
                with open(path, "w", encoding="utf-8") as handle:
                    json.dump(data, handle)
                paths.append(path)
            for extra, verdict in (((), "WARN"), (("--future-date-tolerance-minutes", "none"), "PASS")):
                out = io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                    code = main(paths + ["--now", BEFORE_26H, "--json", *extra])
                self.assertEqual((code, json.loads(out.getvalue())["verdict"]), (0, verdict))


T0 = dt.datetime(2030, 1, 1, 0, 0, tzinfo=dt.timezone.utc)


@unittest.skipUnless(HAVE_QISKIT, "qiskit is not installed")
class FutureDatedProbe(unittest.TestCase):
    def setUp(self):
        circuits, self.d = build_probe_circuits(syn.LINE, seed=2)
        self.samples = StatevectorSampler(seed=np.random.default_rng(11)).run(circuits, shots=500).result()

    def test_measured_after_the_check_is_a_warn(self):
        r = read_probe(self.d, self.samples, measured_at=T0 + dt.timedelta(hours=1), now=T0)
        self.assertTrue(r.response_passed)
        self.assertTrue(r.future_dated)
        self.assertEqual(r.verdict, WARN)
        self.assertFalse(r.passed)
        reason = ("probe dated 2030-01-01T01:00:00+00:00, 60 min after the time of the check "
                  "(2030-01-01T00:00:00+00:00); check the clock or the time given")
        self.assertEqual(r.reasons, [reason])
        self.assertIn("WARN: " + reason, r.format_text())
        self.assertEqual(r.to_dict()["thresholds"]["future_date_tolerance_minutes"], 5.0)

    def test_within_tolerance_or_switched_off(self):
        r = read_probe(self.d, self.samples, measured_at=T0 + dt.timedelta(minutes=4), now=T0)
        self.assertEqual((r.verdict, r.reasons), (PASS, []))
        off = read_probe(self.d, self.samples, measured_at=T0 + dt.timedelta(hours=30), now=T0,
                         thresholds=ProbeThresholds(future_date_tolerance_minutes=None))
        self.assertEqual(off.verdict, PASS)

    def test_fail_stays_fail(self):
        r = read_probe(self.d, self.samples, measured_at=T0 + dt.timedelta(hours=1), now=T0,
                       thresholds=ProbeThresholds(pooled_slope_pass=1.5))
        self.assertEqual(r.verdict, FAIL)
        self.assertEqual(len(r.reasons), 2)


if __name__ == "__main__":
    unittest.main()
