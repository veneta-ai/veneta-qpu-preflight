# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 VENETA Inc.
"""Command line: check a plan file against a properties file.

Exit status: 0 when the verdict is PASS or WARN, 2 when it is FAIL, 1 when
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


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="veneta-qpu-preflight",
        description="Check an execution plan against the calibration a processor reports. "
        "The default limits are our own working values; every one can be changed.",
    )
    p.add_argument("properties", help="JSON file as backend.properties().to_dict() gives")
    p.add_argument("plan", help="JSON file describing the parts: couplers, qubits, control couplers")
    p.add_argument("--now", help="moment the calibration age is measured at (ISO 8601; default: the current time)")
    p.add_argument("--out", help="write the result as JSON to this file")
    p.add_argument("--json", action="store_true", help="print the result as JSON instead of text")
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
    p.add_argument("--stale-is-failure", action="store_true", help="a calibration older than the limit is a FAIL, not a WARN")
    p.add_argument("--two-qubit-gates", type=_names, default=list(DEFAULT_TWO_QUBIT_GATES), help="default cz,rzz")
    p.add_argument("--single-qubit-gates", type=_names, default=list(DEFAULT_SINGLE_QUBIT_GATES), help="default sx,rx")
    p.add_argument("--required-gates", type=_names, default=[], help="gates that must have entries even if reported nowhere")
    p.add_argument("--gate-length-gate", default=DEFAULT_GATE_LENGTH_GATE, help="default %(default)s")
    p.add_argument("--version", action="version", version="%(prog)s " + __version__)
    return p


def _sha256(path: str) -> str:
    with open(path, "rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest()


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    thresholds = Thresholds(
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
    )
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
        )
        record = result.to_dict()
        record["properties_sha256"] = _sha256(args.properties)
        record["plan_sha256"] = _sha256(args.plan)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print("veneta-qpu-preflight: %s" % error, file=sys.stderr)
        return 1
    if args.out:
        with open(args.out, "w", encoding="utf-8") as handle:
            json.dump(record, handle, indent=1)
            handle.write("\n")
    print(json.dumps(record, indent=1) if args.json else result.format_text())
    return 0 if result.passed else 2
