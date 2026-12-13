# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 VENETA Inc.
"""Probe, then run, in one session.

Offline.  A mock backend, session and Sampler (the probe's samples are exact
state-vector samples), and qiskit-ibm-runtime's local testing mode with a
fake backend, where ``Session`` and ``SamplerV2`` run on a simulator.  No
job leaves the machine.
"""
import copy
import dataclasses
import datetime as dt
import json
import unittest

import numpy as np

from veneta_qpu_preflight import (
    CALIBRATION_CHANGED,
    MAIN_SUBMITTED,
    PROBE_FAILED,
    PROBE_UNREADABLE,
    REFUSED_PREFLIGHT,
    REFUSED_RECHECK,
    GatedRun,
    Part,
    ProbeOptions,
    ProbeThresholds,
    Thresholds,
    build_probe_circuits,
    read_probe,
    run_gated,
)
from veneta_qpu_preflight.probe import _probe_circuit

from . import synthetic as syn

try:
    from qiskit import ClassicalRegister, QuantumCircuit, QuantumRegister
    from qiskit.primitives import StatevectorSampler

    HAVE_QISKIT = True
except ImportError:  # pragma: no cover
    HAVE_QISKIT = False

try:
    from qiskit import transpile
    from qiskit_ibm_runtime.fake_provider import FakeFez
    import qiskit_aer  # noqa: F401  (without it local mode falls back to a simulator of at most 24 qubits)

    HAVE_LOCAL_MODE = True
except ImportError:  # pragma: no cover
    HAVE_LOCAL_MODE = False

T0 = dt.datetime(2030, 1, 1, 6, 0, tzinfo=dt.timezone.utc)   # six hours after the synthetic calibration
SPAN_START = T0 + dt.timedelta(minutes=2)


def two_parts():
    return {"parts": {
        "left": {"couplers": [[0, 1], [1, 2]], "measured_qubits": [0, 1, 2]},
        "right": {"couplers": [[2, 3], [3, 4]], "measured_qubits": [2, 3, 4]},
    }}


def user_circuit():
    qc = QuantumCircuit(QuantumRegister(5, "q"), ClassicalRegister(5, "meas"), name="main")
    qc.rz(np.pi / 2, 0)
    qc.sx(0)
    for a, b in syn.LINE:
        qc.cz(a, b)
    qc.measure(range(5), range(5))
    return qc


class Clock:
    def __init__(self, start=T0):
        self.t = start

    def __call__(self):
        self.t += dt.timedelta(seconds=1)
        return self.t


class Props:
    def __init__(self, data):
        self.data = data

    def to_dict(self):
        return copy.deepcopy(self.data)


class Coupling:
    def get_edges(self):
        return [(a, b) for a, b in syn.LINE] + [(b, a) for a, b in syn.LINE]


class Target:
    operation_names = ["rz", "sx", "rx", "cz", "rzz", "measure"]


class Backend:
    """Gives a properties dictionary per call, in order (the last one repeats)."""

    num_qubits = 5
    coupling_map = Coupling()
    target = Target()

    def __init__(self, *sequence):
        self.sequence = list(sequence) or [syn.properties()]
        self.calls = []

    def properties(self, refresh=False, datetime=None):
        self.calls.append(datetime)
        index = min(len(self.calls) - 1, len(self.sequence) - 1)
        return Props(self.sequence[index])


class Span:
    def __init__(self, start, stop):
        self.start, self.stop = start, stop


class Result:
    def __init__(self, items, spans=True):
        self._items = list(items)
        self.metadata = {"version": 2}
        if spans:
            self.metadata["execution"] = {"execution_spans": [Span(SPAN_START, SPAN_START + dt.timedelta(seconds=4))]}

    def __len__(self):
        return len(self._items)

    def __getitem__(self, i):
        return self._items[i]


class Job:
    def __init__(self, job_id, result=None, error=None, done=True):
        self._id, self._result, self._error, self._done = job_id, result, error, done
        self.cancelled = False

    def job_id(self):
        return self._id

    def result(self, timeout=None):
        if self._error is not None:
            raise self._error
        return self._result

    def done(self):
        return self._done

    def cancel(self):
        self.cancelled = True


class Session:
    def __init__(self, backend=None, max_time=None):
        self.backend, self.max_time = backend, max_time
        self.session_id = "session-1"
        self.closed = 0
        self.submitted = []

    def close(self):
        self.closed += 1


class World:
    """The mock session and Sampler.  The first submission is the probe; its
    samples come from ``probe_samples(pubs)``.  Later submissions are main jobs."""

    def __init__(self, probe_samples=None, probe_error=None, main_error=None, spans=True, probe_done=True):
        self.session = Session()
        self.probe_samples = probe_samples or ideal_samples
        self.probe_error, self.main_error, self.spans, self.probe_done = probe_error, main_error, spans, probe_done
        self.sessions_opened = 0
        self.jobs = []

    def session_factory(self, backend, max_time):
        self.sessions_opened += 1
        self.session.max_time = max_time
        return self.session

    def sampler_factory(self, session, options):
        world = self

        class Sampler:
            def run(self, pubs, shots=None):
                pubs = list(pubs)
                session.submitted.append((len(pubs), shots, options))
                if not world.jobs:
                    job = Job("probe-job", None if world.probe_error else Result(world.probe_samples(pubs, shots), world.spans),
                              world.probe_error, world.probe_done)
                else:
                    if world.main_error is not None:
                        raise world.main_error
                    job = Job("main-job-%d" % len(world.jobs))
                world.jobs.append(job)
                return job

        return Sampler()

    def run(self, backend, plan="two parts", pubs=None, **kw):
        kw.setdefault("clock", Clock())
        kw.setdefault("probe_options", ProbeOptions(n_circuits=10, seed=3))
        return run_gated(backend, two_parts() if plan == "two parts" else plan, [user_circuit()] if pubs is None else pubs,
                         session_factory=self.session_factory, sampler_factory=self.sampler_factory, **kw)


def ideal_samples(pubs, shots):
    return list(StatevectorSampler(seed=np.random.default_rng(5)).run(list(pubs), shots=shots).result())


def broken_coupler_samples(coupler):
    """Samples of the probe with no interaction on one coupler: that coupler does not respond."""

    def samples(pubs, shots):
        _, d = build_probe_circuits(syn.LINE, n_circuits=len(pubs), seed=3, num_qubits=5)
        e = d.couplers.index(coupler)
        dead = dataclasses.replace(d, angles=[[0.0 if j == e else x for j, x in enumerate(row)] for row in d.angles])
        return ideal_samples([_probe_circuit(dead, c) for c in range(d.n_circuits)], shots)

    return samples


def redated(props, when):
    out = copy.deepcopy(props)
    out["last_update_date"] = when
    return out


@unittest.skipUnless(HAVE_QISKIT, "qiskit is not installed")
class ProbeSubset(unittest.TestCase):
    def test_read_probe_on_a_subset_of_couplers(self):
        circuits, d = build_probe_circuits(syn.LINE, n_circuits=10, seed=3)
        samples = broken_coupler_samples((3, 4))(circuits, 500)
        whole = read_probe(d, samples)
        left = read_probe(d, samples, couplers=[(1, 0), (1, 2)])
        right = read_probe(d, samples, couplers=[(2, 3), (3, 4)])
        self.assertEqual(whole.verdict, "FAIL")
        self.assertEqual([r.coupler for r in left.rows], [(0, 1), (1, 2)])
        self.assertEqual(left.verdict, "PASS")
        self.assertEqual(right.verdict, "FAIL")
        self.assertEqual([r.coupler for r in right.faults], [(3, 4)])
        # rows of the subset are the rows of the whole reading
        self.assertAlmostEqual(left.rows[0].slope, whole.rows[0].slope, places=12)
        with self.assertRaises(ValueError):
            read_probe(d, samples, couplers=[(0, 4)])
        with self.assertRaises(ValueError):
            read_probe(d, samples, couplers=[])


@unittest.skipUnless(HAVE_QISKIT, "qiskit is not installed")
class Gated(unittest.TestCase):
    def test_probe_pass_submits_the_main_pubs_in_the_same_session(self):
        world, backend = World(), Backend()
        r = world.run(backend, max_session_time="10m", sampler_options={"main": 1}, main_shots=1000,
                      probe_options=ProbeOptions(n_circuits=10, seed=3, sampler_options={"probe": 1}))
        self.assertEqual(r.status, MAIN_SUBMITTED)
        self.assertTrue(r.main_submitted)
        self.assertEqual((r.probe_job_id, r.main_job_id), ("probe-job", "main-job-1"))
        self.assertIs(r.main_job, world.jobs[1])
        # one session, probe first, then the main PUBs, each with its own options
        self.assertEqual(world.sessions_opened, 1)
        self.assertEqual(world.session.max_time, "10m")
        self.assertEqual(world.session.submitted, [(10, 500, {"probe": 1}), (1, 1000, {"main": 1})])
        # the session this function opened is closed once the main PUBs are in it
        self.assertEqual((world.session.closed, r.session_closed), (1, True))
        # the calibration in force at the probe is read at the start of its execution span
        self.assertEqual(backend.calls, [None, SPAN_START, None])

    def test_verdict_record(self):
        world = World()
        r = world.run(Backend())
        self.assertEqual(r.probe_verdict, "PASS")
        self.assertEqual(r.part_verdicts, {"left": "PASS", "right": "PASS"})
        self.assertEqual([row.coupler for row in r.part_probes["left"].rows], [(0, 1), (1, 2)])
        self.assertEqual(r.probe.measured_at, SPAN_START)
        self.assertEqual(r.probe_window.start, SPAN_START)
        self.assertEqual([c.stage for c in r.calibrations], ["before the session", "in force at the probe", "before the main PUBs"])
        self.assertEqual({c.last_update.isoformat() for c in r.calibrations}, {"2030-01-01T00:00:00+00:00"})
        self.assertEqual(r.calibrations[1].source, "properties at %s" % SPAN_START.isoformat())
        self.assertEqual(r.calibration_check.verdict, "UNCHANGED")
        self.assertEqual(list(r.times), ["preflight", "probe_submitted", "probe_done", "recheck", "main_submitted"])
        self.assertTrue(r.times["probe_done"] < r.times["main_submitted"])
        record = json.loads(json.dumps(r.to_dict()))
        for key, value in (("status", MAIN_SUBMITTED), ("probe_job_id", "probe-job"), ("main_job_id", "main-job-1"),
                           ("session_id", "session-1"), ("probe_verdict", "PASS"), ("session_closed", True)):
            self.assertEqual(record[key], value)
        self.assertEqual(record["part_verdicts"], {"left": "PASS", "right": "PASS"})
        self.assertEqual(len(record["calibrations"]), 3)
        self.assertEqual(record["calibration_check"]["verdict"], "UNCHANGED")
        self.assertEqual(record["description"]["couplers"], [list(c) for c in syn.LINE])
        self.assertNotIn("main_job", record)
        text = r.format_text()
        self.assertIn("gated run: MAIN-SUBMITTED | main job main-job-1 | probe job probe-job | session session-1 (closed)", text)
        self.assertIn("probe: PASS | per part: left PASS, right PASS", text)

    def test_probe_fail_submits_nothing_more_and_closes_the_session(self):
        world = World(probe_samples=broken_coupler_samples((3, 4)))
        r = world.run(Backend())
        self.assertEqual(r.status, PROBE_FAILED)
        self.assertFalse(r.main_submitted)
        self.assertIsNone(r.main_job_id)
        self.assertEqual(len(world.session.submitted), 1)            # the probe only
        self.assertEqual((world.session.closed, r.session_closed), (1, True))
        self.assertEqual(r.part_verdicts, {"left": "PASS", "right": "FAIL"})
        self.assertIn("parts not passing: right", r.reasons[0])
        self.assertIn("the main PUBs were not submitted", r.reasons[-1])
        self.assertIsNone(r.calibration_check)

    def test_probe_fail_of_the_pooled_slope(self):
        world = World()
        r = world.run(Backend(), probe_options=ProbeOptions(n_circuits=10, seed=3,
                                                             thresholds=ProbeThresholds(pooled_slope_pass=1.5)))
        self.assertEqual((r.status, r.probe_verdict, len(world.session.submitted)), (PROBE_FAILED, "FAIL", 1))
        self.assertIn("pooled slope", r.reasons[0])

    def test_a_declared_control_coupler_is_probed_but_does_not_gate(self):
        plan = two_parts()
        plan["parts"]["right"]["control_couplers"] = [{"coupler": [3, 4], "reason": "kept as a reference"}]
        world = World(probe_samples=broken_coupler_samples((3, 4)))
        r = world.run(Backend(), plan=plan)
        self.assertEqual(r.status, MAIN_SUBMITTED)
        self.assertEqual(len(r.description.couplers), 4)
        self.assertEqual([row.coupler for row in r.part_probes["right"].rows], [(2, 3)])

    def test_unreadable_probe_submits_nothing_more(self):
        world = World(probe_error=RuntimeError("job failed"), probe_done=False)
        r = world.run(Backend())
        self.assertEqual(r.status, PROBE_UNREADABLE)
        self.assertIn("RuntimeError: job failed", r.reasons[0])
        self.assertEqual((len(world.session.submitted), world.session.closed), (1, 1))
        self.assertTrue(world.jobs[0].cancelled)

        world = World(probe_samples=lambda pubs, shots: [{"0": 1}] * len(pubs))   # wrong shape of samples
        r = world.run(Backend())
        self.assertEqual((r.status, len(world.session.submitted), world.session.closed), (PROBE_UNREADABLE, 1, 1))

    def test_without_spans(self):
        world = World(spans=False)
        r = world.run(Backend())
        self.assertEqual(r.status, MAIN_SUBMITTED)
        self.assertIsNone(r.probe.age_hours)
        self.assertEqual(r.calibrations[1].source, "properties read right after the probe (no execution spans)")
        world = World(spans=False)
        r = world.run(Backend(), require_execution_spans=True)
        self.assertEqual((r.status, len(world.session.submitted), world.session.closed), (PROBE_UNREADABLE, 1, 1))

    def test_calibration_changed_after_the_probe(self):
        base = syn.properties()
        changed = redated(syn.set_gate(base, "cz", [3, 4], error=8e-3), "2030-01-01T06:01:00+00:00")
        world = World()
        r = world.run(Backend(base, base, changed))
        self.assertEqual(r.status, CALIBRATION_CHANGED)
        self.assertIsNone(r.main_job_id)
        self.assertEqual((len(world.session.submitted), world.session.closed), (1, 1))
        self.assertEqual(r.calibration_check.verdict, "CHANGED-STILL-PASS")
        self.assertEqual([c.subject() for c in r.calibration_check.changes], ["coupler (3, 4)"])
        self.assertRegex(r.reasons[0], r"^the calibration changed after the probe \(CHANGED-STILL-PASS; 1 of the 37 "
                                       r"entries compared changed; dated 2030-01-01T00:00:00\+00:00, now 2030-01-01T06:01:00\+00:00\)$")
        # a new date alone counts as a change too: the device was recalibrated after the probe
        world = World()
        r = world.run(Backend(base, base, redated(base, "2030-01-01T06:01:00+00:00")))
        self.assertEqual((r.status, r.calibration_check.verdict, len(world.session.submitted)),
                         (CALIBRATION_CHANGED, "UNCHANGED", 1))
        n = r.calibration_check.entries_compared
        self.assertEqual(r.reasons[0], "the calibration date changed after the probe (dated 2030-01-01T00:00:00+00:00, "
                         "now 2030-01-01T06:01:00+00:00) while the values the check reads on the plan's qubits and "
                         "couplers were unchanged (0 of the %d entries compared carry a new date)" % n)
        self.assertNotIn("changed after the probe (UNCHANGED", r.format_text())

    def test_recalibration_between_the_check_and_the_probe_is_checked_again(self):
        base = syn.properties()
        bad = redated(syn.set_gate(base, "cz", [0, 1], error=0.09), "2030-01-01T05:00:00+00:00")
        world = World()
        r = world.run(Backend(base, bad, bad))
        self.assertEqual((r.status, len(world.session.submitted), world.session.closed), (REFUSED_RECHECK, 1, 1))

    def test_preflight_refusal_opens_no_session(self):
        world = World()
        r = world.run(Backend(syn.set_gate(syn.properties(), "cz", [0, 1], error=0.09)))
        self.assertEqual(r.status, REFUSED_PREFLIGHT)
        self.assertEqual((world.sessions_opened, world.session.submitted, r.probe_job_id), (0, [], None))
        self.assertEqual(r.preflight.verdict, "FAIL")
        # a WARN is refused unless allowed
        warn = syn.set_gate(syn.properties(), "cz", [0, 1], error=0.03)
        world = World()
        self.assertEqual(world.run(Backend(warn)).status, REFUSED_PREFLIGHT)
        self.assertEqual(world.sessions_opened, 0)
        world = World()
        self.assertEqual(world.run(Backend(warn), allow_warn=True).status, MAIN_SUBMITTED)
        # a calibration older than its limit is a WARN of the check, and refused the same way
        world = World()
        self.assertEqual(world.run(Backend(), clock=Clock(T0 + dt.timedelta(hours=40))).status, REFUSED_PREFLIGHT)

    def test_exception_closes_the_session(self):
        world = World(main_error=RuntimeError("submission refused"))
        with self.assertRaises(RuntimeError) as caught:
            world.run(Backend())
        self.assertEqual(world.session.closed, 1)
        record = caught.exception.gated_run
        self.assertIsInstance(record, GatedRun)
        self.assertEqual((record.status, record.probe_job_id, record.main_job_id, record.session_closed),
                         ("ERROR", "probe-job", None, True))

        class Interrupting(Backend):
            def properties(self, refresh=False, datetime=None):
                if datetime is not None:
                    raise KeyboardInterrupt
                return super().properties(refresh, datetime)

        world = World()
        with self.assertRaises(KeyboardInterrupt):
            world.run(Interrupting())
        self.assertEqual((world.session.closed, len(world.session.submitted)), (1, 1))

    def test_the_callers_session(self):
        world = World()
        mine = Session()
        world.session = mine
        r = run_gated(Backend(), two_parts(), [user_circuit()], session=mine, clock=Clock(),
                      probe_options={"n_circuits": 10, "seed": 3}, sampler_factory=world.sampler_factory)
        self.assertEqual((r.status, mine.closed, r.session_closed), (MAIN_SUBMITTED, 0, False))
        self.assertEqual(len(mine.submitted), 2)
        world = World(probe_samples=broken_coupler_samples((0, 1)))
        mine = Session()
        world.session = mine
        r = run_gated(Backend(), two_parts(), [user_circuit()], session=mine, clock=Clock(),
                      probe_options={"n_circuits": 10, "seed": 3}, sampler_factory=world.sampler_factory)
        self.assertEqual((r.status, mine.closed, len(mine.submitted)), (PROBE_FAILED, 1, 1))

    def test_refusals_before_anything_is_submitted(self):
        world = World()
        with self.assertRaises(ValueError):
            world.run(Backend(), pubs=[])
        with self.assertRaises(ValueError):
            world.run(Backend(), plan={"parts": {"m": {"measured_qubits": [0]}}})
        with self.assertRaises(ValueError):                           # a light cone above the limit
            world.run(Backend(), probe_options=ProbeOptions(n_circuits=10, max_cone_qubits=3))
        self.assertEqual((world.sessions_opened, world.session.submitted), (0, []))

    def test_plan_from_the_circuits(self):
        world = World()
        r = world.run(Backend(), plan=None, pubs=[user_circuit()])
        self.assertEqual(r.status, MAIN_SUBMITTED)
        self.assertEqual(r.part_verdicts, {"main": "PASS"})
        r = World().run(Backend(), plan=Part("p", couplers={(0, 1): 1}))
        self.assertEqual(r.part_verdicts, {"p": "PASS"})


@unittest.skipUnless(HAVE_LOCAL_MODE, "qiskit-ibm-runtime with qiskit-aer is not installed")
class LocalTestingMode(unittest.TestCase):
    """qiskit-ibm-runtime's local testing mode: a fake backend, a real ``Session`` and ``SamplerV2`` on a simulator."""

    @classmethod
    def setUpClass(cls):
        cls.backend = FakeFez()
        props = cls.backend.properties().to_dict()
        cls.now = props["last_update_date"] + dt.timedelta(hours=1)
        qc = QuantumCircuit(4, name="main")
        qc.h(0)
        for q in range(3):
            qc.cx(q, q + 1)
        qc.measure_all()
        cls.main = transpile(qc, cls.backend, initial_layout=[0, 1, 2, 3], optimization_level=1, seed_transpiler=1)
        cls.plan = {"parts": {"main": {"couplers": [[0, 1], [1, 2], [2, 3]], "measured_qubits": [0, 1, 2, 3]}}}
        # the fake calibration is a fixed snapshot: its entries' own ages are not what this test is about
        cls.thresholds = Thresholds(max_entry_age_hours=None)

    def run_local(self, **kw):
        return run_gated(self.backend, self.plan, [self.main], thresholds=self.thresholds, two_qubit_gates=("cz",),
                         single_qubit_gates=("sx",), clock=lambda: self.now, **kw)

    def test_pass_then_main_job(self):
        r = self.run_local(probe_options=ProbeOptions(n_circuits=10, shots=500), main_shots=200)
        self.assertEqual(r.status, MAIN_SUBMITTED, r.format_text())
        self.assertEqual(r.description.two_qubit_gate, "cz")
        self.assertEqual(r.probe_verdict, "PASS")
        self.assertEqual(r.calibration_check.verdict, "UNCHANGED")
        self.assertIsNotNone(r.main_job_id)
        self.assertEqual(r.main_job.result()[0].data.meas.num_shots, 200)

    def test_fail_then_nothing(self):
        r = self.run_local(probe_options=ProbeOptions(n_circuits=10, shots=500,
                                                      thresholds=ProbeThresholds(pooled_slope_pass=1.5)))
        self.assertEqual((r.status, r.main_job_id, r.session_closed), (PROBE_FAILED, None, True))


if __name__ == "__main__":
    unittest.main()
