# Changelog

## 0.3.1 (2026-12-17)

Quality release; no change to any check, threshold or verdict.

- Continuous integration on every change: tests on Python 3.10 to 3.13 with
  the current Qiskit SDK, qiskit-ibm-runtime and qiskit-aer, on Linux, macOS
  and Windows, and on Python 3.10 with Qiskit 2.0; lint (ruff), type check
  (mypy), coverage of at least 90 %, and a build checked with
  `twine check --strict` and installed in a clean environment.
- The package is typed (`py.typed`, PEP 561) and passes mypy. Type narrowing
  was added where a value is known not to be `None`; nothing changes at run
  time.
- Project links on PyPI (home page, documentation, changelog, issues),
  Python version classifiers, `CITATION.cff`, `SECURITY.md`, issue and pull
  request templates.
- Releases are published to PyPI from GitHub by trusted publishing.

## 0.3.0 (2026-12-16)

Probe, then run, in one session.

- `run_gated` (`veneta_qpu_preflight.gated`): checks the plan against a
  freshly read calibration, opens a `Session` on the backend (or uses the
  caller's), submits the probe circuits for the plan's couplers in it and
  waits for them, reads the probe for the plan and for each part, reads the
  calibration in force at the probe from its execution spans, and submits the
  main PUBs in the same session only when the probe passes and the
  calibration has not changed since. Otherwise it submits nothing more and
  closes the session. It returns a `GatedRun` record: status, reasons, probe
  job ID, verdict per part, calibration dates, main job ID or `None`.
  `ProbeOptions` sets the probe's size, shots, gate, verdict lines, timeout
  and Sampler options.
- This is the one function of the package that submits jobs, through the
  caller's backend object and account. There is no command-line form.
- `read_probe` takes `couplers`, a subset of the probed couplers; the rows
  and the pooled slope are then those of the subset. Without it the result is
  unchanged.
- When only the calibration date changed after the probe, the reason of a
  `CALIBRATION-CHANGED` record says that the date changed while the values
  the check reads were unchanged, and how many entries compared carry a new
  date. When values changed, it gives how many entries compared changed.
  The status and the decision are the same as before.
- The local-mode tests of `run_gated` are skipped when qiskit-aer is not
  installed; without it the local testing mode falls back to a simulator
  too small for the fake backend.
- Includes the changes of 0.2.3.

## 0.2.3 (2026-12-13)

- A date after the moment of the check is now a WARN. Before, the date of a
  properties file, the date of an entry the plan uses, or the time a probe
  ran (`measured_at`) could lie in the future, give a negative age and no
  finding. The reason names the date, how far it lies after the check and
  the moment of the check, and asks to check the clock or the file (or the
  time given, for a probe). A skew up to 5 minutes gives no finding: the new
  threshold `future_date_tolerance_minutes` (on `Thresholds` and on
  `ProbeThresholds`, `None` switches it off) sets it, and the command line
  has `--future-date-tolerance-minutes` on the check, the post-check and the
  probe. An entry dated at or before a file date that is itself ahead of
  the check is left to the finding about the file. This check does not
  depend on the age limits and is never a FAIL. `ProbeResult.future_dated`
  says whether a reading is dated after the check.
- `post_check`: where a properties file lists both directions of a coupler
  and one of them has a gate error that is not a number, the comparison
  now keeps that entry, as the plan check does. Before, the result depended
  on the order of the two directions in the file, and the verdict could be
  UNCHANGED while the plan check on the execution-time properties was FAIL.
- `post_check`: a `submitted_at` that cannot be read now raises an error
  that names `submitted_at`; before, the error named `now`.
- README: the Qiskit SDK versions the test suite passed with (2.5.2, 2.6.2
  and 2.6.3, on Python 3.12). The requirement stays `qiskit>=2.0,<3`.

## 0.2.2 (2026-12-13)

- The Qiskit requirement now has an upper bound: `qiskit>=2.0,<3`.

## 0.2.1 (2026-12-11)

The date of a properties file can move while the entries a circuit uses
keep an older date. This release checks the age of each entry the plan uses.

- `Calibration.from_properties_dict` keeps the date of every gate error,
  readout error, T1 and T2 entry, in dictionaries parallel to the values
  (`two_qubit_error_date`, `single_qubit_error_date`, `readout_error_date`,
  `t1_date`, `t2_date`). Where both directions of a coupler are listed, the
  older date is kept. A `Target` dates nothing; `entry_dates_available` is
  false for it.
- `check_plan` takes the age of every entry the plan uses at `now` and
  reports, per part and for the plan (`entry_ages`, an `EntryAges`): the
  oldest entry with its date and age, the median age, and the count older
  than the limit. A used entry older than `Thresholds.max_entry_age_hours`
  (default 36 h) and older than the date of the file is a WARN, or a FAIL
  with `stale_is_failure` (CONTROL on a declared control coupler). Entries
  without a date are counted as not dated and give no finding.
- Command line: `--max-entry-age-hours` (`none` switches the check off).
- The text report has one more line (`entry ages: ...`) under the first, and
  the JSON form has `entry_ages` for the plan and for each part, and
  `max_entry_age_hours` among the thresholds. A plan whose entries are all as
  new as the file gets the same verdict and findings as before.

## 0.2.0 (2026-12-10)

For jobs that wait in a long queue, where the calibration checked at
submission may not be the one in force at execution.

- Embedded probe (`veneta_qpu_preflight.embedded`): `embed_probe` puts the
  probe circuits in front of the user's own PUBs, for one Sampler job, and
  returns the combined list with an index map; `read_embedded` splits the
  result, reads the probe with `read_probe`, and returns PASS, WARN or FAIL
  for the job with the user's results untouched and the execution window
  where the result carries execution spans.
- Execution-time post-check (`veneta_qpu_preflight.postcheck`): `post_check`
  compares the properties at submission with those in force at execution,
  per qubit and coupler of the plan (old value, new value, dates), re-runs the
  plan check on the execution-time properties, and gives UNCHANGED,
  CHANGED-STILL-PASS, CHANGED-WARN or CHANGED-FAIL. `execution_window` reads
  the execution spans of a job, a result or a metadata dictionary, and
  returns `None` when they are absent.
- Queue warning (`queue_warning`, and `pending_jobs` / `seconds_per_job` on
  `check_plan`, `check_properties` and `check_circuits`): WARN when the
  user's estimate of the wait is longer than `queue_wait_warn_hours`
  (default 12), or, without an estimate, at or above
  `queue_pending_jobs_warn` pending jobs (default 100).
- Probe validity: `ProbeThresholds.max_age_hours` (default 12). A reading
  older than this, given the time the probe ran (`measured_at`), is a WARN,
  never a PASS. `ProbeResult` carries `measured_at`, `age_hours`, `reasons`
  and `at(now)`. `ProbeResult.passed` is true only for PASS.
- Command line: `post-check`, `probe` and `queue` commands; `--pending-jobs`,
  `--seconds-per-job`, `--queue-wait-warn-hours` and
  `--queue-pending-jobs-warn` on the check. The existing invocation is
  unchanged.
- The output of every existing call is unchanged when the new arguments are
  not used, except that a probe reading's JSON form has four more keys
  (`measured_at`, `checked_at`, `age_hours`, `reasons`).

## 0.1.0 (2026-12-07)

Initial version.

- `check_properties`: check a plan description against a properties
  dictionary or JSON file; console script `veneta-qpu-preflight`.
- `check_circuits`: check transpiled circuits against the calibration of a
  backend object (`.properties()` or `.target`); the qubits and couplers are
  read from the circuits.
- Checks: two-qubit gate error per coupler (`cz`, and `rzz` where reported),
  readout error, single-qubit gate error (`sx`, and `rx` where reported),
  T1 and T2, `cz` gate length against the median, age of the calibration.
- A missing entry is a FAIL. A declared control coupler with a written reason
  is reported as CONTROL.
- All thresholds and gate names are parameters.
- Live probe (`veneta_qpu_preflight.probe`): `build_probe_circuits` (depth-one
  circuits on physical qubits, `rzz` or `cz` form), `exact_correlators`
  (exact on the light cone of each coupler, refused above a size limit) and
  `read_probe` (slope per coupler with standard error, fault / not judged,
  pooled slope, PASS or FAIL). All lines are parameters.
