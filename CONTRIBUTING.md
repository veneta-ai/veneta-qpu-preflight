# Contributing

Issues and pull requests are welcome.

- Install with `python -m pip install -e ".[dev]"`. Before opening a pull
  request run `python -m pytest --cov`, `ruff check src tests` and `mypy`;
  the CI runs the same and needs them to pass. The tests need no network and
  no account.
- Tests and examples use synthetic values only. Do not add calibration files
  of real devices, job identifiers or account details to the repository or to
  an issue.
- A change to a default threshold or to the meaning of a verdict needs a line
  in `CHANGELOG.md` and a test.
- New source files start with the two header lines the existing files carry
  (`SPDX-License-Identifier: Apache-2.0` and the copyright line).
- Contributions are accepted under the Apache License 2.0 (section 5 of
  `LICENSE`).
- The [Code of Conduct](CODE_OF_CONDUCT.md) applies.
