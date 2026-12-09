# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 VENETA Inc.
"""Queue warning: will the job run under the calibration checked now?

On a busy processor a job can wait in the queue for hours or days, and
processors recalibrate several times a day.  The check at submission then
describes a calibration that may no longer be in force when the job runs.

This module does not model the queue.  It takes the number of pending jobs
the user reads from the backend (``backend.status().pending_jobs``) and,
optionally, the user's own estimate of the seconds one job takes:

* with an estimate, the expected wait is ``pending jobs x seconds per job``,
  and it is a WARN when it is longer than ``wait_warn_hours`` (default 12);
* without one, it is a WARN when the count alone is at or above
  ``pending_jobs_warn`` (default 100), and the reason says that it is based
  on the count alone.

The recommendation that comes with a WARN is to embed the probe in the job
(:mod:`veneta_qpu_preflight.embedded`) and to run the post-check against the
calibration in force at execution (:mod:`veneta_qpu_preflight.postcheck`).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict, Optional

PASS, WARN = "PASS", "WARN"

DEFAULT_WAIT_WARN_HOURS = 12.0
DEFAULT_PENDING_JOBS_WARN = 100

RECOMMENDATION = (
    "embed the probe in the job and run the post-check against the calibration in force at execution"
)


@dataclass
class QueueCheck:
    """The result of :func:`queue_warning`."""

    verdict: str
    reason: str
    pending_jobs: int
    seconds_per_job: Optional[float]
    expected_wait_hours: Optional[float]
    wait_warn_hours: float
    pending_jobs_warn: int

    @property
    def basis(self) -> str:
        """``"estimate"`` when a time per job was given, else ``"count"``."""
        return "count" if self.seconds_per_job is None else "estimate"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "what": "queue warning: pending jobs against the validity of the calibration",
            "verdict": self.verdict,
            "reason": self.reason,
            "basis": self.basis,
            "pending_jobs": self.pending_jobs,
            "seconds_per_job": self.seconds_per_job,
            "expected_wait_hours": self.expected_wait_hours,
            "wait_warn_hours": self.wait_warn_hours,
            "pending_jobs_warn": self.pending_jobs_warn,
        }

    def format_text(self) -> str:
        return "queue: %s | %s" % (self.verdict, self.reason)


def queue_warning(
    pending_jobs: Any,
    seconds_per_job: Optional[float] = None,
    *,
    wait_warn_hours: float = DEFAULT_WAIT_WARN_HOURS,
    pending_jobs_warn: int = DEFAULT_PENDING_JOBS_WARN,
) -> QueueCheck:
    """Say whether the queue is likely to outlast the calibration.

    Args:
        pending_jobs: the number of jobs ahead, as the user reads it from
            ``backend.status().pending_jobs``.
        seconds_per_job: optional; the user's own estimate of the seconds one
            pending job takes.  The package has no estimate of its own.
        wait_warn_hours: with an estimate, a WARN when the expected wait is
            longer than this many hours (default 12).
        pending_jobs_warn: without an estimate, a WARN at or above this many
            pending jobs (default 100).

    Returns:
        A :class:`QueueCheck` with verdict PASS or WARN.  The queue can grow
        or shrink after the count was read, and jobs differ in length; the
        result is a warning, never a prediction.
    """
    if isinstance(pending_jobs, bool) or pending_jobs is None:
        raise ValueError("pending_jobs must be a whole number, got %r" % (pending_jobs,))
    count = int(pending_jobs)
    if count != pending_jobs or count < 0:
        raise ValueError("pending_jobs must be a whole number of zero or more, got %r" % (pending_jobs,))
    hours_limit = float(wait_warn_hours)
    if not (math.isfinite(hours_limit) and hours_limit > 0):
        raise ValueError("wait_warn_hours must be a positive number")
    if int(pending_jobs_warn) < 1:
        raise ValueError("pending_jobs_warn must be at least 1")
    if seconds_per_job is not None:
        per_job = float(seconds_per_job)
        if not (math.isfinite(per_job) and per_job >= 0):
            raise ValueError("seconds_per_job must be a number of zero or more")
        wait = count * per_job / 3600.0
        if wait > hours_limit:
            verdict = WARN
            reason = (
                "expected wait %.1f h (%d pending jobs x %g s, your estimate) is longer than the calibration "
                "validity of %g h; %s" % (wait, count, per_job, hours_limit, RECOMMENDATION)
            )
        else:
            verdict = PASS
            reason = "expected wait %.1f h (%d pending jobs x %g s, your estimate); limit %g h" % (
                wait, count, per_job, hours_limit)
        return QueueCheck(verdict, reason, count, per_job, wait, hours_limit, int(pending_jobs_warn))
    if count >= int(pending_jobs_warn):
        verdict = WARN
        reason = (
            "%d pending jobs, at or above %d; based on the count alone (no time per job given), the wait may "
            "outlast the calibration; %s" % (count, int(pending_jobs_warn), RECOMMENDATION)
        )
    else:
        verdict = PASS
        reason = "%d pending jobs, below %d; based on the count alone (no time per job given)" % (
            count, int(pending_jobs_warn))
    return QueueCheck(verdict, reason, count, None, None, hours_limit, int(pending_jobs_warn))
