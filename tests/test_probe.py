# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 VENETA Inc.
"""The live probe.  Offline: samples come from an exact state-vector sampler."""
import json
import math
import unittest

import numpy as np

from veneta_qpu_preflight import (
    ProbeDescription,
    ProbeThresholds,
    build_probe_circuits,
    exact_correlators,
    measured_correlators,
    read_probe,
)
from veneta_qpu_preflight import probe as probe_module

try:
    from qiskit import QuantumCircuit, transpile
    from qiskit.primitives import StatevectorSampler
    from qiskit.providers.fake_provider import GenericBackendV2
    from qiskit.quantum_info import Statevector
    from qiskit.transpiler import CouplingMap

    HAVE_QISKIT = True
except ImportError:  # pragma: no cover
    HAVE_QISKIT = False

# Small cuts of lattices; the qubit numbers are arbitrary physical labels.
PATH = [(2, 3), (3, 4), (4, 5), (5, 6)]
HEAVY_HEX = [(2, 3), (3, 4), (4, 5), (5, 6), (4, 7), (7, 9), (8, 9), (9, 10)]    # two rows joined by a bridge qubit
SQUARE_2X3 = [(0, 1), (1, 2), (3, 4), (4, 5), (0, 3), (1, 4), (2, 5)]
SQUARE_3X3 = SQUARE_2X3 + [(6, 7), (7, 8), (3, 6), (4, 7), (5, 8)]
CUTS = {"path": PATH, "heavy-hex": HEAVY_HEX, "square 2x3": SQUARE_2X3, "square 3x3": SQUARE_3X3}


def sample(circuits, shots, seed=5):
    # A generator, not an integer: an integer seed would restart the same random stream for every circuit
    # and the circuits' sampling errors would no longer be independent.
    return StatevectorSampler(seed=np.random.default_rng(seed)).run(list(circuits), shots=shots).result()


def bit_arrays(result):
    """Per circuit an array (shots, bits) with column j = classical bit j, built from the counts keys."""
    out = []
    for pub in result:
        rows = []
        for key, n in pub.data.probe.get_counts().items():
            rows += [[int(ch) for ch in reversed(key)]] * n
        out.append(np.asarray(rows, dtype=np.uint8))
    return out


def full_state_correlators(circuit, description):
    probabilities = Statevector(circuit.remove_final_measurements(inplace=False)).probabilities()
    index = np.arange(len(probabilities))
    z = 1 - 2 * ((index[:, None] >> np.arange(circuit.num_qubits)) & 1)
    return np.array([np.sum(probabilities * z[:, a] * z[:, b]) for a, b in description.couplers])


class Defaults(unittest.TestCase):
    def test_default_values(self):
        t = ProbeThresholds()
        self.assertEqual((t.fault_slope, t.fault_sigmas, t.not_judged_standard_error, t.pooled_slope_pass), (0.6, 3.0, 0.1, 0.75))
        self.assertEqual((probe_module.DEFAULT_N_CIRCUITS, probe_module.DEFAULT_SHOTS), (20, 500))
        self.assertEqual(probe_module.DEFAULT_MAX_CONE_QUBITS, 12)
        self.assertEqual(probe_module.DEFAULT_ANGLE_RANGE, (math.pi / 8, 3 * math.pi / 8))


@unittest.skipUnless(HAVE_QISKIT, "qiskit is not installed")
class Circuits(unittest.TestCase):
    def test_structure(self):
        circuits, d = build_probe_circuits(HEAVY_HEX, seed=1)
        self.assertEqual(len(circuits), 20)
        self.assertEqual(d.qubits, [2, 3, 4, 5, 6, 7, 8, 9, 10])
        self.assertEqual(d.num_qubits, 11)
        for qc in circuits:
            self.assertEqual(qc.num_qubits, 11)
            self.assertEqual(set(qc.count_ops()), {"sx", "rz", "rzz", "measure"})
            pairs = sorted(
                tuple(sorted(qc.find_bit(q).index for q in inst.qubits)) for inst in qc.data if inst.operation.name == "rzz"
            )
            self.assertEqual(pairs, sorted(d.couplers))            # depth one: each coupler exactly once
            measured = {qc.find_bit(inst.clbits[0]).index: qc.find_bit(inst.qubits[0]).index
                        for inst in qc.data if inst.operation.name == "measure"}
            self.assertEqual(measured, dict(enumerate(d.qubits)))  # classical bit j holds the j-th probe qubit

    def test_angles_seed_and_signs(self):
        _, d = build_probe_circuits(PATH, seed=1)
        _, same = build_probe_circuits(PATH, seed=1)
        _, other = build_probe_circuits(PATH, seed=2)
        self.assertEqual(d.angles, same.angles)
        self.assertNotEqual(d.angles, other.angles)
        flat = np.asarray(d.angles).ravel()
        self.assertTrue((flat >= math.pi / 8).all() and (flat <= 3 * math.pi / 8).all())
        self.assertEqual(d.rx_angles[:4], [math.pi / 4, -math.pi / 4, math.pi / 4, -math.pi / 4])
        _, wide = build_probe_circuits(PATH, n_circuits=3, seed=1, angle_range=(0.1, 0.2), rx_angle=0.3)
        self.assertEqual(len(wide.angles), 3)
        self.assertTrue((np.asarray(wide.angles) <= 0.2).all())
        self.assertEqual(wide.rx_angles, [0.3, -0.3, 0.3])

    def test_exact_correlators_have_both_signs(self):
        _, d = build_probe_circuits(SQUARE_3X3, seed=1)
        exact = exact_correlators(d)
        self.assertEqual(exact.shape, (20, 12))
        self.assertTrue((exact[0::2] > 0.02).all() or (exact[0::2] < -0.02).all())
        self.assertTrue((np.sign(exact[0::2]) == -np.sign(exact[1::2])).all())

    def test_bad_arguments(self):
        with self.assertRaises(ValueError):
            build_probe_circuits(PATH, two_qubit_gate="cx")
        with self.assertRaises(ValueError):
            build_probe_circuits([(0, 1), (1, 0)])
        with self.assertRaises(ValueError):
            build_probe_circuits([])
        with self.assertRaises(ValueError):
            build_probe_circuits()
        with self.assertRaises(ValueError):
            build_probe_circuits(PATH, num_qubits=4)

    def test_couplers_from_backend_and_from_circuit(self):
        for basis, gate in ((["cz", "rzz", "sx", "rz", "x", "id"], "rzz"), (["cz", "sx", "rz", "x", "id"], "cz")):
            backend = GenericBackendV2(num_qubits=5, basis_gates=basis, coupling_map=CouplingMap.from_line(5), seed=1)
            circuits, d = build_probe_circuits(backend=backend, qubits=[1, 2, 3], two_qubit_gate=gate, n_circuits=4)
            self.assertEqual(d.couplers, [(1, 2), (2, 3)])
            for qc in circuits:
                self.assertEqual(qc.num_qubits, 5)
                for inst in qc.data:                               # every instruction is native on its physical qubits
                    qargs = tuple(qc.find_bit(q).index for q in inst.qubits)
                    self.assertTrue(backend.target.instruction_supported(inst.operation.name, qargs), inst.operation.name)
            with self.assertRaises(ValueError):
                build_probe_circuits([(0, 2)], backend=backend)
        logical = QuantumCircuit(3)
        logical.cx(0, 1)
        logical.cx(1, 2)
        transpiled = transpile(logical, backend, initial_layout=[2, 3, 4], optimization_level=1, seed_transpiler=3)
        _, d = build_probe_circuits(transpiled, n_circuits=2)
        self.assertEqual(d.couplers, [(2, 3), (3, 4)])
        self.assertEqual(d.num_qubits, 5)


@unittest.skipUnless(HAVE_QISKIT, "qiskit is not installed")
class ExactValues(unittest.TestCase):
    def test_light_cone_values_equal_the_full_state_vector(self):
        for name, cut in CUTS.items():
            circuits, d = build_probe_circuits(cut, n_circuits=6, seed=4)
            exact = exact_correlators(d)
            for c, qc in enumerate(circuits):
                worst = float(np.abs(full_state_correlators(qc, d) - exact[c]).max())
                self.assertLess(worst, 1e-10, name)

    def test_cz_form_equals_rzz_form_in_distribution(self):
        for name, cut in CUTS.items():
            rzz, d_rzz = build_probe_circuits(cut, n_circuits=4, seed=9, two_qubit_gate="rzz")
            cz, d_cz = build_probe_circuits(cut, n_circuits=4, seed=9, two_qubit_gate="cz")
            self.assertEqual(d_rzz.angles, d_cz.angles)
            self.assertEqual(set(cz[0].count_ops()), {"sx", "rz", "cz", "measure"})
            self.assertEqual(cz[0].count_ops()["cz"], 2 * len(cut))
            for a, b in zip(rzz, cz, strict=True):
                pa = Statevector(a.remove_final_measurements(inplace=False)).probabilities()
                pb = Statevector(b.remove_final_measurements(inplace=False)).probabilities()
                self.assertLess(float(np.abs(pa - pb).max()), 1e-10, name)

    def test_cone_sizes_and_limit(self):
        _, d = build_probe_circuits(SQUARE_3X3, n_circuits=1)
        self.assertEqual(max(len(probe_module.light_cone(d, c)) for c in d.couplers), 7)
        star = [(0, leaf) for leaf in range(1, 13)]                # every cone holds all 13 qubits
        _, d = build_probe_circuits(star, n_circuits=2)
        with self.assertRaises(ValueError) as caught:
            exact_correlators(d)
        self.assertIn("above the limit of 12", str(caught.exception))
        with self.assertRaises(ValueError):
            read_probe(d, [{"0" * 13: 1}] * 2)
        self.assertEqual(exact_correlators(d, max_cone_qubits=13).shape, (2, 12))
        with self.assertRaises(ValueError):
            exact_correlators(d, max_cone_qubits=21)


@unittest.skipUnless(HAVE_QISKIT, "qiskit is not installed")
class Reading(unittest.TestCase):
    def test_exact_sampling_passes_with_slopes_near_one(self):
        for name, cut in CUTS.items():
            for gate in ("rzz", "cz"):
                circuits, d = build_probe_circuits(cut, seed=3, two_qubit_gate=gate)
                r = read_probe(d, sample(circuits, 500))
                self.assertEqual(r.verdict, "PASS", name)
                self.assertTrue(r.passed)
                self.assertEqual((len(r.faults), len(r.not_judged)), (0, 0), name)
                self.assertLess(abs(r.pooled_slope - 1.0), 0.05, name)
                for row in r.rows:
                    self.assertEqual(row.status, "ok")
                    self.assertLess(abs(row.slope - 1.0), 5 * row.standard_error, name)
                    self.assertLess(row.standard_error, 0.1)
                self.assertEqual((r.n_circuits, r.shots_min, r.shots_max), (20, 500, 500))

    def test_independent_bit_flips_lower_the_slope_by_the_expected_factor(self):
        p = 0.1                                                    # each measured bit flipped with this probability
        circuits, d = build_probe_circuits(SQUARE_3X3, seed=3)
        rng = np.random.default_rng(77)
        flipped = [bits ^ (rng.random(bits.shape) < p) for bits in bit_arrays(sample(circuits, 4000))]
        r = read_probe(d, flipped)
        self.assertLess(abs(r.pooled_slope - (1 - 2 * p) ** 2), 0.03)   # <ZZ> scales by (1 - 2p)^2 = 0.64
        self.assertEqual(r.verdict, "FAIL")                              # below the pooled pass line of 0.75
        self.assertEqual(r.faults, [])                                   # 0.64 is not below the fault line of 0.6
        for row in r.rows:
            self.assertLess(abs(row.slope - 0.64), 0.08)

    def test_dead_coupler_is_a_fault(self):
        dead = (3, 4)
        circuits, d = build_probe_circuits(SQUARE_3X3, seed=3)
        broken = []
        for qc in circuits:                                        # the same circuits with the gate on one coupler removed
            out = qc.copy_empty_like()
            for inst in qc.data:
                pair = tuple(sorted(qc.find_bit(q).index for q in inst.qubits))
                if not (inst.operation.name == "rzz" and pair == dead):
                    out.append(inst.operation, inst.qubits, inst.clbits)
            broken.append(out)
        r = read_probe(d, sample(broken, 500))
        self.assertEqual(r.verdict, "FAIL")
        self.assertEqual([row.coupler for row in r.faults], [dead])
        self.assertLess(abs(r.faults[0].slope), 0.2)
        self.assertIn("FAULT: coupler (3, 4)", r.format_text())
        self.assertEqual(r.to_dict()["faults"][0]["coupler"], [3, 4])

    def test_too_few_shots_is_not_judged(self):
        circuits, d = build_probe_circuits(SQUARE_3X3, seed=3)
        r = read_probe(d, sample(circuits, 8))
        self.assertGreaterEqual(len(r.not_judged), 10)
        self.assertEqual([row for row in r.rows if row.status == "ok"], [])
        for row in r.not_judged:
            self.assertGreater(row.standard_error, 0.1)
        self.assertEqual(len(r.to_dict()["not_judged"]), len(r.not_judged))
        self.assertIn("NOT JUDGED: coupler", r.format_text())

    def test_thresholds_are_parameters(self):
        circuits, d = build_probe_circuits(SQUARE_3X3, seed=3)
        good = sample(circuits, 500)
        strict = read_probe(d, good, thresholds=ProbeThresholds(not_judged_standard_error=0.005))
        self.assertEqual(len(strict.not_judged), 12)
        self.assertEqual(strict.verdict, "PASS")
        self.assertEqual(read_probe(d, good, thresholds=ProbeThresholds(pooled_slope_pass=1.2)).verdict, "FAIL")
        self.assertEqual(len(read_probe(d, good, thresholds=ProbeThresholds(fault_slope=1.5)).faults), 12)
        rng = np.random.default_rng(78)
        flipped = [bits ^ (rng.random(bits.shape) < 0.1) for bits in bit_arrays(sample(circuits, 4000))]
        self.assertEqual(read_probe(d, flipped).verdict, "FAIL")
        self.assertEqual(read_probe(d, flipped, thresholds=ProbeThresholds(pooled_slope_pass=0.6)).verdict, "PASS")
        self.assertEqual(len(read_probe(d, flipped, thresholds=ProbeThresholds(fault_slope=0.9)).faults), 12)
        self.assertEqual(read_probe(d, flipped, thresholds=ProbeThresholds(fault_slope=0.9, fault_sigmas=100.0)).faults, [])

    def test_result_forms_agree(self):
        circuits, d = build_probe_circuits(HEAVY_HEX, seed=6, n_circuits=5)
        result = sample(circuits, 300)
        reference = read_probe(d, result).to_dict()                                         # the Sampler result itself
        self.assertEqual(read_probe(d, list(result)).to_dict(), reference)                 # its per-circuit results
        self.assertEqual(read_probe(d, [pub.data.probe for pub in result]).to_dict(), reference)          # BitArray
        counts = [pub.data.probe.get_counts() for pub in result]
        self.assertEqual(read_probe(d, counts).to_dict(), reference)                        # counts, bit-string keys
        as_int = [{int(key, 2): n for key, n in c.items()} for c in counts]
        self.assertEqual(read_probe(d, as_int).to_dict(), reference)                        # counts, integer keys
        as_hex = [{hex(int(key, 2)): n for key, n in c.items()} for c in counts]
        self.assertEqual(read_probe(d, as_hex).to_dict(), reference)                        # counts, 0x keys
        self.assertEqual(read_probe(d, bit_arrays(result)).to_dict(), reference)            # arrays of 0/1
        json.dumps(reference)

    def test_description_round_trip(self):
        circuits, d = build_probe_circuits(PATH, seed=6, n_circuits=4, two_qubit_gate="cz")
        again = ProbeDescription.from_dict(json.loads(json.dumps(d.to_dict())))
        self.assertEqual(again, d)
        result = sample(circuits, 200)
        self.assertEqual(read_probe(again, result).to_dict(), read_probe(d, result).to_dict())

    def test_wrong_number_of_results_or_bits(self):
        circuits, d = build_probe_circuits(PATH, seed=6, n_circuits=4)
        result = sample(circuits, 50)
        with self.assertRaises(ValueError):
            read_probe(d, list(result)[:3])
        with self.assertRaises(ValueError):
            read_probe(d, [{"0000": 5}] * 4)                       # five qubits are measured, not four
        with self.assertRaises(ValueError):
            read_probe(d, [{"0x40": 5}] * 4)


class BitOrder(unittest.TestCase):
    """Classical bit j is the j-th probe qubit in ascending order; no qiskit needed here."""

    def description(self):
        return ProbeDescription(
            couplers=[(4, 7), (7, 9)], qubits=[4, 7, 9], angles=[[0.5, 0.6]], rx_angles=[math.pi / 4], seed=0, num_qubits=10
        )

    def test_rightmost_character_is_the_lowest_qubit(self):
        d = self.description()
        # only qubit 4 (classical bit 0) reads 1: Z4 Z7 = -1 and Z7 Z9 = +1
        for form in ({"001": 10}, {1: 10}, {"0x1": 10}, np.array([[1, 0, 0]] * 10), {"0 0_1": 10}):
            measured, shots = measured_correlators(d, [form])
            self.assertEqual(measured.tolist(), [[-1.0, 1.0]])
            self.assertEqual(shots.tolist(), [10.0])
        # only qubit 9 (classical bit 2) reads 1: Z4 Z7 = +1 and Z7 Z9 = -1
        for form in ({"100": 10}, {4: 10}, {"0x4": 10}, np.array([[0, 0, 1]] * 10)):
            measured, _ = measured_correlators(d, [form])
            self.assertEqual(measured.tolist(), [[1.0, -1.0]])

    def test_counts_are_weighted(self):
        measured, shots = measured_correlators(self.description(), {"000": 30, "001": 10})
        self.assertEqual(measured.tolist(), [[0.5, 1.0]])
        self.assertEqual(shots.tolist(), [40.0])

    @unittest.skipUnless(HAVE_QISKIT, "qiskit is not installed")
    def test_order_against_a_sampler(self):
        # X on physical qubit 9 only; the sampled classical bit 2 must read 1
        d = self.description()
        qc = QuantumCircuit(10, 3)
        qc.x(9)
        for j, q in enumerate(d.qubits):
            qc.measure(q, j)
        result = StatevectorSampler(seed=1).run([qc], shots=20).result()
        self.assertEqual(result[0].data.c.get_counts(), {"100": 20})
        measured, _ = measured_correlators(d, [result[0].data.c])
        self.assertEqual(measured.tolist(), [[1.0, -1.0]])


if __name__ == "__main__":
    unittest.main()
