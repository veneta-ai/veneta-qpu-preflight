# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 VENETA Inc.
"""The execution plan: which qubits and couplers each part of a job uses."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Mapping, Optional, Set, Union

from .calibration import Coupler, coupler_key

ControlCouplers = Union[Mapping[Any, str], Iterable[Mapping[str, Any]], None]


def normalise_control_couplers(declared: ControlCouplers) -> Dict[Coupler, str]:
    """Declared control couplers as ``{coupler: written reason}``.

    Accepts a mapping ``{(a, b): "reason"}`` or a list of
    ``{"coupler": [a, b], "reason": "..."}``.  A declaration without a written
    reason is refused: the exception exists for couplers kept on purpose, and
    the reason is part of the report.
    """
    out: Dict[Coupler, str] = {}
    if not declared:
        return out
    if isinstance(declared, Mapping):
        items = [(pair, reason) for pair, reason in declared.items()]
    else:
        items = []
        for entry in declared:
            if not isinstance(entry, Mapping) or "coupler" not in entry:
                raise ValueError("a control coupler is declared as {'coupler': [a, b], 'reason': '...'}")
            items.append((entry["coupler"], entry.get("reason")))
    for pair, reason in items:
        pair = tuple(pair)
        if len(pair) != 2:
            raise ValueError(f"a control coupler needs two qubits, got {pair!r}")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError(f"control coupler {pair!r} is declared without a written reason")
        out[coupler_key(*pair)] = reason.strip()
    return out


@dataclass
class Part:
    """One part of an execution plan (for example one circuit or one group).

    Attributes:
        name: how the part is called in the report.
        couplers: ``{coupler: number of two-qubit gates on it}``.
        qubits: physical qubits that carry gates.
        measured_qubits: physical qubits that are measured.
        control_couplers: ``{coupler: written reason}`` for couplers kept on
            purpose; their findings are reported as CONTROL, not FAIL.
        coupler_gates: ``{coupler: gate names}`` the part is known to apply on
            a coupler; an entry of each of these gates is required there.
    """

    name: str
    couplers: Dict[Coupler, int] = field(default_factory=dict)
    qubits: Set[int] = field(default_factory=set)
    measured_qubits: Set[int] = field(default_factory=set)
    control_couplers: Dict[Coupler, str] = field(default_factory=dict)
    coupler_gates: Dict[Coupler, Set[str]] = field(default_factory=dict)

    def add_coupler(self, a: int, b: int, gate: Optional[str] = None, count: int = 1) -> None:
        key = coupler_key(a, b)
        self.couplers[key] = self.couplers.get(key, 0) + int(count)
        self.qubits.update(key)
        if gate:
            self.coupler_gates.setdefault(key, set()).add(str(gate))

    @classmethod
    def from_dict(cls, name: str, data: Mapping[str, Any]) -> "Part":
        """Build a part from its JSON description.

        Keys: ``couplers`` (list of ``[a, b]``; a pair listed twice counts
        twice), ``qubits`` (optional; the qubits of the couplers are always
        included), ``measured_qubits`` (optional; all qubits of the part when
        omitted), ``control_couplers`` (optional list of
        ``{"coupler": [a, b], "reason": "..."}``), ``coupler_gates``
        (optional list of ``{"coupler": [a, b], "gates": ["rzz"]}``).
        """
        part = cls(name=str(name))
        for pair in data.get("couplers", []):
            if len(pair) != 2:
                raise ValueError(f"part {name!r}: a coupler is a pair of qubits, got {pair!r}")
            part.add_coupler(pair[0], pair[1])
        part.qubits.update(int(q) for q in data.get("qubits", []))
        if "measured_qubits" in data and data["measured_qubits"] is not None:
            part.measured_qubits = {int(q) for q in data["measured_qubits"]}
        else:
            part.measured_qubits = set(part.qubits)
        part.control_couplers = normalise_control_couplers(data.get("control_couplers"))
        for entry in data.get("coupler_gates", []):
            key = coupler_key(*entry["coupler"])
            part.coupler_gates.setdefault(key, set()).update(str(g) for g in entry.get("gates", []))
        return part


def parts_from_plan(plan: Mapping[str, Any]) -> List[Part]:
    """The parts of a plan dictionary.

    ``plan["parts"]`` is either a mapping ``{name: part}`` or a list of parts
    that each carry a ``name``.
    """
    if not isinstance(plan, Mapping) or "parts" not in plan:
        raise ValueError("a plan needs the key 'parts'")
    raw = plan["parts"]
    if isinstance(raw, Mapping):
        parts = [Part.from_dict(name, body) for name, body in raw.items()]
    else:
        parts = [Part.from_dict(body.get("name", f"part-{i}"), body) for i, body in enumerate(raw)]
    if not parts:
        raise ValueError("the plan has no parts")
    names = [p.name for p in parts]
    if len(set(names)) != len(names):
        raise ValueError("part names must be unique")
    return parts
