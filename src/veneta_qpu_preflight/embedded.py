# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 VENETA Inc.
"""Embedded probe: the probe circuits inside the user's own Sampler job.

A separate probe job can run hours away from the main job when the queue is
long, and a recalibration can fall between the two.  Here the depth-one probe
circuits are put in front of the user's own PUBs, in one list submitted as
one job, so that probe and main circuits execute in the same job, under the
calibration in force at that moment.

* :func:`embed_probe` takes the user's circuits or PUBs and the plan (or the
  couplers), builds the probe circuits with
  :func:`veneta_qpu_preflight.build_probe_circuits`, and returns the combined
  PUB list with an index map.
* :func:`read_embedded` takes the job's result, splits the probe part from
  the user part, reads the probe with :func:`veneta_qpu_preflight.read_probe`
  and returns PASS, WARN or FAIL for the job, together with the user's own
  results, untouched and in their original order.

Cost.  The probe adds ``n_circuits`` circuits of depth one to the job (20 by
default), each run at the job's number of shots; at 500 shots that is 10,000
shots in total.  The QPU time this adds is billed to the user's account like
the rest of the job.

The module builds circuits and reads results.  It submits nothing.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence

from .calibration import Coupler, coupler_key
from .plan import Part, parts_from_plan
from .postcheck import ExecutionWindow, execution_window
from .probe import (
    DEFAULT_ANGLE_RANGE,
    DEFAULT_MAX_CONE_QUBITS,
    DEFAULT_N_CIRCUITS,
    DEFAULT_RX_ANGLE,
    ProbeDescription,
    ProbeResult,
    ProbeThresholds,
    build_probe_circuits,
    read_probe,
)


def _circuit_of(pub: Any) -> Any:
    """The circuit of a PUB: a circuit, a tuple ``(circuit, ...)`` or an object with ``.circuit``."""
    if hasattr(pub, "data") and hasattr(pub, "find_bit"):
        return pub
    if hasattr(pub, "circuit"):
        return pub.circuit
    if isinstance(pub, (tuple, list)) and pub:
        return pub[0]
    raise TypeError("a PUB is a circuit, a tuple (circuit, ...) or an object with .circuit; got %r" % (type(pub),))


def _couplers_of(plan: Any, circuits: Sequence[Any]) -> List[Coupler]:
    if plan is None:
        from .circuits import part_from_circuit

        found: set = set()
        for circuit in circuits:
            found.update(part_from_circuit(circuit).couplers)
        return sorted(found)
    if isinstance(plan, Part):
        return sorted(plan.couplers)
    if isinstance(plan, (str, os.PathLike)):
        with open(plan, "r", encoding="utf-8") as handle:
            plan = json.load(handle)
    if isinstance(plan, Mapping):
        found = set()
        for part in parts_from_plan(plan):
            found.update(part.couplers)
        return sorted(found)
    items = list(plan)
    if items and all(isinstance(p, Part) for p in items):
        found = set()
        for part in items:
            found.update(part.couplers)
        return sorted(found)
    return sorted({coupler_key(*pair) for pair in items})


@dataclass
class EmbeddedJob:
    """The combined PUB list and how to take it apart again.

    Attributes:
        pubs: the probe PUBs followed by the user's PUBs, as passed in.
            Submit this list as one Sampler job.
        probe_indices: positions of the probe PUBs in ``pubs``.
        user_indices: positions of the user's PUBs in ``pubs``, in the
            user's order (``user_indices[i]`` is the position of the user's
            PUB ``i``).
        description: the probe description; the reader needs it.
        probe_shots: shots per probe circuit (``None``: the job's default).
    """

    pubs: List[Any]
    probe_indices: List[int]
    user_indices: List[int]
    description: ProbeDescription
    probe_shots: Optional[int] = None

    @property
    def index_map(self) -> Dict[str, List[int]]:
        return {"probe": list(self.probe_indices), "user": list(self.user_indices)}

    def to_dict(self) -> Dict[str, Any]:
        """A JSON-serialisable form (without the circuits), to keep with the job ID."""
        return {
            "what": "embedded live probe: index map and probe description",
            "probe": list(self.probe_indices),
            "user": list(self.user_indices),
            "probe_shots": self.probe_shots,
            "description": self.description.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "EmbeddedJob":
        """Rebuild the index map and description (``pubs`` is left empty)."""
        return cls(
            pubs=[],
            probe_indices=[int(i) for i in data["probe"]],
            user_indices=[int(i) for i in data["user"]],
            description=ProbeDescription.from_dict(data["description"]),
            probe_shots=None if data.get("probe_shots") is None else int(data["probe_shots"]),
        )


def embed_probe(
    pubs: Any,
    plan: Any = None,
    *,
    n_circuits: int = DEFAULT_N_CIRCUITS,
    seed: int = 0,
    probe_shots: Optional[int] = None,
    backend: Any = None,
    two_qubit_gate: str = "rzz",
    num_qubits: Optional[int] = None,
    angle_range=DEFAULT_ANGLE_RANGE,
    rx_angle: float = DEFAULT_RX_ANGLE,
) -> EmbeddedJob:
    """Put the probe circuits in front of the user's PUBs.

    Args:
        pubs: the user's Sampler PUBs: transpiled circuits, tuples
            ``(circuit, parameter values, shots)``, or PUB objects.  One
            circuit alone is accepted too.  They are passed through untouched.
        plan: the couplers to probe: a plan dictionary or the path of a JSON
            file holding one (the couplers of all its parts), a :class:`Part` or a list of them, or a list of pairs.
            When omitted, the couplers the user's circuits apply two-qubit
            gates on.
        n_circuits, seed, two_qubit_gate, angle_range, rx_angle, backend: as
            in :func:`veneta_qpu_preflight.build_probe_circuits`.
        probe_shots: ``None`` (default): the probe PUBs are bare circuits and
            run at the job's number of shots; the default verdict lines
            assume 500 or more.  A number is written into each probe PUB as
            ``(circuit, None, probe_shots)``; recent qiskit-ibm-runtime
            releases deprecate different shots across the PUBs of one job,
            so prefer the default.
        num_qubits: the width of the probe circuits; by default the backend's
            width, else the widest of the user's circuits.

    Returns:
        An :class:`EmbeddedJob`.  Submit ``job.pubs`` as one Sampler job, and
        keep ``job.to_dict()`` for :func:`read_embedded`.

    The probe circuits act on physical qubits and need no routing; do not run
    them through a pass manager.  Whatever options the Sampler applies to the
    job (twirling, dynamical decoupling) apply to the probe circuits as well.
    """
    if hasattr(pubs, "data") and hasattr(pubs, "find_bit"):
        pubs = [pubs]
    user = list(pubs)
    if not user:
        raise ValueError("no PUBs to embed the probe in")
    circuits = [_circuit_of(pub) for pub in user]
    couplers = _couplers_of(plan, circuits)
    if not couplers:
        raise ValueError("no couplers to probe: the plan is empty and the circuits apply no two-qubit gate")
    width = num_qubits
    if width is None and backend is None:
        width = max(int(c.num_qubits) for c in circuits)
    if probe_shots is not None and int(probe_shots) < 1:
        raise ValueError("probe_shots must be at least 1, or None")
    probe_circuits, description = build_probe_circuits(
        couplers,
        n_circuits=n_circuits,
        seed=seed,
        backend=backend,
        two_qubit_gate=two_qubit_gate,
        num_qubits=width,
        angle_range=angle_range,
        rx_angle=rx_angle,
    )
    probe_pubs: List[Any] = (
        list(probe_circuits) if probe_shots is None else [(qc, None, int(probe_shots)) for qc in probe_circuits]
    )
    n = len(probe_pubs)
    return EmbeddedJob(
        pubs=probe_pubs + user,
        probe_indices=list(range(n)),
        user_indices=list(range(n, n + len(user))),
        description=description,
        probe_shots=None if probe_shots is None else int(probe_shots),
    )


@dataclass
class EmbeddedResult:
    """The reading of a job with an embedded probe.

    Attributes:
        probe: the probe reading (:class:`ProbeResult`).
        user_results: the user's results, untouched, in the user's order.
        window: when the job executed, from the result's execution spans,
            where present.
        probe_window, user_window: the same, restricted to the probe PUBs
            and to the user's PUBs, where the spans say which PUBs they hold.
    """

    probe: ProbeResult
    user_results: List[Any]
    window: Optional[ExecutionWindow] = None
    probe_window: Optional[ExecutionWindow] = None
    user_window: Optional[ExecutionWindow] = None

    @property
    def verdict(self) -> str:
        """The probe's verdict: PASS, WARN (reading too old, or dated after the check) or FAIL."""
        return self.probe.verdict

    @property
    def passed(self) -> bool:
        return self.probe.passed

    @property
    def separation_hours(self) -> Optional[float]:
        """Hours between the end of the earlier part and the start of the later
        one (0 when they overlap); ``None`` when the spans do not tell."""
        p, u = self.probe_window, self.user_window
        if p is None or u is None or p.pubs is None or u.pubs is None:
            return None
        gap = max((u.start - p.stop).total_seconds(), (p.start - u.stop).total_seconds(), 0.0)
        return gap / 3600.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "what": "embedded live probe: the probe part of the job read, the user's results passed through",
            "verdict": self.verdict,
            "user_results": len(self.user_results),
            "window": None if self.window is None else self.window.to_dict(),
            "probe_window": None if self.probe_window is None else self.probe_window.to_dict(),
            "user_window": None if self.user_window is None else self.user_window.to_dict(),
            "separation_hours": self.separation_hours,
            "probe": self.probe.to_dict(),
        }

    def format_text(self) -> str:
        lines = ["embedded probe: %s | user results %d" % (self.verdict, len(self.user_results))]
        if self.window is not None:
            lines.append(
                "  executed %s to %s (%d span%s, from the %s)"
                % (self.window.start.isoformat(), self.window.stop.isoformat(), self.window.spans,
                   "" if self.window.spans == 1 else "s", self.window.source)
            )
        else:
            lines.append("  execution window: not in the result")
        if self.separation_hours is not None:
            lines.append("  probe and user circuits %.2f h apart" % self.separation_hours)
        lines.extend("  " + line for line in self.probe.format_text().splitlines())
        return "\n".join(lines)


def read_embedded(
    embedded: Any,
    result: Any,
    *,
    thresholds: Optional[ProbeThresholds] = None,
    max_cone_qubits: int = DEFAULT_MAX_CONE_QUBITS,
    measured_at: Any = None,
    now: Any = None,
) -> EmbeddedResult:
    """Split a job result into the probe part and the user's part, and read the probe.

    Args:
        embedded: the :class:`EmbeddedJob` from :func:`embed_probe`, or its
            ``to_dict()`` form.
        result: the job's result (``job.result()``), or any sequence with one
            entry per PUB in the submitted order.
        thresholds: the probe's verdict lines and maximum age
            (:class:`ProbeThresholds`; maximum age 12 h by default).
        max_cone_qubits: as in :func:`veneta_qpu_preflight.exact_correlators`.
        measured_at: when the probe ran.  By default the start of the probe
            PUBs' execution span from the result's metadata, where present;
            without either, the age of the reading is not checked.
        now: the moment the age is taken at; the current time when omitted.

    Returns:
        An :class:`EmbeddedResult`: the job's verdict (PASS, WARN or FAIL)
        and the user's results untouched.
    """
    job = embedded if isinstance(embedded, EmbeddedJob) else EmbeddedJob.from_dict(embedded)
    total = len(job.probe_indices) + len(job.user_indices)
    try:
        n = len(result)
    except TypeError as error:
        raise TypeError("the result must hold one entry per PUB") from error
    if n != total:
        raise ValueError("the result holds %d entries; the embedded job had %d PUBs" % (n, total))
    probe_items = [result[i] for i in job.probe_indices]
    user_results = [result[i] for i in job.user_indices]
    window = execution_window(result) if not isinstance(result, (list, tuple)) else None
    probe_window = user_window = None
    if window is not None:
        probe_window = execution_window(result, pubs=job.probe_indices)
        user_window = execution_window(result, pubs=job.user_indices)
    ran_at = measured_at
    if ran_at is None:
        ran_at = probe_window.start if probe_window is not None else (window.start if window is not None else None)
    reading = read_probe(
        job.description,
        probe_items,
        thresholds=thresholds,
        max_cone_qubits=max_cone_qubits,
        measured_at=ran_at,
        now=now,
    )
    return EmbeddedResult(reading, user_results, window, probe_window, user_window)
