# `packs/generic` (`sw-*`, `v0.10.0` `entrecôte`)

Generic software engineering Factory Pack built on `scion-frontiers/agent-team` (SEP) and `core-gcp-fde-base` for arbitrary brownfield or greenfield software repositories (Go, Node/TypeScript, Python, Java, Rust, frontend web apps, APIs, CLIs, libraries, or monorepos).

## Included Components
- **15 Offline Templates (`sw-*`):** All 13 upstream `agent-team` SEP roles plus `sw-generic-deployer` and `sw-kaizen-analyst`, within the `<= 1,800` line context budget.
- **10 Hub Skill Bank Skills:** 4 project-attached (`gcp-fde-guardrails`, `gcp-sandbox-contract`, `gcp-kaizen-light`, `generic-software-guardrails`) and 6 role-scoped (`software-engineering-process`, `agent-state-continuity`, `artifact-durability`, `code-review`, `release-notes-daily`, `gcp-kaizen-analyst`).
- **Lean Runtime Base (`packs/generic/Dockerfile`):** Extends `core-gcp-fde-base` without ADK or CES dependencies. Customer repositories add language toolchains through `.factory/Dockerfile.customer` and `.factory/Dockerfile.customer-tester` (`ADR-019`).
- **3-Tier `deploy_target` Support (`generic-verdict-gate.yml` + `generic_sandbox_gate.py`):**
  - `deploy_target: none` *(default 80/20)*: Libraries, CLIs, and local/Testcontainers suites. Zero Sandbox project or Janitor required; GitHub Actions executes `commands.{build,lint,test}` from `base_ref` under `--network none`.
  - `deploy_target: cloud-run` *(batteries-included)*: Enables `packs = ["generic"]` in Stage 01 (`iam_generic.tf`), live Cloud Run v2 `factory_ci=true` provenance verification in `verify-verdict.py`, and SSRF-safe REST Cloud Run Janitor teardown (`packs/generic/scripts/sandbox_janitor.py`).
  - `deploy_target: custom` *(dynamic via `/grill-me`)*: For GKE, Cloud Functions, Firebase, or Terraform sandboxes. Runs `commands.e2e` and (`if: always()`) optional `commands.teardown` strictly from `base_ref` (`origin/main`) inside the pinned container image.

## Quickstart
```bash
./build.sh --check packs/generic
./build.sh --release-kit packs/generic --out /tmp/generic-kit
python3 core-gcp-fde/scripts/factory_onboard.py scan --repo /path/to/repo --pack generic --roster-preset lean --emit-draft /tmp/factory-draft.yaml
python3 core-gcp-fde/scripts/factory_onboard.py summary --profile /tmp/factory-draft.yaml --repo /path/to/repo
python3 core-gcp-fde/scripts/factory_onboard.py emit --repo /path/to/repo --profile /tmp/factory-draft.yaml --dry-run
python3 core-gcp-fde/scripts/factory_onboard.py validate --repo /path/to/repo
```
