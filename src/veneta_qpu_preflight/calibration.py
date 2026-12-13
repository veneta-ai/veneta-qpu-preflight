# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 VENETA Inc.
"""The calibration a processor reports, in the form the check reads.

Two sources are understood:

* a properties dictionary, as ``backend.properties().to_dict()`` gives
  (:meth:`Calibration.from_properties_dict`);
* a ``qiskit.transpiler.Target`` (:meth:`Calibration.from_target`), which
  carries the errors and gate lengths but no calibration date.

A properties dictionary also gives every entry its own date.  These dates
are kept next to the values, because the date of the file as a whole can
move while the entries a circuit uses keep an older date.

Nothing here measures anything: the values are what the device reports.
"""
from __future__ import annotations

import datetime as _dt
import math
from dataclasses import dataclass, field
from typing import Any, Dict, Mapping, Optional, Tuple

Coupler = Tuple[int, int]

_TO_MICROSECONDS = {"s": 1e6, "ms": 1e3, "us": 1.0, "\u00b5s": 1.0, "\u03bcs": 1.0, "ns": 1e-3}


def coupler_key(a: int, b: int) -> Coupler:
    """A coupler as an ordered pair of physical qubits (in ascending order)."""
    a, b = int(a), int(b)
    if a == b:
        raise ValueError(f"a coupler needs two different qubits, got ({a}, {b})")
    return (a, b) if a < b else (b, a)


def _number(value: Any) -> Optional[float]:
    """``value`` as a float, ``nan`` kept; ``None`` when it is not a number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _worse(old: Optional[float], new: float) -> float:
    """The larger of two reported errors; a value that is not a number wins."""
    if old is None:
        return new
    if math.isnan(old) or math.isnan(new):
        return float("nan")
    return max(old, new)


def _older(slot: Dict[Any, _dt.datetime], key: Any, date: _dt.datetime) -> None:
    """Keep the older of two dates of one entry (both directions of a coupler)."""
    old = slot.get(key)
    if old is None or date < old:
        slot[key] = date


def _microseconds(value: float, unit: Optional[str]) -> float:
    return value * _TO_MICROSECONDS.get((unit or "us").strip(), 1.0)


def parse_time(value: Any) -> Optional[_dt.datetime]:
    """A datetime from a datetime or an ISO 8601 string; naive values are UTC."""
    if value is None:
        return None
    if isinstance(value, _dt.datetime):
        t = value
    else:
        text = str(value).strip()
        if not text or text == "None":
            return None
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        try:
            t = _dt.datetime.fromisoformat(text)
        except ValueError:
            return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=_dt.timezone.utc)
    return t


def describe_hours(hours: float) -> str:
    """A span of time for a message: minutes below 90 minutes, else hours."""
    if abs(hours) * 60.0 < 90.0:
        return "%.0f min" % (hours * 60.0)
    return "%.1f h" % hours


def hours_after(date: _dt.datetime, moment: _dt.datetime) -> float:
    """How many hours ``date`` lies after ``moment`` (negative when before)."""
    return (date - moment).total_seconds() / 3600.0


@dataclass
class Calibration:
    """Reported calibration values, indexed by physical qubit and coupler.

    Attributes:
        backend_name: the name the source carries, if any.
        last_update: the calibration date the source carries, if any.
        two_qubit_error: ``{gate name: {coupler: error}}``.
        two_qubit_length_ns: ``{gate name: {coupler: length in ns}}``.
        single_qubit_error: ``{gate name: {qubit: error}}``.
        readout_error: ``{qubit: error}``.
        t1_us, t2_us: ``{qubit: microseconds}``.
        two_qubit_error_date, single_qubit_error_date: the date of each
            error entry, in the same shape as the error dictionaries.
        readout_error_date, t1_date, t2_date: ``{qubit: date}``.
        source: ``"properties"`` or ``"target"``.

    The date dictionaries hold only the entries the source dates.  A
    ``Target`` dates nothing, so they stay empty for that source
    (:attr:`entry_dates_available` is false).  Where a source lists both
    directions of a coupler, the older of the two dates is kept.

    A value the source lists but that is not a finite number is kept as
    ``nan`` so that the check can report it; it is never read as zero.
    Where a source lists both directions of a coupler, the larger error and
    the longer gate are kept.
    """

    backend_name: Optional[str] = None
    last_update: Optional[_dt.datetime] = None
    two_qubit_error: Dict[str, Dict[Coupler, float]] = field(default_factory=dict)
    two_qubit_length_ns: Dict[str, Dict[Coupler, float]] = field(default_factory=dict)
    single_qubit_error: Dict[str, Dict[int, float]] = field(default_factory=dict)
    readout_error: Dict[int, float] = field(default_factory=dict)
    t1_us: Dict[int, float] = field(default_factory=dict)
    t2_us: Dict[int, float] = field(default_factory=dict)
    two_qubit_error_date: Dict[str, Dict[Coupler, _dt.datetime]] = field(default_factory=dict)
    single_qubit_error_date: Dict[str, Dict[int, _dt.datetime]] = field(default_factory=dict)
    readout_error_date: Dict[int, _dt.datetime] = field(default_factory=dict)
    t1_date: Dict[int, _dt.datetime] = field(default_factory=dict)
    t2_date: Dict[int, _dt.datetime] = field(default_factory=dict)
    source: str = "properties"

    @property
    def entry_dates_available(self) -> bool:
        """False for a source that carries no per-entry dates (a ``Target``)."""
        return self.source != "target"

    # -- builders ---------------------------------------------------------

    @classmethod
    def from_properties_dict(cls, properties: Mapping[str, Any]) -> "Calibration":
        """Read a properties dictionary (``backend.properties().to_dict()``).

        Expected keys: ``gates`` (each with ``gate``, ``qubits`` and
        ``parameters`` holding ``gate_error`` and ``gate_length``), ``qubits``
        (one list of ``{"name", "value", "unit"}`` per qubit, with
        ``readout_error``, ``T1``, ``T2``), and optionally ``backend_name``
        and ``last_update_date``.
        """
        if not isinstance(properties, Mapping) or "gates" not in properties or "qubits" not in properties:
            raise ValueError("a properties dictionary needs the keys 'gates' and 'qubits'")
        cal = cls(
            backend_name=None if properties.get("backend_name") is None else str(properties.get("backend_name")),
            last_update=parse_time(properties.get("last_update_date")),
            source="properties",
        )
        for gate in properties["gates"]:
            name = str(gate.get("gate"))
            qubits = [int(q) for q in gate.get("qubits", [])]
            params = {p.get("name"): p for p in gate.get("parameters", [])}
            error = _number(params.get("gate_error", {}).get("value")) if "gate_error" in params else None
            error_date = parse_time(params["gate_error"].get("date")) if "gate_error" in params else None
            length = None
            if "gate_length" in params:
                length = _number(params["gate_length"].get("value"))
                if length is not None:
                    length = 1e3 * _microseconds(length, params["gate_length"].get("unit") or "ns")
            if len(qubits) == 2:
                key = coupler_key(*qubits)
                if "gate_error" in params:
                    slot = cal.two_qubit_error.setdefault(name, {})
                    slot[key] = _worse(slot.get(key), float("nan") if error is None else error)
                    if error_date is not None:
                        _older(cal.two_qubit_error_date.setdefault(name, {}), key, error_date)
                if length is not None and not math.isnan(length):
                    slot = cal.two_qubit_length_ns.setdefault(name, {})
                    slot[key] = max(slot.get(key, 0.0), length)
            elif len(qubits) == 1 and "gate_error" in params:
                slot1 = cal.single_qubit_error.setdefault(name, {})
                slot1[qubits[0]] = _worse(slot1.get(qubits[0]), float("nan") if error is None else error)
                if error_date is not None:
                    _older(cal.single_qubit_error_date.setdefault(name, {}), qubits[0], error_date)
        dates = {"readout_error": cal.readout_error_date, "T1": cal.t1_date, "T2": cal.t2_date}
        for index, entries in enumerate(properties["qubits"]):
            for entry in entries:
                name = entry.get("name")
                if name not in ("readout_error", "T1", "T2"):
                    continue
                value = _number(entry.get("value"))
                entry_date = parse_time(entry.get("date"))
                if entry_date is not None and (name == "readout_error" or value is not None):
                    dates[name][index] = entry_date
                if name == "readout_error":
                    cal.readout_error[index] = float("nan") if value is None else value
                elif value is not None:
                    target = cal.t1_us if name == "T1" else cal.t2_us
                    target[index] = _microseconds(value, entry.get("unit"))
        return cal

    @classmethod
    def from_target(cls, target: Any, backend_name: Optional[str] = None) -> "Calibration":
        """Read a ``qiskit.transpiler.Target``.

        The error of the ``measure`` instruction is taken as the readout
        error.  A target carries no calibration date and no entry dates, so
        neither the age of the calibration nor that of its entries can be
        checked from this source.
        """
        cal = cls(backend_name=backend_name, last_update=None, source="target")
        for name in target.operation_names:
            try:
                per_qargs = target[name]
            except KeyError:
                continue
            for qargs, props in (per_qargs or {}).items():
                if qargs is None or props is None:
                    continue
                error = getattr(props, "error", None)
                duration = getattr(props, "duration", None)
                if len(qargs) == 2:
                    key = coupler_key(*qargs)
                    if error is not None:
                        slot = cal.two_qubit_error.setdefault(name, {})
                        slot[key] = _worse(slot.get(key), float(error))
                    if duration is not None and not math.isnan(float(duration)):
                        slot = cal.two_qubit_length_ns.setdefault(name, {})
                        slot[key] = max(slot.get(key, 0.0), float(duration) * 1e9)
                elif len(qargs) == 1 and error is not None:
                    qubit = int(qargs[0])
                    if name == "measure":
                        cal.readout_error[qubit] = _worse(cal.readout_error.get(qubit), float(error))
                    elif name not in ("reset", "delay"):
                        slot1 = cal.single_qubit_error.setdefault(name, {})
                        slot1[qubit] = _worse(slot1.get(qubit), float(error))
        for index, qubit_props in enumerate(getattr(target, "qubit_properties", None) or []):
            if qubit_props is None:
                continue
            for attr, store in (("t1", cal.t1_us), ("t2", cal.t2_us)):
                value = getattr(qubit_props, attr, None)
                if value is not None and not math.isnan(float(value)):
                    store[index] = float(value) * 1e6
        return cal

    @classmethod
    def from_backend(cls, backend: Any, source: str = "auto") -> "Calibration":
        """Read the calibration from a backend object.

        Args:
            backend: an ``IBMBackend`` of qiskit-ibm-runtime, or any object
                with ``.properties()`` (returning something with
                ``.to_dict()``) or ``.target``.
            source: ``"auto"`` uses ``.properties()`` when it exists and
                returns something, else ``.target``; ``"properties"`` or
                ``"target"`` force one of them.

        Reading ``.properties()`` is whatever the backend object does; this
        package opens no connection of its own.
        """
        if source not in ("auto", "properties", "target"):
            raise ValueError("source must be 'auto', 'properties' or 'target'")
        if source in ("auto", "properties"):
            getter = getattr(backend, "properties", None)
            props = getter() if callable(getter) else None
            if props is not None:
                data = props.to_dict() if hasattr(props, "to_dict") else props
                return cls.from_properties_dict(data)
            if source == "properties":
                raise ValueError("the backend gave no properties")
        target = getattr(backend, "target", None)
        if target is None:
            raise TypeError("the backend has neither usable .properties() nor .target")
        name = getattr(backend, "name", None)
        if callable(name):
            name = name()
        return cls.from_target(target, backend_name=None if name is None else str(name))

    # -- queries ----------------------------------------------------------

    def reports_gate(self, gate: str) -> bool:
        """True when at least one error entry of ``gate`` is present."""
        return bool(self.two_qubit_error.get(gate)) or bool(self.single_qubit_error.get(gate))
