# Security

## Reporting a vulnerability

Please do not open a public issue for a security problem. Use GitHub's
private vulnerability reporting for this repository
("Security" tab → "Report a vulnerability"), or write to contact@veneta.ai.
We reply within five working days.

## What to keep out of reports and issues

The package reads calibration data and, in `run_gated`, submits jobs through
your own backend object and account. Never include an API token, an account
or instance identifier, or a job identifier in an issue, a pull request or an
attached file.

## Supported versions

Fixes are made on the latest release.
