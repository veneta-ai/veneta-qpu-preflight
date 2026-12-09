# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 VENETA Inc.
"""Entry point for a backend object and transpiled circuits.

The physical qubits and the two-qubit couplers are read from the circuits
themselves: in a circuit transpiled for a backend, the index of a circuit
qubit is the index of the physical qubit it runs on.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Sequence

from .calibration import Calibration
from .check import PlanResult, check_plan
from .plan import ControlCouplers, Part, normalise_control_couplers
from .thresholds import (
    DEFAULT_GATE_LENGTH_GATE,
    DEFAULT_SINGLE_QUBIT_GATES,
    DEFAULT_TWO_QUBIT_GATES,
    Thresholds,
)

#: Instructions that do not count as a use of a qubit.
IGNORED_INSTRUCTIONS = frozenset({"barrier", "delay"})


def _walk(circuit: Any, physical: Dict[int, int], part: Part) -> None:
    for instruction in circuit.data:
        operation = instruction.operation
        name = operation.name
        qubits = [physical[circuit.find_bit(q).index] for q in instruction.qubits]
        blocks = getattr(operation, "blocks", None)
        if blocks:  # a control-flow instruction: read the circuits inside it
            for block in blocks:
                _walk(block, {i: q for i, q in enumerate(qubits)}, part)
            continue
        if name in IGNORED_INSTRUCTIONS or not qubits:
            continue
        if name == "measure":
            part.qubits.update(qubits)
            part.measured_qubits.update(qubits)
        elif len(qubits) == 1:
            part.qubits.add(qubits[0])
        elif len(qubits) == 2:
            part.add_coupler(qubits[0], qubits[1], gate=name)
        else:
            raise ValueError(
                "instruction %r acts on %d qubits; pass circuits that are transpiled for the backend" % (name, len(qubits))
            )


def part_from_circuit(circuit: Any, name: Optional[str] = None) -> Part:
    """The qubits and couplers one transpiled circuit uses.

    Every instruction counts except barriers and delays.  A two-qubit
    instruction marks its pair as a coupler used and records the gate name;
    a ``measure`` marks its qubit as measured.  Control-flow instructions are
    read through to the circuits they contain.
    """
    part = Part(name=str(name if name is not None else getattr(circuit, "name", "circuit")))
    _walk(circuit, {i: i for i in range(circuit.num_qubits)}, part)
    return part


def parts_from_circuits(circuits: Any, control_couplers: ControlCouplers = None) -> List[Part]:
    """One :class:`Part` per circuit; duplicate circuit names get an index."""
    if hasattr(circuits, "data") and hasattr(circuits, "find_bit"):
        circuits = [circuits]
    circuits = list(circuits)
    if not circuits:
        raise ValueError("no circuits were given")
    declared = normalise_control_couplers(control_couplers)
    names = [str(getattr(c, "name", "circuit")) for c in circuits]
    parts: List[Part] = []
    for index, circuit in enumerate(circuits):
        name = names[index] if names.count(names[index]) == 1 else "%s[%d]" % (names[index], index)
        part = part_from_circuit(circuit, name=name)
        part.control_couplers = dict(declared)
        parts.append(part)
    return parts


def check_circuits(
    backend: Any,
    circuits: Any,
    *,
    control_couplers: ControlCouplers = None,
    thresholds: Optional[Thresholds] = None,
    two_qubit_gates: Sequence[str] = DEFAULT_TWO_QUBIT_GATES,
    single_qubit_gates: Sequence[str] = DEFAULT_SINGLE_QUBIT_GATES,
    required_gates: Sequence[str] = (),
    gate_length_gate: str = DEFAULT_GATE_LENGTH_GATE,
    source: str = "auto",
    now: Any = None,
    pending_jobs: Optional[int] = None,
    seconds_per_job: Optional[float] = None,
) -> PlanResult:
    """Check transpiled circuits against the calibration their backend reports.

    Args:
        backend: an ``IBMBackend`` of qiskit-ibm-runtime, or any object with
            ``.properties()`` or ``.target`` (see
            :meth:`Calibration.from_backend`).
        circuits: one transpiled ``QuantumCircuit`` or several.  Each circuit
            is one part of the plan.
        control_couplers: couplers kept on purpose, as ``{(a, b): "reason"}``
            or a list of ``{"coupler": [a, b], "reason": "..."}``; applied to
            every circuit.
        thresholds, two_qubit_gates, single_qubit_gates, required_gates,
        gate_length_gate, now, pending_jobs, seconds_per_job: as in :func:`veneta_qpu_preflight.check_plan`.
            The defaults are our own working values.
        source: ``"auto"``, ``"properties"`` or ``"target"``.

    On top of the listed gates, every two-qubit gate a circuit applies on a
    coupler must have an error entry on that coupler; a circuit that is not
    transpiled for the backend therefore fails with "no ... entry".

    Returns:
        A :class:`PlanResult` with one part per circuit and one verdict for
        the whole plan.
    """
    calibration = Calibration.from_backend(backend, source=source)
    parts = parts_from_circuits(circuits, control_couplers=control_couplers)
    return check_plan(
        calibration,
        parts,
        thresholds=thresholds,
        two_qubit_gates=two_qubit_gates,
        single_qubit_gates=single_qubit_gates,
        required_gates=required_gates,
        gate_length_gate=gate_length_gate,
        now=now,
        pending_jobs=pending_jobs,
        seconds_per_job=seconds_per_job,
    )
