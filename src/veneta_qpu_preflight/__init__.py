# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 VENETA Inc.
"""veneta-qpu-preflight: a check to run before sending circuits to a processor.

Given the calibration a processor reports and the qubits and couplers a job
will use, it says PASS, WARN or FAIL per part and for the whole plan, with
reasons.  It reads reported values; it does not measure anything.

A second module, :mod:`veneta_qpu_preflight.probe`, builds depth-one probe
circuits for the user to run and reads their samples.

For long queues: :mod:`veneta_qpu_preflight.embedded` puts the probe inside
the user's own job, :mod:`veneta_qpu_preflight.postcheck` compares the
calibration at submission with the one in force at execution, and
:mod:`veneta_qpu_preflight.queue_check` warns when the wait is likely to
outlast the calibration.  :mod:`veneta_qpu_preflight.gated` runs the probe in a
session and submits the main job in the same session only if the probe
passes; it is the one module that submits jobs, through the caller's backend
and account.
"""
from .api import check_properties
from .calibration import Calibration
from .check import CONTROL, FAIL, PASS, WARN, EntryAge, EntryAges, Finding, PartResult, PlanResult, check_plan
from .circuits import check_circuits, part_from_circuit, parts_from_circuits
from .embedded import EmbeddedJob, EmbeddedResult, embed_probe, read_embedded
from .gated import (
    CALIBRATION_CHANGED,
    MAIN_SUBMITTED,
    PROBE_FAILED,
    PROBE_UNREADABLE,
    REFUSED_PREFLIGHT,
    REFUSED_RECHECK,
    CalibrationStamp,
    GatedRun,
    ProbeOptions,
    run_gated,
)
from .plan import Part, parts_from_plan
from .postcheck import (
    CHANGED_FAIL,
    CHANGED_STILL_PASS,
    CHANGED_WARN,
    UNCHANGED,
    Change,
    ExecutionWindow,
    PostCheckResult,
    execution_window,
    post_check,
    window_from_spans,
)
from .probe import (
    DEFAULT_PROBE_MAX_AGE_HOURS,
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
from .queue_check import QueueCheck, queue_warning
from .thresholds import (
    DEFAULT_GATE_LENGTH_GATE,
    DEFAULT_SINGLE_QUBIT_GATES,
    DEFAULT_TWO_QUBIT_GATES,
    Thresholds,
)

__version__ = "0.3.0.dev0"

__all__ = [
    "CALIBRATION_CHANGED",
    "CHANGED_FAIL",
    "CHANGED_STILL_PASS",
    "CHANGED_WARN",
    "CONTROL",
    "Calibration",
    "CalibrationStamp",
    "Change",
    "DEFAULT_GATE_LENGTH_GATE",
    "DEFAULT_PROBE_MAX_AGE_HOURS",
    "DEFAULT_SINGLE_QUBIT_GATES",
    "DEFAULT_TWO_QUBIT_GATES",
    "EmbeddedJob",
    "EmbeddedResult",
    "EntryAge",
    "EntryAges",
    "ExecutionWindow",
    "FAIL",
    "Finding",
    "GatedRun",
    "MAIN_SUBMITTED",
    "PASS",
    "PROBE_FAILED",
    "PROBE_UNREADABLE",
    "Part",
    "PartResult",
    "PlanResult",
    "PostCheckResult",
    "ProbeDescription",
    "ProbeOptions",
    "ProbeResult",
    "ProbeRow",
    "ProbeThresholds",
    "QueueCheck",
    "REFUSED_PREFLIGHT",
    "REFUSED_RECHECK",
    "Thresholds",
    "UNCHANGED",
    "WARN",
    "build_probe_circuits",
    "check_circuits",
    "check_plan",
    "check_properties",
    "couplers_from_backend",
    "couplers_from_circuit",
    "embed_probe",
    "exact_correlators",
    "execution_window",
    "measured_correlators",
    "part_from_circuit",
    "parts_from_circuits",
    "parts_from_plan",
    "post_check",
    "queue_warning",
    "read_embedded",
    "read_probe",
    "run_gated",
    "window_from_spans",
    "__version__",
]
