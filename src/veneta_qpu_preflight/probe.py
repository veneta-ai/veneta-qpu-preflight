# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 VENETA Inc.
"""Live probe: do the couplers respond as a depth-one circuit predicts?

The calibration check reads what a device reports.  The probe is the other
half: a small set of circuits the user runs with their own Sampler, and a
reader for the samples.

* :func:`build_probe_circuits` builds depth-one circuits on the physical
  qubits of the couplers a job will use: every qubit is put in the |+> state,
  one RZZ(angle) is applied per coupler, one RX layer follows, and every
  qubit is measured.  The angles are pseudo-random per circuit and coupler.
* :func:`exact_correlators` computes the noiseless <Z_a Z_b> of every coupler
  in every circuit.  After one layer this value depends only on the couplers
  that touch a or b, so it is computed exactly on those qubits (the light
  cone), on the user's machine.
* :func:`read_probe` fits, per coupler, the measured correlators against the
  exact ones over the circuits (a line through the origin).  A slope of 1 is
  the noiseless response and a slope of 0 is no response.

Limits.  The circuits have depth one, so the probe does not see errors that
build up in deeper circuits.  It describes the device at the moment the
circuits ran.  A pass says that no judged coupler is a fault at the given
number of shots, not that every coupler works.  The exact computation grows
with the number of qubits around a coupler and is refused above a stated
limit instead of being approximated.  This module builds circuits and reads
samples; it submits nothing.

All verdict lines are our defaults; change them as needed.
"""
from __future__ import annotations

import datetime as _dt
import math
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple, cast

import numpy as np

from .calibration import Coupler, coupler_key, describe_hours, parse_time

PASS, WARN, FAIL = "PASS", "WARN", "FAIL"
OK, FAULT, NOT_JUDGED = "ok", "fault", "not judged"

#: RZZ angles are drawn uniformly from this interval (radians).  It lies
#: inside (0, pi/2], and it keeps both the sine of a coupler's own angle and
#: the cosines of its neighbours' angles away from zero, so the exact
#: correlators stay well away from zero on lattices of degree up to four.
DEFAULT_ANGLE_RANGE = (math.pi / 8, 3 * math.pi / 8)

#: Magnitude of the RX rotation of the last layer.  Its sign alternates from
#: one circuit to the next, which flips the sign of the exact correlators, so
#: that they are spread over negative and positive values.
DEFAULT_RX_ANGLE = math.pi / 4

DEFAULT_N_CIRCUITS = 20

#: The number of shots per circuit we use with the default thresholds.
DEFAULT_SHOTS = 500

#: Largest light cone (in qubits) computed by default, and the largest the
#: parameter ``max_cone_qubits`` may be raised to.  A coupler on a heavy-hex
#: lattice has a cone of at most 5 qubits, on a square lattice at most 8.
DEFAULT_MAX_CONE_QUBITS = 12
HARD_MAX_CONE_QUBITS = 20

TWO_QUBIT_GATES = ("rzz", "cz")

#: Hours after which a probe reading no longer gives PASS.  Processors are
#: recalibrated regularly; a reading older than this describes a device that
#: may have changed since.
DEFAULT_PROBE_MAX_AGE_HOURS = 12.0


@dataclass(frozen=True)
class ProbeThresholds:
    """Verdict lines of :func:`read_probe`.  Our defaults; change as needed.

    Attributes:
        fault_slope: a coupler is a fault when its slope plus
            ``fault_sigmas`` standard errors is below this (default 0.6).
        fault_sigmas: the number of standard errors in that rule (default 3).
        not_judged_standard_error: a coupler that is not a fault and whose
            standard error is above this is "not judged" (default 0.1).
        pooled_slope_pass: the probe passes only when the slope pooled over
            all couplers is at least this (default 0.75).
        max_age_hours: a reading older than this cannot give PASS; it is a
            WARN with the reason "probe older than ..." (default 12).  The
            age is checked when the reading carries the time the probe ran.
            ``None`` switches the age check off.
        future_date_tolerance_minutes: a reading whose ``measured_at`` lies
            more than this many minutes after the moment of the check cannot
            give PASS; it is a WARN that asks to check the clock or the time
            given (default 5).  ``None`` switches this check off.
    """

    fault_slope: float = 0.6
    fault_sigmas: float = 3.0
    not_judged_standard_error: float = 0.1
    pooled_slope_pass: float = 0.75
    max_age_hours: Optional[float] = DEFAULT_PROBE_MAX_AGE_HOURS
    future_date_tolerance_minutes: Optional[float] = 5.0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ProbeDescription:
    """What the reader needs to know about a set of probe circuits.

    Attributes:
        couplers: the physical couplers, each as an ordered pair.
        qubits: the physical qubits of those couplers in ascending order;
            classical bit ``j`` of every circuit holds ``qubits[j]``.
        angles: ``angles[c][e]`` is the RZZ angle of coupler ``e`` in
            circuit ``c`` (radians).
        rx_angles: the RX angle of the last layer of each circuit.
        seed: the seed the angles were drawn with.
        two_qubit_gate: ``"rzz"`` or ``"cz"``.
        num_qubits: the width of the circuits.
    """

    couplers: List[Coupler]
    qubits: List[int]
    angles: List[List[float]]
    rx_angles: List[float]
    seed: int
    two_qubit_gate: str = "rzz"
    num_qubits: int = 0

    @property
    def n_circuits(self) -> int:
        return len(self.angles)

    def to_dict(self) -> Dict[str, Any]:
        """A JSON-serialisable form, to keep next to the samples."""
        return {
            "what": "description of a set of live-probe circuits",
            "couplers": [list(c) for c in self.couplers],
            "qubits": list(self.qubits),
            "angles": [list(row) for row in self.angles],
            "rx_angles": list(self.rx_angles),
            "seed": self.seed,
            "two_qubit_gate": self.two_qubit_gate,
            "num_qubits": self.num_qubits,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ProbeDescription":
        description = cls(
            couplers=[coupler_key(*c) for c in data["couplers"]],
            qubits=[int(q) for q in data["qubits"]],
            angles=[[float(x) for x in row] for row in data["angles"]],
            rx_angles=[float(x) for x in data["rx_angles"]],
            seed=int(data["seed"]),
            two_qubit_gate=str(data.get("two_qubit_gate", "rzz")),
            num_qubits=int(data.get("num_qubits", 0)),
        )
        description.validate()
        return description

    def validate(self) -> None:
        if not self.couplers:
            raise ValueError("a probe needs at least one coupler")
        if len(set(self.couplers)) != len(self.couplers):
            raise ValueError("a coupler is listed twice")
        if self.qubits != sorted({q for c in self.couplers for q in c}):
            raise ValueError("'qubits' must be the qubits of the couplers in ascending order")
        if len(self.rx_angles) != len(self.angles) or not self.angles:
            raise ValueError("one RX angle and one row of RZZ angles per circuit are needed")
        if any(len(row) != len(self.couplers) for row in self.angles):
            raise ValueError("every circuit needs one RZZ angle per coupler")


# ---------------------------------------------------------------- couplers


def couplers_from_circuit(circuit: Any) -> List[Coupler]:
    """The couplers a transpiled circuit applies two-qubit gates on."""
    from .circuits import part_from_circuit

    return sorted(part_from_circuit(circuit).couplers)


def _backend_edges(backend: Any) -> Optional[set]:
    coupling = getattr(backend, "coupling_map", None)
    if coupling is None and getattr(backend, "target", None) is not None:
        coupling = backend.target.build_coupling_map()
    if coupling is None:
        return None
    edges = coupling.get_edges() if hasattr(coupling, "get_edges") else coupling
    return {coupler_key(a, b) for a, b in edges}


def couplers_from_backend(backend: Any, qubits: Iterable[int]) -> List[Coupler]:
    """The couplers of a backend's coupling map with both ends in ``qubits``."""
    edges = _backend_edges(backend)
    if edges is None:
        raise TypeError("the backend has no coupling map")
    wanted = {int(q) for q in qubits}
    return sorted(c for c in edges if c[0] in wanted and c[1] in wanted)


def _backend_width(backend: Any) -> Optional[int]:
    width = getattr(backend, "num_qubits", None)
    if width is None and getattr(backend, "target", None) is not None:
        width = backend.target.num_qubits
    return None if width is None else int(width)


def _rounds(couplers: Sequence[Coupler]) -> List[int]:
    """Coupler indices ordered by a greedy edge colouring.

    The RZZ gates of the layer commute, so the order does not change what the
    circuit does; this order groups them into a few rounds of disjoint gates.
    """
    used: Dict[int, set] = {}
    colour = []
    for a, b in couplers:
        c = 0
        while c in used.setdefault(a, set()) or c in used.setdefault(b, set()):
            c += 1
        used[a].add(c)
        used[b].add(c)
        colour.append(c)
    return sorted(range(len(couplers)), key=lambda i: (colour[i], i))


# ---------------------------------------------------------------- circuits


def _h(qc: Any, q: int) -> None:
    qc.rz(math.pi / 2, q)
    qc.sx(q)
    qc.rz(math.pi / 2, q)


def _rx(qc: Any, angle: float, q: int) -> None:
    qc.rz(math.pi / 2, q)
    qc.sx(q)
    qc.rz(angle + math.pi, q)
    qc.sx(q)
    qc.rz(math.pi / 2, q)


def _probe_circuit(description: ProbeDescription, index: int) -> Any:
    from qiskit import ClassicalRegister, QuantumCircuit, QuantumRegister

    qubits = description.qubits
    qc = QuantumCircuit(
        QuantumRegister(description.num_qubits, "q"),
        ClassicalRegister(len(qubits), "probe"),
        name="probe-%02d" % index,
    )
    for q in qubits:  # |+> on every qubit
        _h(qc, q)
    for e in _rounds(description.couplers):
        a, b = description.couplers[e]
        angle = description.angles[index][e]
        if description.two_qubit_gate == "rzz":
            qc.rzz(angle, a, b)
        else:  # RZZ(angle) = H_b CZ RX_b(angle) CZ H_b
            _h(qc, b)
            qc.cz(a, b)
            _rx(qc, angle, b)
            qc.cz(a, b)
            _h(qc, b)
    for q in qubits:
        _rx(qc, description.rx_angles[index], q)
    for j, q in enumerate(qubits):
        qc.measure(q, j)
    return qc


def build_probe_circuits(
    couplers: Any = None,
    n_circuits: int = DEFAULT_N_CIRCUITS,
    seed: int = 0,
    *,
    backend: Any = None,
    qubits: Optional[Iterable[int]] = None,
    two_qubit_gate: str = "rzz",
    num_qubits: Optional[int] = None,
    angle_range: Tuple[float, float] = DEFAULT_ANGLE_RANGE,
    rx_angle: float = DEFAULT_RX_ANGLE,
) -> Tuple[List[Any], ProbeDescription]:
    """Build the probe circuits for a set of physical couplers.

    Args:
        couplers: pairs of physical qubits, or a transpiled circuit (its
            two-qubit couplers are taken).  May be omitted when ``backend``
            and ``qubits`` are given.
        n_circuits: the number of circuits (default 20).
        seed: seed of the angles (``numpy.random.default_rng(seed)``).
        backend: optional.  With ``qubits`` and no ``couplers``, the couplers
            are those of the backend's coupling map inside ``qubits``.  When
            given, the circuits get the backend's width and every coupler
            must be in its coupling map.
        qubits: see ``backend``.
        two_qubit_gate: ``"rzz"`` applies one RZZ per coupler; ``"cz"``
            applies the same rotation as two CZ gates with single-qubit
            gates between them.
        num_qubits: the width of the circuits when no backend is given;
            the largest qubit index plus one by default.
        angle_range: RZZ angles are drawn independently and uniformly from
            this interval, one per circuit and coupler.  The default,
            (pi/8, 3 pi/8), is our choice.
        rx_angle: the last layer is RX(+rx_angle) on every qubit in circuits
            with an even index and RX(-rx_angle) in the others (default
            pi/4).

    Returns:
        ``(circuits, description)``.  The circuits act on physical qubits
        (circuit qubit ``i`` is physical qubit ``i``) and contain only
        ``sx``, ``rz``, ``measure`` and the chosen two-qubit gate, so they
        need no routing.  The ``rzz`` form needs a backend that offers
        fractional gates.  Classical bit ``j`` holds the ``j``-th probe
        qubit in ascending order.  Keep the description: the reader needs it.

    With the defaults the probe is 20 circuits; at 500 shots each that is
    10,000 shots, run and paid for by the user.
    """
    if two_qubit_gate not in TWO_QUBIT_GATES:
        raise ValueError("two_qubit_gate must be 'rzz' or 'cz'")
    if int(n_circuits) < 1:
        raise ValueError("n_circuits must be at least 1")
    width = num_qubits
    if couplers is None:
        if backend is None or qubits is None:
            raise ValueError("give couplers, or a backend together with qubits")
        pairs = couplers_from_backend(backend, qubits)
    elif hasattr(couplers, "data") and hasattr(couplers, "find_bit"):
        pairs = couplers_from_circuit(couplers)
        width = width if width is not None else int(couplers.num_qubits)
    else:
        pairs = [coupler_key(*pair) for pair in couplers]
    if len(set(pairs)) != len(pairs):
        raise ValueError("a coupler is listed twice")
    if not pairs:
        raise ValueError("no couplers to probe")
    if backend is not None:
        edges = _backend_edges(backend)
        missing = [] if edges is None else [c for c in pairs if c not in edges]
        if missing:
            raise ValueError("not in the backend's coupling map: %s" % ", ".join(str(c) for c in missing))
        width = _backend_width(backend) or width
    probe_qubits = sorted({q for c in pairs for q in c})
    if width is None:
        width = probe_qubits[-1] + 1
    if probe_qubits[0] < 0 or probe_qubits[-1] >= width:
        raise ValueError("a qubit index is outside the circuit width %d" % width)
    low, high = float(angle_range[0]), float(angle_range[1])
    if not (math.isfinite(low) and math.isfinite(high) and low <= high):
        raise ValueError("angle_range must be a pair (low, high) with low <= high")
    rng = np.random.default_rng(int(seed))
    angles = rng.uniform(low, high, size=(int(n_circuits), len(pairs)))
    description = ProbeDescription(
        couplers=pairs,
        qubits=probe_qubits,
        angles=[[float(x) for x in row] for row in angles],
        rx_angles=[float(rx_angle) if c % 2 == 0 else -float(rx_angle) for c in range(int(n_circuits))],
        seed=int(seed),
        two_qubit_gate=two_qubit_gate,
        num_qubits=int(width),
    )
    description.validate()
    return [_probe_circuit(description, c) for c in range(description.n_circuits)], description


# ------------------------------------------------------- exact correlators


def light_cone(description: ProbeDescription, coupler: Coupler) -> List[int]:
    """The qubits within one coupler of either end of ``coupler``."""
    a, b = coupler
    return sorted({q for c in description.couplers if a in c or b in c for q in c})


def exact_correlators(description: ProbeDescription, max_cone_qubits: int = DEFAULT_MAX_CONE_QUBITS) -> np.ndarray:
    """The noiseless <Z_a Z_b> of every coupler in every circuit.

    Returns an array of shape ``(n_circuits, n_couplers)``.

    The value of a coupler is computed exactly, as a state vector, on its
    light cone: the qubits of all probe couplers that touch a or b.  The
    couplers further away do not change it after one layer.  The cost grows
    as two to the power of the cone size, so a cone of more than
    ``max_cone_qubits`` qubits (default 12; the parameter may be raised to
    20 at most) is refused with a ``ValueError`` instead of being
    approximated.

    Conventions: RZZ(t) = exp(-i t/2 Z Z), RX(t) = exp(-i t/2 X).
    """
    description.validate()
    if max_cone_qubits > HARD_MAX_CONE_QUBITS:
        raise ValueError("max_cone_qubits cannot be raised above %d" % HARD_MAX_CONE_QUBITS)
    couplers = description.couplers
    theta = np.asarray(description.angles, dtype=float)
    half_rx = 0.5 * np.asarray(description.rx_angles, dtype=float)
    cos, sin = np.cos(half_rx)[:, None, None, None], np.sin(half_rx)[:, None, None, None]
    n_circuits = theta.shape[0]
    touching: Dict[int, List[int]] = {}
    for e, (a, b) in enumerate(couplers):
        touching.setdefault(a, []).append(e)
        touching.setdefault(b, []).append(e)
    out = np.zeros((n_circuits, len(couplers)))
    for e, (a, b) in enumerate(couplers):
        near = sorted(set(touching[a]) | set(touching[b]))
        cone = sorted({q for j in near for q in couplers[j]})
        k = len(cone)
        if k > max_cone_qubits:
            raise ValueError(
                "the light cone of coupler (%d, %d) holds %d qubits, above the limit of %d; "
                "the exact value is not computed and is not approximated" % (a, b, k, max_cone_qubits)
            )
        position = {q: t for t, q in enumerate(cone)}
        index = np.arange(1 << k)
        z = 1.0 - 2.0 * ((index[:, None] >> np.arange(k)) & 1)
        phase = np.zeros((n_circuits, 1 << k))
        for j in near:
            u, v = couplers[j]
            phase -= 0.5 * theta[:, j][:, None] * (z[:, position[u]] * z[:, position[v]])[None, :]
        psi = np.exp(1j * phase) / math.sqrt(1 << k)
        for q in (a, b):
            p = position[q]
            t = psi.reshape(n_circuits, 1 << (k - p - 1), 2, 1 << p)
            zero, one = t[:, :, 0:1, :], t[:, :, 1:2, :]
            psi = np.concatenate([cos * zero - 1j * sin * one, -1j * sin * zero + cos * one], axis=2).reshape(n_circuits, -1)
        out[:, e] = (np.abs(psi) ** 2 * (z[:, position[a]] * z[:, position[b]])[None, :]).sum(axis=1)
    return out


# ------------------------------------------------------------- the reader


def _outcomes(item: Any, k: int) -> Tuple[np.ndarray, np.ndarray]:
    """One circuit's samples as (bits, weights); column ``j`` is classical bit ``j``."""
    if not isinstance(item, (Mapping, np.ndarray, list, tuple)) and hasattr(item, "data") and not hasattr(item, "array"):
        data = item.data  # a Sampler (V2) result of one circuit
        register = getattr(data, "probe", None)
        if register is None and hasattr(item, "join_data"):
            register = item.join_data()
        if register is None:
            raise ValueError("the result has no classical register named 'probe'")
        item = register
    if hasattr(item, "array") and hasattr(item, "num_bits"):  # a BitArray
        if int(item.num_bits) != k:
            raise ValueError("the samples hold %d bits, the probe measures %d qubits" % (item.num_bits, k))
        packed = np.asarray(item.array, dtype=np.uint8)
        packed = packed.reshape(-1, packed.shape[-1])
        bits = np.unpackbits(packed, axis=1, bitorder="big")[:, ::-1][:, :k]
        return bits, np.ones(bits.shape[0])
    if isinstance(item, Mapping):  # counts
        values, weights = [], []
        for key, count in item.items():
            if isinstance(key, (int, np.integer)):
                value = int(key)
            else:
                text = str(key).replace(" ", "").replace("_", "")
                if text.lower().startswith("0x"):
                    value = int(text, 16)
                else:
                    if len(text) != k or set(text) - {"0", "1"}:
                        raise ValueError("counts key %r is not a string of %d bits" % (key, k))
                    value = int(text, 2)
            if value < 0 or value >> k:
                raise ValueError("counts key %r does not fit %d bits" % (key, k))
            values.append(value)
            weights.append(float(count))
        if not values:
            raise ValueError("a circuit has no samples")
        cols = [[(v >> j) & 1 for j in range(k)] for v in values]
        return np.asarray(cols, dtype=np.uint8), np.asarray(weights)
    bits = np.asarray(item)
    if bits.ndim != 2 or bits.shape[1] != k or not np.isin(bits, (0, 1)).all():
        raise ValueError("samples must be counts, a BitArray, or an array of 0/1 with one column per probe qubit")
    return bits.astype(np.uint8), np.ones(bits.shape[0])


def measured_correlators(description: ProbeDescription, results: Any) -> Tuple[np.ndarray, np.ndarray]:
    """The measured <Z_a Z_b> per circuit and coupler, and the shots per circuit.

    ``results`` holds one entry per circuit, in the order of the circuits:
    a Sampler (V2) result or its per-circuit results, ``BitArray`` objects,
    counts dictionaries, or arrays of 0/1 with shape ``(shots, qubits)``.

    Bit order: classical bit ``j`` is the ``j``-th probe qubit in ascending
    physical order.  In a counts key written as a bit string the rightmost
    character is classical bit 0 (the Qiskit convention); an integer or
    ``0x`` key has classical bit ``j`` as its bit ``j``; in an array, column
    ``j`` is classical bit ``j``.
    """
    description.validate()
    k = len(description.qubits)
    if isinstance(results, Mapping) or hasattr(results, "array"):
        results = [results]
    items = list(results)
    if len(items) != description.n_circuits:
        raise ValueError("%d results for %d circuits" % (len(items), description.n_circuits))
    column = {q: j for j, q in enumerate(description.qubits)}
    ia = np.asarray([column[a] for a, _ in description.couplers])
    ib = np.asarray([column[b] for _, b in description.couplers])
    measured = np.zeros((len(items), len(description.couplers)))
    shots = np.zeros(len(items))
    for c, item in enumerate(items):
        bits, weights = _outcomes(item, k)
        total = float(weights.sum())
        if total <= 0:
            raise ValueError("circuit %d has no samples" % c)
        z = 1.0 - 2.0 * bits
        measured[c] = (weights[:, None] * z[:, ia] * z[:, ib]).sum(axis=0) / total
        shots[c] = total
    return measured, shots


@dataclass
class ProbeRow:
    """One coupler of a probe reading."""

    coupler: Coupler
    slope: Optional[float]
    standard_error: Optional[float]
    status: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "coupler": list(self.coupler),
            "slope": self.slope,
            "standard_error": self.standard_error,
            "status": self.status,
        }


@dataclass
class ProbeResult:
    """The reading of a probe: one row per coupler, a pooled slope, a verdict."""

    rows: List[ProbeRow]
    pooled_slope: float
    pooled_standard_error: float
    n_circuits: int
    shots_min: int
    shots_max: int
    thresholds: ProbeThresholds = field(default_factory=ProbeThresholds)
    measured_at: Optional[_dt.datetime] = None
    checked_at: Optional[_dt.datetime] = None

    def of_status(self, status: str) -> List[ProbeRow]:
        return [r for r in self.rows if r.status == status]

    @property
    def faults(self) -> List[ProbeRow]:
        return self.of_status(FAULT)

    @property
    def not_judged(self) -> List[ProbeRow]:
        return self.of_status(NOT_JUDGED)

    @property
    def age_hours(self) -> Optional[float]:
        """Hours between the probe run and the check; ``None`` when not known."""
        if self.measured_at is None or self.checked_at is None:
            return None
        return (self.checked_at - self.measured_at).total_seconds() / 3600.0

    @property
    def expired(self) -> bool:
        """True when the reading is older than ``thresholds.max_age_hours``."""
        age, limit = self.age_hours, self.thresholds.max_age_hours
        return age is not None and limit is not None and age > limit

    @property
    def future_dated(self) -> bool:
        """True when ``measured_at`` lies after the check by more than the tolerance."""
        age, tolerance = self.age_hours, self.thresholds.future_date_tolerance_minutes
        return age is not None and tolerance is not None and -age * 60.0 > max(0.0, float(tolerance))

    @property
    def response_passed(self) -> bool:
        """No coupler is a fault and the pooled slope reaches its line."""
        return not self.faults and self.pooled_slope >= self.thresholds.pooled_slope_pass

    @property
    def verdict(self) -> str:
        """FAIL when a coupler is a fault or the pooled slope is below its
        line; otherwise WARN when the reading is older than its maximum age
        or dated after the check by more than the tolerance; otherwise PASS."""
        if not self.response_passed:
            return FAIL
        return WARN if self.expired or self.future_dated else PASS

    @property
    def reasons(self) -> List[str]:
        """Why the verdict is not PASS (empty for a PASS)."""
        out = []
        if self.faults:
            out.append("%d coupler(s) are a fault" % len(self.faults))
        if self.pooled_slope < self.thresholds.pooled_slope_pass:
            out.append("pooled slope %.3f is below its pass line %g" % (self.pooled_slope, self.thresholds.pooled_slope_pass))
        if self.expired:
            out.append("probe older than %g h (%.1f h)" % (cast(float, self.thresholds.max_age_hours), cast(float, self.age_hours)))
        if self.future_dated:
            out.append(self._future_reason())
        return out

    def _future_reason(self) -> str:
        return "probe dated %s, %s after the time of the check (%s); check the clock or the time given" % (
            cast(_dt.datetime, self.measured_at).isoformat(), describe_hours(-cast(float, self.age_hours)),
            cast(_dt.datetime, self.checked_at).isoformat())

    @property
    def passed(self) -> bool:
        """True only for PASS; an expired reading is not a pass."""
        return self.verdict == PASS

    def at(self, now: Any = None) -> "ProbeResult":
        """The same reading, with its age taken at ``now`` (default: the current time)."""
        checked = _dt.datetime.now(_dt.timezone.utc) if now is None else parse_time(now)
        if checked is None:
            raise ValueError("'now' is not a datetime or an ISO 8601 string: %r" % (now,))
        return replace(self, checked_at=checked)

    def to_dict(self) -> Dict[str, Any]:
        """A JSON-serialisable form of the reading."""
        return {
            "what": "live probe: per coupler, the slope of measured against exact <ZZ> over depth-one circuits",
            "verdict": self.verdict,
            "pooled_slope": self.pooled_slope,
            "pooled_standard_error": self.pooled_standard_error,
            "n_circuits": self.n_circuits,
            "shots_per_circuit": [self.shots_min, self.shots_max],
            "couplers_probed": len(self.rows),
            "faults": [r.to_dict() for r in self.faults],
            "not_judged": [r.to_dict() for r in self.not_judged],
            "thresholds": self.thresholds.to_dict(),
            "measured_at": None if self.measured_at is None else self.measured_at.isoformat(),
            "checked_at": None if self.checked_at is None else self.checked_at.isoformat(),
            "age_hours": self.age_hours,
            "reasons": self.reasons,
            "couplers": [r.to_dict() for r in self.rows],
        }

    def format_text(self) -> str:
        """The reading as plain text."""
        shots = "%d" % self.shots_min if self.shots_min == self.shots_max else "%d to %d" % (self.shots_min, self.shots_max)
        lines = [
            "live probe: %s | pooled slope %.3f +/- %.3f (pass line %g) | couplers %d | faults %d | not judged %d | "
            "%d circuits x %s shots"
            % (
                self.verdict,
                self.pooled_slope,
                self.pooled_standard_error,
                self.thresholds.pooled_slope_pass,
                len(self.rows),
                len(self.faults),
                len(self.not_judged),
                self.n_circuits,
                shots,
            )
        ]
        if self.measured_at is not None:
            age = "not checked" if self.age_hours is None else "%.1f h" % self.age_hours
            limit = "off" if self.thresholds.max_age_hours is None else "%g h" % self.thresholds.max_age_hours
            lines.append("      ran at %s | age %s (limit %s)" % (self.measured_at.isoformat(), age, limit))
        if self.expired:
            lines.append("      WARN: probe older than %g h" % cast(float, self.thresholds.max_age_hours))
        if self.future_dated:
            lines.append("      WARN: " + self._future_reason())
        for label, rows in (("FAULT", self.faults), ("NOT JUDGED", self.not_judged)):
            for r in rows:
                if r.slope is None:
                    lines.append("      %s: coupler (%d, %d): no exact signal to fit" % (label, r.coupler[0], r.coupler[1]))
                else:
                    lines.append(
                        "      %s: coupler (%d, %d): slope %.3f +/- %.3f"
                        % (label, r.coupler[0], r.coupler[1], r.slope, cast(float, r.standard_error))
                    )
        return "\n".join(lines)


def read_probe(
    description: ProbeDescription,
    results: Any,
    *,
    thresholds: Optional[ProbeThresholds] = None,
    max_cone_qubits: int = DEFAULT_MAX_CONE_QUBITS,
    measured_at: Any = None,
    now: Any = None,
    couplers: Optional[Iterable[Any]] = None,
) -> ProbeResult:
    """Read the samples of a probe.

    Args:
        description: what :func:`build_probe_circuits` returned.
        results: one entry per circuit, in order; see
            :func:`measured_correlators` for the accepted forms and the bit
            order.
        thresholds: the verdict lines (:class:`ProbeThresholds`).  Our
            defaults, to be changed as needed: fault line 0.6 at 3 standard
            errors, "not judged" above a standard error of 0.1, pooled pass
            line 0.75.
        max_cone_qubits: as in :func:`exact_correlators`.
        measured_at: optional; when the probe circuits ran (datetime or ISO
            8601 string; naive values are UTC), for example the start of the
            job's execution span.  With it, a reading older than
            ``thresholds.max_age_hours`` (default 12 h) is a WARN, never a
            PASS.  A ``measured_at`` after ``now`` by more than
            ``thresholds.future_date_tolerance_minutes`` (default 5) is a
            WARN as well.  Without it the age is not checked.
        now: the moment the age is taken at; the current time when omitted.
        couplers: optional; a subset of the probed couplers.  The rows and
            the pooled slope are then those of this subset only, for example
            the couplers of one part of a plan.  The exact correlators are
            still computed on the full probe, so the neighbours of a coupler
            outside the subset count as they should.

    Per coupler, with m the measured and x the exact correlator of each
    circuit and S its number of shots::

        slope = sum(m x) / sum(x x)
        standard error = sqrt(sum(x x (1 - m m) / S)) / sum(x x)

    A coupler is a "fault" when slope + 3 standard errors is below the fault
    line, whatever its standard error; otherwise "not judged" when its
    standard error is above the limit; otherwise "ok".  The pooled slope is
    the same fit over all couplers together; its standard error treats the
    correlators as independent.  The verdict is PASS when no coupler is a
    fault and the pooled slope is at or above its pass line, and the reading
    is not older than its maximum age (an older one is a WARN).  Couplers
    that are not judged do not fail the probe and are listed.

    Returns:
        A :class:`ProbeResult`.
    """
    th = thresholds or ProbeThresholds()
    ran_at = parse_time(measured_at)
    if measured_at is not None and ran_at is None:
        raise ValueError("'measured_at' is not a datetime or an ISO 8601 string: %r" % (measured_at,))
    checked_at = None
    if ran_at is not None:
        checked_at = _dt.datetime.now(_dt.timezone.utc) if now is None else parse_time(now)
        if checked_at is None:
            raise ValueError("'now' is not a datetime or an ISO 8601 string: %r" % (now,))
    exact = exact_correlators(description, max_cone_qubits=max_cone_qubits)
    measured, shots = measured_correlators(description, results)
    selected = list(description.couplers)
    if couplers is not None:
        position = {c: e for e, c in enumerate(description.couplers)}
        wanted = [coupler_key(*pair) for pair in couplers]
        missing = [c for c in wanted if c not in position]
        if missing:
            raise ValueError("not among the probed couplers: %s" % ", ".join(str(c) for c in missing))
        if not wanted:
            raise ValueError("'couplers' is empty")
        columns = sorted({position[c] for c in wanted})
        exact, measured = exact[:, columns], measured[:, columns]
        selected = [description.couplers[e] for e in columns]
    variance = exact**2 * (1.0 - measured**2) / shots[:, None]
    weight = (exact**2).sum(axis=0)
    rows: List[ProbeRow] = []
    for e, coupler in enumerate(selected):
        if weight[e] < 1e-12:
            rows.append(ProbeRow(coupler, None, None, NOT_JUDGED))
            continue
        slope = float((measured[:, e] * exact[:, e]).sum() / weight[e])
        error = float(math.sqrt(variance[:, e].sum()) / weight[e])
        if slope + th.fault_sigmas * error < th.fault_slope:
            status = FAULT
        elif error > th.not_judged_standard_error:
            status = NOT_JUDGED
        else:
            status = OK
        rows.append(ProbeRow(coupler, slope, error, status))
    total = float(weight.sum())
    if total < 1e-12:
        raise ValueError("the exact correlators are all zero; nothing can be fitted")
    return ProbeResult(
        rows=rows,
        pooled_slope=float((measured * exact).sum() / total),
        pooled_standard_error=float(math.sqrt(variance.sum()) / total),
        n_circuits=description.n_circuits,
        shots_min=int(round(shots.min())),
        shots_max=int(round(shots.max())),
        thresholds=th,
        measured_at=ran_at,
        checked_at=checked_at,
    )
