# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 VENETA Inc.
"""Entry point for a properties dictionary and a plan description."""
from __future__ import annotations

import json
import os
from typing import Any, Mapping, Optional, Sequence, Union

from .calibration import Calibration
from .check import PlanResult, check_plan
from .plan import parts_from_plan
from .thresholds import (
    DEFAULT_GATE_LENGTH_GATE,
    DEFAULT_SINGLE_QUBIT_GATES,
    DEFAULT_TWO_QUBIT_GATES,
    Thresholds,
)


def _load(obj: Union[str, "os.PathLike[str]", Mapping[str, Any]]) -> Mapping[str, Any]:
    if isinstance(obj, Mapping):
        return obj
    with open(obj, "r", encoding="utf-8") as handle:
        return json.load(handle)


def check_properties(
    properties: Any,
    plan: Any,
    *,
    thresholds: Optional[Thresholds] = None,
    two_qubit_gates: Sequence[str] = DEFAULT_TWO_QUBIT_GATES,
    single_qubit_gates: Sequence[str] = DEFAULT_SINGLE_QUBIT_GATES,
    required_gates: Sequence[str] = (),
    gate_length_gate: str = DEFAULT_GATE_LENGTH_GATE,
    now: Any = None,
    pending_jobs: Optional[int] = None,
    seconds_per_job: Optional[float] = None,
) -> PlanResult:
    """Check a plan against a properties dictionary.

    Args:
        properties: a dictionary as ``backend.properties().to_dict()`` gives,
            or the path of a JSON file holding one.
        plan: a plan dictionary or the path of a JSON file holding one::

                {"parts": {"main": {
                    "couplers": [[0, 1], [1, 2]],
                    "measured_qubits": [0, 1, 2],
                    "control_couplers": [
                        {"coupler": [1, 2], "reason": "kept as a reference"}]}}}

        thresholds, two_qubit_gates, single_qubit_gates, required_gates,
        gate_length_gate, now, pending_jobs, seconds_per_job: as in :func:`veneta_qpu_preflight.check_plan`.
            The defaults are our own working values.

    Returns:
        A :class:`PlanResult`.
    """
    calibration = Calibration.from_properties_dict(_load(properties))
    parts = parts_from_plan(_load(plan))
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
