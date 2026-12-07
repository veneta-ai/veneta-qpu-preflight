<a href="https://veneta.ai"><img src="docs/veneta-logo-url-black.png#gh-light-mode-only" alt="VENETA · https://veneta.ai" height="54" align="right"></a>
<a href="https://veneta.ai"><img src="docs/veneta-logo-url-white.png#gh-dark-mode-only" alt="VENETA · https://veneta.ai" height="54" align="right"></a>

# veneta-qpu-preflight

A check to run before sending circuits to an IBM quantum processor. Given the
calibration the processor reports and the qubits and couplers a job will use,
it says PASS, WARN or FAIL for each part of the job and for the whole plan,
and gives the reason for every finding.

The check reads reported values only. A second, optional part is a live probe:
a small set of depth-one circuits that you run with your own Sampler, and a
reader for the samples (see "Live probe"). The package itself submits nothing.

## Three things that are easy to miss

1. **Fractional RZZ errors are checked where the device reports them.** On a
   backend opened with fractional gates, every coupler carries an `rzz` entry
   next to its `cz` entry, and the two can differ. Both are checked on every
   coupler used. A coupler without an `rzz` entry, on a device that reports
   `rzz` elsewhere, is a FAIL.
2. **The age of the calibration is checked.** A calibration older than the
   limit (36 h by default) is reported, and a calibration without a date is
   reported as not checked.
3. **There is one verdict for the whole execution plan, and a written
   exception for control couplers.** A plan can have several parts (for
   example several circuits); the plan's verdict is the worst of them. A
   coupler that is kept on purpose, for example as a reference, can be
   declared with a written reason; its findings are then listed as CONTROL
   instead of FAIL, with the reason next to them.

## Install from source

```
git clone https://github.com/veneta-ai/veneta-qpu-preflight.git
cd veneta-qpu-preflight
python -m pip install .
```

Requires Python 3.10 or later and Qiskit SDK 2.0 or later. `qiskit-ibm-runtime`
is optional (`python -m pip install ".[ibm]"`); it is only needed to obtain a
backend object, and this package opens no connection of its own.

## Usage 1: a properties file and a plan file

Save the properties as the backend gives them:

```python
import json
with open("properties.json", "w") as f:
    json.dump(backend.properties().to_dict(), f, default=str)
```

Describe the plan (`plan.json`):

```json
{"parts": {"main": {
    "couplers": [[0, 1], [1, 2], [2, 3], [3, 4]],
    "measured_qubits": [0, 1, 2, 3, 4],
    "control_couplers": [{"coupler": [2, 3], "reason": "kept as a reference pair"}]
}}}
```

Run the check:

```
veneta-qpu-preflight properties.json plan.json --out result.json
```

Example output (invented values):

```
pre-flight: FAIL | backend fake_device | calibration 2030-01-01T00:00:00+00:00 (properties) | age 40.0 h
  WARN: the calibration is 40.0 h old (limit 36 h)
  [FAIL] main | couplers 4 | qubits 5 | measured 5
      FAIL: qubit 4: readout error 0.12 (fail limit 0.1)
      CONTROL: coupler (2, 3): rzz gate_error 1 (fail limit 0.05) | declared reason: kept as a reference pair
      WARN: coupler (0, 1): cz gate_error 0.031 (warning level 0.02)
```

Exit status: 0 for PASS or WARN, 2 for FAIL, 1 when the input cannot be read.
`veneta-qpu-preflight --help` lists one option per threshold. The same check
from Python:

```python
from veneta_qpu_preflight import check_properties

result = check_properties("properties.json", "plan.json")
print(result.verdict)          # "PASS", "WARN" or "FAIL"
print(result.format_text())
```

## Usage 2: a backend object and transpiled circuits

```python
from qiskit.transpiler import generate_preset_pass_manager
from veneta_qpu_preflight import Thresholds, check_circuits

# backend: an IBMBackend, or any object with .properties() or .target
pass_manager = generate_preset_pass_manager(optimization_level=1, backend=backend)
transpiled = pass_manager.run(circuits)

result = check_circuits(
    backend,
    transpiled,
    control_couplers={(2, 3): "kept as a reference pair"},
    thresholds=Thresholds(two_qubit_error_fail=0.03),
)
print(result.format_text())
if not result.passed:
    raise SystemExit(2)
```

The qubits and couplers are read from the circuits: in a transpiled circuit,
the index of a circuit qubit is the physical qubit. Each circuit is one part
of the plan. Barriers and delays do not count as a use; control-flow
instructions are read through. Every two-qubit gate a circuit applies must
have an error entry on its coupler, so a circuit that was not transpiled for
the backend fails with "no ... entry".

When the backend has `.properties()`, that is the source; otherwise `.target`
is read (the error of `measure` is taken as the readout error). A target
carries no calibration date.

## What is checked, and the defaults

The defaults are the values we use for our own work. They are not a vendor
recommendation and are not tuned to a particular processor. Every one is a
parameter (`Thresholds(...)` in Python, an option of the same name on the
command line).

| Check | Parameter | Default | Level |
|---|---|---|---|
| Two-qubit gate error per coupler (`cz`, and `rzz` where reported) | `two_qubit_error_fail` | 0.05 (5 %) | FAIL at or above |
| | `two_qubit_error_fail_by_gate` | none | FAIL limit for one gate name |
| | `two_qubit_error_warn` | 0.02 (2 %) | WARN at or above |
| Readout error per measured qubit | `readout_error_fail` | 0.10 (10 %) | FAIL at or above |
| | `readout_error_warn` | 0.05 (5 %) | WARN at or above |
| Single-qubit gate error per qubit (`sx`, and `rx` where reported) | `single_qubit_error_fail` | 0.01 (1 %) | FAIL at or above |
| T1, T2 per qubit | `coherence_warn_us` | 30 microseconds | WARN below |
| `cz` gate length against the median over the part's couplers | `gate_length_ratio_warn` | 2 | WARN above |
| Age of the calibration | `max_calibration_age_hours` | 36 h | WARN above; `None` switches it off |
| | `stale_is_failure` | false | when true, FAIL instead of WARN |
| Missing entry, or an entry that is not a number | | | FAIL (never read as zero) |
| Declared control coupler | `control_couplers` | none | CONTROL instead of FAIL |

Gate names are parameters as well: `two_qubit_gates` (default `cz`, `rzz`),
`single_qubit_gates` (default `sx`, `rx`), `gate_length_gate` (default `cz`)
and `required_gates` (default none). A listed gate is checked where the
calibration reports it at all; `required_gates=("rzz", "rx")` makes the
entries of those gates mandatory, which is the setting for a job that uses
fractional gates. If none of the listed gates is reported, the couplers or
qubits cannot be checked and the verdict is FAIL.

A part's verdict is FAIL if it has a FAIL finding, otherwise WARN if it has a
WARN finding, otherwise PASS. CONTROL findings are listed and do not change
the verdict. A control coupler declared without a written reason is refused.

## Live probe

The calibration check cannot see a fault that the device does not report. The
probe module checks, at the moment it is run, that the couplers of a plan
respond as a depth-one circuit predicts.

- `build_probe_circuits` builds the circuits on the physical qubits of the
  couplers: every qubit in the |+> state, one RZZ(angle) per coupler, one RX
  layer, measurement. The angles are pseudo-random per circuit and coupler.
- `exact_correlators` computes the noiseless `<Z_a Z_b>` of every coupler in
  every circuit. After one layer this value depends only on the couplers that
  touch `a` or `b`, so it is computed exactly on those qubits, on your machine.
- `read_probe` fits, per coupler, the measured correlators against the exact
  ones over the circuits (a line through the origin, with its standard error).
  A slope of 1 is the noiseless response; a slope of 0 is no response.

```python
from qiskit_ibm_runtime import SamplerV2
from veneta_qpu_preflight import build_probe_circuits, read_probe

# from a transpiled circuit; or couplers=[(0, 1), (1, 2)]; or backend=backend, qubits=[0, 1, 2]
circuits, description = build_probe_circuits(transpiled_circuit, seed=1)

job = SamplerV2(mode=backend).run(circuits, shots=500)    # you submit the job; QPU usage is billed to your account
result = read_probe(description, job.result())
print(result.format_text())                                # result.verdict is "PASS" or "FAIL"
```

The circuits are on physical qubits and contain only `sx`, `rz`, `measure` and
the two-qubit gate, so they need no routing. `two_qubit_gate="rzz"` (default)
needs a backend opened with fractional gates; `two_qubit_gate="cz"` decomposes
each RZZ rotation into two CZ gates and single-qubit rotations. Classical bit `j` holds the
`j`-th probe qubit in ascending order; in a counts key the rightmost character
is classical bit 0. `read_probe` accepts a Sampler (V2) result, `BitArray`
objects, counts dictionaries, or arrays of 0/1. `description.to_dict()` and
`ProbeDescription.from_dict()` keep the description next to the samples when
the reading happens later.

Cost of the default: 20 circuits; at 500 shots each, 10,000 shots in total,
whatever the number of couplers.

| Setting | Parameter | Default |
|---|---|---|
| Number of circuits | `n_circuits` | 20 |
| Shots per circuit (chosen when you run the Sampler) | | 500 is what the default lines assume |
| RZZ angles | `angle_range` | uniform on (pi/8, 3 pi/8), independent per circuit and coupler |
| RX layer | `rx_angle` | pi/4, sign alternating from circuit to circuit |
| Fault | `fault_slope`, `fault_sigmas` | slope + 3 standard errors below 0.6 |
| Not judged | `not_judged_standard_error` | standard error above 0.1 (and not a fault) |
| Pass line of the slope pooled over all couplers | `pooled_slope_pass` | 0.75 |
| Largest light cone computed | `max_cone_qubits` | 12 qubits; can be raised to 20 at most |

These are our defaults; change them as needed (`ProbeThresholds(...)` and the
arguments of the functions). The verdict is PASS when no coupler is a fault
and the pooled slope is at or above its pass line.

Limits of the probe:

- The probe method has been run before device jobs on several IBM
  processors, and this implementation has been tested on simulated samples
  and on hardware. The default lines (0.6, 3 standard errors, 0.75) are
  starting points; tune them for your device and workload.
- The circuits have depth one. The probe does not see errors that build up in
  deeper circuits.
- It describes the device at the moment the circuits ran.
- A pass at 500 shots says that no judged coupler is a fault. It does not say
  that every coupler works. Couplers listed as "not judged" were not decided;
  more shots or more circuits lower the standard error.
- The slope mixes everything between preparation and readout: gate errors
  and readout errors are not separated. Independent readout flips with
  probability p on both qubits alone lower a slope by the factor (1 - 2p)^2.
- The exact computation grows with the number of qubits around a coupler (two
  to the power of the light-cone size). Above the stated limit the module
  refuses instead of approximating. A coupler on a heavy-hex lattice has a
  cone of at most 5 qubits, on a square lattice at most 8.
- The standard error of the pooled slope treats the correlators as
  independent; it can be somewhat smaller than the actual spread. The
  per-coupler standard errors are not affected.
- Whatever your Sampler does to the circuits (for example twirling or
  dynamical decoupling options) is part of what is measured.

## Limits of the calibration check

- The calibration check reads what the device reports. It does not measure
  anything, and a PASS is not a guarantee of how a job will run.
- A fault that appears after the calibration was taken is not visible to it.
- `rzz` and `rx` entries are present only when the backend was opened with
  fractional gates enabled.
- The age check uses the date of the properties as a whole. Individual
  entries can carry their own, older dates; these are not checked.
- Only the listed single-qubit gates are checked.
- A coupler is treated as undirected; where a source lists both directions,
  the larger error is used.
- Developed and tested with Qiskit SDK 2.6.2 on Python 3.12. Other 2.x
  releases are expected to work and were not run.

## Support

Best effort, kept compatible with current Qiskit releases.

## License

Apache License 2.0; see `LICENSE`. Copyright 2026 VENETA Inc.

This is an independent project. IBM and Qiskit are trademarks of their
respective owners.
