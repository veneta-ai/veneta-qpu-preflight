# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 VENETA Inc.
"""The age of each calibration entry a plan uses.  Synthetic values only.

The properties file is dated LAST_UPDATE (fresh at FRESH_NOW, 6 h later),
while some of the entries it holds keep an older date of their own.
"""
import contextlib
import io
import json
import os
import tempfile
import unittest

from veneta_qpu_preflight import (
    CONTROL,
    FAIL,
    PASS,
    WARN,
    Calibration,
    Thresholds,
    check_plan,
    check_properties,
    parts_from_plan,
)
from veneta_qpu_preflight.cli import main

from . import synthetic as syn

OLD = "2029-12-28T00:00:00+00:00"        # 102 h before FRESH_NOW, 96 h before LAST_UPDATE
SLIGHTLY_OLD = "2029-12-31T12:00:00+00:00"   # 18 h before FRESH_NOW

# A full line plan reads 4 couplers x (cz, rzz) and 5 qubits x (readout, sx, rx, T1, T2).
ENTRIES_USED = 4 * 2 + 5 * 5


def old_coupler(props=None, coupler=(1, 2), gates=("cz", "rzz"), date=OLD):
    props = syn.properties() if props is None else props
    for gate in gates:
        props = syn.set_date(props, gate, list(coupler), date)
    return props


def warns(result):
    return [(f.subject(), f.reason) for part in result.parts for f in part.of_level(WARN)]


class EntryAgeFindings(unittest.TestCase):
    def test_old_entries_warn_although_the_file_is_fresh(self):
        r = check_properties(old_coupler(), syn.plan(), now=syn.FRESH_NOW)
        self.assertAlmostEqual(r.calibration_age_hours, 6.0)
        self.assertEqual(r.calibration_findings, [])
        self.assertEqual(r.verdict, WARN)
        self.assertEqual(r.parts[0].verdict, WARN)
        self.assertEqual(
            warns(r),
            [
                ("coupler (1, 2)", "cz gate_error dated 2029-12-28 00:00+00:00, 102.0 h old (limit 36 h), "
                 "although the calibration is dated 2030-01-01 00:00+00:00"),
                ("coupler (1, 2)", "rzz gate_error dated 2029-12-28 00:00+00:00, 102.0 h old (limit 36 h), "
                 "although the calibration is dated 2030-01-01 00:00+00:00"),
            ],
        )
        ages = r.entry_ages
        self.assertEqual((ages.entries_used, ages.not_dated, ages.older_than_limit), (ENTRIES_USED, 0, 2))
        self.assertEqual(ages.oldest.coupler, (1, 2))
        self.assertAlmostEqual(ages.oldest.age_hours, 102.0)
        self.assertAlmostEqual(ages.median_age_hours, 6.0)
        text = r.format_text()
        self.assertIn("entry ages: 33 of 33 used entries dated | oldest cz gate_error of coupler (1, 2) dated "
                      "2029-12-28 00:00+00:00, 102.0 h old | median 6.0 h | 2 older than 36 h", text)
        self.assertIn("WARN: coupler (1, 2): rzz gate_error dated 2029-12-28 00:00+00:00, 102.0 h old", text)

    def test_stale_is_failure_makes_it_a_fail(self):
        r = check_properties(old_coupler(gates=("rzz",)), syn.plan(), now=syn.FRESH_NOW,
                             thresholds=Thresholds(stale_is_failure=True))
        self.assertEqual(r.verdict, FAIL)
        self.assertEqual([f.coupler for f in r.parts[0].of_level(FAIL)], [(1, 2)])
        self.assertFalse(r.passed)

    def test_control_coupler_is_listed_as_control(self):
        plan = syn.plan(control=[{"coupler": [1, 2], "reason": "kept as a reference"}])
        r = check_properties(old_coupler(gates=("rzz",)), plan, now=syn.FRESH_NOW,
                             thresholds=Thresholds(stale_is_failure=True))
        self.assertEqual(r.verdict, PASS)
        control = r.parts[0].of_level(CONTROL)
        self.assertEqual(len(control), 1)
        self.assertEqual(control[0].control_reason, "kept as a reference")

    def test_no_finding_when_every_entry_is_fresh(self):
        props = old_coupler(date=SLIGHTLY_OLD)
        r = check_properties(props, syn.plan(), now=syn.FRESH_NOW)
        self.assertEqual(r.verdict, PASS)
        self.assertEqual(r.parts[0].findings, [])
        self.assertEqual(r.entry_ages.older_than_limit, 0)
        self.assertAlmostEqual(r.entry_ages.oldest.age_hours, 18.0)

    def test_unused_stale_entries_are_ignored(self):
        props = old_coupler(coupler=(3, 4))
        plan = {"parts": {"main": {"couplers": [[0, 1], [1, 2]], "measured_qubits": [0, 1, 2]}}}
        r = check_properties(props, plan, now=syn.FRESH_NOW)
        self.assertEqual(r.verdict, PASS)
        self.assertEqual(r.entry_ages.older_than_limit, 0)
        self.assertEqual(r.entry_ages.entries_used, 2 * 2 + 3 * 5)

    def test_unmeasured_qubit_readout_is_not_used(self):
        props = syn.properties()
        props["qubits"][2] = [dict(e, date=OLD) if e["name"] == "readout_error" else e for e in props["qubits"][2]]
        plan = {"parts": {"main": {"couplers": [[1, 2]], "measured_qubits": [1]}}}
        self.assertEqual(check_properties(props, plan, now=syn.FRESH_NOW).verdict, PASS)
        plan["parts"]["main"]["measured_qubits"] = [1, 2]
        r = check_properties(props, plan, now=syn.FRESH_NOW)
        self.assertEqual(r.verdict, WARN)
        self.assertEqual([(f.qubit, f.reason.split(" dated")[0]) for f in r.parts[0].findings], [(2, "readout error")])

    def test_entries_as_old_as_the_file_are_left_to_the_calibration_check(self):
        r = check_properties(syn.properties(), syn.plan(), now=syn.STALE_NOW)
        self.assertEqual([f.reason for f in r.calibration_findings], ["the calibration is 40.0 h old (limit 36 h)"])
        self.assertEqual(r.parts[0].findings, [])
        self.assertEqual(r.entry_ages.older_than_limit, ENTRIES_USED)

    def test_shared_entries_are_counted_once_for_the_plan(self):
        plan = {"parts": {"a": {"couplers": [[1, 2]]}, "b": {"couplers": [[1, 2], [2, 3]]}}}
        r = check_properties(old_coupler(), plan, now=syn.FRESH_NOW)
        self.assertEqual(r.parts[0].entry_ages.older_than_limit, 2)
        self.assertEqual(r.parts[1].entry_ages.older_than_limit, 2)
        self.assertEqual(r.entry_ages.older_than_limit, 2)
        self.assertEqual(r.entry_ages.entries_used, 2 * 2 + 3 * 5)   # measured qubits default to the qubits used


class EntryAgeLimit(unittest.TestCase):
    def test_default_and_parameter(self):
        self.assertEqual(Thresholds().max_entry_age_hours, 36.0)
        props = old_coupler()
        self.assertEqual(
            check_properties(props, syn.plan(), now=syn.FRESH_NOW, thresholds=Thresholds(max_entry_age_hours=200.0)).verdict,
            PASS,
        )
        off = check_properties(props, syn.plan(), now=syn.FRESH_NOW, thresholds=Thresholds(max_entry_age_hours=None))
        self.assertEqual(off.verdict, PASS)
        self.assertIsNone(off.entry_ages.older_than_limit)
        self.assertAlmostEqual(off.entry_ages.oldest.age_hours, 102.0)
        self.assertIn("limit off", off.format_text())

    def test_separate_from_the_calibration_limit(self):
        r = check_properties(old_coupler(), syn.plan(), now=syn.FRESH_NOW,
                             thresholds=Thresholds(max_calibration_age_hours=None))
        self.assertEqual(r.verdict, WARN)
        self.assertEqual(len(warns(r)), 2)


class NotDated(unittest.TestCase):
    def test_entry_without_date_is_counted_not_judged(self):
        props = old_coupler(coupler=(1, 2), gates=("rzz",), date=None)
        r = check_properties(props, syn.plan(), now=syn.FRESH_NOW)
        self.assertEqual(r.verdict, PASS)
        self.assertEqual(r.entry_ages.not_dated, 1)
        self.assertEqual(r.entry_ages.dated, ENTRIES_USED - 1)
        self.assertIn("| 1 not dated", r.format_text())

    def test_no_entry_dated(self):
        props = syn.properties()
        for g in props["gates"]:
            for p in g["parameters"]:
                p.pop("date", None)
        for entries in props["qubits"]:
            for e in entries:
                e.pop("date", None)
        r = check_properties(props, syn.plan(), now=syn.FRESH_NOW)
        self.assertEqual(r.verdict, PASS)
        self.assertEqual((r.entry_ages.not_dated, r.entry_ages.oldest, r.entry_ages.median_age_hours), (ENTRIES_USED, None, None))
        self.assertIn("entry ages: 33 used entries, not dated", r.format_text())

    def test_target_source_says_so(self):
        from qiskit.providers.fake_provider import GenericBackendV2
        from qiskit.transpiler import CouplingMap

        backend = GenericBackendV2(num_qubits=5, basis_gates=["cz", "sx", "rz", "x", "id"],
                                   coupling_map=CouplingMap.from_line(5), seed=7)
        cal = Calibration.from_target(backend.target)
        self.assertFalse(cal.entry_dates_available)
        self.assertEqual((cal.two_qubit_error_date, cal.readout_error_date), ({}, {}))
        r = check_plan(cal, parts_from_plan(syn.plan()), now=syn.FRESH_NOW)
        self.assertGreater(r.entry_ages.entries_used, 0)
        self.assertEqual(r.entry_ages.not_dated, r.entry_ages.entries_used)
        self.assertEqual(r.entry_ages.note, "a Target carries no entry dates")
        self.assertIn("not dated (a Target carries no entry dates)", r.format_text())
        self.assertEqual(r.parts[0].of_level(WARN), [])


class CalibrationDates(unittest.TestCase):
    def test_dates_kept_parallel_to_values(self):
        cal = Calibration.from_properties_dict(old_coupler(gates=("rzz",)))
        self.assertEqual(cal.two_qubit_error_date["rzz"][(1, 2)].isoformat(), OLD)
        self.assertEqual(cal.two_qubit_error_date["cz"][(1, 2)].isoformat(), syn.LAST_UPDATE)
        self.assertEqual(cal.single_qubit_error_date["sx"][0].isoformat(), syn.LAST_UPDATE)
        self.assertEqual(set(cal.readout_error_date), set(cal.readout_error))
        self.assertEqual(set(cal.t1_date), set(cal.t1_us))
        self.assertEqual(set(cal.t2_date), set(cal.t2_us))
        self.assertTrue(cal.entry_dates_available)

    def test_both_directions_keep_the_older_date(self):
        props = syn.properties()
        props["gates"].append(
            {"gate": "rzz", "qubits": [2, 1], "name": "rzz2_1",
             "parameters": [{"name": "gate_error", "unit": "", "value": 6e-3, "date": OLD}]}
        )
        cal = Calibration.from_properties_dict(props)
        self.assertEqual(cal.two_qubit_error_date["rzz"][(1, 2)].isoformat(), OLD)

    def test_result_dictionary(self):
        r = check_properties(old_coupler(), syn.plan(), now=syn.FRESH_NOW)
        record = r.to_dict()
        self.assertEqual(record["entry_ages"]["older_than_limit"], 2)
        self.assertEqual(record["entry_ages"]["oldest"]["coupler"], [1, 2])
        self.assertEqual(record["entry_ages"]["oldest"]["date"], OLD)
        self.assertEqual(record["parts"][0]["entry_ages"]["entries_used"], ENTRIES_USED)
        self.assertEqual(record["thresholds"]["max_entry_age_hours"], 36.0)
        json.dumps(record)


class CommandLineFlag(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.props = self.write("p.json", old_coupler())
        self.plan = self.write("plan.json", syn.plan())

    def write(self, name, data):
        path = os.path.join(self._dir.name, name)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
        return path

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(list(argv))
        return code, out.getvalue()

    def test_default_warns(self):
        code, out = self.run_cli(self.props, self.plan, "--now", syn.FRESH_NOW)
        self.assertEqual(code, 0)
        self.assertIn("pre-flight: WARN", out)
        self.assertIn("WARN: coupler (1, 2): cz gate_error dated 2029-12-28 00:00+00:00", out)

    def test_flag_sets_and_switches_off_the_limit(self):
        code, out = self.run_cli(self.props, self.plan, "--now", syn.FRESH_NOW, "--max-entry-age-hours", "200")
        self.assertEqual(code, 0)
        self.assertIn("pre-flight: PASS", out)
        code, out = self.run_cli(self.props, self.plan, "--now", syn.FRESH_NOW, "--max-entry-age-hours", "none", "--json")
        record = json.loads(out)
        self.assertEqual((code, record["verdict"], record["thresholds"]["max_entry_age_hours"]), (0, "PASS", None))
        code, out = self.run_cli(self.props, self.plan, "--now", syn.FRESH_NOW, "--max-entry-age-hours", "4", "--json")
        self.assertEqual((code, json.loads(out)["entry_ages"]["older_than_limit"]), (0, ENTRIES_USED))

    def test_stale_is_failure_exits_two(self):
        code, out = self.run_cli(self.props, self.plan, "--now", syn.FRESH_NOW, "--stale-is-failure")
        self.assertEqual(code, 2)
        self.assertIn("FAIL: coupler (1, 2): rzz gate_error dated", out)


if __name__ == "__main__":
    unittest.main()
