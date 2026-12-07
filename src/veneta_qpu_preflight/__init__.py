# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 VENETA Inc.
"""veneta-qpu-preflight: a check to run before sending circuits to a processor.

Given the calibration a processor reports and the qubits and couplers a job
will use, it says PASS, WARN or FAIL per part and for the whole plan, with
reasons.  It reads reported values; it does not measure anything.

A second module, :mod:`veneta_qpu_preflight.probe`, builds depth-one probe
circuits for the user to run and reads their samples.
"""
from .api import check_properties
from .calibration import Calibration
from .check import CONTROL, FAIL, PASS, WARN, Finding, PartResult, PlanResult, check_plan
from .circuits import check_circuits, part_from_circuit, parts_from_circuits
from .plan import Part, parts_from_plan
from .probe import (
    ProbeDescription,
    ProbeResult,
    ProbeRow,
    ProbeThresholds,
    build_probe_circuits,
    couplers_from_backend,
    couplers_from_circuit,
    exact_correlators,
    measured_correlators,
    read_probe,
)
from .thresholds import (
    DEFAULT_GATE_LENGTH_GATE,
    DEFAULT_SINGLE_QUBIT_GATES,
    DEFAULT_TWO_QUBIT_GATES,
    Thresholds,
)

__version__ = "0.1.0"

__all__ = [
    "CONTROL",
    "FAIL",
    "PASS",
    "WARN",
    "Calibration",
    "DEFAULT_GATE_LENGTH_GATE",
    "DEFAULT_SINGLE_QUBIT_GATES",
    "DEFAULT_TWO_QUBIT_GATES",
    "Finding",
    "Part",
    "PartResult",
    "PlanResult",
    "ProbeDescription",
    "ProbeResult",
    "ProbeRow",
    "ProbeThresholds",
    "Thresholds",
    "build_probe_circuits",
    "check_circuits",
    "check_plan",
    "check_properties",
    "couplers_from_backend",
    "couplers_from_circuit",
    "exact_correlators",
    "measured_correlators",
    "part_from_circuit",
    "parts_from_circuits",
    "parts_from_plan",
    "read_probe",
    "__version__",
]
