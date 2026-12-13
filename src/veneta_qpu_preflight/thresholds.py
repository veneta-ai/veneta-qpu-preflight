# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 VENETA Inc.
"""Thresholds of the pre-flight check.

The default values are the ones we use for our own work.  They are not a
recommendation by any device vendor and they are not tuned to a particular
processor: every one of them is a parameter.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, Mapping, Optional


@dataclass(frozen=True)
class Thresholds:
    """Limits used by :func:`veneta_qpu_preflight.check_plan`.

    All defaults are our own working values; change any of them.

    Attributes:
        two_qubit_error_fail: a reported two-qubit gate error at or above this
            value is a FAIL (default 0.05).
        two_qubit_error_warn: at or above this value, and below the fail
            limit, it is a WARN (default 0.02).
        two_qubit_error_fail_by_gate: optional fail limit per gate name, for
            example ``{"rzz": 0.08}``; a gate not named here uses
            ``two_qubit_error_fail``.
        readout_error_fail: a reported readout error at or above this value
            is a FAIL (default 0.10).
        readout_error_warn: at or above this value it is a WARN (default 0.05).
        single_qubit_error_fail: a reported single-qubit gate error at or
            above this value is a FAIL (default 0.01).
        coherence_warn_us: a reported T1 or T2 below this many microseconds is
            a WARN (default 30).
        gate_length_ratio_warn: a two-qubit gate longer than this multiple of
            the median over the couplers of the same part is a WARN
            (default 2).
        max_calibration_age_hours: a calibration older than this is reported
            (default 36).  ``None`` switches the age check off.
        stale_is_failure: when true, a calibration older than the limit is a
            FAIL instead of a WARN (default false).  The same holds for an
            entry older than ``max_entry_age_hours``.
        queue_wait_warn_hours: used only when the number of pending jobs is
            given.  When the expected wait in the queue is longer than this,
            the plan gets a WARN: the calibration checked now may not be the
            one in force when the job runs (default 12).
        queue_pending_jobs_warn: used only when the number of pending jobs is
            given and no time per job is: at or above this many pending jobs
            the plan gets a WARN (default 100).
        max_entry_age_hours: an entry the plan uses (a gate error, a readout
            error, T1 or T2 of a part's couplers and qubits) whose own date is
            older than this is reported (default 36, the same as
            ``max_calibration_age_hours``, and set separately).  ``None``
            switches the entry age check off; the ages are still listed.
        future_date_tolerance_minutes: a date in the calibration (the date
            of the file as a whole, or the date of an entry the plan uses)
            more than this many minutes after the moment of the check is a
            WARN: the clock of the check or the file is not what it should
            be (default 5).  Within this tolerance a date after the check
            gives no finding.  ``None`` switches this check off.  It does
            not depend on the two age limits.
    """

    two_qubit_error_fail: float = 0.05
    two_qubit_error_warn: float = 0.02
    two_qubit_error_fail_by_gate: Mapping[str, float] = field(default_factory=dict)
    readout_error_fail: float = 0.10
    readout_error_warn: float = 0.05
    single_qubit_error_fail: float = 0.01
    coherence_warn_us: float = 30.0
    gate_length_ratio_warn: float = 2.0
    max_calibration_age_hours: Optional[float] = 36.0
    stale_is_failure: bool = False
    queue_wait_warn_hours: float = 12.0
    queue_pending_jobs_warn: int = 100
    max_entry_age_hours: Optional[float] = 36.0
    future_date_tolerance_minutes: Optional[float] = 5.0

    def two_qubit_fail_for(self, gate: str) -> float:
        """The fail limit that applies to ``gate``."""
        return float(self.two_qubit_error_fail_by_gate.get(gate, self.two_qubit_error_fail))

    def to_dict(self) -> Dict[str, Any]:
        out = asdict(self)
        out["two_qubit_error_fail_by_gate"] = dict(self.two_qubit_error_fail_by_gate)
        return out


#: Two-qubit gates whose reported error is checked on every coupler used,
#: where the calibration reports the gate at all.
DEFAULT_TWO_QUBIT_GATES = ("cz", "rzz")

#: Single-qubit gates whose reported error is checked on every qubit used,
#: where the calibration reports the gate at all.
DEFAULT_SINGLE_QUBIT_GATES = ("sx", "rx")

#: The two-qubit gate whose reported length is compared with the median.
DEFAULT_GATE_LENGTH_GATE = "cz"
