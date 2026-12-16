# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 VENETA Inc.
"""Execution-time post-check: was the job run under the calibration checked?

A job can wait in the queue for hours or days, and processors are
recalibrated regularly, so the calibration checked at submission may not be
the one in force when the job executed.

:func:`post_check` takes two properties dictionaries as the backend gives
them, the one read at submission and the one in force at execution (for
example ``backend.properties(datetime=<execution start>).to_dict()``), and
the plan.  It lists, per qubit and coupler the plan uses, every entry the
check reads whose value changed (old value, new value, and the date of each),
re-runs the plan check on the execution-time properties, and gives one
verdict:

* ``UNCHANGED``: no value the check reads changed on the plan's qubits and
  couplers;
* ``CHANGED-STILL-PASS``: values changed and the plan check on the
  execution-time properties is PASS;
* ``CHANGED-WARN``: values changed and that check is WARN;
* ``CHANGED-FAIL``: values changed and that check is FAIL.

:func:`execution_window` reads the start and stop of a job's execution from
its execution spans, where the job or its result carries them.

The module reads what it is given.  It opens no connection.
"""
from __future__ import annotations

import datetime as _dt
import json
import math
import os
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple, Union, cast

from .calibration import Calibration, Coupler, coupler_key, parse_time
from .check import FAIL, PASS, WARN, PlanResult, check_plan
from .plan import Part, parts_from_plan
from .thresholds import (
    DEFAULT_GATE_LENGTH_GATE,
    DEFAULT_SINGLE_QUBIT_GATES,
    DEFAULT_TWO_QUBIT_GATES,
    Thresholds,
)

UNCHANGED = "UNCHANGED"
CHANGED_STILL_PASS = "CHANGED-STILL-PASS"
CHANGED_WARN = "CHANGED-WARN"
CHANGED_FAIL = "CHANGED-FAIL"

_QUBIT_ENTRIES = ("readout_error", "T1", "T2")


def _load(obj: Union[str, "os.PathLike[str]", Mapping[str, Any]]) -> Mapping[str, Any]:
    if isinstance(obj, Mapping):
        return obj
    with open(obj, "r", encoding="utf-8") as handle:
        return json.load(handle)


def _value(raw: Any) -> Optional[float]:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    return float(raw)


def _date(raw: Any) -> Optional[str]:
    if raw is None:
        return None
    t = parse_time(raw)
    return str(raw) if t is None else t.isoformat()


def _same(a: Optional[float], b: Optional[float]) -> bool:
    if a is None or b is None:
        return a is None and b is None
    if math.isnan(a) or math.isnan(b):
        return math.isnan(a) and math.isnan(b)
    return a == b


def _replaces(old: Optional[float], new: Optional[float], *, nan_wins: bool) -> bool:
    """True when ``new`` takes the place of ``old`` for the other direction of a coupler."""
    if new is None:
        return False
    if old is None:
        return True
    if math.isnan(old):
        return not nan_wins
    if math.isnan(new):
        return nan_wins
    return new > old


# key: ("coupler", (a, b), "cz gate_error") or ("qubit", q, "readout_error")
_Key = Tuple[str, Any, str]


def _entries(
    properties: Mapping[str, Any],
    couplers: Set[Coupler],
    qubits: Set[int],
    two_qubit_gates: Sequence[str],
    single_qubit_gates: Sequence[str],
    gate_length_gate: str,
) -> Dict[_Key, Tuple[Optional[float], Optional[str]]]:
    """The entries the check reads, on the given couplers and qubits: ``{key: (value, date)}``."""
    out: Dict[_Key, Tuple[Optional[float], Optional[str]]] = {}
    for gate in properties.get("gates", []):
        name = str(gate.get("gate"))
        gq = [int(q) for q in gate.get("qubits", [])]
        for param in gate.get("parameters", []):
            pname = param.get("name")
            if len(gq) == 2:
                key2 = coupler_key(*gq)
                if key2 not in couplers:
                    continue
                wanted = (pname == "gate_error" and name in two_qubit_gates) or (
                    pname == "gate_length" and name == gate_length_gate
                )
                if not wanted:
                    continue
                k: _Key = ("coupler", key2, "%s %s" % (name, pname))
            elif len(gq) == 1:
                if gq[0] not in qubits or pname != "gate_error" or name not in single_qubit_gates:
                    continue
                k = ("qubit", gq[0], "%s gate_error" % name)
            else:
                continue
            value = _value(param.get("value"))
            if value is None and param.get("value") is not None:
                value = float("nan")
            entry = (value, _date(param.get("date")))
            old = out.get(k)
            # where both directions are listed, keep what the check keeps: the larger
            # value, and for an error a value that is not a number wins
            if old is None or _replaces(old[0], value, nan_wins=pname == "gate_error"):
                out[k] = entry
    for index, items in enumerate(properties.get("qubits", [])):
        if index not in qubits:
            continue
        for item in items:
            name = item.get("name")
            if name not in _QUBIT_ENTRIES:
                continue
            value = _value(item.get("value"))
            if value is None and item.get("value") is not None:
                value = float("nan")
            out[("qubit", index, name)] = (value, _date(item.get("date")))
    return out


@dataclass
class Change:
    """One entry whose value differs between submission and execution."""

    entry: str
    old: Optional[float]
    new: Optional[float]
    old_date: Optional[str]
    new_date: Optional[str]
    coupler: Optional[Coupler] = None
    qubit: Optional[int] = None

    def subject(self) -> str:
        if self.coupler is not None:
            return "coupler (%d, %d)" % self.coupler
        return "qubit %d" % cast(int, self.qubit)

    def to_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "entry": self.entry,
            "old": self.old,
            "new": self.new,
            "old_date": self.old_date,
            "new_date": self.new_date,
        }
        if self.coupler is not None:
            out["coupler"] = list(self.coupler)
        if self.qubit is not None:
            out["qubit"] = self.qubit
        return out

    def format_text(self) -> str:
        def show(v: Optional[float]) -> str:
            return "absent" if v is None else "%.4g" % v

        return "%s: %s %s -> %s (dated %s -> %s)" % (
            self.subject(), self.entry, show(self.old), show(self.new), self.old_date or "not dated",
            self.new_date or "not dated",
        )


@dataclass
class PostCheckResult:
    """The result of :func:`post_check`."""

    verdict: str
    changes: List[Change]
    redated: int
    entries_compared: int
    submission: PlanResult
    execution: PlanResult
    executed_at: Optional[_dt.datetime] = None

    @property
    def passed(self) -> bool:
        """False when the plan check on the execution-time properties is FAIL."""
        return self.execution.verdict != FAIL

    def to_dict(self) -> Dict[str, Any]:
        return {
            "what": "post-check: the calibration at submission against the calibration in force at execution",
            "verdict": self.verdict,
            "executed_at": None if self.executed_at is None else self.executed_at.isoformat(),
            "submission_calibration": None if self.submission.last_update is None else self.submission.last_update.isoformat(),
            "execution_calibration": None if self.execution.last_update is None else self.execution.last_update.isoformat(),
            "entries_compared": self.entries_compared,
            "changed": len(self.changes),
            "redated_same_value": self.redated,
            "changes": [c.to_dict() for c in self.changes],
            "submission_check": self.submission.to_dict(),
            "execution_check": self.execution.to_dict(),
        }

    def format_text(self) -> str:
        def when(t: Optional[_dt.datetime]) -> str:
            return "not dated" if t is None else t.isoformat()

        lines = [
            "post-check: %s | calibration at submission %s | at execution %s | entries compared %d | changed %d"
            % (
                self.verdict,
                when(self.submission.last_update),
                when(self.execution.last_update),
                self.entries_compared,
                len(self.changes),
            ),
            "  check at submission: %s | check on the execution-time calibration: %s"
            % (self.submission.verdict, self.execution.verdict),
        ]
        if self.redated:
            lines.append("  %d entr%s re-dated with the same value" % (self.redated, "y" if self.redated == 1 else "ies"))
        for c in self.changes:
            lines.append("    changed: " + c.format_text())
        execution_text = self.execution.format_text().splitlines()
        for line in execution_text[1:]:
            lines.append("  " + line)
        return "\n".join(lines)


def _plan_parts(plan: Any) -> List[Part]:
    if isinstance(plan, (list, tuple)) and plan and all(isinstance(p, Part) for p in plan):
        return list(plan)
    if isinstance(plan, Part):
        return [plan]
    return parts_from_plan(_load(plan))


def post_check(
    submission_properties: Any,
    execution_properties: Any,
    plan: Any,
    *,
    thresholds: Optional[Thresholds] = None,
    two_qubit_gates: Sequence[str] = DEFAULT_TWO_QUBIT_GATES,
    single_qubit_gates: Sequence[str] = DEFAULT_SINGLE_QUBIT_GATES,
    required_gates: Sequence[str] = (),
    gate_length_gate: str = DEFAULT_GATE_LENGTH_GATE,
    submitted_at: Any = None,
    executed_at: Any = None,
) -> PostCheckResult:
    """Compare the calibration at submission with the one in force at execution.

    Args:
        submission_properties: the properties dictionary read at submission
            (``backend.properties().to_dict()``), or a JSON file holding it.
        execution_properties: the properties dictionary in force when the job
            executed, for example
            ``backend.properties(datetime=<execution start>).to_dict()``, or a
            JSON file holding it.
        plan: a plan dictionary or file (as for
            :func:`veneta_qpu_preflight.check_properties`), or a list of
            :class:`Part` (for example from ``parts_from_circuits``).
        thresholds, two_qubit_gates, single_qubit_gates, required_gates,
        gate_length_gate: as in :func:`veneta_qpu_preflight.check_plan`; the
            same settings are used for both checks.
        submitted_at: the moment the submission check is dated at; the date
            of the submission properties when omitted.
        executed_at: the start of the execution (for example from
            :func:`execution_window`).  The age of the execution-time
            calibration is measured at this moment; when omitted, at the date
            of the execution properties.

    Returns:
        A :class:`PostCheckResult`.  Only the entries the check reads are
        compared (the listed two-qubit and single-qubit gate errors, the
        length of ``gate_length_gate``, readout error, T1 and T2), on the
        qubits and couplers of the plan.  An entry present on one side only
        counts as a change.  An entry whose date changed while its value did
        not is counted as re-dated, not as a change.
    """
    before = _load(submission_properties)
    after = _load(execution_properties)
    parts = _plan_parts(plan)
    cal_before = Calibration.from_properties_dict(before)
    cal_after = Calibration.from_properties_dict(after)
    couplers: Set[Coupler] = set()
    qubits: Set[int] = set()
    for part in parts:
        couplers.update(part.couplers)
        qubits.update(part.qubits)
        qubits.update(part.measured_qubits)
        for key in part.couplers:
            qubits.update(key)
    args = (couplers, qubits, tuple(two_qubit_gates), tuple(single_qubit_gates), gate_length_gate)
    old_entries = _entries(before, *args)
    new_entries = _entries(after, *args)
    changes: List[Change] = []
    redated = 0
    for entry_key in sorted(set(old_entries) | set(new_entries), key=lambda k: (k[0], k[1], k[2])):
        old_value, old_date = old_entries.get(entry_key, (None, None))
        new_value, new_date = new_entries.get(entry_key, (None, None))
        present_both = entry_key in old_entries and entry_key in new_entries
        if present_both and _same(old_value, new_value):
            if old_date != new_date:
                redated += 1
            continue
        kind, subject, entry = entry_key
        changes.append(
            Change(
                entry=entry,
                old=old_value,
                new=new_value,
                old_date=old_date,
                new_date=new_date,
                coupler=subject if kind == "coupler" else None,
                qubit=subject if kind == "qubit" else None,
            )
        )
    common: Dict[str, Any] = dict(
        thresholds=thresholds,
        two_qubit_gates=two_qubit_gates,
        single_qubit_gates=single_qubit_gates,
        required_gates=required_gates,
        gate_length_gate=gate_length_gate,
    )
    if submitted_at is not None and parse_time(submitted_at) is None:
        raise ValueError("'submitted_at' is not a datetime or an ISO 8601 string: %r" % (submitted_at,))
    when_submitted = submitted_at if submitted_at is not None else cal_before.last_update
    ran_at = parse_time(executed_at)
    if executed_at is not None and ran_at is None:
        raise ValueError("'executed_at' is not a datetime or an ISO 8601 string: %r" % (executed_at,))
    when_executed = ran_at if ran_at is not None else cal_after.last_update
    submission = check_plan(cal_before, parts, now=when_submitted, **common)
    execution = check_plan(cal_after, parts, now=when_executed, **common)
    if not changes:
        verdict = UNCHANGED
    else:
        verdict = {PASS: CHANGED_STILL_PASS, WARN: CHANGED_WARN, FAIL: CHANGED_FAIL}[execution.verdict]
    return PostCheckResult(
        verdict=verdict,
        changes=changes,
        redated=redated,
        entries_compared=len(set(old_entries) | set(new_entries)),
        submission=submission,
        execution=execution,
        executed_at=ran_at,
    )


# ------------------------------------------------------- execution window


@dataclass
class ExecutionWindow:
    """When a job executed, read from its execution spans.

    Attributes:
        start: the earliest start of the spans read.
        stop: the latest stop of the spans read.
        spans: the number of spans read.
        source: ``"metrics"`` or ``"result metadata"`` (or ``"given"`` when
            the spans were passed in directly).
        pubs: the PUB indices the window was restricted to, or ``None`` when
            it was not restricted or the spans do not say which PUBs they
            hold.
    """

    start: _dt.datetime
    stop: _dt.datetime
    spans: int
    source: str
    pubs: Optional[List[int]] = None

    @property
    def duration_seconds(self) -> float:
        return (self.stop - self.start).total_seconds()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "start": self.start.isoformat(),
            "stop": self.stop.isoformat(),
            "duration_seconds": self.duration_seconds,
            "spans": self.spans,
            "source": self.source,
            "pubs": self.pubs,
        }


def _find_spans(obj: Any) -> Any:
    """The execution spans inside a metrics or metadata mapping, or ``None``."""
    if obj is None:
        return None
    if isinstance(obj, Mapping):
        if "execution_spans" in obj:
            return obj["execution_spans"]
        execution = obj.get("execution")
        if execution is not None:
            return _find_spans(execution)
        return None
    if hasattr(obj, "metadata") and not callable(obj.metadata):
        return _find_spans(obj.metadata)
    return None


def _span_fields(span: Any) -> Tuple[Optional[_dt.datetime], Optional[_dt.datetime], Optional[List[int]]]:
    if isinstance(span, Mapping):
        start, stop = span.get("start"), span.get("stop")
        pubs = span.get("pub_idxs")
        if pubs is None and isinstance(span.get("data_slices"), Mapping):
            pubs = list(span["data_slices"])
    elif hasattr(span, "start") and hasattr(span, "stop"):
        start, stop = span.start, span.stop
        pubs = getattr(span, "pub_idxs", None)
    elif isinstance(span, (list, tuple)) and len(span) >= 2:
        start, stop, pubs = span[0], span[1], None
    else:
        return None, None, None
    pub_list = None if pubs is None else [int(p) for p in pubs]
    return parse_time(start), parse_time(stop), pub_list


def window_from_spans(spans: Any, *, pubs: Optional[Iterable[int]] = None, source: str = "given") -> Optional[ExecutionWindow]:
    """The execution window of a set of spans; ``None`` when there are none.

    ``spans`` is an ``ExecutionSpans`` object of qiskit-ibm-runtime, or a
    list of spans (objects with ``start`` and ``stop``, mappings with those
    keys, or ``[start, stop]`` pairs).  With ``pubs``, only the spans that
    hold one of those PUB indices count; a span that does not say which PUBs
    it holds counts for every PUB.
    """
    if spans is None or isinstance(spans, (str, bytes)):
        return None
    try:
        items = list(spans)
    except TypeError:
        return None
    wanted = None if pubs is None else {int(p) for p in pubs}
    starts, stops = [], []
    known = True
    for span in items:
        start, stop, span_pubs = _span_fields(span)
        if start is None or stop is None:
            continue
        if span_pubs is None:
            known = False
        elif wanted is not None and not (wanted & set(span_pubs)):
            continue
        starts.append(start)
        stops.append(stop)
    if not starts:
        return None
    restricted = None if wanted is None or not known else sorted(wanted)
    return ExecutionWindow(min(starts), max(stops), len(starts), source, restricted)


def execution_window(source: Any, *, pubs: Optional[Iterable[int]] = None, use_result: bool = True) -> Optional[ExecutionWindow]:
    """When a job executed, from its execution spans; ``None`` when absent.

    Args:
        source: a runtime job, a job result, a ``job.metrics()`` dictionary,
            a result's ``metadata`` dictionary, or the spans themselves.
            For a job, ``job.metrics()`` is read first (spans under
            ``["execution"]["execution_spans"]``, where present), then
            ``job.result().metadata["execution"]["execution_spans"]``.
        pubs: optional PUB indices; the window is then that of the spans
            holding those PUBs.
        use_result: when false, ``job.result()`` is not called (it waits for
            the job to finish).

    Returns:
        An :class:`ExecutionWindow`, or ``None`` when no spans are found.
        A job's "running" timestamp is not used: it can be earlier than the
        execution itself.

    Calling ``metrics()`` or ``result()`` on a job is whatever the job object
    does; this package opens no connection of its own.
    """
    if source is None:
        return None
    metrics = getattr(source, "metrics", None)
    if callable(metrics):
        try:
            data = metrics()
        except Exception:  # absent or unreachable metrics are not an error here
            data = None
        window = window_from_spans(_find_spans(data), pubs=pubs, source="metrics")
        if window is not None:
            return window
        result = getattr(source, "result", None)
        if use_result and callable(result):
            try:
                data = result()
            except Exception:
                data = None
            return window_from_spans(_find_spans(data), pubs=pubs, source="result metadata")
        return None
    if isinstance(source, Mapping):
        found = _find_spans(source)
        label = "metrics" if "timestamps" in source or "usage" in source else "result metadata"
        return window_from_spans(found, pubs=pubs, source=label)
    if hasattr(source, "metadata") and not callable(source.metadata):
        return window_from_spans(_find_spans(source), pubs=pubs, source="result metadata")
    return window_from_spans(source, pubs=pubs, source="given")
