# Contributing

Issues and pull requests are welcome.

- Run the tests before opening a pull request. They need no network:
  `python -m pytest`, or `python -m unittest discover -s tests -t .`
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
