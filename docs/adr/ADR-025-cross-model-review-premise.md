# ADR-025: Vertex AI Default Routing, Cross-Vendor Bias, Zero-Hardcode Tiers, and Fail-Closed Model-Family Gate

- **Status:** Accepted (consolidates former ADR-006)
- **Date:** 2026-12-03 (Consolidated: 2026-12-04)
- **Invariants:** [INV-24](../INVARIANTS.md#inv-24-vertex-ai-default-routing-zero-hardcode-tiers-and-fail-closed-cross-model-gate)

## Context

Enterprise Google Cloud customers require billing consolidation, VPC Service Controls, and data residency through first-party Vertex AI rather than personal API keys.
Hardcoding concrete model version strings across templates, presets, or customer `.factory/` files creates rapid drift when upstream Scion advances.
Meanwhile, `cross-model` and `cross-vendor` profiles promise an independent review by a distinct model family or vendor. Live qualification (`Q04-B-F3`) exposed that mapping `extra-large` and `large` onto effort variants of one model (`gemini-4-neon-high` vs `gemini-4-neon-medium`) violated that premise.
Enabling `CLAUDE_CODE_USE_VERTEX=1` without `ANTHROPIC_VERTEX_PROJECT_ID` or Model Garden opt-in also causes silent failures inside Claude containers.

## Decision

1. **Default all harnesses to first-party Vertex AI with zero static API keys:**
   - `core-gcp-fde/harness-configs/antigravity-vertex.yaml` sets `auth_selected_type: vertex-ai`, `GOOGLE_GENAI_USE_VERTEXAI=true`, and `GOOGLE_CLOUD_LOCATION` (`harnesses.vertex_gemini_location`, default `global`).
   - `core-gcp-fde/harness-configs/claude-vertex.yaml` sets `CLAUDE_CODE_USE_VERTEX=1`, `CLOUD_ML_REGION` (`harnesses.vertex_claude_region`, default `global`), and derives `ANTHROPIC_VERTEX_PROJECT_ID` deterministically from `inference_project_id`.
   - If `cross-vendor` or any `claude-vertex` role is configured while `harnesses.claude_model_garden_enabled` is `false`, `scripts/lib/model_routing.py` and `deploy/03-hub-bootstrap/parse_hub_project.py` fail closed.
2. **Enforce the cross-vendor / cross-model review premise with zero hardcoded model strings:**
   - **Recommended default (`cross-vendor`):** Author roles (`default`, `developer`, `architect`, `test-engineer`) use `antigravity-vertex` `extra-large`. Reviewer roles (`code-reviewer`, `security-auditor`) use `claude-vertex` `large`.
   - **First-party Gemini fallback (`cross-model`):** Author roles use `antigravity-vertex` `extra-large`. Reviewer roles use `antigravity-vertex` `medium` (`thinking_level: 100`), resolving to a distinct Gemini family.
   - **Explicit opt-out (`single-family`):** Allowed with a mandatory human review warning in pull requests.
   - Effort variants of one model (`-high`, `-medium`, `-low`) belong to one model family.
3. **Verify Claude Model Garden readiness at `$0` and pin aliases for offline gating:**
   - `scripts/lib/doctor_claude.py` verifies Vertex AI Model Garden Claude availability at zero tokens (`$0`) alongside Org Policies (`constraints/vertexai.allowedModels`, `constraints/vertexai.allowedPartnerModelFeatures`). Onboarding pauses with a 3-step enablement checklist when Claude is unavailable or lets the operator choose `cross-model`.
   - Root `compat.yaml` `models.tier_aliases` pins upstream Scion harness `model_aliases` (verified against the pinned binary by `canaries/scion/check_cli_contract.py --live-scion`).
4. **Enforce the model-family gate fail-closed across four points:**
   - `scripts/lib/model_family.py` and `scripts/lib/model_routing.py` reject collisions during onboarding, `factory_onboard.py validate`, Stage 03 parsing/harness rendering, and `python3 /opt/gcp-fde/factory_onboard.py routing --repo . --role <role>` (called by Coordinators before every `scion start`).

## Consequences

- Every built-in preset and scaffold stays free of hardcoded model IDs while guaranteeing vendor or family independence between authors and reviewers.
- Misconfigured Claude Model Garden setups or upstream tier-alias collisions fail fast before provisioning or spawning reviewers.

## Enforcement

- `compat.yaml`
- `core-gcp-fde/harness-configs/antigravity-vertex.yaml`
- `core-gcp-fde/harness-configs/claude-vertex.yaml`
- `scripts/lib/model_family.py`
- `scripts/lib/model_routing.py`
- `scripts/lib/doctor_claude.py`
- `core-gcp-fde/scripts/factory_onboard.py`
- `deploy/03-hub-bootstrap/parse_hub_project.py`
- `deploy/03-hub-bootstrap/lib/hub_project_parser.py`
- `deploy/03-hub-bootstrap/lib/harness_renderer.py`
- `canaries/scion/check_cli_contract.py`
- `tests/onboarding/test_cross_model_family_gate.py`
