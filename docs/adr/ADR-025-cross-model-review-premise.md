# ADR-025: Cross-Vendor Default Bias, Zero-Hardcode Tiers, and Fail-Closed Model-Family Gate

- **Status:** Accepted
- **Date:** 2026-12-03
- **Invariants:** [INV-09](../INVARIANTS.md#inv-09-vertex-ai-default-and-generic-model-tiers), [INV-10](../INVARIANTS.md#inv-10-fail-closed-claude-on-vertex-preflight), [INV-24](../INVARIANTS.md#inv-24-cross-model-review-premise-and-fail-closed-model-family-gate)
- **Amends:** [ADR-006](ADR-006-vertex-ai-generic-tiers-and-fail-closed-claude.md)

## Context

The `cross-model` and `cross-vendor` profiles promise an independent review. A different model family or vendor reviews every change. Before this ADR, the first-party `cross-model` preset routed `developer` to `extra-large` and routed `code-reviewer` and `security-auditor` to `large`.

Scion resolves tiers through the harness-config `model_aliases` table. In `v0.4.0-preview.4` and `v0.4.0-preview.5`, the `antigravity` table maps `large` to `gemini-4-neon-medium` and `extra-large` to `gemini-4-neon-high`. Both IDs belong to one model family. Q-04 found this live (`Q04-B-F3`). The author ran on `gemini-4-neon-high`, and the reviewer ran on `gemini-4-neon-medium`.

Hardcoding concrete model strings inside presets or customer `.factory/` files would break `INV-09`. Those strings age fast when upstream Scion advances. Meanwhile, `cross-vendor` (Gemini writes via `antigravity-vertex` `extra-large`, Claude reviews via `claude-vertex` `large`) keeps zero hardcoded model IDs and gives real vendor independence.

## Decision

1. **Premise.** If `diversity_profile` is `cross-vendor`, every reviewer role uses another vendor than every author role. If `diversity_profile` is `cross-model`, every reviewer role uses another model family than every author role. `single-family` stays the explicit opt-out with a mandatory human review warning.
2. **Recommended bias with guided Claude opt-in.** The platform recommends `cross-vendor` (Gemini `extra-large` writes, Claude `large` on Vertex AI Model Garden reviews). Onboarding surfaces this bias in `/grill-me`, the interactive wizard, Blueprint Summary, and docs. If Organization Policies block Claude or Model Garden lacks opt-in, onboarding pauses with a 3-step checklist. The checklist lists the Model Garden URL, both Vertex Organization Policies, and `fde-factory doctor --mode pre-hub`. Customers who restrict partner models can switch explicitly to first-party `cross-model` or `single-family`.
3. **Zero hardcoded model strings in presets.** Every built-in preset uses Scion generic tiers only:
   - `cross-vendor` (recommended): author roles use `antigravity-vertex` `extra-large`. Reviewer roles use `claude-vertex` `large`.
   - `cross-model` (first-party Gemini fallback): author roles use `antigravity-vertex` `extra-large`. Reviewer roles use `antigravity-vertex` `medium` (`thinking_level: 100`). Under pinned Scion aliases, `extra-large` and `medium` resolve to distinct Gemini families. Operators can still override `model_routing.<role>.model` explicitly when needed.
4. **Model family rule.** The model family is the concrete model ID without the publisher path, the `@version` suffix, and trailing effort, channel, and numeric tokens. Effort variants of one model (for example `gemini-4-neon-high` and `gemini-4-neon-medium`) belong to one family.
5. **Pinned alias table for offline gating.** `compat.yaml` `models.tier_aliases` holds a copy of the upstream Scion harness-config `model_aliases`. The gate resolves every tier through this table and fails closed on unknown tiers or vendor mismatches. The L1 canary checks the table against the CLI snapshot (offline) and against the embedded harness-configs of the pinned Scion binary (`--live-scion`).
6. **Fail-closed enforcement points.**
   - `scripts/lib/model_routing.py` runs the gate on every routing build (onboarding `emit`, wizard, Blueprint Summary, and legacy v1 emitter).
   - `factory_onboard.py validate` and the Stage 03 parser (`hub_project_parser.py`) share `validate_factory_routing()`.
   - The Stage 03 harness renderer refuses an upstream base whose `model_aliases` differ from `compat.yaml`.
   - `factory_onboard.py routing --role <role>` prints the gated `harness`, `model`, and `thinking_level`. Coordinators and eng-managers call it before every `scion start` and spawn nothing on non-zero exit.
   - `fde-factory doctor --mode pre-hub` and `post-hub` run a zero-token `$0` Vertex AI Claude readiness probe (`scripts/lib/doctor_claude.py`) alongside effective Organization Policy checks.
7. **Day-2 upgrade and shared Inference projects.** Re-emit replaces untouched legacy `cross-model` reviewer specs (`antigravity-vertex`, `large`, `100`) with tier `medium` (`100`). Stage 01 adds optional `existing_inference_predict_role_id`. Multiple factories or qualification runs can then share one persistent Inference project without custom role `409` or soft-delete collisions. `scripts/audit-silent-403.py` adds `--principal-filter` for shared projects.

## Consequences

- Zero hardcoded model version strings enter built-in presets or repo scaffolds. Every preset evolves automatically with upstream Scion releases (`INV-09`).
- Recommended `cross-vendor` factories gain true multi-vendor review (Google and Anthropic) with an automated `$0` pre-flight check before Stage 01 apply.
- Customers restricted to first-party Gemini stay unblocked via `cross-model` (`extra-large` vs `medium`), with transparent documentation of the tier trade-off and optional explicit per-role overrides.
- Same-family collisions fail `validate`, Stage 03 `apply`, and the spawn resolver.
- Shared or persistent Inference projects can serve multiple factories or live qualification runs at `$0` idle cost.

## Live Qualification

Q-04 (`Q-2026-12-03-04`) found `Q04-B-F3` live on `scion v0.4.0-preview.5`. Q-05 (`Q-2026-12-04-05`) checked `cross-vendor` live on both `BM-GENERIC-01` (Pass@1, 18.8 min) and `BM-ADK-01` (Pass@1, 7.05 min). Google `gemini-4-neon-high` wrote both PRs, and Anthropic `claude-opus-5-5` reviewed both blind on a shared persistent Inference project with zero hardcoded model IDs. Both topologies passed `fde-factory doctor` at `$0`, negative collision gates, `INV-18` with `0` unexpected denials, and `$0` teardown. Q-05 also fixed `Q05-F1` in `scripts/lib/doctor_gcp.py` for reused `existing_inference_predict_role_id`.

## Enforcement

- `scripts/lib/model_family.py`
- `scripts/lib/model_routing.py`
- `scripts/lib/doctor_claude.py`
- `scripts/lib/doctor_gcp.py`
- `scripts/lib/gcp_org_policies.py`
- `scripts/lib/onboard_tui.py`
- `scripts/lib/onboard_validator.py`
- `scripts/lib/onboard_factory_v2.py`
- `scripts/lib/onboard_hub_config.py`
- `core-gcp-fde/scripts/factory_onboard.py`
- `deploy/01-landing-zone/iam_inference.tf` and `deploy/01-landing-zone/variables.tf`
- `deploy/03-hub-bootstrap/lib/hub_project_parser.py` and `deploy/03-hub-bootstrap/lib/harness_renderer.py`
- `canaries/scion/check_cli_contract.py`
- `scripts/audit-silent-403.py` and `scripts/lib/silent_403.py`
- `core-gcp-fde/images/base.Dockerfile`
- `core-gcp-fde/skills/gcp-fde-guardrails/SKILL.md`
- `packs/*/templates/coordinator/delta.md` and `packs/*/templates/eng-manager/delta.md`
- `tests/onboarding/test_cross_model_family_gate.py`
