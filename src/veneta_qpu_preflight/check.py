# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 VENETA Inc.
"""The pre-flight check: a plan against the calibration a device reports.

For every part of the plan the check lists findings at three levels:

* FAIL: an entry the part needs is missing or not a number, or a reported
  error is at or above its fail limit;
* CONTROL: the same, on a coupler the plan declares as kept on purpose with
  a written reason; it is listed and does not fail the part;
* WARN: a value at or above its warning level, a short T1 or T2, an
  unusually long two-qubit gate, a calibration older than the limit, an
  entry the part uses whose own date is older than the limit and older than
  the date of the calibration as a whole, or a date (of the calibration or of
  a used entry) after the moment of the check by more than the tolerance.

A part's verdict is FAIL when it has a FAIL finding, else WARN when it has a
WARN finding, else PASS.  The plan's verdict is the worst of its parts and of
the findings about the calibration as a whole.

The check reads reported values only.  It measures nothing, and a PASS is not
a statement about how a job will run.
"""
from __future__ import annotations

import datetime as _dt
import math
import statistics
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple, cast

from .calibration import Calibration, Coupler, describe_hours, hours_after, parse_time
from .plan import Part
from .queue_check import QueueCheck, queue_warning
from .thresholds import (
    DEFAULT_GATE_LENGTH_GATE,
    DEFAULT_SINGLE_QUBIT_GATES,
    DEFAULT_TWO_QUBIT_GATES,
    Thresholds,
)

PASS, WARN, FAIL, CONTROL = "PASS", "WARN", "FAIL", "CONTROL"
_RANK = {PASS: 0, WARN: 1, FAIL: 2}


@dataclass
class Finding:
    """One line of the report.

    ``level`` is FAIL, CONTROL or WARN.  Exactly one of ``coupler`` and
    ``qubit`` is set, or neither when the finding is about the calibration or
    the part as a whole.  ``control_reason`` repeats the written reason of a
    declared control coupler.
    """

    level: str
    reason: str
    coupler: Optional[Coupler] = None
    qubit: Optional[int] = None
    control_reason: Optional[str] = None

    def subject(self) -> str:
        if self.coupler is not None:
            return "coupler (%d, %d)" % self.coupler
        if self.qubit is not None:
            return "qubit %d" % self.qubit
        return "calibration"

    def to_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"level": self.level, "reason": self.reason}
        if self.coupler is not None:
            out["coupler"] = list(self.coupler)
        if self.qubit is not None:
            out["qubit"] = self.qubit
        if self.control_reason is not None:
            out["control_reason"] = self.control_reason
        return out


def _show_date(t: _dt.datetime) -> str:
    return t.isoformat(sep=" ", timespec="minutes")


@dataclass
class EntryAge:
    """The date and the age of one calibration entry a plan uses.

    ``entry`` names the entry (``"rzz gate_error"``, ``"readout error"``,
    ``"T1"``, ...); exactly one of ``coupler`` and ``qubit`` is set.
    """

    entry: str
    date: _dt.datetime
    age_hours: float
    coupler: Optional[Coupler] = None
    qubit: Optional[int] = None

    def subject(self) -> str:
        if self.coupler is not None:
            return "coupler (%d, %d)" % self.coupler
        return "qubit %d" % cast(int, self.qubit)

    def describe(self) -> str:
        return "%s of %s dated %s, %.1f h old" % (self.entry, self.subject(), _show_date(self.date), self.age_hours)

    def to_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"entry": self.entry}
        if self.coupler is not None:
            out["coupler"] = list(self.coupler)
        if self.qubit is not None:
            out["qubit"] = self.qubit
        out["date"] = self.date.isoformat()
        out["age_hours"] = self.age_hours
        return out


@dataclass
class EntryAges:
    """The ages of the calibration entries a part, or a whole plan, uses.

    The entries are the ones the check reads on the part's couplers and
    qubits: the error of every checked two-qubit gate per coupler, the error
    of every checked single-qubit gate per qubit, the readout error of every
    measured qubit, and T1 and T2.  An entry the source does not date is
    counted in ``not_dated`` and gives no finding.

    Attributes:
        entries_used: the entries present in the calibration that the check
            reads for this part or plan.
        not_dated: how many of them carry no date.
        oldest: the oldest dated entry, or ``None``.
        median_age_hours: the median age of the dated entries, or ``None``.
        older_than_limit: how many dated entries are older than
            ``limit_hours``; ``None`` when the limit is switched off.
        limit_hours: ``Thresholds.max_entry_age_hours``.
        note: why no entry is dated, where that is known (a ``Target``).
    """

    entries_used: int
    not_dated: int
    oldest: Optional[EntryAge]
    median_age_hours: Optional[float]
    older_than_limit: Optional[int]
    limit_hours: Optional[float]
    note: Optional[str] = None

    @property
    def dated(self) -> int:
        return self.entries_used - self.not_dated

    def to_dict(self) -> Dict[str, Any]:
        return {
            "entries_used": self.entries_used,
            "dated": self.dated,
            "not_dated": self.not_dated,
            "oldest": None if self.oldest is None else self.oldest.to_dict(),
            "median_age_hours": self.median_age_hours,
            "older_than_limit": self.older_than_limit,
            "limit_hours": self.limit_hours,
            **({} if self.note is None else {"note": self.note}),
        }

    def format_text(self) -> str:
        """One line: dated count, oldest entry, median age, count over the limit."""
        if self.entries_used == 0:
            return "entry ages: no entries used"
        if self.dated == 0:
            return "entry ages: %d used entries, not dated%s" % (
                self.entries_used, "" if self.note is None else " (%s)" % self.note)
        items = ["%d of %d used entries dated" % (self.dated, self.entries_used)]
        if self.oldest is not None:
            items.append("oldest %s" % self.oldest.describe())
        if self.median_age_hours is not None:
            items.append("median %.1f h" % self.median_age_hours)
        if self.limit_hours is None:
            items.append("limit off")
        else:
            items.append("%d older than %g h" % (self.older_than_limit or 0, self.limit_hours))
        if self.not_dated:
            items.append("%d not dated" % self.not_dated)
        return "entry ages: " + " | ".join(items)


_UsedEntry = Tuple[str, Optional[Coupler], Optional[int], Optional[_dt.datetime]]


def _entry_ages(used: Sequence[_UsedEntry], checked_at: _dt.datetime, limit: Optional[float], note: Optional[str]) -> EntryAges:
    ages = [
        EntryAge(entry, date, (checked_at - date).total_seconds() / 3600.0, coupler=coupler, qubit=qubit)
        for entry, coupler, qubit, date in used
        if date is not None
    ]
    oldest = max(ages, key=lambda a: a.age_hours) if ages else None
    return EntryAges(
        entries_used=len(used),
        not_dated=len(used) - len(ages),
        oldest=oldest,
        median_age_hours=statistics.median(a.age_hours for a in ages) if ages else None,
        older_than_limit=None if limit is None else sum(1 for a in ages if a.age_hours > limit),
        limit_hours=limit,
        note=note if not ages else None,
    )


def _verdict(findings: Iterable[Finding]) -> str:
    levels = {f.level for f in findings}
    return FAIL if FAIL in levels else WARN if WARN in levels else PASS


@dataclass
class PartResult:
    """The findings and the verdict of one part."""

    name: str
    couplers_used: int
    qubits_used: int
    measured_qubits: int
    findings: List[Finding] = field(default_factory=list)
    entry_ages: Optional[EntryAges] = None

    @property
    def verdict(self) -> str:
        return _verdict(self.findings)

    def of_level(self, level: str) -> List[Finding]:
        return [f for f in self.findings if f.level == level]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "verdict": self.verdict,
            "couplers_used": self.couplers_used,
            "qubits_used": self.qubits_used,
            "measured_qubits": self.measured_qubits,
            "fail": [f.to_dict() for f in self.of_level(FAIL)],
            "control": [f.to_dict() for f in self.of_level(CONTROL)],
            "warn": [f.to_dict() for f in self.of_level(WARN)],
            **({} if self.entry_ages is None else {"entry_ages": self.entry_ages.to_dict()}),
        }


@dataclass
class PlanResult:
    """The result of a pre-flight check of a whole plan."""

    parts: List[PartResult]
    calibration_findings: List[Finding]
    backend_name: Optional[str]
    calibration_source: str
    last_update: Optional[_dt.datetime]
    checked_at: _dt.datetime
    calibration_age_hours: Optional[float]
    thresholds: Thresholds
    gates_checked: Dict[str, List[str]]
    queue: Optional[QueueCheck] = None
    entry_ages: Optional[EntryAges] = None

    @property
    def verdict(self) -> str:
        """PASS, WARN or FAIL for the whole plan."""
        worst = _verdict(self.calibration_findings)
        for part in self.parts:
            if _RANK[part.verdict] > _RANK[worst]:
                worst = part.verdict
        return worst

    @property
    def passed(self) -> bool:
        """True unless the verdict is FAIL."""
        return self.verdict != FAIL

    def to_dict(self) -> Dict[str, Any]:
        """A JSON-serialisable form of the result."""
        return {
            "what": "pre-flight check of an execution plan against the reported calibration",
            "verdict": self.verdict,
            "backend": self.backend_name,
            "calibration_source": self.calibration_source,
            "last_update_date": None if self.last_update is None else self.last_update.isoformat(),
            "checked_at": self.checked_at.isoformat(),
            "calibration_age_hours": self.calibration_age_hours,
            **({} if self.entry_ages is None else {"entry_ages": self.entry_ages.to_dict()}),
            "calibration": [f.to_dict() for f in self.calibration_findings],
            "thresholds": self.thresholds.to_dict(),
            "gates_checked": self.gates_checked,
            "parts": [p.to_dict() for p in self.parts],
            **({} if self.queue is None else {"queue": self.queue.to_dict()}),
        }

    def format_text(self) -> str:
        """The report as plain text, one line per finding."""
        age = "not known" if self.calibration_age_hours is None else "%.1f h" % self.calibration_age_hours
        lines = [
            "pre-flight: %s | backend %s | calibration %s (%s) | age %s"
            % (
                self.verdict,
                self.backend_name or "not named",
                "not dated" if self.last_update is None else self.last_update.isoformat(),
                self.calibration_source,
                age,
            )
        ]
        if self.entry_ages is not None:
            lines.append("  " + self.entry_ages.format_text())
        for f in self.calibration_findings:
            lines.append("  %s: %s" % (f.level, f.reason))
        if self.queue is not None and self.queue.verdict == PASS:
            lines.append("  queue: %s" % self.queue.reason)
        for part in self.parts:
            lines.append(
                "  [%s] %s | couplers %d | qubits %d | measured %d"
                % (part.verdict, part.name, part.couplers_used, part.qubits_used, part.measured_qubits)
            )
            for level in (FAIL, CONTROL, WARN):
                for f in part.of_level(level):
                    tail = "" if f.control_reason is None else " | declared reason: %s" % f.control_reason
                    lines.append("      %s: %s: %s%s" % (level, f.subject(), f.reason, tail))
        return "\n".join(lines)


def _entry_problem(value: Optional[float], limit: float, label: str) -> Optional[str]:
    """Why a required entry fails, or ``None`` when it does not."""
    if value is None:
        return "no %s entry" % label
    if math.isnan(value) or math.isinf(value):
        return "%s is not a number" % label
    if value >= limit:
        return "%s %.4g (fail limit %g)" % (label, value, limit)
    return None


def _check_part(
    cal: Calibration,
    part: Part,
    th: Thresholds,
    two_qubit_gates: Sequence[str],
    single_qubit_gates: Sequence[str],
    required_gates: Sequence[str],
    gate_length_gate: str,
    checked_at: _dt.datetime,
) -> Tuple[PartResult, List[_UsedEntry]]:
    findings: List[Finding] = []
    used: List[_UsedEntry] = []
    qubits = set(part.qubits) | set(part.measured_qubits)
    for key in part.couplers:
        qubits.update(key)

    # -- couplers ---------------------------------------------------------
    reported_2q = [g for g in two_qubit_gates if cal.two_qubit_error.get(g)]
    required_2q = [g for g in required_gates if g in two_qubit_gates]
    lengths = cal.two_qubit_length_ns.get(gate_length_gate, {})
    used_lengths = [lengths[k] for k in part.couplers if k in lengths]
    median = statistics.median(used_lengths) if used_lengths else None
    unchecked = 0
    for key in sorted(part.couplers):
        gates: List[str] = []
        for g in list(sorted(part.coupler_gates.get(key, ()))) + required_2q + reported_2q:
            if g not in gates:
                gates.append(g)
        if not gates:
            unchecked += 1
            continue
        control_reason = part.control_couplers.get(key)
        for g in gates:
            if key in cal.two_qubit_error.get(g, {}):
                used.append(("%s gate_error" % g, key, None, cal.two_qubit_error_date.get(g, {}).get(key)))
        problems = []
        for g in gates:
            value = cal.two_qubit_error.get(g, {}).get(key)
            problem = _entry_problem(value, th.two_qubit_fail_for(g), "%s gate_error" % g)
            if problem:
                problems.append(problem)
        level = CONTROL if control_reason is not None else FAIL
        for problem in problems:
            findings.append(Finding(level, problem, coupler=key, control_reason=control_reason))
        long_gate = (
            median is not None
            and median > 0
            and key in lengths
            and lengths[key] > th.gate_length_ratio_warn * median
        )
        if not problems:
            for g in gates:
                value = cal.two_qubit_error[g][key]
                if value >= th.two_qubit_error_warn:
                    findings.append(
                        Finding(WARN, "%s gate_error %.4g (warning level %g)" % (g, value, th.two_qubit_error_warn), coupler=key)
                    )
        if long_gate and (not problems or control_reason is not None):
            findings.append(
                Finding(
                    WARN,
                    "%s gate length %.0f ns (median of this part %.0f ns)" % (gate_length_gate, lengths[key], cast(float, median)),
                    coupler=key,
                )
            )
    if unchecked:
        findings.append(
            Finding(
                FAIL,
                "no error entry of any checked two-qubit gate (%s) is reported; %d coupler(s) could not be checked"
                % (", ".join(two_qubit_gates) or "none named", unchecked),
            )
        )

    # -- qubits -----------------------------------------------------------
    reported_1q = [g for g in single_qubit_gates if cal.single_qubit_error.get(g)]
    gates_1q: List[str] = []
    for g in [g for g in required_gates if g in single_qubit_gates] + reported_1q:
        if g not in gates_1q:
            gates_1q.append(g)
    if qubits and not gates_1q:
        findings.append(
            Finding(
                FAIL,
                "no error entry of any checked single-qubit gate (%s) is reported; %d qubit(s) could not be checked"
                % (", ".join(single_qubit_gates) or "none named", len(qubits)),
            )
        )
    for q in sorted(qubits):
        if q in part.measured_qubits and q in cal.readout_error:
            used.append(("readout error", None, q, cal.readout_error_date.get(q)))
        for g in gates_1q:
            if q in cal.single_qubit_error.get(g, {}):
                used.append(("%s gate_error" % g, None, q, cal.single_qubit_error_date.get(g, {}).get(q)))
        for label, table, dates in (("T1", cal.t1_us, cal.t1_date), ("T2", cal.t2_us, cal.t2_date)):
            if q in table:
                used.append((label, None, q, dates.get(q)))
        if q in part.measured_qubits:
            value = cal.readout_error.get(q)
            problem = _entry_problem(value, th.readout_error_fail, "readout error")
            if problem:
                findings.append(Finding(FAIL, problem, qubit=q))
            elif cast(float, value) >= th.readout_error_warn:
                findings.append(
                    Finding(WARN, "readout error %.4g (warning level %g)" % (cast(float, value), th.readout_error_warn), qubit=q)
                )
        for g in gates_1q:
            problem = _entry_problem(
                cal.single_qubit_error.get(g, {}).get(q), th.single_qubit_error_fail, "%s gate_error" % g
            )
            if problem:
                findings.append(Finding(FAIL, problem, qubit=q))
        for label, table in (("T1", cal.t1_us), ("T2", cal.t2_us)):
            if q in table and table[q] < th.coherence_warn_us:
                findings.append(
                    Finding(WARN, "%s %.0f us (warning level %g us)" % (label, table[q], th.coherence_warn_us), qubit=q)
                )
    findings.extend(_entry_age_findings(cal, part, th, used, checked_at))
    findings.extend(_entry_future_findings(cal, th, used, checked_at))
    result = PartResult(
        name=part.name,
        couplers_used=len(part.couplers),
        qubits_used=len(qubits),
        measured_qubits=len(part.measured_qubits),
        findings=findings,
        entry_ages=_entry_ages(used, checked_at, th.max_entry_age_hours, _entry_note(cal)),
    )
    return result, used


def _entry_note(cal: Calibration) -> Optional[str]:
    if not cal.entry_dates_available:
        return "a Target carries no entry dates"
    return None


def _entry_age_findings(
    cal: Calibration, part: Part, th: Thresholds, used: Sequence[_UsedEntry], checked_at: _dt.datetime
) -> List[Finding]:
    """A finding for every used entry older than the limit and older than the calibration's date.

    An entry dated at (or after) the date of the calibration as a whole is
    left to the calibration age check, which already reports it.
    """
    limit = th.max_entry_age_hours
    if limit is None:
        return []
    out: List[Finding] = []
    for entry, coupler, qubit, date in used:
        if date is None:
            continue
        age = (checked_at - date).total_seconds() / 3600.0
        if age <= limit:
            continue
        if cal.last_update is not None and date >= cal.last_update:
            continue
        reason = "%s dated %s, %.1f h old (limit %g h)" % (entry, _show_date(date), age, limit)
        if cal.last_update is not None:
            reason += ", although the calibration is dated %s" % _show_date(cal.last_update)
        control_reason = None if coupler is None else part.control_couplers.get(coupler)
        if th.stale_is_failure:
            level = CONTROL if control_reason is not None else FAIL
        else:
            level = WARN
        out.append(
            Finding(level, reason, coupler=coupler, qubit=qubit, control_reason=control_reason if level == CONTROL else None)
        )
    return out


def _ahead_limit_hours(th: Thresholds) -> Optional[float]:
    if th.future_date_tolerance_minutes is None:
        return None
    return max(0.0, float(th.future_date_tolerance_minutes)) / 60.0


def _future_reason(what: str, date: _dt.datetime, checked_at: _dt.datetime) -> str:
    return "%s dated %s, %s after the time of the check (%s); check the clock or the file" % (
        what, _show_date(date), describe_hours(hours_after(date, checked_at)), _show_date(checked_at))


def _file_is_ahead(cal: Calibration, th: Thresholds, checked_at: _dt.datetime) -> bool:
    limit = _ahead_limit_hours(th)
    return (
        limit is not None
        and cal.last_update is not None
        and hours_after(cal.last_update, checked_at) > limit
    )


def _entry_future_findings(
    cal: Calibration, th: Thresholds, used: Sequence[_UsedEntry], checked_at: _dt.datetime
) -> List[Finding]:
    """A WARN for every used entry dated after the check by more than the tolerance.

    An entry dated at or before a calibration date that is itself ahead of
    the check is left to the finding about the calibration as a whole.
    """
    limit = _ahead_limit_hours(th)
    if limit is None:
        return []
    file_ahead = _file_is_ahead(cal, th, checked_at)
    out: List[Finding] = []
    for entry, coupler, qubit, date in used:
        if date is None or hours_after(date, checked_at) <= limit:
            continue
        if file_ahead and date <= cast(_dt.datetime, cal.last_update):
            continue
        out.append(Finding(WARN, _future_reason(entry, date, checked_at), coupler=coupler, qubit=qubit))
    return out


def check_plan(
    calibration: Calibration,
    parts: Sequence[Part],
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
    """Check every part of a plan against a calibration.

    Args:
        calibration: what the device reports (:class:`Calibration`).
        parts: the parts of the plan (:class:`Part`).
        thresholds: the limits; :class:`Thresholds` with our defaults when
            omitted (two-qubit error fail 0.05 / warn 0.02, readout error
            fail 0.10 / warn 0.05, single-qubit error fail 0.01, T1 or T2
            warn below 30 us, gate length warn above 2 x median, calibration
            age 36 h).
        two_qubit_gates: gate names checked on every coupler used.  A gate of
            this list is checked where the calibration reports it at all (so
            ``rzz`` is checked on devices that report fractional gates); once
            a gate is reported anywhere, a used coupler without an entry of it
            is a FAIL.  Default ``("cz", "rzz")``.
        single_qubit_gates: the same for qubits.  Default ``("sx", "rx")``.
        required_gates: gate names (of either list) that must have an entry
            even when the calibration reports them nowhere, for example
            ``("rzz", "rx")`` for a job that uses fractional gates.
        gate_length_gate: the two-qubit gate whose length is compared with
            the median over the part's couplers.  Default ``"cz"``.
        now: the moment the age of the calibration and of its entries is
            measured at (datetime or ISO 8601 string; naive values are read
            as UTC).  The current time when omitted.
        pending_jobs: optional; the number of jobs ahead in the queue, as
            read from ``backend.status().pending_jobs``.  When given, the
            queue warning of :func:`veneta_qpu_preflight.queue_warning` is
            added to the plan (``thresholds.queue_wait_warn_hours``,
            ``thresholds.queue_pending_jobs_warn``).
        seconds_per_job: optional; your own estimate of the seconds one
            pending job takes.  Without it the warning is based on the count
            alone.

    Returns:
        A :class:`PlanResult`; ``.verdict`` is PASS, WARN or FAIL.

    The age of every entry the plan uses is taken from the entry's own date
    (``result.entry_ages`` for the plan, ``part.entry_ages`` per part): the
    oldest entry, the median age and the count older than
    ``thresholds.max_entry_age_hours``.  An entry older than that limit and
    older than the date of the calibration as a whole is a WARN (a FAIL with
    ``stale_is_failure``).  An entry without a date is counted as not dated
    and gives no finding.

    A date after ``now`` by more than
    ``thresholds.future_date_tolerance_minutes`` (default 5) is a WARN, for
    the calibration as a whole and for every entry the plan uses: the age
    of such a date is negative and says nothing.  The reason names the date
    and how far it lies after the check, and asks to check the clock or the
    file.

    A missing entry is a FAIL, never a zero.  If the calibration reports none
    of the listed gates, the couplers or qubits cannot be checked and that is
    a FAIL as well.
    """
    th = thresholds or Thresholds()
    unknown = [g for g in required_gates if g not in two_qubit_gates and g not in single_qubit_gates]
    if unknown:
        raise ValueError(
            "required_gates names %s, which is in neither two_qubit_gates nor single_qubit_gates" % ", ".join(unknown)
        )
    checked_at = parse_time(now) if now is not None else _dt.datetime.now(_dt.timezone.utc)
    if checked_at is None:
        raise ValueError("'now' is not a datetime or an ISO 8601 string: %r" % (now,))
    results: List[PartResult] = []
    plan_used: Dict[Tuple[str, Optional[Coupler], Optional[int]], _UsedEntry] = {}
    for part in parts:
        result, used = _check_part(
            calibration, part, th, tuple(two_qubit_gates), tuple(single_qubit_gates), tuple(required_gates),
            gate_length_gate, checked_at,
        )
        results.append(result)
        for item in used:
            plan_used.setdefault(item[:3], item)
    cal_findings: List[Finding] = []
    age: Optional[float] = None
    if calibration.last_update is not None:
        age = (checked_at - calibration.last_update).total_seconds() / 3600.0
    if th.max_calibration_age_hours is not None:
        if age is None:
            cal_findings.append(Finding(WARN, "the calibration carries no date; its age was not checked"))
        elif age > th.max_calibration_age_hours:
            cal_findings.append(
                Finding(
                    FAIL if th.stale_is_failure else WARN,
                    "the calibration is %.1f h old (limit %g h)" % (age, th.max_calibration_age_hours),
                )
            )
    if _file_is_ahead(calibration, th, checked_at):
        cal_findings.append(Finding(WARN, _future_reason("the calibration is", cast(_dt.datetime, calibration.last_update), checked_at)))
    queue: Optional[QueueCheck] = None
    if pending_jobs is not None:
        queue = queue_warning(
            pending_jobs,
            seconds_per_job,
            wait_warn_hours=th.queue_wait_warn_hours,
            pending_jobs_warn=th.queue_pending_jobs_warn,
        )
        if queue.verdict == WARN:
            cal_findings.append(Finding(WARN, "queue: " + queue.reason))
    elif seconds_per_job is not None:
        raise ValueError("seconds_per_job is used only together with pending_jobs")
    return PlanResult(
        parts=results,
        calibration_findings=cal_findings,
        backend_name=calibration.backend_name,
        calibration_source=calibration.source,
        last_update=calibration.last_update,
        checked_at=checked_at,
        calibration_age_hours=age,
        thresholds=th,
        gates_checked={
            "two_qubit": list(two_qubit_gates),
            "single_qubit": list(single_qubit_gates),
            "required": list(required_gates),
            "gate_length": [gate_length_gate],
        },
        queue=queue,
        entry_ages=_entry_ages(list(plan_used.values()), checked_at, th.max_entry_age_hours, _entry_note(calibration)),
    )
