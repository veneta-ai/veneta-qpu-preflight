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

    def test_queue_flags_on_the_check(self):
        p, plan = self.write("p.json", syn.properties()), self.write("plan.json", syn.plan())
        code, out, _ = self.run_cli(p, plan, "--now", syn.FRESH_NOW, "--pending-jobs", "250")
        self.assertEqual(code, 0)
        self.assertIn("pre-flight: WARN", out)
        self.assertIn("queue: 250 pending jobs", out)
        code, out, _ = self.run_cli(p, plan, "--now", syn.FRESH_NOW, "--pending-jobs", "250", "--queue-pending-jobs-warn", "500")
        self.assertIn("pre-flight: PASS", out)
        code, out, _ = self.run_cli(p, plan, "--now", syn.FRESH_NOW, "--pending-jobs", "20", "--seconds-per-job", "3600", "--json")
        self.assertEqual(json.loads(out)["queue"]["verdict"], "WARN")

    def test_queue_command(self):
        code, out, _ = self.run_cli("queue", "--pending-jobs", "99")
        self.assertEqual((code, out.strip().split(" |")[0]), (0, "queue: PASS"))
        code, out, _ = self.run_cli("queue", "--pending-jobs", "10", "--seconds-per-job", "7200", "--wait-warn-hours", "6", "--json")
        record = json.loads(out)
        self.assertEqual((code, record["verdict"], record["expected_wait_hours"]), (0, "WARN", 20.0))
        code, _, _ = self.run_cli("queue", "--pending-jobs", "-3")
        self.assertEqual(code, 1)

    def test_post_check_command(self):
        before = syn.properties()
        after = syn.set_gate(before, "cz", [0, 1], error=0.2)
        after["last_update_date"] = "2030-01-01T09:00:00+00:00"
        b, a, plan = self.write("b.json", before), self.write("a.json", after), self.write("plan.json", syn.plan())
        code, out, _ = self.run_cli("post-check", b, b, plan)
        self.assertEqual(code, 0)
        self.assertIn("post-check: UNCHANGED", out)
        result_path = os.path.join(self._dir.name, "post.json")
        code, out, _ = self.run_cli("post-check", b, a, plan, "--out", result_path)
        self.assertEqual(code, 2)
        self.assertIn("post-check: CHANGED-FAIL", out)
        with open(result_path, encoding="utf-8") as handle:
            record = json.load(handle)
        self.assertEqual((record["verdict"], record["changed"], len(record["execution_sha256"])), ("CHANGED-FAIL", 1, 64))
        code, out, _ = self.run_cli("post-check", b, a, plan, "--two-qubit-error-fail", "0.5", "--json")
        self.assertEqual((code, json.loads(out)["verdict"]), (0, "CHANGED-WARN"))
        meta = self.write("meta.json", {"execution": {"execution_spans": [{"start": syn.STALE_NOW, "stop": syn.STALE_NOW}]}})
        code, out, _ = self.run_cli("post-check", b, b, plan, "--execution-metadata", meta, "--json")
        record = json.loads(out)
        self.assertEqual((record["verdict"], record["execution_check"]["verdict"]), ("UNCHANGED", "WARN"))
        code, _, err = self.run_cli("post-check", b, b, plan, "--execution-metadata", self.write("m.json", {}))
        self.assertEqual(code, 1)
        self.assertIn("no execution spans", err)

    def test_probe_command_and_its_age(self):
        try:
            import numpy as np
            from qiskit import QuantumCircuit
            from qiskit.primitives import StatevectorSampler
        except ImportError:  # pragma: no cover
            self.skipTest("qiskit is not installed")
        from veneta_qpu_preflight import build_probe_circuits, embed_probe

        def counts_of(circuits):
            result = StatevectorSampler(seed=np.random.default_rng(1)).run(list(circuits), shots=500).result()
            return [pub.data.probe.get_counts() for pub in result]

        circuits, d = build_probe_circuits(syn.LINE, seed=2, n_circuits=8)
        desc, samples = self.write("d.json", d.to_dict()), self.write("s.json", counts_of(circuits))
        t0, t13 = "2030-01-01T00:00:00Z", "2030-01-01T13:00:00Z"
        code, out, _ = self.run_cli("probe", desc, samples, "--measured-at", t0, "--now", "2030-01-01T01:00:00Z")
        self.assertEqual(code, 0)
        self.assertIn("live probe: PASS", out)
        code, out, _ = self.run_cli("probe", desc, samples, "--measured-at", t0, "--now", t13)
        self.assertEqual(code, 0)
        self.assertIn("live probe: WARN", out)
        self.assertIn("probe older than 12 h", out)
        code, out, _ = self.run_cli("probe", desc, samples, "--measured-at", t0, "--now", t13, "--probe-max-age-hours", "24")
        self.assertIn("live probe: PASS", out)
        code, _, _ = self.run_cli("probe", desc, samples, "--pooled-slope-pass", "1.5")
        self.assertEqual(code, 2)
        # an embedded job: one entry per PUB; the user's entries are not read
        user = QuantumCircuit(5)
        user.cz(0, 1)
        user.measure_all()
        job = embed_probe([user], syn.plan(), n_circuits=8, seed=2)
        entries = counts_of(job.pubs[:8]) + [None]
        code, out, _ = self.run_cli(
            "probe", self.write("job.json", job.to_dict()), self.write("all.json", entries),
            "--measured-at", t0, "--now", t13, "--json",
        )
        self.assertEqual((code, json.loads(out)["verdict"]), (0, "WARN"))


if __name__ == "__main__":
    unittest.main()
