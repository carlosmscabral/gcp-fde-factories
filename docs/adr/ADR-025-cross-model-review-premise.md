# ADR-025: Cross-Model Review Premise and Fail-Closed Model-Family Gate

- **Status:** Accepted
- **Date:** 2026-12-03
- **Invariants:** [INV-09](../INVARIANTS.md#inv-09-vertex-ai-default-and-generic-model-tiers), [INV-24](../INVARIANTS.md#inv-24-cross-model-review-premise-and-fail-closed-model-family-gate)
- **Amends:** [ADR-006](ADR-006-vertex-ai-generic-tiers-and-fail-closed-claude.md)

## Context

The `cross-model` diversity profile promises an independent review. A model family that differs from the author model family reviews every change. Before this ADR, the Day-1 preset routed `developer` to the `extra-large` tier. It routed `code-reviewer` and `security-auditor` to the `large` tier.

Scion resolves tiers through the harness-config `model_aliases` table. In `v0.4.0-preview.4` and `v0.4.0-preview.5`, the `antigravity` table maps `large` to `gemini-4-neon-medium` and `extra-large` to `gemini-4-neon-high`. Both IDs belong to one model family. Q-04 found this live (`Q04-B-F3`). The author ran on `gemini-4-neon-high`, and the reviewer ran on `gemini-4-neon-medium`.

Q-02 reviewed with `gemini-4-carbon-medium` only because the coordinator chose an explicit model by itself. The same preset gave two different results. A model choice by an LLM is not a control.

The guardrail said "distinct models from the same vendor". Two effort variants of one model satisfy that text. They do not give an independent review.

## Decision

1. **Premise.** If `diversity_profile` is `cross-model`, every reviewer role uses a model family that differs from every author role. If `diversity_profile` is `cross-vendor`, every reviewer role uses another vendor. `single-family` stays the explicit opt-out with a mandatory human review warning.
2. **Model family.** The model family is the model ID without the publisher path, the `@version` suffix, and trailing effort, channel, and numeric tokens. For example, `gemini-4-neon-high` and `gemini-4-neon-medium` are the family `gemini-4-neon`. `claude-opus-5-5` is the family `claude-opus`.
3. **Roles.** The author roles are `default`, `developer`, `architect`, and `test-engineer`. The `default` entry covers every role without its own routing entry. The reviewer roles are `code-reviewer` and `security-auditor`.
4. **Pinned alias table.** `compat.yaml` `models.tier_aliases` holds a copy of the upstream harness-config `model_aliases` for the pinned Scion binary. The gate resolves every tier through this table. If a tier has no pinned mapping, the gate fails closed.
5. **Reviewer pin.** The `cross-model` preset routes reviewer roles to the explicit model ID in `compat.yaml` `models.antigravity_reviewer_alt`. Authors keep the tiers, so author models still follow upstream Scion releases. `scion start --model` accepts explicit model IDs, so the pin uses an upstream primitive. An operator can override any reviewer with `model_routing.<role>.model`. The gate checks every override.
6. **Fail-closed enforcement points.**
   - `scripts/lib/model_routing.py` runs the gate on every routing build. This covers onboarding `emit`, the wizard, the Blueprint Summary, and the v1 hub-project emitter.
   - `factory_onboard.py validate` and the Stage 03 parser (`hub_project_parser.py`) share `validate_factory_routing()`.
   - The Stage 03 harness renderer refuses an upstream base harness-config whose `model_aliases` differ from the pinned table. The gated table is the table that runs.
   - `factory_onboard.py routing --role <role>` prints the gated `harness`, `model`, and `thinking_level`. Coordinators and eng-managers call it before every `scion start`. If it exits non-zero, they spawn nothing.
   - The L1 canary compares the pinned table with the CLI snapshot (offline) and with the embedded harness-configs of the pinned binary (`--live-scion`).
7. **Day-2 upgrade.** Re-emit replaces untouched legacy reviewer specs (`antigravity-vertex`, `large`, `100`) with the reviewer pin and records a note. Customized specs stay unchanged, so the gate still reports a real collision.

## Consequences

- Day-1 `cross-model` factories review with another model family. The current pin gives `gemini-4-neon` authors and `gemini-4-carbon` reviewers.
- A factory config with a same-family reviewer fails `validate`, Stage 03 `apply`, and the spawn resolver. The operator runs `factory_onboard.py emit` again or sets `model_routing.<role>.model` to another family.
- A Scion version bump must refresh `models.tier_aliases` and `models.antigravity_reviewer_alt` in every `compat.yaml` file together. The L1 canary fails until the table matches the new binary.
- The runtime image ships `/opt/gcp-fde/compat.yaml`, so the in-image gate resolves tiers without network access.
- Repo scaffolds that list reviewer routing (`packs/*/repo-scaffold/.factory/hub-project.yaml`) carry the reviewer pin. A test keeps them equal to `compat.yaml`.

## Live Qualification

Q-04 (`Q-2026-12-03-04`) found `Q04-B-F3` live on `scion v0.4.0-preview.5`. The next L2 or L3 round checks the fix live. In that round, `scion usage --by agent,model` must show a reviewer family that differs from the author family for the `S1` benchmark.

## Enforcement

- `scripts/lib/model_family.py`
- `scripts/lib/model_routing.py`
- `scripts/lib/onboard_validator.py`
- `scripts/lib/onboard_factory_v2.py`
- `scripts/lib/onboard_hub_config.py`
- `core-gcp-fde/scripts/factory_onboard.py`
- `deploy/03-hub-bootstrap/lib/hub_project_parser.py`
- `deploy/03-hub-bootstrap/lib/harness_renderer.py`
- `canaries/scion/check_cli_contract.py`
- `core-gcp-fde/images/base.Dockerfile`
- `core-gcp-fde/skills/gcp-fde-guardrails/SKILL.md`
- `packs/*/templates/coordinator/delta.md` and `packs/*/templates/eng-manager/delta.md`
- `compat.yaml`, `packs/*/compat.yaml`, and `schemas/compat.schema.json`
- `tests/onboarding/test_cross_model_family_gate.py`
