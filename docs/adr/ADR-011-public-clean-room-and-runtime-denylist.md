# ADR-011: Public Clean-Room Gate and Runtime Secret Denylist

- **Status:** Accepted
- **Date:** 2026-11-22 (Updated: 2026-12-04)
- **Invariants:** [INV-15](../INVARIANTS.md#inv-15-public-clean-room-sanitization-and-runtime-secret-denylist)

## Context

`gcp-fde-factories` is an open, public catalog shared with Google Cloud Field Delivery Engineers and enterprise customers.
Accidental commits of internal corporate links, personal project identifiers, billing IDs, customer names, or API tokens create immediate security incidents.
Runtime adapters reading secrets from Secret Manager or environment variables can also leak bearer tokens into HTTP error responses or Cloud Logging if left unredacted.

## Decision

1. Run `scripts/sanitize-public-check.py` (backed by `scripts/lib/sanitizer.py`) as a mandatory gate inside `./build.sh --check` and `.github/workflows/ci.yml`.
2. Block all internal corporate URLs, corporate email domains, billing account patterns, personal project identifiers, and hardcoded secret patterns across all tracked files.
3. Strip surrounding whitespace, reject embedded CR/LF characters, and pass error messages through secret redaction in every secret reader and HTTP adapter (`Q05-F2`).
4. Enforce runtime secret isolation in Scion templates and skills: never echo environment credentials into logs, verdicts, or pull request comments.
5. Keep all live qualification tfvars, kubeconfigs, tokens, and experiment logs outside the repository in local scratch directories.

## Consequences

- Contributors receive immediate local feedback if a personal project ID or internal link enters any tracked file.
- Customer engagements can fork or mirror `gcp-fde-factories` directly without scrubbing private artifacts.

## Enforcement

- `scripts/sanitize-public-check.py`
- `scripts/lib/sanitizer.py`
- `scripts/delta-watcher/watcher.py`
- `scripts/delta-watcher/intake_models.py`
- `scripts/delta-watcher/github.py`
- `build.sh`
- `tests/catalog_governance/test_schemas_cli_and_sanitizer.py`
- `tests/delta_watcher/test_delta_watcher_hardening.py`
