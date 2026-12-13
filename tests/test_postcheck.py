# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 VENETA Inc.
"""The execution-time post-check and the execution window.  Synthetic values only."""
import copy
import datetime as dt
import unittest

from veneta_qpu_preflight import (
    CHANGED_FAIL,
    CHANGED_STILL_PASS,
    CHANGED_WARN,
    FAIL,
    PASS,
    UNCHANGED,
    WARN,
    execution_window,
    post_check,
    window_from_spans,
)

from . import synthetic as syn

LATER = "2030-01-01T09:00:00+00:00"   # a recalibration 9 h after syn.LAST_UPDATE


def redated(props, date=LATER):
    """A copy with every date, and the date of the whole, set to ``date``."""
    out = copy.deepcopy(props)
    out["last_update_date"] = date
    for g in out["gates"]:
        for p in g["parameters"]:
            p["date"] = date
    for entries in out["qubits"]:
        for e in entries:
            e["date"] = date
    return out


class PostCheck(unittest.TestCase):
    def test_identical_is_unchanged(self):
        r = post_check(syn.properties(), syn.properties(), syn.plan())
        self.assertEqual(r.verdict, UNCHANGED)
        self.assertEqual((r.changes, r.redated), ([], 0))
        self.assertTrue(r.passed)
        # 4 couplers x (cz error, rzz error, cz length) + 5 qubits x (sx, rx, readout, T1, T2)
        self.assertEqual(r.entries_compared, 4 * 3 + 5 * 5)
        self.assertIn("post-check: UNCHANGED", r.format_text())

    def test_error_not_a_number_in_one_direction_is_a_change(self):
        # the check keeps a value that is not a number over a number for the two directions
        # of a coupler; the comparison does the same, whichever direction is listed first
        for first in (False, True):
            after = copy.deepcopy(syn.properties())
            reverse = {"gate": "cz", "qubits": [2, 1], "name": "cz2_1",
                       "parameters": [{"name": "gate_error", "unit": "", "value": float("nan"), "date": syn.LAST_UPDATE}]}
            if first:
                after["gates"].insert(0, reverse)
            else:
                after["gates"].append(reverse)
            r = post_check(syn.properties(), after, syn.plan())
            self.assertEqual(r.execution.verdict, FAIL)
            self.assertEqual(r.verdict, CHANGED_FAIL)
            self.assertEqual([(c.coupler, c.entry) for c in r.changes], [((1, 2), "cz gate_error")])
            self.assertTrue(r.changes[0].new != r.changes[0].new)       # nan

    def test_length_not_a_number_in_one_direction_is_ignored_as_in_the_check(self):
        after = copy.deepcopy(syn.properties())
        after["gates"].append({"gate": "cz", "qubits": [2, 1], "name": "cz2_1",
                               "parameters": [{"name": "gate_length", "unit": "ns", "value": float("nan"),
                                               "date": syn.LAST_UPDATE}]})
        self.assertEqual(post_check(syn.properties(), after, syn.plan()).verdict, UNCHANGED)

    def test_bad_times_name_the_argument(self):
        with self.assertRaisesRegex(ValueError, "'submitted_at'"):
            post_check(syn.properties(), syn.properties(), syn.plan(), submitted_at="yesterday")
        with self.assertRaisesRegex(ValueError, "'executed_at'"):
            post_check(syn.properties(), syn.properties(), syn.plan(), executed_at="later")

    def test_recalibrated_with_the_same_values_is_unchanged(self):
        r = post_check(syn.properties(), redated(syn.properties()), syn.plan())
        self.assertEqual(r.verdict, UNCHANGED)
        self.assertEqual(r.redated, r.entries_compared)
        self.assertIn("re-dated with the same value", r.format_text())

    def test_changed_still_pass_reports_old_new_and_dates(self):
        after = redated(syn.set_gate(syn.properties(), "cz", [1, 2], error=0.006))
        r = post_check(syn.properties(), after, syn.plan())
        self.assertEqual(r.verdict, CHANGED_STILL_PASS)
        self.assertEqual(len(r.changes), 1)
        c = r.changes[0]
        self.assertEqual((c.coupler, c.entry, c.old, c.new), ((1, 2), "cz gate_error", 0.004, 0.006))
        self.assertEqual((c.old_date, c.new_date), (syn.LAST_UPDATE, LATER))
        self.assertEqual(r.to_dict()["changes"][0]["coupler"], [1, 2])
        self.assertIn("coupler (1, 2): cz gate_error 0.004 -> 0.006", r.format_text())
        self.assertEqual((r.submission.verdict, r.execution.verdict), (PASS, PASS))

    def test_changed_warn(self):
        after = redated(syn.set_gate(syn.properties(), "rzz", [2, 3], error=0.03))
        r = post_check(syn.properties(), after, syn.plan())
        self.assertEqual(r.verdict, CHANGED_WARN)
        self.assertTrue(r.passed)

    def test_changed_fail(self):
        after = redated(syn.set_qubit(syn.properties(), 4, "readout_error", 0.2))
        r = post_check(syn.properties(), after, syn.plan())
        self.assertEqual(r.verdict, CHANGED_FAIL)
        self.assertFalse(r.passed)
        self.assertEqual([(c.qubit, c.entry) for c in r.changes], [(4, "readout_error")])
        self.assertEqual(r.execution.verdict, FAIL)
        self.assertIn("FAIL: qubit 4: readout error 0.2", r.format_text())

    def test_entry_gone_is_a_change_and_a_fail(self):
        after = redated(syn.set_gate(syn.properties(), "rzz", [0, 1], remove=True))
        r = post_check(syn.properties(), after, syn.plan())
        self.assertEqual(r.verdict, CHANGED_FAIL)
        self.assertEqual([(c.coupler, c.old, c.new) for c in r.changes], [((0, 1), 0.006, None)])
        self.assertIn("-> absent", r.format_text())

    def test_only_the_plans_qubits_and_couplers_count(self):
        small = {"parts": {"a": {"couplers": [[0, 1]], "measured_qubits": [0, 1]}}}
        after = redated(syn.set_gate(syn.properties(), "cz", [3, 4], error=0.2))
        after = syn.set_qubit(after, 4, "readout_error", 0.3)
        self.assertEqual(post_check(syn.properties(), after, small).verdict, UNCHANGED)
        self.assertEqual(post_check(syn.properties(), after, syn.plan()).verdict, CHANGED_FAIL)

    def test_age_at_execution(self):
        r = post_check(syn.properties(), syn.properties(), syn.plan(), executed_at=syn.STALE_NOW)
        self.assertEqual(r.verdict, UNCHANGED)
        self.assertEqual(r.execution.verdict, WARN)           # 40 h old at execution, limit 36 h
        self.assertIn("40.0 h old", r.format_text())
        self.assertEqual(r.to_dict()["executed_at"], syn.STALE_NOW)
        with self.assertRaises(ValueError):
            post_check(syn.properties(), syn.properties(), syn.plan(), executed_at="not a time")


T0 = dt.datetime(2030, 1, 3, 4, 0, tzinfo=dt.timezone.utc)


class Span:
    def __init__(self, start, stop, pubs=None):
        self.start, self.stop = start, stop
        if pubs is not None:
            self.pub_idxs = pubs


class Result:
    def __init__(self, items, spans=None):
        self._items = list(items)
        self.metadata = {"version": 2}
        if spans is not None:
            self.metadata["execution"] = {"execution_spans": spans}

    def __len__(self):
        return len(self._items)

    def __getitem__(self, i):
        return self._items[i]


class Job:
    def __init__(self, metrics=None, result=None, metrics_error=False):
        self._metrics, self._result, self._error = metrics, result, metrics_error
        self.result_calls = 0

    def metrics(self):
        if self._error:
            raise RuntimeError("unreachable")
        return self._metrics or {"timestamps": {"running": "2030-01-01T00:00:00Z"}}

    def result(self):
        self.result_calls += 1
        return self._result


class Window(unittest.TestCase):
    def test_from_result_metadata(self):
        spans = [Span(T0, T0 + dt.timedelta(seconds=40)), Span(T0 + dt.timedelta(seconds=40), T0 + dt.timedelta(seconds=70))]
        w = execution_window(Result([], spans))
        self.assertEqual((w.start, w.stop, w.spans, w.source), (T0, T0 + dt.timedelta(seconds=70), 2, "result metadata"))
        self.assertEqual(w.duration_seconds, 70.0)

    def test_from_a_job(self):
        spans = [{"start": "2030-01-03T04:00:00Z", "stop": "2030-01-03T04:01:00Z"}]
        from_metrics = execution_window(Job(metrics={"execution": {"execution_spans": spans}}))
        self.assertEqual((from_metrics.start, from_metrics.source), (T0, "metrics"))
        job = Job(result=Result([], [Span(T0, T0)]))
        self.assertEqual(execution_window(job).source, "result metadata")   # the running timestamp is not used
        self.assertIsNone(execution_window(job, use_result=False))
        self.assertEqual(job.result_calls, 1)
        self.assertEqual(execution_window(Job(metrics_error=True, result=Result([], [Span(T0, T0)]))).start, T0)

    def test_absent(self):
        self.assertIsNone(execution_window(None))
        self.assertIsNone(execution_window(Result([])))
        self.assertIsNone(execution_window(Job(result=Result([]))))
        self.assertIsNone(execution_window({"timestamps": {}}))
        self.assertIsNone(window_from_spans([]))
        self.assertIsNone(window_from_spans([{"start": None, "stop": None}]))

    def test_restricted_to_pubs(self):
        spans = [Span(T0, T0 + dt.timedelta(minutes=1), [0, 1]), Span(T0 + dt.timedelta(hours=5), T0 + dt.timedelta(hours=5, minutes=1), [2])]
        w = window_from_spans(spans, pubs=[2])
        self.assertEqual((w.start, w.pubs), (T0 + dt.timedelta(hours=5), [2]))
        unknown = window_from_spans([Span(T0, T0)], pubs=[2])           # spans that do not name their PUBs
        self.assertIsNone(unknown.pubs)

    def test_runtime_execution_spans(self):
        try:
            from qiskit_ibm_runtime.execution_span import ExecutionSpans, SliceSpan
        except ImportError:  # pragma: no cover
            self.skipTest("qiskit-ibm-runtime is not installed")
        spans = ExecutionSpans([
            SliceSpan(T0, T0 + dt.timedelta(seconds=30), {0: ((10,), slice(0, 10))}),
            SliceSpan(T0 + dt.timedelta(seconds=30), T0 + dt.timedelta(seconds=90), {1: ((10,), slice(0, 10))}),
        ])
        w = execution_window(Result([], spans))
        self.assertEqual((w.start, w.stop, w.spans), (T0, T0 + dt.timedelta(seconds=90), 2))
        self.assertEqual(execution_window(Result([], spans), pubs=[1]).start, T0 + dt.timedelta(seconds=30))


if __name__ == "__main__":
    unittest.main()
