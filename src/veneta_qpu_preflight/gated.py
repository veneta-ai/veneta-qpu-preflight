# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 VENETA Inc.
"""Probe, then run, in one session.

When the queue is long, a check made at submission says nothing about the
moment the job executes, and a probe submitted as a separate job can run
next to the main job and still report too late to stop it.  Inside one
session the order is kept: the probe runs, its verdict is computed, and only
then is the main job submitted.

:func:`run_gated` does this in seven steps:

1. the plan check on a freshly read calibration (as
   :func:`veneta_qpu_preflight.check_plan`); nothing is submitted unless it
   passes;
2. a session is opened on the backend (or the caller's session is used);
3. the probe circuits of :func:`veneta_qpu_preflight.build_probe_circuits`
   for the couplers of the plan are submitted as one Sampler job in the
   session, and the function waits for them;
4. the probe is read with :func:`veneta_qpu_preflight.read_probe`, for the
   whole plan and per part; the calibration in force when the probe ran is
   read from the backend at the start of the probe's execution spans;
5. if the probe passes, the calibration is read again and compared with the
   one in force at the probe (:func:`veneta_qpu_preflight.post_check`); the
   main PUBs are submitted in the same session only when nothing changed and
   the plan check on that calibration still passes;
6. otherwise nothing more is submitted and the session is closed;
7. a :class:`GatedRun` record says what happened and why.

The main PUBs are never submitted when the probe fails, when it cannot be
read, or when the calibration changed after it.  On any exception after the
session was opened, the session is closed and the exception is raised again
(with the record so far as its ``gated_run`` attribute).

Unlike the rest of the package, this module submits jobs: through the
backend object and the qiskit-ibm-runtime ``Session`` and ``SamplerV2`` the
caller has, with the caller's account.  Sessions are subject to the plan of
that account and to IBM's session rules, and session time is billed under
the plan's rules.  The probe adds a short job (by default 20 circuits of
depth one at 500 shots).  A pass describes the device at the moment the
probe ran; it is not a guarantee for the main job.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from .calibration import Calibration, Coupler
from .check import FAIL, PASS, WARN, PlanResult, check_plan
from .circuits import parts_from_circuits
from .embedded import _circuit_of
from .plan import Part, parts_from_plan
from .postcheck import UNCHANGED, ExecutionWindow, PostCheckResult, execution_window, post_check
from .probe import (
    DEFAULT_MAX_CONE_QUBITS,
    DEFAULT_N_CIRCUITS,
    DEFAULT_SHOTS,
    ProbeDescription,
    ProbeResult,
    ProbeThresholds,
    build_probe_circuits,
    exact_correlators,
    read_probe,
)
from .thresholds import (
    DEFAULT_GATE_LENGTH_GATE,
    DEFAULT_SINGLE_QUBIT_GATES,
    DEFAULT_TWO_QUBIT_GATES,
    Thresholds,
)

#: The main PUBs were submitted in the session.
MAIN_SUBMITTED = "MAIN-SUBMITTED"
#: The plan check before the session did not pass; no session was opened.
REFUSED_PREFLIGHT = "REFUSED-PREFLIGHT"
#: The probe ran and its verdict is not PASS.
PROBE_FAILED = "PROBE-FAILED"
#: The probe job failed, timed out, or its samples could not be read.
PROBE_UNREADABLE = "PROBE-UNREADABLE"
#: The calibration changed after the probe, or could not be read again.
CALIBRATION_CHANGED = "CALIBRATION-CHANGED"
#: The calibration did not change, but the plan check on it does not pass.
REFUSED_RECHECK = "REFUSED-RECHECK"
#: An exception was raised after the session was opened.
ERROR = "ERROR"


@dataclass
class ProbeOptions:
    """How the probe of :func:`run_gated` is built, run and read.

    Attributes:
        n_circuits: probe circuits (default 20).
        shots: shots per probe circuit (default 500; the default verdict
            lines assume 500 or more).
        seed: seed of the probe angles.
        two_qubit_gate: ``"rzz"`` or ``"cz"``; ``None`` (default) takes
            ``"rzz"`` when the backend's target offers it, else ``"cz"``.
        thresholds: the verdict lines (:class:`ProbeThresholds`).
        max_cone_qubits: as in :func:`veneta_qpu_preflight.exact_correlators`.
        timeout: seconds to wait for the probe job; ``None`` waits as long as
            the job takes.  A probe that does not finish in time is not read,
            and the main PUBs are not submitted.
        sampler_options: options of the probe's Sampler (``None``: the
            Sampler's defaults).  The main PUBs use their own options.
    """

    n_circuits: int = DEFAULT_N_CIRCUITS
    shots: int = DEFAULT_SHOTS
    seed: int = 0
    two_qubit_gate: Optional[str] = None
    thresholds: Optional[ProbeThresholds] = None
    max_cone_qubits: int = DEFAULT_MAX_CONE_QUBITS
    timeout: Optional[float] = None
    sampler_options: Any = None


@dataclass
class CalibrationStamp:
    """One reading of the calibration during a gated run."""

    stage: str
    last_update: Optional[_dt.datetime]
    read_at: _dt.datetime
    source: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "stage": self.stage,
            "last_update_date": None if self.last_update is None else self.last_update.isoformat(),
            "read_at": self.read_at.isoformat(),
            "source": self.source,
        }


@dataclass
class GatedRun:
    """What :func:`run_gated` did.

    Attributes:
        status: one of ``MAIN-SUBMITTED``, ``REFUSED-PREFLIGHT``,
            ``PROBE-FAILED``, ``PROBE-UNREADABLE``, ``CALIBRATION-CHANGED``,
            ``REFUSED-RECHECK``, ``ERROR``.
        reasons: why the main PUBs were or were not submitted.
        preflight: the plan check before the session.
        session_id: the session's ID where the session gives one.
        session_closed: whether this function closed the session.
        probe_job_id: the ID of the probe job, or ``None``.
        probe: the reading over the gated couplers of all parts.
        part_probes: per part, the reading over its own couplers, or
            ``None`` for a part without couplers to judge.
        probe_window: the probe's execution window, where the result or the
            job carries execution spans.
        calibrations: every reading of the calibration, in order: before the
            session, in force at the probe, before the main PUBs.
        calibration_check: the calibration in force at the probe compared
            with the one read before the main PUBs.
        main_job_id: the ID of the main job, or ``None`` when it was not
            submitted.
        main_job: the main job object (not in ``to_dict``).
        description: the probe description, to keep with the samples.
        times: the moments of each step (UTC).
    """

    status: str
    reasons: List[str]
    preflight: PlanResult
    allow_warn: bool = False
    session_id: Optional[str] = None
    session_closed: bool = False
    probe_job_id: Optional[str] = None
    probe: Optional[ProbeResult] = None
    part_probes: Dict[str, Optional[ProbeResult]] = field(default_factory=dict)
    probe_window: Optional[ExecutionWindow] = None
    calibrations: List[CalibrationStamp] = field(default_factory=list)
    calibration_check: Optional[PostCheckResult] = None
    main_job_id: Optional[str] = None
    main_job: Any = None
    description: Optional[ProbeDescription] = None
    times: Dict[str, _dt.datetime] = field(default_factory=dict)

    @property
    def main_submitted(self) -> bool:
        return self.status == MAIN_SUBMITTED

    @property
    def probe_verdict(self) -> Optional[str]:
        return None if self.probe is None else self.probe.verdict

    @property
    def part_verdicts(self) -> Dict[str, str]:
        """Per part: PASS, WARN, FAIL, or ``NOT PROBED`` for a part without couplers to judge."""
        return {name: ("NOT PROBED" if r is None else r.verdict) for name, r in self.part_probes.items()}

    def to_dict(self) -> Dict[str, Any]:
        """A JSON-serialisable form, to keep with the job IDs."""
        return {
            "what": "gated run: a probe in a session, the main PUBs submitted in the same session only if it passes",
            "status": self.status,
            "main_submitted": self.main_submitted,
            "reasons": list(self.reasons),
            "allow_warn": self.allow_warn,
            "session_id": self.session_id,
            "session_closed": self.session_closed,
            "probe_job_id": self.probe_job_id,
            "main_job_id": self.main_job_id,
            "probe_verdict": self.probe_verdict,
            "part_verdicts": self.part_verdicts,
            "probe_window": None if self.probe_window is None else self.probe_window.to_dict(),
            "calibrations": [c.to_dict() for c in self.calibrations],
            "calibration_check": None if self.calibration_check is None else {
                "verdict": self.calibration_check.verdict,
                "changed": len(self.calibration_check.changes),
                "changes": [c.to_dict() for c in self.calibration_check.changes],
                "plan_check": self.calibration_check.execution.verdict,
            },
            "times": {k: v.isoformat() for k, v in self.times.items()},
            "preflight": self.preflight.to_dict(),
            "probe": None if self.probe is None else self.probe.to_dict(),
            "part_probes": {k: (None if v is None else v.to_dict()) for k, v in self.part_probes.items()},
            "description": None if self.description is None else self.description.to_dict(),
        }

    def format_text(self) -> str:
        lines = [
            "gated run: %s | main job %s | probe job %s | session %s%s"
            % (
                self.status,
                self.main_job_id or "not submitted",
                self.probe_job_id or "none",
                self.session_id or "not named",
                " (closed)" if self.session_closed else "",
            ),
            "  pre-flight: %s" % self.preflight.verdict,
        ]
        if self.probe is not None:
            lines.append("  probe: %s | per part: %s" % (
                self.probe.verdict, ", ".join("%s %s" % kv for kv in self.part_verdicts.items())))
        if self.probe_window is not None:
            lines.append("  probe executed %s to %s" % (self.probe_window.start.isoformat(), self.probe_window.stop.isoformat()))
        for c in self.calibrations:
            lines.append("  calibration %s: %s (%s)" % (
                c.stage, "not dated" if c.last_update is None else c.last_update.isoformat(), c.source))
        if self.calibration_check is not None:
            lines.append("  since the probe: %s | plan check %s" % (
                self.calibration_check.verdict, self.calibration_check.execution.verdict))
        for reason in self.reasons:
            lines.append("  - %s" % reason)
        return "\n".join(lines)


# ------------------------------------------------------------------ helpers


def _utcnow() -> _dt.datetime:
    return _dt.datetime.now(_dt.timezone.utc)


def _parts(plan: Any, pubs: Sequence[Any]) -> List[Part]:
    if plan is None:
        return parts_from_circuits([_circuit_of(p) for p in pubs])
    if isinstance(plan, Part):
        return [plan]
    if isinstance(plan, (list, tuple)) and plan and all(isinstance(p, Part) for p in plan):
        return list(plan)
    if isinstance(plan, (str, os.PathLike)):
        with open(plan, "r", encoding="utf-8") as handle:
            plan = json.load(handle)
    if isinstance(plan, Mapping):
        return parts_from_plan(plan)
    raise TypeError("plan must be a plan dictionary or file, a Part, a list of Part, or None")


def _gated_couplers(part: Part) -> List[Coupler]:
    """The couplers of a part whose probe reading gates the main job: all but declared control couplers."""
    return sorted(c for c in part.couplers if c not in part.control_couplers)


def _read_properties(backend: Any, at: Optional[_dt.datetime] = None) -> Tuple[Optional[Mapping[str, Any]], str]:
    """A fresh properties dictionary; at ``at`` when the backend can give a past moment."""
    getter = getattr(backend, "properties", None)
    if not callable(getter):
        return None, "the backend has no properties()"
    props = None
    source = "properties, read now"
    if at is not None:
        try:
            props = getter(refresh=True, datetime=at)
            source = "properties at %s" % at.isoformat()
        except TypeError:
            props = None
            source = "properties, read now (the backend gives no past moment)"
    if props is None:
        try:
            props = getter(refresh=True)
        except TypeError:
            props = getter()
    if props is None:
        return None, "the backend gave no properties"
    return (props.to_dict() if hasattr(props, "to_dict") else props), source


def _accepted(verdict: str, allow_warn: bool) -> bool:
    return verdict == PASS or (allow_warn and verdict == WARN)


def _probe_gate(backend: Any, option: Optional[str]) -> str:
    if option is not None:
        return option
    target = getattr(backend, "target", None)
    names = getattr(target, "operation_names", None) if target is not None else None
    return "rzz" if names is not None and "rzz" in names else "cz"


def _default_session(backend: Any, max_time: Any) -> Any:
    from qiskit_ibm_runtime import Session

    return Session(backend=backend, max_time=max_time)


def _default_sampler(session: Any, options: Any) -> Any:
    from qiskit_ibm_runtime import SamplerV2

    return SamplerV2(mode=session, options=options)


def _job_id(job: Any) -> Optional[str]:
    getter = getattr(job, "job_id", None)
    value = getter() if callable(getter) else getter
    return None if value is None else str(value)


def _session_id(session: Any) -> Optional[str]:
    value = getattr(session, "session_id", None)
    value = value() if callable(value) else value
    return None if value is None else str(value)


def _close(session: Any) -> bool:
    close = getattr(session, "close", None)
    if not callable(close):
        return False
    close()
    return True


def _cancel_if_pending(job: Any) -> None:
    if job is None:
        return
    try:
        done = job.done() if callable(getattr(job, "done", None)) else True
        if not done and callable(getattr(job, "cancel", None)):
            job.cancel()
    except Exception:  # best effort; the session is closed anyway
        pass


# --------------------------------------------------------------- the runner


def _changed_reason(check: PostCheckResult, at_probe: Optional[_dt.datetime], now: Optional[_dt.datetime]) -> str:
    """Why the calibration counts as changed after the probe."""
    def when(t: Optional[_dt.datetime]) -> str:
        return "not dated" if t is None else t.isoformat()

    if check.verdict == UNCHANGED:
        return (
            "the calibration date changed after the probe (dated %s, now %s) while the values the check reads on "
            "the plan's qubits and couplers were unchanged (%d of the %d entries compared carry a new date)"
            % (when(at_probe), when(now), check.redated, check.entries_compared)
        )
    return "the calibration changed after the probe (%s; %d of the %d entries compared changed; dated %s, now %s)" % (
        check.verdict, len(check.changes), check.entries_compared, when(at_probe), when(now))


def run_gated(
    backend: Any,
    plan: Any,
    main_pubs: Any,
    *,
    session: Any = None,
    max_session_time: Any = None,
    probe_options: Optional[ProbeOptions] = None,
    sampler_options: Any = None,
    main_shots: Optional[int] = None,
    allow_warn: bool = False,
    thresholds: Optional[Thresholds] = None,
    two_qubit_gates: Sequence[str] = DEFAULT_TWO_QUBIT_GATES,
    single_qubit_gates: Sequence[str] = DEFAULT_SINGLE_QUBIT_GATES,
    required_gates: Sequence[str] = (),
    gate_length_gate: str = DEFAULT_GATE_LENGTH_GATE,
    require_execution_spans: bool = False,
    close_after_main: Optional[bool] = None,
    session_factory: Optional[Callable[[Any, Any], Any]] = None,
    sampler_factory: Optional[Callable[[Any, Any], Any]] = None,
    clock: Optional[Callable[[], _dt.datetime]] = None,
) -> GatedRun:
    """Run the probe in a session and submit the main PUBs there only if it passes.

    Args:
        backend: an ``IBMBackend`` (or a fake backend of qiskit-ibm-runtime
            in local testing mode): ``.properties()``, ``.target`` and a
            coupling map are read from it.
        plan: the plan (a plan dictionary or file, a :class:`Part` or a list
            of them), or ``None`` for one part per main circuit, read from the
            circuits.  Its couplers are probed; declared control couplers are
            probed and listed but do not gate the main job.
        main_pubs: the main Sampler PUBs, transpiled for the backend.
        session: an open ``Session`` to use; by default one is opened with
            ``max_time=max_session_time``.
        max_session_time: the session's maximum time (as ``Session`` takes
            it), when this function opens the session.
        probe_options: :class:`ProbeOptions` (or a dictionary of its fields).
        sampler_options: options of the main job's Sampler.
        main_shots: shots of the main job (``None``: the PUBs' or the
            Sampler's own).
        allow_warn: when true, a WARN of the plan check is accepted, before
            the session and again before the main PUBs.  The probe itself
            must PASS.
        thresholds, two_qubit_gates, single_qubit_gates, required_gates,
        gate_length_gate: as in :func:`veneta_qpu_preflight.check_plan`.
        require_execution_spans: when true, a probe result without execution
            spans is not read and the main PUBs are not submitted.  By
            default such a probe is read, without an age check, and the
            calibration in force at the probe is the one read right after it.
        close_after_main: close the session once the main PUBs are submitted
            (a closed session runs the jobs already in it and accepts no new
            ones).  Default: true when this function opened the session,
            false for the caller's session.  When the main PUBs are not
            submitted, the session is always closed.
        session_factory, sampler_factory: ``(backend, max_time) -> session``
            and ``(session, options) -> sampler``; by default
            qiskit-ibm-runtime's ``Session`` and ``SamplerV2``.
        clock: returns the current time (UTC); for tests.

    Returns:
        A :class:`GatedRun`.  ``main_job`` holds the main job when it was
        submitted; wait for it as usual.

    Raises:
        ValueError: before anything is submitted, when the plan has no
            couplers to probe or a probe coupler's light cone is too large to
            compute exactly.
    """
    now = clock or _utcnow
    po = probe_options if isinstance(probe_options, ProbeOptions) else ProbeOptions(**dict(probe_options or {}))
    if hasattr(main_pubs, "data") and hasattr(main_pubs, "find_bit"):
        main_pubs = [main_pubs]
    pubs = list(main_pubs)
    if not pubs:
        raise ValueError("no main PUBs")
    parts = _parts(plan, pubs)
    all_couplers = sorted({c for p in parts for c in p.couplers})
    gated = sorted({c for p in parts for c in _gated_couplers(p)})
    if not gated:
        raise ValueError("the plan has no couplers whose probe could gate the main job")
    probe_circuits, description = build_probe_circuits(
        all_couplers, n_circuits=po.n_circuits, seed=po.seed, backend=backend,
        two_qubit_gate=_probe_gate(backend, po.two_qubit_gate),
    )
    exact_correlators(description, max_cone_qubits=po.max_cone_qubits)  # refuse here, before any submission
    check_args: Dict[str, Any] = dict(
        thresholds=thresholds,
        two_qubit_gates=two_qubit_gates,
        single_qubit_gates=single_qubit_gates,
        required_gates=required_gates,
        gate_length_gate=gate_length_gate,
    )

    # (a) the plan check on a fresh calibration
    times: Dict[str, _dt.datetime] = {}
    times["preflight"] = now()
    props0, source0 = _read_properties(backend)
    if props0 is None:
        preflight = check_plan(Calibration(), parts, now=times["preflight"], **check_args)
        return GatedRun(REFUSED_PREFLIGHT, ["no calibration to check: %s" % source0], preflight,
                        allow_warn=allow_warn, description=description, times=times)
    cal0 = Calibration.from_properties_dict(props0)
    preflight = check_plan(cal0, parts, now=times["preflight"], **check_args)
    record = GatedRun(
        status=ERROR, reasons=[], preflight=preflight, allow_warn=allow_warn, description=description, times=times,
        calibrations=[CalibrationStamp("before the session", cal0.last_update, times["preflight"], source0)],
    )
    if not _accepted(preflight.verdict, allow_warn):
        record.status = REFUSED_PREFLIGHT
        record.reasons.append("the plan check before the session is %s%s; no session was opened"
                              % (preflight.verdict, "" if allow_warn or preflight.verdict == FAIL else " (WARN not allowed)"))
        return record

    # (b) the session
    own_session = session is None
    if own_session:
        session = (session_factory or _default_session)(backend, max_session_time)
    make_sampler = sampler_factory or _default_sampler
    probe_job = None
    closed = False

    def close_session() -> None:
        nonlocal closed
        if not closed:
            closed = True
            record.session_closed = _close(session)

    def stop(status: str, reason: str) -> GatedRun:
        record.status = status
        record.reasons.append(reason)
        _cancel_if_pending(probe_job)
        close_session()
        record.reasons.append("the main PUBs were not submitted; the session was closed")
        return record

    try:
        record.session_id = _session_id(session)

        # (c) the probe, in the session
        times["probe_submitted"] = now()
        probe_job = make_sampler(session, po.sampler_options).run(probe_circuits, shots=int(po.shots))
        record.probe_job_id = _job_id(probe_job)

        # (d) its verdict, and the calibration in force when it ran
        try:
            result = probe_job.result(timeout=po.timeout) if po.timeout is not None else probe_job.result()
            times["probe_done"] = now()
            window = execution_window(result) or execution_window(probe_job, use_result=False)
            record.probe_window = window
            if window is None and require_execution_spans:
                return stop(PROBE_UNREADABLE, "the probe result carries no execution spans")
            ran_at = None if window is None else window.start
            read: Dict[str, Any] = dict(thresholds=po.thresholds, max_cone_qubits=po.max_cone_qubits, measured_at=ran_at,
                        now=times["probe_done"])
            record.probe = read_probe(description, result, couplers=gated, **read)
            for part in parts:
                own = _gated_couplers(part)
                record.part_probes[part.name] = read_probe(description, result, couplers=own, **read) if own else None
        except Exception as error:  # a failed, cancelled or unreadable probe never lets the main job through
            return stop(PROBE_UNREADABLE, "the probe could not be read: %s: %s" % (type(error).__name__, error))

        props_probe, source_probe = _read_properties(backend, at=ran_at)
        if window is None and props_probe is not None:
            source_probe = "properties read right after the probe (no execution spans)"
        cal_probe = None if props_probe is None else Calibration.from_properties_dict(props_probe)
        record.calibrations.append(CalibrationStamp(
            "in force at the probe", None if cal_probe is None else cal_probe.last_update, now(), source_probe))
        failing = [name for name, r in record.part_probes.items() if r is not None and r.verdict != PASS]
        if record.probe.verdict != PASS or failing:
            reason = "the probe is %s" % record.probe.verdict
            if record.probe.reasons:
                reason += " (%s)" % "; ".join(record.probe.reasons)
            if failing:
                reason += "; parts not passing: %s" % ", ".join(failing)
            return stop(PROBE_FAILED, reason)
        if props_probe is None:
            return stop(CALIBRATION_CHANGED, "the calibration in force at the probe could not be read: %s" % source_probe)
        assert cal_probe is not None                                 # read from props_probe above

        # (e) the calibration again, unchanged since the probe, then the main PUBs
        times["recheck"] = now()
        props_now, source_now = _read_properties(backend)
        if props_now is None:
            return stop(CALIBRATION_CHANGED, "the calibration could not be read again: %s" % source_now)
        cal_now = Calibration.from_properties_dict(props_now)
        record.calibrations.append(CalibrationStamp("before the main PUBs", cal_now.last_update, times["recheck"], source_now))
        check = post_check(props_probe, props_now, parts, submitted_at=times["probe_done"],
                           executed_at=times["recheck"], **check_args)
        record.calibration_check = check
        if check.verdict != UNCHANGED or cal_probe.last_update != cal_now.last_update:
            return stop(CALIBRATION_CHANGED, _changed_reason(check, cal_probe.last_update, cal_now.last_update))
        if not _accepted(check.execution.verdict, allow_warn):
            return stop(REFUSED_RECHECK, "the plan check on the calibration before the main PUBs is %s" % check.execution.verdict)

        times["main_submitted"] = now()
        main_sampler = make_sampler(session, sampler_options)
        main_job = main_sampler.run(pubs) if main_shots is None else main_sampler.run(pubs, shots=int(main_shots))
        record.main_job = main_job
        record.main_job_id = _job_id(main_job)
        record.status = MAIN_SUBMITTED
        record.reasons.append("the probe passed and the calibration is unchanged since it ran; "
                              "the main PUBs were submitted in the same session")
        if close_after_main if close_after_main is not None else own_session:
            try:
                close_session()
            except Exception as error:  # the main job is in the session already; say so and keep the record
                record.reasons.append("closing the session after the main PUBs raised %s: %s" % (type(error).__name__, error))
        return record
    except BaseException as error:
        record.status = ERROR
        record.reasons.append("%s: %s" % (type(error).__name__, error))
        _cancel_if_pending(probe_job)
        try:
            close_session()
        except Exception:
            pass
        try:
            error.gated_run = record  # type: ignore[attr-defined]
        except Exception:
            pass
        raise
