# ADR-001: Four-Layer Catalog, Offline Release Kits, and Pinned Supply Chain

- **Status:** Accepted (consolidates former ADR-004, ADR-010, and container supply-chain rules from ADR-020)
- **Date:** 2026-11-22 (Consolidated: 2026-12-04, Amended: 2026-12-16)
- **Invariants:** [INV-01](../INVARIANTS.md#inv-01-offline-self-contained-kits-digest-pinned-images-and-pinned-fail-closed-hub)

## Context

Google Cloud Field Delivery Engineers deliver autonomous software factories across multiple enterprise domains (`generic`, `adk`, `gecx`).
Forking upstream Scion creates merge debt on every release, and external pulls from GitHub or public registries fail inside restricted customer networks.
Mixing lean CI containers with full Scion harness images also caused runtime boot failures because `sciontool init` requires `tmux`, harness CLIs, and root-to-`scion` privilege drop.

## Decision

1. **Structure the catalog in four decoupled layers:**
   - **Layer 0 (`vendor/`):** Read-only SHA-40 pinned upstream agent teams (`vendor/agent-team/`, `vendor/agents-cli/`).
   - **Layer 1 (`core-gcp-fde/`):** Domain-agnostic FDE skills, Vertex AI harness configs, Kaizen collector, and brownfield onboarding tools.
   - **Layer 2 (`packs/`):** Self-contained domain packs (`packs/gecx/`, `packs/adk/`, `packs/generic/`, `packs/_template-pack/`) isolated by `pack_prefix`.
   - **Layer 3 (`.factory/[<prefix>/]`):** Per-repository or per-monorepo-subproject overlays emitted by `core-gcp-fde/scripts/factory_onboard.py`.
2. **Consume upstream Scion as a pinned external dependency with single-source `compat.yaml`:**
   - Pin every tested `GoogleCloudPlatform/scion` release with a SHA-256 checksum in root `compat.yaml` (with `packs:` overrides resolved by `scripts/lib/compat_checks.py`).
   - Match Stage 02 default Scion versions to `scion.tested[0]` and validate live CLI flags through `canaries/scion/check_cli_contract.py`.
   - Manage upstream drift through `fde-factory bump` (`scripts/lib/upstream_bump.py`) and the weekly `.github/workflows/upstream-drift-watch.yml` alert.
3. **Package offline Release Kits with strict image separation and `@sha256:` pinning:**
   - Build self-contained kits via `scripts/lib/release_kit.py` (`./build.sh --release-kit`) carrying `manifest.json` (embedded per-file SHA-256 hashes), `skills.lock`, templates, skills, harness configs, `repo-scaffold/`, `core-gcp-fde/images/base.Dockerfile`, and `packs/<pack>/Dockerfile`.
   - Derive every published pack skill and overlay skill version deterministically as a SemVer prerelease `<base_version>-c<tree_sha256[:12]>` (stripping `__pycache__`, `*.pyc`, `.DS_Store`, `*.swp`, `*.swo`, and `*~`), record both `base_version` and `version` in `manifest.json`, and pin every template `role_skills` entry to `skill://scion/global/<name>@<version>`. Prerelease versions preserve upstream traceability (such as `1.18.0-c<hash12>`) and never hijack unversioned `latest` resolution on older sibling factories.
   - Reconcile project-attached pack skills and project-wide overlays in Stage 03 (`deploy/03-hub-bootstrap/lib/hub_lifecycle.sh` and `harness_renderer.py`) using exact `SkillBaseURI` matching (never substring), add-before-remove ordering with HTTP `409` idempotency, removal by `entries[].id`, scope-constrained removal guards, and two-phase operator-local XDG state (`${XDG_STATE_HOME:-$HOME/.local/state}/gcp-fde/managed-skills/`) outside the Git repository so dropped, excluded, or rescoped skills detach cleanly while operator-added skills remain untouched.
   - Separate lean CI images (`<pack>-runtime` from digest-pinned `python:3.12-slim-bookworm`, `FINAL_USER=scion`) from Scion harness images (`<pack>-antigravity-runtime`, `<pack>-claude-runtime`, built on pinned upstream harness bases with `FINAL_USER=root` so `sciontool init` drops privileges to `USER scion`).
   - Lock `/opt/*` files as root-owned read-only (`0555`/`a+rX,go-w`), neutralize repo hooks (`core.hooksPath=/dev/null`, `HUSKY=0`), and pin every staged image and GitHub Action to immutable digests or 40-char SHAs.
   - Reject unpinned tags, placeholder refs, or mixed CI/harness images inside `deploy/03-hub-bootstrap/bootstrap-hub-project.sh`.
4. **Harden Scion Hub runtime defaults fail-closed:**
   - Enable `policytroubleshooter.googleapis.com` and configure `default_gcp_identity_mode=block`, `default_agent_role=baseline`, and `gcp_iam_check_mode=enforce`.
   - Set `gcp_iam_deny_unknown_policy=fail-open` for project-scoped Hub Service Accounts (or `fail-closed` when org-level `roles/iam.denyReviewer` is granted), passed explicitly from Stage 02 to Stage 03.
   - Never start production Hubs with `--dev-auth`. Bind `--hosted --host 0.0.0.0` behind IAP with `container_hub_endpoint: "http://scion-hub.internal:8080"`.

## Consequences

- Operators ship one offline directory with verifiable SHA-256 checksums into air-gapped or private customer networks.
- Tag mutation attacks cannot alter running containers because every runtime, harness, Delta Watcher, and Janitor image pins an immutable `@sha256:` digest.
- Adding a new domain pack requires only a folder under `packs/` without changing `core-gcp-fde/` or Stage 01 networking.

## Enforcement

- `compat.yaml`
- `skills.lock`
- `build.sh`
- `scripts/build.py`
- `scripts/lib/release_kit.py`
- `scripts/lib/lock_verifier.py`
- `scripts/lib/compat_checks.py`
- `scripts/lib/upstream_bump.py`
- `deploy/02-factory-runtime/lite-vm/cloud-init.tftpl`
- `deploy/03-hub-bootstrap/stage-release-kit.sh`
- `deploy/03-hub-bootstrap/bootstrap-hub-project.sh`
- `canaries/scion/check_cli_contract.py`
- `tests/catalog_governance/test_release_kit_and_packs.py`
- `tests/stage02_runtime/test_container_hardening.py`
