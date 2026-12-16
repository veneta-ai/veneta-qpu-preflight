# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 VENETA Inc.
"""The embedded probe and the probe's maximum age.  Offline: exact state-vector samples."""
import datetime as dt
import unittest

import numpy as np

from veneta_qpu_preflight import (
    DEFAULT_PROBE_MAX_AGE_HOURS,
    EmbeddedJob,
    Part,
    ProbeThresholds,
    build_probe_circuits,
    embed_probe,
    read_embedded,
    read_probe,
)

from . import synthetic as syn

try:
    from qiskit import ClassicalRegister, QuantumCircuit, QuantumRegister
    from qiskit.primitives import StatevectorSampler

    HAVE_QISKIT = True
except ImportError:  # pragma: no cover
    HAVE_QISKIT = False

T0 = dt.datetime(2030, 1, 1, 0, 0, tzinfo=dt.timezone.utc)


def run(pubs, shots=200, seed=11):
    return StatevectorSampler(seed=np.random.default_rng(seed)).run(list(pubs), shots=shots).result()


def user_circuit(name):
    """A small user circuit on the synthetic line: a GHZ-like chain, measured into its own register."""
    qc = QuantumCircuit(QuantumRegister(5, "q"), ClassicalRegister(5, "meas"), name=name)
    qc.rz(np.pi / 2, 0)
    qc.sx(0)
    for a, b in syn.LINE:
        qc.cz(a, b)
    qc.measure(range(5), range(5))
    return qc


class Span:
    def __init__(self, start, stop, pubs=None):
        self.start, self.stop = start, stop
        if pubs is not None:
            self.pub_idxs = pubs


class Wrapped:
    """A job result: the per-PUB results plus metadata with execution spans."""

    def __init__(self, items, spans=None):
        self._items = list(items)
        self.metadata = {"version": 2}
        if spans is not None:
            self.metadata["execution"] = {"execution_spans": spans}

    def __len__(self):
        return len(self._items)

    def __getitem__(self, i):
        return self._items[i]


@unittest.skipUnless(HAVE_QISKIT, "qiskit is not installed")
class ProbeAge(unittest.TestCase):
    def setUp(self):
        circuits, self.d = build_probe_circuits(syn.LINE, seed=2)
        self.samples = run(circuits, 500)

    def test_default(self):
        self.assertEqual(DEFAULT_PROBE_MAX_AGE_HOURS, 12.0)
        self.assertEqual(ProbeThresholds().max_age_hours, 12.0)

    def test_fresh_reading_passes(self):
        r = read_probe(self.d, self.samples, measured_at=T0, now=T0 + dt.timedelta(hours=11))
        self.assertEqual(r.verdict, "PASS")
        self.assertAlmostEqual(r.age_hours, 11.0)
        self.assertEqual(r.reasons, [])
        self.assertIn("age 11.0 h (limit 12 h)", r.format_text())

    def test_expired_reading_cannot_pass(self):
        r = read_probe(self.d, self.samples, measured_at=T0, now=T0 + dt.timedelta(hours=13))
        self.assertTrue(r.response_passed)
        self.assertEqual(r.verdict, "WARN")
        self.assertFalse(r.passed)
        self.assertEqual(r.reasons, ["probe older than 12 h (13.0 h)"])
        self.assertIn("WARN: probe older than 12 h", r.format_text())
        self.assertEqual(r.to_dict()["reasons"], r.reasons)
        # the limit is a setting; None switches it off
        self.assertEqual(read_probe(self.d, self.samples, measured_at=T0, now=T0 + dt.timedelta(hours=13),
                                    thresholds=ProbeThresholds(max_age_hours=24)).verdict, "PASS")
        self.assertEqual(read_probe(self.d, self.samples, measured_at=T0, now=T0 + dt.timedelta(hours=13),
                                    thresholds=ProbeThresholds(max_age_hours=None)).verdict, "PASS")

    def test_age_taken_later_and_default_now(self):
        r = read_probe(self.d, self.samples, measured_at=T0, now=T0)
        self.assertEqual(r.verdict, "PASS")
        self.assertEqual(r.at(T0 + dt.timedelta(hours=20)).verdict, "WARN")
        self.assertEqual(read_probe(self.d, self.samples, measured_at="2020-01-01T00:00:00Z").verdict, "WARN")
        untimed = read_probe(self.d, self.samples)                # no time given: the age is not checked
        self.assertEqual((untimed.verdict, untimed.age_hours), ("PASS", None))

    def test_fail_stays_fail(self):
        r = read_probe(self.d, self.samples, measured_at=T0, now=T0 + dt.timedelta(hours=13),
                       thresholds=ProbeThresholds(pooled_slope_pass=1.5))
        self.assertEqual(r.verdict, "FAIL")
        self.assertEqual(len(r.reasons), 2)

    def test_bad_times(self):
        with self.assertRaises(ValueError):
            read_probe(self.d, self.samples, measured_at="yesterday")
        with self.assertRaises(ValueError):
            read_probe(self.d, self.samples, measured_at=T0, now="later")


@unittest.skipUnless(HAVE_QISKIT, "qiskit is not installed")
class Embedded(unittest.TestCase):
    def setUp(self):
        self.user = [user_circuit("main-a"), (user_circuit("main-b"), None, 300)]
        self.job = embed_probe(self.user, syn.plan(), n_circuits=10, seed=4, probe_shots=500)

    def test_combined_list_and_index_map(self):
        job = self.job
        self.assertEqual(len(job.pubs), 12)
        self.assertEqual(job.index_map, {"probe": list(range(10)), "user": [10, 11]})
        self.assertIs(job.pubs[10], self.user[0])                 # the user's PUBs are passed through untouched
        self.assertIs(job.pubs[11], self.user[1])
        circuit, values, shots = job.pubs[0]
        self.assertEqual((values, shots, circuit.num_qubits), (None, 500, 5))
        self.assertEqual(job.description.couplers, syn.LINE)
        saved = EmbeddedJob.from_dict(job.to_dict())
        self.assertEqual((saved.probe_indices, saved.user_indices, saved.probe_shots), ([*range(10)], [10, 11], 500))

    def test_couplers_from_the_circuits_or_a_list(self):
        self.assertEqual(embed_probe(self.user, n_circuits=2).description.couplers, syn.LINE)
        self.assertEqual(embed_probe(self.user, [(1, 2)], n_circuits=2).description.couplers, [(1, 2)])
        part = Part("p")
        part.add_coupler(3, 4)
        self.assertEqual(embed_probe(user_circuit("x"), part, n_circuits=2).description.couplers, [(3, 4)])
        bare = embed_probe(self.user, n_circuits=3)
        self.assertTrue(hasattr(bare.pubs[0], "find_bit"))       # a bare circuit: the job's default shots apply
        self.assertIsNone(bare.probe_shots)
        import json
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "plan.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(syn.plan(), handle)
            self.assertEqual(embed_probe(self.user, path, n_circuits=2).description.couplers, syn.LINE)
        with self.assertRaises(ValueError):
            embed_probe([], syn.plan())
        with self.assertRaises(ValueError):
            embed_probe(self.user, syn.plan(), probe_shots=0)

    def test_one_job_split_and_read(self):
        result = run(self.job.pubs)
        spans = [Span(T0, T0 + dt.timedelta(seconds=50), list(range(12)))]
        r = read_embedded(self.job, Wrapped(result, spans), now=T0 + dt.timedelta(hours=1))
        self.assertEqual(r.verdict, "PASS")
        self.assertEqual(len(r.user_results), 2)
        self.assertIs(r.user_results[0], result[10])
        self.assertIs(r.user_results[1], result[11])
        self.assertEqual(r.user_results[1].data.meas.num_shots, 300)
        self.assertEqual(r.probe.n_circuits, 10)
        self.assertEqual((r.probe.measured_at, r.window.start, r.separation_hours), (T0, T0, 0.0))
        self.assertIn("embedded probe: PASS | user results 2", r.format_text())
        self.assertEqual(r.to_dict()["probe"]["verdict"], "PASS")
        # the saved form reads the same
        self.assertEqual(read_embedded(self.job.to_dict(), Wrapped(result, spans), now=T0).verdict, "PASS")

    def test_expired_and_separated(self):
        result = run(self.job.pubs)
        spans = [Span(T0, T0 + dt.timedelta(minutes=1), list(range(10))),
                 Span(T0 + dt.timedelta(hours=3), T0 + dt.timedelta(hours=3, minutes=1), [10, 11])]
        r = read_embedded(self.job, Wrapped(result, spans), now=T0 + dt.timedelta(hours=14))
        self.assertEqual(r.verdict, "WARN")
        self.assertIn("probe older than 12 h", r.probe.reasons[0])
        self.assertAlmostEqual(r.separation_hours, 3.0 - 1 / 60)
        self.assertIn("probe and user circuits 2.98 h apart", r.format_text())

    def test_without_spans_the_age_is_not_checked(self):
        result = run(self.job.pubs)
        r = read_embedded(self.job, list(result))
        self.assertEqual((r.verdict, r.window, r.probe.age_hours), ("PASS", None, None))
        self.assertIn("execution window: not in the result", r.format_text())
        self.assertEqual(read_embedded(self.job, list(result), measured_at=T0, now=T0 + dt.timedelta(hours=13)).verdict, "WARN")

    def test_broken_probe_fails_the_job(self):
        result = list(run(self.job.pubs))
        rng = np.random.default_rng(3)
        noise = []
        for _ in range(10):                                        # no response: uniformly random bits
            counts = {}
            for v in rng.integers(0, 32, size=500):
                key = format(int(v), "05b")
                counts[key] = counts.get(key, 0) + 1
            noise.append(counts)
        r = read_embedded(self.job, noise + result[10:])
        self.assertEqual(r.verdict, "FAIL")
        self.assertIs(r.user_results[0], result[10])

    def test_wrong_length(self):
        with self.assertRaises(ValueError):
            read_embedded(self.job, list(run(self.job.pubs))[:-1])


if __name__ == "__main__":
    unittest.main()
