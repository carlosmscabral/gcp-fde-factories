# `packs/generic` (`sw-*`, `v0.12.0` `granito`)

Generic software engineering Factory Pack built on `scion-frontiers/agent-team` (SEP) and `core-gcp-fde-base` for arbitrary brownfield or greenfield software repositories (Go, Node/TypeScript, Python, Java, Rust, frontend web apps, APIs, CLIs, libraries, or monorepos).

## Included Components
- **15 Offline Templates (`sw-*`):** All 13 upstream `agent-team` SEP roles plus `sw-generic-deployer` and `sw-kaizen-analyst`, within the `<= 45 KB` eager-context byte budget (`max_eager_bytes_per_role`) and G1/G2 skill-closure gates.
- **14 Hub Skill Bank Skills:** 4 project-attached (`gcp-fde-guardrails`, `gcp-sandbox-contract`, `gcp-kaizen-light`, `generic-software-guardrails`) and 10 role-scoped (7 SEP/Kaizen: `software-engineering-process`, `agent-state-continuity`, `artifact-durability`, `code-review`, `docs-update`, `release-notes-daily`, `gcp-kaizen-analyst`, plus 3 vendored `addyosmani/agent-skills`: `test-driven-development`, `debugging-and-error-recovery`, `security-and-hardening`).
- **Lean Runtime Base (`packs/generic/Dockerfile`):** Extends `core-gcp-fde-base` without ADK or CES dependencies. Customer repositories add language toolchains through `.factory/Dockerfile.customer` and `.factory/Dockerfile.customer-tester` (`ADR-019`).
- **Proportional CI Gate & 3-Tier `deploy_target` Support (`generic-l1-ci.yml` / `generic-verdict-gate.yml` + `generic_sandbox_gate.py`, `ADR-005`):**
  - **`git_flow.ci_gate: auto` (Default -> `l1-only`):** Emits hardened zero-WIF `generic-l1-ci.yml` with pinned Node/Python setup and real `commands.install` (or lockfile-inferred install) + `lint`/`test`/`build`. Zero cloud WIF variables or `.factory/verdicts/` commits required.
  - **`git_flow.ci_gate: verdict-gate` (Explicit Opt-In):** Splits zero-WIF `l1-ci` from WIF `verify-verdict` (SHA-bound maintainer approval on protected paths, AI-bridge/PII hygiene, CI-executed `commands.e2e` from `base_ref`, informational-only PR verdicts, and `if: always()` Janitor teardown for `cloud-run`, `custom`, or `gke`).

## Quickstart
```bash
./build.sh --check packs/generic
./build.sh --release-kit packs/generic --out /tmp/generic-kit
python3 core-gcp-fde/scripts/factory_onboard.py scan --repo /path/to/repo --pack generic --roster-preset lean --emit-draft /tmp/factory-draft.yaml
python3 core-gcp-fde/scripts/factory_onboard.py summary --profile /tmp/factory-draft.yaml --repo /path/to/repo
python3 core-gcp-fde/scripts/factory_onboard.py emit --repo /path/to/repo --profile /tmp/factory-draft.yaml --dry-run
python3 core-gcp-fde/scripts/factory_onboard.py validate --repo /path/to/repo
```
