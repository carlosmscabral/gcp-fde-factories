# Security Policy

> **Disclaimer:** This is not an officially supported Google product. This project is not eligible for the [Google Open Source Software Vulnerability Rewards Program (VRP)](https://bughunters.google.com/).

## Supported Versions

Only the latest tagged release on `main` receives security fixes and upstream compatibility updates.

| Version | Supported |
| :--- | :---: |
| `0.9.x` | Yes |
| `< 0.9.0` | No |

## Reporting a Vulnerability

Do not open public GitHub Issues for undisclosed security vulnerabilities.

1. Use [GitHub Security Advisories](https://github.com/carlosmscabral/gcp-fde-factories/security/advisories/new) (Private Vulnerability Reporting) to report the finding with reproduction steps and impact assessment.
2. Include the affected component (`deploy/01-landing-zone`, `deploy/02-factory-runtime`, `deploy/03-hub-bootstrap`, `scripts/`, `packs/<pack>`, or `scripts/delta-watcher`) and the exact commit SHA or tag.
3. Maintainers acknowledge reports within 5 business days and coordinate a fix before public disclosure.

## Security Design Invariants

The normative security boundaries enforced by automated CI gates are documented in [docs/INVARIANTS.md](docs/INVARIANTS.md), including:

- Split Sandbox IAM identities (`sandbox_deployer`, `sandbox_evaluator`, `sandbox_janitor`) with strict Hub exclusion (`INV-04`).
- Fail-closed PR Verdict anti-forgery verification bound to immutable commit SHAs and live Sandbox API provenance (`INV-07`).
- Offline Release Kit SHA-256 checksums, digest-pinned runtime images, and pinned Scion release verification (`INV-01`, `INV-15`).
- Zero-silent-403 Cloud Audit Log validation (`INV-18`) and public clean-room sanitization (`scripts/sanitize-public-check.py`).
