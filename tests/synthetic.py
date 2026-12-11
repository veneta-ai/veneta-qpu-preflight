# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 VENETA Inc.
"""Synthetic calibration data for the tests.  Every number is invented."""
import copy

DEVICE = "fake_device"
LAST_UPDATE = "2030-01-01T00:00:00+00:00"
FRESH_NOW = "2030-01-01T06:00:00+00:00"   # 6 h after LAST_UPDATE
STALE_NOW = "2030-01-02T16:00:00+00:00"   # 40 h after LAST_UPDATE
LINE = [(0, 1), (1, 2), (2, 3), (3, 4)]


def _gate(name, qubits, error=None, length=None):
    parameters = []
    if error is not None:
        parameters.append({"name": "gate_error", "unit": "", "value": error, "date": LAST_UPDATE})
    if length is not None:
        parameters.append({"name": "gate_length", "unit": "ns", "value": length, "date": LAST_UPDATE})
    return {"gate": name, "qubits": list(qubits), "name": "%s%s" % (name, "_".join(str(q) for q in qubits)), "parameters": parameters}


def properties(fractional=True, n=5):
    """A properties dictionary of a five-qubit line with good values everywhere."""
    gates = []
    for q in range(n):
        gates.append(_gate("sx", [q], 2e-4, 32.0))
        gates.append(_gate("rz", [q], 0.0, 0.0))
        if fractional:
            gates.append(_gate("rx", [q], 3e-4, 32.0))
    for a, b in LINE:
        gates.append(_gate("cz", [a, b], 4e-3, 68.0))
        if fractional:
            gates.append(_gate("rzz", [a, b], 6e-3, 68.0))
    qubits = [
        [
            {"name": "T1", "unit": "us", "value": 180.0, "date": LAST_UPDATE},
            {"name": "T2", "unit": "us", "value": 120.0, "date": LAST_UPDATE},
            {"name": "readout_error", "unit": "", "value": 0.012, "date": LAST_UPDATE},
        ]
        for _ in range(n)
    ]
    return {"backend_name": DEVICE, "backend_version": "0.0.0", "last_update_date": LAST_UPDATE, "qubits": qubits, "gates": gates, "general": []}


def set_gate(props, name, qubits, error=None, length=None, remove=False):
    """Change (or remove) one gate entry of a properties dictionary, in a copy."""
    out = copy.deepcopy(props)
    kept = []
    for g in out["gates"]:
        if g["gate"] == name and sorted(g["qubits"]) == sorted(qubits):
            if remove:
                continue
            for p in g["parameters"]:
                if p["name"] == "gate_error" and error is not None:
                    p["value"] = error
                if p["name"] == "gate_length" and length is not None:
                    p["value"] = length
        kept.append(g)
    out["gates"] = kept
    return out


def set_qubit(props, qubit, name, value=None, remove=False):
    """Change (or remove) one qubit entry of a properties dictionary, in a copy."""
    out = copy.deepcopy(props)
    entries = [e for e in out["qubits"][qubit] if not (remove and e["name"] == name)]
    for e in entries:
        if e["name"] == name and value is not None:
            e["value"] = value
    out["qubits"][qubit] = entries
    return out


def plan(control=None):
    """One part that uses the whole line and measures every qubit."""
    part = {"couplers": [list(c) for c in LINE], "measured_qubits": [0, 1, 2, 3, 4]}
    if control:
        part["control_couplers"] = control
    return {"parts": {"main": part}}


def set_date(props, name, qubits, date, parameter="gate_error"):
    """Give one gate parameter its own date (``None`` removes the date), in a copy."""
    out = copy.deepcopy(props)
    for g in out["gates"]:
        if g["gate"] == name and sorted(g["qubits"]) == sorted(qubits):
            for p in g["parameters"]:
                if p["name"] == parameter:
                    if date is None:
                        p.pop("date", None)
                    else:
                        p["date"] = date
    return out
