<a href="https://veneta.ai"><img src="docs/veneta-logo-site-v3.png" alt="VENETA · https://veneta.ai" height="107" align="right"></a>
<br>
<br>

# veneta-qpu-preflight

A check to run before sending circuits to an IBM quantum processor. Given the
calibration the processor reports and the qubits and couplers a job will use,
it says PASS, WARN or FAIL for each part of the job and for the whole plan,
and gives the reason for every finding.

The check reads reported values only. A second, optional part is a live probe:
a small set of depth-one circuits that you run with your own Sampler, and a
reader for the samples (see "Live probe"). For jobs that wait in a long queue
there are four more tools (see "When the queue is long"). Apart from
`run_gated` (see "Probe and run in one session"), which submits through your
own backend object and account, the package submits nothing.

## Three things that are easy to miss

1. **Fractional RZZ errors are checked where the device reports them.** On a
   backend opened with fractional gates, every coupler carries an `rzz` entry
   next to its `cz` entry, and the two can differ. Both are checked on every
   coupler used. A coupler without an `rzz` entry, on a device that reports
   `rzz` elsewhere, is a FAIL.
2. **The age of the calibration is checked.** A calibration older than the
   limit (36 h by default) is reported, and a calibration without a date is
   reported as not checked.

   The timestamp of a properties file can move while the entries a circuit
   uses stay old: each entry carries its own date, and a recalibration may
   renew only some of them. The check therefore also
   reports the age of every entry the plan uses (the gate errors of its
   couplers and qubits, the readout errors of its measured qubits, T1 and
   T2): the oldest entry, the median age, and how many are older than
   `max_entry_age_hours` (36 h by default). A used entry older than that
   limit, and older than the date of the file, is a WARN that names the
   entry, its date and its age. An entry without a date is counted as not
   dated and gives no finding.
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
  entry ages: 33 of 33 used entries dated | oldest cz gate_error of coupler (0, 1) dated 2030-01-01 00:00+00:00, 40.0 h old | median 40.0 h | 33 older than 36 h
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
| Age of each entry the plan uses, from the entry's own date | `max_entry_age_hours` | 36 h | WARN above, when also older than the file's date; `None` switches it off |
| | `stale_is_failure` | false | when true, FAIL instead of WARN (for both age checks) |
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
print(result.format_text())                                # result.verdict is "PASS", "WARN" or "FAIL"
```

With `measured_at=` the time the probe ran, the age of the reading is
checked as well (see "When the queue is long").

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
| Maximum age of a reading | `max_age_hours` | 12 h; `None` switches it off |

These are our defaults; change them as needed (`ProbeThresholds(...)` and the
arguments of the functions). The verdict is FAIL when a coupler is a fault or
the pooled slope is below its pass line; otherwise WARN when the reading is
older than its maximum age; otherwise PASS. The age is checked when you give
the time the probe ran (`measured_at`); without it, it is not checked.

Limits of the probe:

- The probe method has been run before device jobs on several IBM
  processors, and this implementation has been tested on simulated samples
  and on hardware. The default lines (0.6, 3 standard errors, 0.75) are
  starting points; tune them for your device and workload.
- The circuits have depth one. The probe does not see errors that build up in
  deeper circuits.
- It describes the device at the moment the circuits ran. To have that
  moment be the moment your job ran, embed the probe in the job (see "When
  the queue is long").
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

## When the queue is long

On a busy processor a job can wait in the queue for hours or days.
Processors are recalibrated regularly, so the calibration checked at
submission may not be the one in force when the job executes. A
separate probe job has the same problem: it can run hours away from the main
job, under a different calibration. The checks above look at the moment of
submission only. Four tools cover the time between submission and execution.

### 1. Embedded probe: probe and main circuits in one job

`embed_probe` puts the probe circuits in front of your own PUBs, in one list
that you submit as one Sampler job, so that they execute in the same job
under the same calibration. `read_embedded` takes the job's result apart:
it reads the probe part and hands back your own results untouched, in your
order.

```python
from qiskit_ibm_runtime import SamplerV2
from veneta_qpu_preflight import embed_probe, read_embedded

embedded = embed_probe(transpiled_circuits, "plan.json", seed=1)   # or a list of couplers; or None: the circuits' own
job = SamplerV2(mode=backend).run(embedded.pubs, shots=1000)      # one job; you submit it
saved = embedded.to_dict()                                        # keep this with the job ID

reading = read_embedded(saved, job.result())
print(reading.format_text())       # PASS, WARN or FAIL for the job, with the execution window
my_results = reading.user_results  # your PUB results, untouched
```

`embedded.index_map` says where everything is: `{"probe": [0, ..., 19],
"user": [20, ...]}`. The probe circuits run at the job's number of shots; the
default verdict lines assume 500 or more. When the result carries execution
spans, the start of the probe's span is taken as the time the probe ran, the
age of the reading is checked (see 4), and, where the spans say which PUBs
they hold, the report gives how far apart the probe and your circuits ran.

Cost: the probe adds `n_circuits` circuits of depth one (20 by default) to
your job. At 1,000 shots that is 20,000 extra shots of short circuits, billed
to your account with the rest of the job; fewer circuits (`n_circuits=10`)
halve it and widen the standard errors. Whatever options your Sampler
applies to the job (twirling, dynamical decoupling) apply to the probe too.
The probe circuits are already on physical qubits: put them in the list as
they are, not through a pass manager.

### 2. Post-check against the calibration in force at execution

`post_check` takes the properties read at submission, the properties in
force at execution, and the plan. It lists, per qubit and coupler the plan
uses, every value the check reads that changed (old value, new value, the
date of each), re-runs the plan check on the execution-time properties, and
gives one verdict:

| Verdict | Meaning |
|---|---|
| `UNCHANGED` | no value the check reads changed on the plan's qubits and couplers |
| `CHANGED-STILL-PASS` | values changed; the plan check on the execution-time properties is PASS |
| `CHANGED-WARN` | values changed; that check is WARN |
| `CHANGED-FAIL` | values changed; that check is FAIL |

An entry present on one side only counts as a change. An entry re-dated with
the same value is counted separately and is not a change. Both plan checks
are in the result (`result.submission`, `result.execution`); `UNCHANGED`
speaks about the values, and the execution-time check still reports, for
example, a calibration that was older than the age limit when the job ran,
or entries the plan uses that were older than `max_entry_age_hours` then.

```python
from veneta_qpu_preflight import execution_window, post_check

at_submission = backend.properties().to_dict()      # read when you submit
# ... the job waits in the queue and runs ...
window = execution_window(job)        # reads the job's execution spans; None when absent
at_execution = backend.properties(datetime=window.start).to_dict()

result = post_check(at_submission, at_execution, "plan.json", executed_at=window.start)
print(result.verdict)                 # e.g. "CHANGED-STILL-PASS"
print(result.format_text())
```

`execution_window` reads `job.metrics()["execution"]["execution_spans"]`
where present, then `job.result().metadata["execution"]["execution_spans"]`;
it also accepts a result, either dictionary, or the spans themselves, and
returns `None` when no spans are found. The job's "running" timestamp is not
used: it can be earlier than the execution itself. Fetching the properties
of a past moment is done by qiskit-ibm-runtime with your account; this
package opens no connection:

```python
from qiskit_ibm_runtime import QiskitRuntimeService

service = QiskitRuntimeService()
backend = service.backend("<backend name>")
at_execution = backend.properties(datetime=window.start).to_dict()
```

From the command line, with the properties saved as JSON (and optionally the
job's metrics or the result's metadata, with the spans as ISO 8601 strings):

```
veneta-qpu-preflight post-check at_submission.json at_execution.json plan.json --executed-at 2030-01-02T04:00:00Z
veneta-qpu-preflight post-check at_submission.json at_execution.json plan.json --execution-metadata metadata.json
```

Exit status 2 when the check on the execution-time properties is FAIL
(always the case for `CHANGED-FAIL`), 0 otherwise.

### 3. Queue warning

Give the number of pending jobs, as you read it from
`backend.status().pending_jobs`, and optionally your own estimate of the
seconds one job takes. The package has no queue model of its own.

- With an estimate: WARN when pending jobs x seconds per job is longer than
  `queue_wait_warn_hours` (default 12 h, the same as the probe's maximum age).
- Without one: WARN at or above `queue_pending_jobs_warn` pending jobs
  (default 100); the reason says that it is based on the count alone.

A WARN recommends the embedded probe and the post-check.

```python
from veneta_qpu_preflight import check_circuits, queue_warning

print(queue_warning(backend.status().pending_jobs).format_text())
# or as part of the plan's verdict:
result = check_circuits(backend, transpiled, pending_jobs=backend.status().pending_jobs, seconds_per_job=60)
```

```
veneta-qpu-preflight properties.json plan.json --pending-jobs 250 [--seconds-per-job 60]
veneta-qpu-preflight queue --pending-jobs 250 [--seconds-per-job 60] [--wait-warn-hours 12] [--pending-jobs-warn 100]
```

The queue can grow or shrink after you read the count, and jobs differ in
length: the result is a warning, not a prediction.

### 4. Maximum age of a probe reading

A probe reading describes the device at the moment the probe ran. With the
time it ran (`measured_at`, filled in from the execution spans by
`read_embedded`), a reading older than `ProbeThresholds(max_age_hours=...)`
(default 12 h) cannot give PASS: it is a WARN with the reason "probe older
than 12 h". A FAIL stays a FAIL. `result.at(later)` takes the age again at a
later moment.

```python
from veneta_qpu_preflight import ProbeThresholds, read_probe

result = read_probe(description, samples, measured_at=window.start,
                    thresholds=ProbeThresholds(max_age_hours=6))
```

```
veneta-qpu-preflight probe description.json samples.json --measured-at 2030-01-02T04:00:00Z --probe-max-age-hours 6
```

`samples.json` is a list of counts dictionaries, one per probe circuit;
`description.json` is `description.to_dict()`, or `embedded.to_dict()` of an
embedded probe with one entry per PUB in `samples.json`. Exit status: 0 for
PASS or WARN, 2 for FAIL, 1 when the input cannot be read.

## Probe and run in one session

A probe submitted as its own job, and a main job submitted after it, wait in
the queue separately. They can then run one right after the other, and the
probe's verdict arrives after the main job has started. A check made at
submission cannot help either: it describes the calibration at submission,
not at execution. `run_gated` keeps the order inside one session: a short
measurement taken just before the main job, inside the same session, and the
main job only if that measurement passes.

`run_gated(backend, plan, main_pubs, ...)` does the following.

1. It reads the calibration from the backend and checks the plan against it
   (as `check_plan`). Unless the verdict is PASS, or WARN with
   `allow_warn=True`, it returns without opening a session.
2. It opens a `Session` on the backend (`max_session_time` sets its maximum
   time), or uses the session you pass as `session`.
3. It submits the probe circuits for the couplers of the plan as one Sampler
   job in the session and waits for the result.
4. It reads the probe for the whole plan and for each part, with the same
   reader as `read_probe`. It reads the calibration in force when the probe
   ran, from the backend at the start of the probe's execution span.
5. If the probe passes, it reads the calibration again. When nothing the
   check reads has changed since the probe, the calibration date is the same,
   and the plan check still passes, it submits your PUBs in the same session.
6. Otherwise it submits nothing more and closes the session.
7. It returns a `GatedRun` record.

```python
from qiskit_ibm_runtime import QiskitRuntimeService
from veneta_qpu_preflight import ProbeOptions, run_gated

backend = QiskitRuntimeService().backend("<backend name>")
run = run_gated(
    backend, "plan.json", transpiled_pubs,
    max_session_time="15m",
    probe_options=ProbeOptions(n_circuits=20, shots=500),
    main_shots=4000,
)
print(run.format_text())
if run.main_submitted:
    result = run.main_job.result()
saved = run.to_dict()      # keep this with the job IDs
```

The record holds the status, the reasons, the plan check before the
session, the probe job ID, the probe verdict for the plan and for each part,
the probe's execution window, the calibration dates read before the session,
at the probe and before the main job, the comparison of the last two, and
the main job ID (or `None`). The status is one of:

| Status | Meaning |
|---|---|
| `MAIN-SUBMITTED` | the probe passed and the calibration did not change after it; the main PUBs are in the session |
| `REFUSED-PREFLIGHT` | the plan check before the session did not pass; no session was opened |
| `PROBE-FAILED` | the probe ran and its verdict, or that of a part, is not PASS |
| `PROBE-UNREADABLE` | the probe job failed or timed out, or its samples could not be read |
| `CALIBRATION-CHANGED` | the calibration changed after the probe, or could not be read again |
| `REFUSED-RECHECK` | the calibration did not change, but the plan check on it does not pass |

The main PUBs are never submitted when the probe fails or cannot be read.
When they are not submitted, the session is closed. On an exception after
the session was opened, the session is closed and the exception is raised
again, with the record so far as its `gated_run` attribute. A session this
function opened is also closed after the main PUBs are submitted; a closed
session runs the jobs already in it and accepts no new ones. A session you
pass in stays open after a successful run unless you set
`close_after_main=True`.

Details:

- A declared control coupler is probed and listed, but its reading does not
  stop the main job.
- The probe's two-qubit gate is `rzz` when the backend offers it and `cz`
  otherwise; `ProbeOptions(two_qubit_gate=...)` sets it.
- `ProbeOptions(timeout=...)` limits the wait for the probe. A probe that
  does not finish in time is not read, and the main job is not submitted.
- `ProbeOptions(sampler_options=...)` sets the probe's Sampler options;
  `sampler_options` sets those of the main job.
- When the probe result carries no execution spans, the probe is read
  without an age check, and the calibration read right after the probe is
  recorded as the one in force. `require_execution_spans=True` treats such a
  probe as unreadable instead.
- A new calibration date with the same values counts as a change.
- A light cone too large for the exact computation, or a plan without
  couplers, is refused before anything is submitted.

There is no command-line form. The command line reads saved files and opens
no connection; this function needs a backend object, your account and your
PUBs with their parameter values, which are better passed in Python.

Limits:

- Sessions are subject to the plan of your IBM Quantum account and to IBM's
  session rules; the IBM documentation on execution modes
  (https://quantum.cloud.ibm.com/docs/en/guides/execution-modes) says which
  plans can use them, and the Open Plan cannot. Check that your plan allows
  sessions before you use this function. Where it does not,
  qiskit-ibm-runtime raises an error when the session is opened or the probe
  is submitted, and the main job is not submitted.
- Session time is billed under your plan's rules. For a session this can
  include the time between its jobs, not only the time the circuits run.
  `max_session_time` caps the session.
- The probe adds a short job of a few seconds (by default 20 circuits of
  depth one at 500 shots).
- A pass is a pass at the moment the probe ran. It is not a guarantee of how
  the main job will run. The probe has depth one and does not see errors that
  build up in deeper circuits.
- The function was tested with mocks and with the local testing mode of
  qiskit-ibm-runtime 0.49 (a fake backend on a simulator), not on a
  processor.

## Limits of the calibration check

- The calibration check reads what the device reports. It does not measure
  anything, and a PASS is not a guarantee of how a job will run.
- A fault that appears after the calibration was taken is not visible to it.
  A recalibration between submission and execution is visible only to the
  post-check (see "When the queue is long").
- `rzz` and `rx` entries are present only when the backend was opened with
  fractional gates enabled.
- The entry age check reads the dates the properties give per entry. A
  `Target` carries no dates, so neither age check applies to it, and the
  result says the entries are not dated. The dates of gate lengths are not
  checked.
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
