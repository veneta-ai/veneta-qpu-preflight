# Changelog

## 0.1.0 (2026-12-07)

Initial version.

- `check_properties`: check a plan description against a properties
  dictionary or JSON file; console script `veneta-qpu-preflight`.
- `check_circuits`: check transpiled circuits against the calibration of a
  backend object (`.properties()` or `.target`); the qubits and couplers are
  read from the circuits.
- Checks: two-qubit gate error per coupler (`cz`, and `rzz` where reported),
  read-out error, single-qubit gate error (`sx`, and `rx` where reported),
  T1 and T2, `cz` gate length against the median, age of the calibration.
- A missing entry is a FAIL. A declared control coupler with a written reason
  is reported as CONTROL.
- All thresholds and gate names are parameters.
- Live probe (`veneta_qpu_preflight.probe`): `build_probe_circuits` (depth-one
  circuits on physical qubits, `rzz` or `cz` form), `exact_correlators`
  (exact on the light cone of each coupler, refused above a size limit) and
  `read_probe` (slope per coupler with standard error, fault / not judged,
  pooled slope, PASS or FAIL). All lines are parameters.
