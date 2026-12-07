# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 VENETA Inc.
"""The command line.  Synthetic values only."""
import contextlib
import io
import json
import os
import tempfile
import unittest

from veneta_qpu_preflight.cli import main

from . import synthetic as syn


class CommandLine(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)

    def write(self, name, data):
        path = os.path.join(self._dir.name, name)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
        return path

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_pass_exits_zero(self):
        code, out, _ = self.run_cli(self.write("p.json", syn.properties()), self.write("plan.json", syn.plan()), "--now", syn.FRESH_NOW)
        self.assertEqual(code, 0)
        self.assertIn("pre-flight: PASS | backend fake_device", out)

    def test_fail_exits_two_and_writes_result(self):
        props = syn.set_gate(syn.properties(), "cz", [0, 1], error=0.2)
        result_path = os.path.join(self._dir.name, "result.json")
        code, out, _ = self.run_cli(
            self.write("p.json", props), self.write("plan.json", syn.plan()), "--now", syn.FRESH_NOW, "--out", result_path
        )
        self.assertEqual(code, 2)
        self.assertIn("FAIL: coupler (0, 1): cz gate_error 0.2", out)
        with open(result_path, encoding="utf-8") as handle:
            record = json.load(handle)
        self.assertEqual(record["verdict"], "FAIL")
        self.assertEqual(len(record["plan_sha256"]), 64)
        self.assertEqual(record["thresholds"]["two_qubit_error_fail"], 0.05)

    def test_warn_exits_zero_and_flags_override(self):
        props = syn.set_gate(syn.properties(), "cz", [0, 1], error=0.03)
        p, plan = self.write("p.json", props), self.write("plan.json", syn.plan())
        code, out, _ = self.run_cli(p, plan, "--now", syn.FRESH_NOW, "--json")
        self.assertEqual((code, json.loads(out)["verdict"]), (0, "WARN"))
        code, _, _ = self.run_cli(p, plan, "--now", syn.FRESH_NOW, "--two-qubit-error-fail", "0.025")
        self.assertEqual(code, 2)
        code, out, _ = self.run_cli(p, plan, "--now", syn.STALE_NOW, "--two-qubit-error-warn", "0.04", "--max-calibration-age-hours", "none")
        self.assertEqual(code, 0)
        self.assertIn("pre-flight: PASS", out)
        code, _, _ = self.run_cli(p, plan, "--now", syn.STALE_NOW, "--stale-is-failure")
        self.assertEqual(code, 2)

    def test_unreadable_input_exits_one(self):
        code, _, err = self.run_cli(os.path.join(self._dir.name, "absent.json"), self.write("plan.json", syn.plan()))
        self.assertEqual(code, 1)
        self.assertIn("veneta-qpu-preflight:", err)


if __name__ == "__main__":
    unittest.main()
