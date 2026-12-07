# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 VENETA Inc.
"""The check on properties dictionaries.  Synthetic values only."""
import unittest

from veneta_qpu_preflight import CONTROL, FAIL, PASS, WARN, Calibration, Part, Thresholds, check_plan, check_properties

from . import synthetic as syn


def reasons(result, level):
    out = [f.reason for f in result.calibration_findings if f.level == level]
    for part in result.parts:
        out += [f.reason for f in part.of_level(level)]
    return out


class Verdicts(unittest.TestCase):
    def test_pass(self):
        r = check_properties(syn.properties(), syn.plan(), now=syn.FRESH_NOW)
        self.assertEqual(r.verdict, PASS)
        self.assertTrue(r.passed)
        self.assertEqual(r.backend_name, syn.DEVICE)
        self.assertAlmostEqual(r.calibration_age_hours, 6.0)
        self.assertEqual(r.parts[0].couplers_used, 4)
        self.assertEqual(r.parts[0].measured_qubits, 5)
        self.assertEqual(r.parts[0].findings, [])
        self.assertEqual(r.to_dict()["verdict"], PASS)
        self.assertIn("pre-flight: PASS", r.format_text())

    def test_warn_levels(self):
        p = syn.set_gate(syn.properties(), "rzz", [0, 1], error=0.03)
        p = syn.set_gate(p, "cz", [2, 3], length=200.0)
        p = syn.set_qubit(p, 4, "readout_error", 0.07)
        p = syn.set_qubit(p, 3, "T1", 20.0)
        r = check_properties(p, syn.plan(), now=syn.FRESH_NOW)
        self.assertEqual(r.verdict, WARN)
        self.assertTrue(r.passed)
        text = " | ".join(reasons(r, WARN))
        self.assertIn("rzz gate_error 0.03", text)
        self.assertIn("cz gate length 200 ns", text)
        self.assertIn("readout error 0.07", text)
        self.assertIn("T1 20 us", text)
        self.assertEqual(reasons(r, FAIL), [])

    def test_fail_values(self):
        p = syn.set_gate(syn.properties(), "cz", [1, 2], error=0.06)
        p = syn.set_gate(p, "rzz", [2, 3], error=1.0)
        p = syn.set_qubit(p, 0, "readout_error", 0.2)
        p = syn.set_gate(p, "sx", [4], error=0.02)
        r = check_properties(p, syn.plan(), now=syn.FRESH_NOW)
        self.assertEqual(r.verdict, FAIL)
        self.assertFalse(r.passed)
        fails = r.parts[0].of_level(FAIL)
        self.assertEqual({f.coupler for f in fails if f.coupler}, {(1, 2), (2, 3)})
        self.assertEqual({f.qubit for f in fails if f.qubit is not None}, {0, 4})

    def test_boundary_values_fail(self):
        # "at or above" the limit fails
        p = syn.set_gate(syn.properties(), "cz", [0, 1], error=0.05)
        self.assertEqual(check_properties(p, syn.plan(), now=syn.FRESH_NOW).verdict, FAIL)
        p = syn.set_qubit(syn.properties(), 1, "readout_error", 0.10)
        self.assertEqual(check_properties(p, syn.plan(), now=syn.FRESH_NOW).verdict, FAIL)
        p = syn.set_gate(syn.properties(), "rx", [1], error=0.01)
        self.assertEqual(check_properties(p, syn.plan(), now=syn.FRESH_NOW).verdict, FAIL)

    def test_whole_plan_is_the_worst_part(self):
        p = syn.set_gate(syn.properties(), "cz", [3, 4], error=0.5)
        plan = {"parts": [
            {"name": "left", "couplers": [[0, 1], [1, 2]]},
            {"name": "right", "couplers": [[2, 3], [3, 4]]},
        ]}
        r = check_properties(p, plan, now=syn.FRESH_NOW)
        self.assertEqual([part.verdict for part in r.parts], [PASS, FAIL])
        self.assertEqual(r.verdict, FAIL)


class ControlCoupler(unittest.TestCase):
    def test_declared_control_is_reported_not_failed(self):
        p = syn.set_gate(syn.properties(), "rzz", [2, 3], error=1.0)
        self.assertEqual(check_properties(p, syn.plan(), now=syn.FRESH_NOW).verdict, FAIL)
        declared = [{"coupler": [3, 2], "reason": "kept as a known faulty reference"}]
        r = check_properties(p, syn.plan(control=declared), now=syn.FRESH_NOW)
        self.assertEqual(r.verdict, PASS)
        control = r.parts[0].of_level(CONTROL)
        self.assertEqual(len(control), 1)
        self.assertEqual(control[0].coupler, (2, 3))
        self.assertEqual(control[0].control_reason, "kept as a known faulty reference")
        self.assertIn("CONTROL: coupler (2, 3)", r.format_text())
        self.assertEqual(r.to_dict()["parts"][0]["control"][0]["coupler"], [2, 3])

    def test_control_does_not_cover_other_couplers_or_qubits(self):
        p = syn.set_gate(syn.properties(), "rzz", [2, 3], error=1.0)
        p = syn.set_gate(p, "cz", [0, 1], error=0.2)
        declared = [{"coupler": [2, 3], "reason": "reference"}]
        r = check_properties(p, syn.plan(control=declared), now=syn.FRESH_NOW)
        self.assertEqual(r.verdict, FAIL)
        self.assertEqual([f.coupler for f in r.parts[0].of_level(FAIL)], [(0, 1)])

    def test_control_needs_a_written_reason(self):
        for declared in ([{"coupler": [2, 3]}], [{"coupler": [2, 3], "reason": "  "}]):
            with self.assertRaises(ValueError):
                check_properties(syn.properties(), syn.plan(control=declared), now=syn.FRESH_NOW)


class MissingEntries(unittest.TestCase):
    def test_missing_coupler_entry_fails(self):
        p = syn.set_gate(syn.properties(), "rzz", [1, 2], remove=True)
        r = check_properties(p, syn.plan(), now=syn.FRESH_NOW)
        self.assertEqual(r.verdict, FAIL)
        self.assertEqual(reasons(r, FAIL), ["no rzz gate_error entry"])
        p = syn.set_gate(syn.properties(), "cz", [1, 2], remove=True)
        self.assertEqual(reasons(check_properties(p, syn.plan(), now=syn.FRESH_NOW), FAIL), ["no cz gate_error entry"])

    def test_missing_qubit_entries_fail(self):
        p = syn.set_qubit(syn.properties(), 2, "readout_error", remove=True)
        p = syn.set_gate(p, "sx", [3], remove=True)
        r = check_properties(p, syn.plan(), now=syn.FRESH_NOW)
        self.assertEqual(sorted(reasons(r, FAIL)), ["no readout error entry", "no sx gate_error entry"])

    def test_entry_that_is_not_a_number_fails(self):
        p = syn.set_gate(syn.properties(), "cz", [0, 1], error=float("nan"))
        r = check_properties(p, syn.plan(), now=syn.FRESH_NOW)
        self.assertEqual(reasons(r, FAIL), ["cz gate_error is not a number"])

    def test_unmeasured_qubit_needs_no_readout_entry(self):
        p = syn.set_qubit(syn.properties(), 4, "readout_error", remove=True)
        plan = {"parts": {"main": {"couplers": [[3, 4]], "measured_qubits": [3]}}}
        self.assertEqual(check_properties(p, plan, now=syn.FRESH_NOW).verdict, PASS)

    def test_fractional_gates_checked_where_reported(self):
        plain = syn.properties(fractional=False)
        # no rzz or rx anywhere: they are not checked by default
        self.assertEqual(check_properties(plain, syn.plan(), now=syn.FRESH_NOW).verdict, PASS)
        # ... unless the job needs them
        r = check_properties(plain, syn.plan(), now=syn.FRESH_NOW, required_gates=("rzz", "rx"))
        self.assertEqual(r.verdict, FAIL)
        self.assertEqual(reasons(r, FAIL).count("no rzz gate_error entry"), 4)
        self.assertEqual(reasons(r, FAIL).count("no rx gate_error entry"), 5)

    def test_no_checked_gate_reported_at_all_fails(self):
        r = check_properties(syn.properties(), syn.plan(), now=syn.FRESH_NOW, two_qubit_gates=("ecr",))
        self.assertEqual(r.verdict, FAIL)
        self.assertIn("4 coupler(s) could not be checked", reasons(r, FAIL)[0])

    def test_required_gate_must_be_listed(self):
        with self.assertRaises(ValueError):
            check_properties(syn.properties(), syn.plan(), required_gates=("ecr",))

    def test_bad_inputs(self):
        with self.assertRaises(ValueError):
            check_properties({"qubits": []}, syn.plan())
        with self.assertRaises(ValueError):
            check_properties(syn.properties(), {"parts": {}})


class CalibrationAge(unittest.TestCase):
    def test_stale_calibration_warns(self):
        r = check_properties(syn.properties(), syn.plan(), now=syn.STALE_NOW)
        self.assertEqual(r.verdict, WARN)
        self.assertAlmostEqual(r.calibration_age_hours, 40.0)
        self.assertEqual(reasons(r, WARN), ["the calibration is 40.0 h old (limit 36 h)"])
        self.assertEqual(r.parts[0].verdict, PASS)

    def test_stale_calibration_can_fail(self):
        r = check_properties(syn.properties(), syn.plan(), now=syn.STALE_NOW, thresholds=Thresholds(stale_is_failure=True))
        self.assertEqual(r.verdict, FAIL)

    def test_age_limit_is_a_parameter(self):
        longer = Thresholds(max_calibration_age_hours=48.0)
        self.assertEqual(check_properties(syn.properties(), syn.plan(), now=syn.STALE_NOW, thresholds=longer).verdict, PASS)
        shorter = Thresholds(max_calibration_age_hours=4.0)
        self.assertEqual(check_properties(syn.properties(), syn.plan(), now=syn.FRESH_NOW, thresholds=shorter).verdict, WARN)
        off = Thresholds(max_calibration_age_hours=None)
        self.assertEqual(check_properties(syn.properties(), syn.plan(), now=syn.STALE_NOW, thresholds=off).verdict, PASS)

    def test_undated_calibration_warns(self):
        p = syn.properties()
        del p["last_update_date"]
        r = check_properties(p, syn.plan(), now=syn.FRESH_NOW)
        self.assertEqual(r.verdict, WARN)
        self.assertIsNone(r.calibration_age_hours)

    def test_naive_times_are_utc(self):
        r = check_properties(syn.properties(), syn.plan(), now="2030-01-01T06:00:00")
        self.assertAlmostEqual(r.calibration_age_hours, 6.0)
        r = check_properties(syn.properties(), syn.plan(), now="2030-01-01T15:00:00+09:00")
        self.assertAlmostEqual(r.calibration_age_hours, 6.0)


class ThresholdOverrides(unittest.TestCase):
    def test_defaults(self):
        t = Thresholds()
        self.assertEqual(
            (t.two_qubit_error_fail, t.two_qubit_error_warn, t.readout_error_fail, t.readout_error_warn,
             t.single_qubit_error_fail, t.coherence_warn_us, t.gate_length_ratio_warn, t.max_calibration_age_hours,
             t.stale_is_failure),
            (0.05, 0.02, 0.10, 0.05, 0.01, 30.0, 2.0, 36.0, False),
        )

    def test_two_qubit_limits(self):
        p = syn.set_gate(syn.properties(), "cz", [0, 1], error=0.03)
        self.assertEqual(check_properties(p, syn.plan(), now=syn.FRESH_NOW).verdict, WARN)
        strict = Thresholds(two_qubit_error_fail=0.025)
        self.assertEqual(check_properties(p, syn.plan(), now=syn.FRESH_NOW, thresholds=strict).verdict, FAIL)
        loose = Thresholds(two_qubit_error_warn=0.04)
        self.assertEqual(check_properties(p, syn.plan(), now=syn.FRESH_NOW, thresholds=loose).verdict, PASS)

    def test_limit_per_gate(self):
        p = syn.set_gate(syn.properties(), "rzz", [0, 1], error=0.06)
        self.assertEqual(check_properties(p, syn.plan(), now=syn.FRESH_NOW).verdict, FAIL)
        per_gate = Thresholds(two_qubit_error_fail_by_gate={"rzz": 0.08}, two_qubit_error_warn=0.07)
        self.assertEqual(check_properties(p, syn.plan(), now=syn.FRESH_NOW, thresholds=per_gate).verdict, PASS)

    def test_qubit_limits(self):
        p = syn.set_qubit(syn.properties(), 0, "readout_error", 0.07)
        p = syn.set_qubit(p, 1, "T2", 25.0)
        p = syn.set_gate(p, "sx", [2], error=0.004)
        self.assertEqual(check_properties(p, syn.plan(), now=syn.FRESH_NOW).verdict, WARN)
        t = Thresholds(readout_error_warn=0.08, coherence_warn_us=10.0)
        self.assertEqual(check_properties(p, syn.plan(), now=syn.FRESH_NOW, thresholds=t).verdict, PASS)
        t = Thresholds(readout_error_fail=0.06)
        self.assertEqual(check_properties(p, syn.plan(), now=syn.FRESH_NOW, thresholds=t).verdict, FAIL)
        t = Thresholds(single_qubit_error_fail=0.003)
        self.assertEqual(check_properties(p, syn.plan(), now=syn.FRESH_NOW, thresholds=t).verdict, FAIL)

    def test_gate_length_ratio(self):
        p = syn.set_gate(syn.properties(), "cz", [2, 3], length=200.0)
        self.assertEqual(check_properties(p, syn.plan(), now=syn.FRESH_NOW).verdict, WARN)
        t = Thresholds(gate_length_ratio_warn=4.0)
        self.assertEqual(check_properties(p, syn.plan(), now=syn.FRESH_NOW, thresholds=t).verdict, PASS)


class DirectUse(unittest.TestCase):
    def test_check_plan_with_objects(self):
        cal = Calibration.from_properties_dict(syn.properties())
        part = Part(name="pair")
        part.add_coupler(1, 0, gate="rzz")
        part.measured_qubits = {0, 1}
        r = check_plan(cal, [part], now=syn.FRESH_NOW)
        self.assertEqual(r.verdict, PASS)
        self.assertEqual(part.couplers, {(0, 1): 1})

    def test_units_are_converted(self):
        p = syn.properties()
        for e in p["qubits"][0]:
            if e["name"] == "T1":
                e["value"], e["unit"] = 20e-6, "s"
        cal = Calibration.from_properties_dict(p)
        self.assertAlmostEqual(cal.t1_us[0], 20.0)
        self.assertEqual(check_plan(cal, [Part.from_dict("m", syn.plan()["parts"]["main"])], now=syn.FRESH_NOW).verdict, WARN)


if __name__ == "__main__":
    unittest.main()
