# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 VENETA Inc.
"""The backend + transpiled-circuit entry point.  No network, synthetic values."""
import unittest

from veneta_qpu_preflight import CONTROL, FAIL, PASS, WARN, Calibration, Thresholds, check_circuits, part_from_circuit

from . import synthetic as syn

try:
    from qiskit import QuantumCircuit, transpile
    from qiskit.providers.fake_provider import GenericBackendV2
    from qiskit.transpiler import CouplingMap, InstructionProperties

    HAVE_QISKIT = True
except ImportError:  # pragma: no cover
    HAVE_QISKIT = False


def generic_backend():
    """A five-qubit line with cz, rzz, sx, rx; every reported value set by hand."""
    backend = GenericBackendV2(
        num_qubits=5,
        basis_gates=["cz", "rzz", "sx", "rx", "rz", "x", "id"],
        coupling_map=CouplingMap.from_line(5),
        seed=1234,
    )
    target = backend.target
    for name in ("cz", "rzz"):
        for qargs in list(target[name]):
            target.update_instruction_properties(name, qargs, InstructionProperties(duration=68e-9, error=5e-3))
    for name in ("sx", "rx", "x", "id"):
        for qargs in list(target[name]):
            target.update_instruction_properties(name, qargs, InstructionProperties(duration=32e-9, error=2e-4))
    for qargs in list(target["measure"]):
        target.update_instruction_properties("measure", qargs, InstructionProperties(duration=1e-6, error=0.012))
    return backend


def set_error(backend, name, pair, error):
    for qargs in (tuple(pair), tuple(reversed(pair))):
        backend.target.update_instruction_properties(name, qargs, InstructionProperties(duration=68e-9, error=error))


def logical_circuit():
    qc = QuantumCircuit(3, 3, name="three")
    qc.h(0)
    qc.cx(0, 1)
    qc.rzz(0.3, 1, 2)
    qc.barrier()
    qc.measure([0, 1, 2], [0, 1, 2])
    return qc


class _Props:
    def __init__(self, data):
        self._data = data

    def to_dict(self):
        return self._data


class StubBackend:
    """The smallest thing the entry point accepts: a name and ``.properties()``."""

    name = syn.DEVICE

    def __init__(self, data):
        self._data = data

    def properties(self):
        return _Props(self._data)


NO_AGE = Thresholds(max_calibration_age_hours=None)


@unittest.skipUnless(HAVE_QISKIT, "qiskit is not installed")
class TranspiledCircuitsOnGenericBackend(unittest.TestCase):
    def setUp(self):
        self.backend = generic_backend()
        self.circuit = transpile(logical_circuit(), self.backend, initial_layout=[1, 2, 3], optimization_level=1, seed_transpiler=7)

    def test_usage_is_read_from_physical_qubits(self):
        part = part_from_circuit(self.circuit)
        self.assertEqual(set(part.couplers), {(1, 2), (2, 3)})
        self.assertEqual(part.qubits, {1, 2, 3})
        self.assertEqual(part.measured_qubits, {1, 2, 3})
        self.assertEqual(part.coupler_gates[(2, 3)], {"rzz"})

    def test_pass(self):
        r = check_circuits(self.backend, self.circuit, thresholds=NO_AGE)
        self.assertEqual(r.calibration_source, "target")
        self.assertEqual(r.verdict, PASS)
        self.assertEqual(r.parts[0].name, "three")

    def test_target_has_no_date_so_age_warns_by_default(self):
        r = check_circuits(self.backend, self.circuit)
        self.assertEqual(r.verdict, WARN)
        self.assertIn("no date", r.calibration_findings[0].reason)

    def test_fail_on_a_used_coupler_only(self):
        set_error(self.backend, "rzz", (2, 3), 0.3)
        set_error(self.backend, "cz", (0, 1), 0.9)     # not used by the circuit
        r = check_circuits(self.backend, self.circuit, thresholds=NO_AGE)
        self.assertEqual(r.verdict, FAIL)
        fails = r.parts[0].of_level(FAIL)
        self.assertEqual([f.coupler for f in fails], [(2, 3)])
        self.assertIn("rzz gate_error 0.3", fails[0].reason)

    def test_control_coupler(self):
        set_error(self.backend, "rzz", (2, 3), 1.0)
        r = check_circuits(
            self.backend, self.circuit, thresholds=NO_AGE, control_couplers={(3, 2): "kept on purpose as a reference"}
        )
        self.assertEqual(r.verdict, PASS)
        self.assertEqual([f.coupler for f in r.parts[0].of_level(CONTROL)], [(2, 3)])

    def test_warn_and_override(self):
        set_error(self.backend, "cz", (1, 2), 0.03)
        self.assertEqual(check_circuits(self.backend, self.circuit, thresholds=NO_AGE).verdict, WARN)
        strict = Thresholds(max_calibration_age_hours=None, two_qubit_error_fail=0.025)
        self.assertEqual(check_circuits(self.backend, self.circuit, thresholds=strict).verdict, FAIL)

    def test_several_circuits_give_one_plan_verdict(self):
        other = QuantumCircuit(5, 1, name="pair")
        other.sx(3)
        other.cz(3, 4)
        other.measure(4, 0)
        set_error(self.backend, "cz", (3, 4), 0.4)
        r = check_circuits(self.backend, [self.circuit, other], thresholds=NO_AGE)
        self.assertEqual([p.verdict for p in r.parts], [PASS, FAIL])
        self.assertEqual(r.verdict, FAIL)

    def test_circuit_that_is_not_transpiled_fails(self):
        r = check_circuits(self.backend, logical_circuit(), thresholds=NO_AGE)
        self.assertEqual(r.verdict, FAIL)
        self.assertIn("no cx gate_error entry", [f.reason for f in r.parts[0].of_level(FAIL)])

    def test_wide_instruction_is_refused(self):
        qc = QuantumCircuit(3)
        qc.ccx(0, 1, 2)
        with self.assertRaises(ValueError):
            check_circuits(self.backend, qc, thresholds=NO_AGE)


@unittest.skipUnless(HAVE_QISKIT, "qiskit is not installed")
class StubBackendWithProperties(unittest.TestCase):
    def physical_circuit(self):
        qc = QuantumCircuit(5, 2, name="physical")
        qc.sx(1)
        qc.rzz(0.2, 1, 2)
        qc.delay(100, 4)          # a delay is not a use of qubit 4
        qc.measure([1, 2], [0, 1])
        return qc

    def test_properties_are_preferred_and_dated(self):
        r = check_circuits(StubBackend(syn.properties()), self.physical_circuit(), now=syn.FRESH_NOW)
        self.assertEqual(r.calibration_source, "properties")
        self.assertEqual(r.backend_name, syn.DEVICE)
        self.assertAlmostEqual(r.calibration_age_hours, 6.0)
        self.assertEqual(r.verdict, PASS)
        self.assertEqual(r.parts[0].qubits_used, 2)

    def test_stale(self):
        r = check_circuits(StubBackend(syn.properties()), self.physical_circuit(), now=syn.STALE_NOW)
        self.assertEqual(r.verdict, WARN)

    def test_circuit_uses_rzz_but_device_reports_none(self):
        r = check_circuits(StubBackend(syn.properties(fractional=False)), self.physical_circuit(), now=syn.FRESH_NOW)
        self.assertEqual(r.verdict, FAIL)
        self.assertEqual([f.reason for f in r.parts[0].of_level(FAIL)], ["no rzz gate_error entry"])

    def test_control_flow_blocks_are_read(self):
        qc = QuantumCircuit(5, 1, name="dynamic")
        qc.measure(0, 0)
        with qc.if_test((qc.clbits[0], 1)):
            qc.cz(3, 4)
        part = part_from_circuit(qc)
        self.assertEqual(set(part.couplers), {(3, 4)})
        self.assertEqual(part.measured_qubits, {0})

    def test_backend_without_calibration_is_refused(self):
        with self.assertRaises(TypeError):
            Calibration.from_backend(object())


if __name__ == "__main__":
    unittest.main()
