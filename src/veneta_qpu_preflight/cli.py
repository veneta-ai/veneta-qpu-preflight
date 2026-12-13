# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 VENETA Inc.
"""Command line.

    veneta-qpu-preflight PROPERTIES PLAN [options]       the check at submission
    veneta-qpu-preflight post-check SUBMISSION EXECUTION PLAN [options]
    veneta-qpu-preflight probe DESCRIPTION SAMPLES [options]
    veneta-qpu-preflight queue --pending-jobs N [options]

Exit status: 0 when the verdict is PASS or WARN (for the post-check also
UNCHANGED, CHANGED-STILL-PASS, CHANGED-WARN), 2 when it is FAIL (for the
post-check CHANGED-FAIL, or a FAIL on the execution-time calibration), 1 when
the input could not be read.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from typing import List, Optional, Sequence

from . import __version__
from .api import check_properties
from .embedded import EmbeddedJob, read_embedded
from .postcheck import execution_window, post_check
from .probe import ProbeDescription, ProbeThresholds, read_probe
from .queue_check import queue_warning
from .thresholds import (
    DEFAULT_GATE_LENGTH_GATE,
    DEFAULT_SINGLE_QUBIT_GATES,
    DEFAULT_TWO_QUBIT_GATES,
    Thresholds,
)

_D = Thresholds()


def _names(text: str) -> List[str]:
    return [item.strip() for item in text.split(",") if item.strip()]


def _age(text: str) -> Optional[float]:
    return None if text.strip().lower() in ("none", "off") else float(text)


def _per_gate(text: str) -> dict:
    out = {}
    for item in _names(text):
        gate, _, value = item.partition("=")
        out[gate.strip()] = float(value)
    return out


SUBCOMMANDS = ("post-check", "probe", "queue")


def _add_output_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--out", help="write the result as JSON to this file")
    p.add_argument("--json", action="store_true", help="print the result as JSON instead of text")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="veneta-qpu-preflight",
        description="Check an execution plan against the calibration a processor reports. "
        "The default limits are our own working values; every one can be changed. "
        "Further commands: 'post-check', 'probe' and 'queue' (each with --help).",
    )
    p.add_argument("properties", help="JSON file as backend.properties().to_dict() gives")
    p.add_argument("plan", help="JSON file describing the parts: couplers, qubits, control couplers")
    p.add_argument("--now", help="moment the calibration age is measured at (ISO 8601; default: the current time)")
    _add_output_args(p)
    _add_threshold_args(p)
    p.add_argument("--pending-jobs", type=int, help="jobs ahead in the queue (backend.status().pending_jobs); adds the queue warning")
    p.add_argument("--seconds-per-job", type=float, help="your estimate of the seconds one pending job takes (with --pending-jobs)")
    p.add_argument("--version", action="version", version="%(prog)s " + __version__)
    return p


def _add_threshold_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--two-qubit-error-fail", type=float, default=_D.two_qubit_error_fail, help="default %(default)s")
    p.add_argument("--two-qubit-error-warn", type=float, default=_D.two_qubit_error_warn, help="default %(default)s")
    p.add_argument(
        "--two-qubit-error-fail-by-gate", type=_per_gate, default={}, metavar="GATE=LIMIT[,...]",
        help="fail limit per gate name, for example rzz=0.08",
    )
    p.add_argument("--readout-error-fail", type=float, default=_D.readout_error_fail, help="default %(default)s")
    p.add_argument("--readout-error-warn", type=float, default=_D.readout_error_warn, help="default %(default)s")
    p.add_argument("--single-qubit-error-fail", type=float, default=_D.single_qubit_error_fail, help="default %(default)s")
    p.add_argument("--coherence-warn-us", type=float, default=_D.coherence_warn_us, help="T1/T2 warning level in microseconds, default %(default)s")
    p.add_argument("--gate-length-ratio-warn", type=float, default=_D.gate_length_ratio_warn, help="default %(default)s")
    p.add_argument(
        "--max-calibration-age-hours", type=_age, default=_D.max_calibration_age_hours,
        help="default %(default)s; 'none' switches the age check off",
    )
    p.add_argument(
        "--max-entry-age-hours", type=_age, default=_D.max_entry_age_hours,
        help="age limit of each calibration entry the plan uses, from the entry's own date; "
        "default %(default)s; 'none' switches the entry age check off",
    )
    p.add_argument(
        "--future-date-tolerance-minutes", type=_age, default=_D.future_date_tolerance_minutes,
        help="a calibration or entry date more than this many minutes after the check is a WARN; "
        "default %(default)s; 'none' switches it off",
    )
    p.add_argument("--stale-is-failure", action="store_true",
                   help="a calibration or a used entry older than its limit is a FAIL, not a WARN")
    p.add_argument("--two-qubit-gates", type=_names, default=list(DEFAULT_TWO_QUBIT_GATES), help="default cz,rzz")
    p.add_argument("--single-qubit-gates", type=_names, default=list(DEFAULT_SINGLE_QUBIT_GATES), help="default sx,rx")
    p.add_argument("--required-gates", type=_names, default=[], help="gates that must have entries even if reported nowhere")
    p.add_argument("--gate-length-gate", default=DEFAULT_GATE_LENGTH_GATE, help="default %(default)s")
    p.add_argument("--queue-wait-warn-hours", type=float, default=_D.queue_wait_warn_hours,
                   help="queue warning: expected wait above this many hours, default %(default)s")
    p.add_argument("--queue-pending-jobs-warn", type=int, default=_D.queue_pending_jobs_warn,
                   help="queue warning without a time per job: this many pending jobs or more, default %(default)s")


def _post_check_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="veneta-qpu-preflight post-check",
        description="Compare the calibration at submission with the one in force at execution, "
        "and re-run the plan check on the execution-time calibration.",
    )
    p.add_argument("submission", help="properties JSON read at submission")
    p.add_argument("execution", help="properties JSON in force at execution: backend.properties(datetime=<execution start>)")
    p.add_argument("plan", help="the plan JSON")
    p.add_argument("--executed-at", help="start of the execution (ISO 8601)")
    p.add_argument("--execution-metadata", help="JSON file of job.metrics() or of a result's metadata; "
                   "the start of its execution spans is used as --executed-at")
    p.add_argument("--submitted-at", help="moment of the submission check (ISO 8601; default: the date of the submission properties)")
    _add_output_args(p)
    _add_threshold_args(p)
    return p


def _probe_parser() -> argparse.ArgumentParser:
    t = ProbeThresholds()
    p = argparse.ArgumentParser(
        prog="veneta-qpu-preflight probe",
        description="Read saved probe samples. DESCRIPTION is description.to_dict() of a probe, or "
        "EmbeddedJob.to_dict() of an embedded probe; SAMPLES is a JSON list with one counts dictionary per "
        "probe circuit (for an embedded probe: one entry per PUB, the user's entries are not read).",
    )
    p.add_argument("description", help="probe description JSON, or an embedded job's JSON")
    p.add_argument("samples", help="JSON list of counts dictionaries")
    p.add_argument("--measured-at", help="when the probe ran (ISO 8601); without it the age is not checked")
    p.add_argument("--now", help="moment the age is taken at (ISO 8601; default: the current time)")
    p.add_argument("--probe-max-age-hours", type=_age, default=t.max_age_hours,
                   help="a reading older than this is a WARN, never a PASS; default %(default)s; 'none' switches it off")
    p.add_argument("--future-date-tolerance-minutes", type=_age, default=t.future_date_tolerance_minutes,
                   help="a --measured-at more than this many minutes after --now is a WARN; default %(default)s; "
                   "'none' switches it off")
    p.add_argument("--fault-slope", type=float, default=t.fault_slope, help="default %(default)s")
    p.add_argument("--fault-sigmas", type=float, default=t.fault_sigmas, help="default %(default)s")
    p.add_argument("--not-judged-standard-error", type=float, default=t.not_judged_standard_error, help="default %(default)s")
    p.add_argument("--pooled-slope-pass", type=float, default=t.pooled_slope_pass, help="default %(default)s")
    _add_output_args(p)
    return p


def _queue_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="veneta-qpu-preflight queue",
        description="Warn when the queue is likely to outlast the calibration. The package has no queue model: "
        "give your own time per job, or the warning is based on the count alone.",
    )
    p.add_argument("--pending-jobs", type=int, required=True, help="backend.status().pending_jobs")
    p.add_argument("--seconds-per-job", type=float, help="your estimate of the seconds one pending job takes")
    p.add_argument("--wait-warn-hours", type=float, default=_D.queue_wait_warn_hours, help="default %(default)s")
    p.add_argument("--pending-jobs-warn", type=int, default=_D.queue_pending_jobs_warn, help="default %(default)s")
    _add_output_args(p)
    return p


def _sha256(path: str) -> str:
    with open(path, "rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest()


def _thresholds(args: argparse.Namespace) -> Thresholds:
    return Thresholds(
        two_qubit_error_fail=args.two_qubit_error_fail,
        two_qubit_error_warn=args.two_qubit_error_warn,
        two_qubit_error_fail_by_gate=args.two_qubit_error_fail_by_gate,
        readout_error_fail=args.readout_error_fail,
        readout_error_warn=args.readout_error_warn,
        single_qubit_error_fail=args.single_qubit_error_fail,
        coherence_warn_us=args.coherence_warn_us,
        gate_length_ratio_warn=args.gate_length_ratio_warn,
        max_calibration_age_hours=args.max_calibration_age_hours,
        stale_is_failure=args.stale_is_failure,
        queue_wait_warn_hours=args.queue_wait_warn_hours,
        queue_pending_jobs_warn=args.queue_pending_jobs_warn,
        max_entry_age_hours=args.max_entry_age_hours,
        future_date_tolerance_minutes=args.future_date_tolerance_minutes,
    )


def _gate_args(args: argparse.Namespace) -> dict:
    return dict(
        two_qubit_gates=args.two_qubit_gates,
        single_qubit_gates=args.single_qubit_gates,
        required_gates=args.required_gates,
        gate_length_gate=args.gate_length_gate,
    )


def _emit(args: argparse.Namespace, record: dict, text: str) -> None:
    if args.out:
        with open(args.out, "w", encoding="utf-8") as handle:
            json.dump(record, handle, indent=1)
            handle.write("\n")
    print(json.dumps(record, indent=1) if args.json else text)


def _fail(error: Exception) -> int:
    print("veneta-qpu-preflight: %s" % error, file=sys.stderr)
    return 1


def _load_json(path: str):
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def _main_post_check(argv: Sequence[str]) -> int:
    args = _post_check_parser().parse_args(argv)
    try:
        executed_at = args.executed_at
        if executed_at is None and args.execution_metadata:
            window = execution_window(_load_json(args.execution_metadata))
            if window is None:
                raise ValueError("no execution spans in %s" % args.execution_metadata)
            executed_at = window.start
        result = post_check(
            args.submission,
            args.execution,
            args.plan,
            thresholds=_thresholds(args),
            submitted_at=args.submitted_at,
            executed_at=executed_at,
            **_gate_args(args),
        )
        record = result.to_dict()
        for name in ("submission", "execution", "plan"):
            record["%s_sha256" % name] = _sha256(getattr(args, name))
    except (OSError, ValueError, KeyError, TypeError) as error:
        return _fail(error)
    _emit(args, record, result.format_text())
    return 0 if result.passed else 2


def _main_probe(argv: Sequence[str]) -> int:
    args = _probe_parser().parse_args(argv)
    thresholds = ProbeThresholds(
        fault_slope=args.fault_slope,
        fault_sigmas=args.fault_sigmas,
        not_judged_standard_error=args.not_judged_standard_error,
        pooled_slope_pass=args.pooled_slope_pass,
        max_age_hours=args.probe_max_age_hours,
        future_date_tolerance_minutes=args.future_date_tolerance_minutes,
    )
    try:
        description = _load_json(args.description)
        samples = _load_json(args.samples)
        if not isinstance(samples, list):
            raise ValueError("the samples file must hold a JSON list")
        if "probe" in description and "user" in description:
            result = read_embedded(
                EmbeddedJob.from_dict(description), samples, thresholds=thresholds,
                measured_at=args.measured_at, now=args.now,
            )
            record, text, verdict = result.to_dict(), result.format_text(), result.verdict
        else:
            reading = read_probe(
                ProbeDescription.from_dict(description), samples, thresholds=thresholds,
                measured_at=args.measured_at, now=args.now,
            )
            record, text, verdict = reading.to_dict(), reading.format_text(), reading.verdict
        record["description_sha256"] = _sha256(args.description)
        record["samples_sha256"] = _sha256(args.samples)
    except (OSError, ValueError, KeyError, TypeError) as error:
        return _fail(error)
    _emit(args, record, text)
    return 2 if verdict == "FAIL" else 0


def _main_queue(argv: Sequence[str]) -> int:
    args = _queue_parser().parse_args(argv)
    try:
        result = queue_warning(
            args.pending_jobs,
            args.seconds_per_job,
            wait_warn_hours=args.wait_warn_hours,
            pending_jobs_warn=args.pending_jobs_warn,
        )
    except ValueError as error:
        return _fail(error)
    _emit(args, result.to_dict(), result.format_text())
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in SUBCOMMANDS:
        command, rest = argv[0], argv[1:]
        if command == "post-check":
            return _main_post_check(rest)
        if command == "probe":
            return _main_probe(rest)
        return _main_queue(rest)
    args = build_parser().parse_args(argv)
    thresholds = _thresholds(args)
    try:
        result = check_properties(
            args.properties,
            args.plan,
            thresholds=thresholds,
            two_qubit_gates=args.two_qubit_gates,
            single_qubit_gates=args.single_qubit_gates,
            required_gates=args.required_gates,
            gate_length_gate=args.gate_length_gate,
            now=args.now,
            pending_jobs=args.pending_jobs,
            seconds_per_job=args.seconds_per_job,
        )
        record = result.to_dict()
        record["properties_sha256"] = _sha256(args.properties)
        record["plan_sha256"] = _sha256(args.plan)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print("veneta-qpu-preflight: %s" % error, file=sys.stderr)
        return 1
    _emit(args, record, result.format_text())
    return 0 if result.passed else 2
