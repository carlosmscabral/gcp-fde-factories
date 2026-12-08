"""Opinionated Vertex AI-first harness and per-role model routing presets (ADR-006, ADR-025).

Every built-in preset uses Scion generic tier aliases (`small`, `medium`, `large`, `extra-large`)
and `thinking_level` (`0-100`) with zero hardcoded model IDs so concrete models evolve with
upstream Scion releases. `cross-vendor` (Gemini writes, Claude on Vertex reviews) is the
recommended default for maximum independence. `cross-model` (1P Gemini `extra-large` author vs
`medium` reviewer) provides a zero-hardcode first-party fallback when partner models are blocked.
The module fails closed on Claude without Model Garden opt-in (INV-10) and on any reviewer that
shares the author model family or vendor (`scripts/lib/model_family.py`, INV-24).
"""
from __future__ import annotations

from typing import Any

from scripts.lib.model_family import (
    REVIEWER_ROLES,
    check_review_diversity,
    format_claude_enablement_steps,
    load_model_catalog,
    resolve_model,
)
from scripts.lib.onboard_roles import normalize_overlay_role, resolve_effective_roster

# Recommended platform default shown in onboarding, docs, and pre-hub readiness checks.
RECOMMENDED_DIVERSITY_PROFILE = "cross-vendor"

# Roles that receive the isolated heavy tester image when toolchain.tester_dockerfile is declared.
HEAVY_TESTER_ROLES = frozenset({"qa-tester", "test-engineer"})

# Releases before ADR-025 emitted this reviewer spec for `cross-model`. Upstream maps `large`
# to the same model family as `extra-large`, so re-emit upgrades untouched copies to `medium`.
LEGACY_CROSS_MODEL_REVIEWER = {"harness": "antigravity-vertex", "model": "large", "thinking_level": 100}


def _preset_routing(diversity_profile: str) -> dict[str, dict[str, Any]]:
    """Returns the zero-hardcode semantic-tier routing preset for one diversity profile."""
    xl = {"harness": "antigravity-vertex", "model": "extra-large", "thinking_level": 100}
    doc_writer = {"harness": "antigravity-vertex", "model": "medium", "thinking_level": 50}
    kaizen = {"harness": "antigravity-vertex", "model": "extra-large", "thinking_level": 75}
    if diversity_profile == "cross-vendor":
        reviewer = {"harness": "claude-vertex", "model": "large", "thinking_level": 75}
    elif diversity_profile == "cross-model":
        # 1P Gemini fallback: `medium` resolves to another model family than `extra-large` with zero hardcoded IDs.
        reviewer = {"harness": "antigravity-vertex", "model": "medium", "thinking_level": 100}
    else:
        return {"default": dict(xl), "doc-writer": doc_writer}
    return {
        "default": dict(xl),
        "developer": dict(xl),
        "architect": dict(xl),
        "code-reviewer": dict(reviewer),
        "security-auditor": dict(reviewer),
        "kaizen-analyst": kaizen,
        "doc-writer": doc_writer,
    }


def build_default_harnesses_and_routing(
    diversity_profile: str,
    raw_harnesses: dict[str, Any] | None = None,
    raw_routing: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Builds the Vertex AI-first harnesses config and the gated per-role model_routing."""
    in_h = raw_harnesses if isinstance(raw_harnesses, dict) else {}
    claude_enabled = bool(in_h.get("claude_model_garden_enabled", False))
    claude_region = str(in_h.get("vertex_claude_region") or "global")

    if diversity_profile == "cross-vendor" and not claude_enabled:
        raise ValueError(
            "diversity_profile 'cross-vendor' requires harnesses.claude_model_garden_enabled: true. "
            + format_claude_enablement_steps(region=claude_region)
        )

    harnesses: dict[str, Any] = {
        "default": str(in_h.get("default") or "antigravity-vertex"),
        "claude_model_garden_enabled": claude_enabled,
        "vertex_gemini_location": str(in_h.get("vertex_gemini_location") or "global"),
        "vertex_claude_region": claude_region,
    }

    merged = _preset_routing(diversity_profile)
    if isinstance(raw_routing, dict):
        for role, spec in raw_routing.items():
            if isinstance(spec, dict) and spec.get("harness") and spec.get("model"):
                merged[str(role)] = dict(spec)

    if not claude_enabled:
        if harnesses["default"] == "claude-vertex":
            raise ValueError(
                "harnesses.default 'claude-vertex' requires harnesses.claude_model_garden_enabled: true. "
                + format_claude_enablement_steps(region=claude_region)
            )
        claude_roles = sorted(r for r, spec in merged.items() if spec.get("harness") == "claude-vertex")
        if claude_roles:
            raise ValueError(
                f"model_routing roles {claude_roles} use 'claude-vertex' while "
                "harnesses.claude_model_garden_enabled is false. "
                + format_claude_enablement_steps(region=claude_region)
            )

    diversity_errors = check_review_diversity(diversity_profile, harnesses, merged)
    if diversity_errors:
        raise ValueError(" | ".join(diversity_errors))
    return harnesses, merged


def upgrade_legacy_reviewer_specs(
    diversity_profile: str, routing: dict[str, Any] | None
) -> tuple[dict[str, Any], list[str]]:
    """Upgrades untouched pre-ADR-025 `cross-model` reviewer specs (`large`) to `medium`.

    Customized reviewer specs stay unchanged so the gate still reports a real collision.
    """
    out = dict(routing) if isinstance(routing, dict) else {}
    if diversity_profile != "cross-model" or not out:
        return out, []
    notes: list[str] = []
    preset = _preset_routing("cross-model")
    for role in REVIEWER_ROLES:
        if out.get(role) == LEGACY_CROSS_MODEL_REVIEWER:
            out[role] = dict(preset[role])
            notes.append(
                f"model_routing.{role}: upgraded the legacy same-family 'large' reviewer to "
                f"tier '{preset[role]['model']}' (ADR-025)"
            )
    return out, notes


def effective_routing(raw: dict[str, Any]) -> tuple[str, dict[str, Any], dict[str, dict[str, Any]]]:
    """Returns the diversity profile, harnesses, and gated routing for one factory config.

    The preset fills every role that the config omits, so a minimal factory.yaml still spawns
    reviewers on a distinct family or vendor. Raises ValueError on any routing violation.
    """
    diversity = str(raw.get("diversity_profile") or "cross-model")
    raw_h = raw.get("harnesses") if isinstance(raw.get("harnesses"), dict) else None
    raw_r = raw.get("model_routing") if isinstance(raw.get("model_routing"), dict) else None
    harnesses, routing = build_default_harnesses_and_routing(diversity, raw_harnesses=raw_h, raw_routing=raw_r)
    return diversity, harnesses, routing


def validate_factory_routing(raw: dict[str, Any]) -> list[str]:
    """Returns every routing error of one factory.yaml mapping.

    Stage 03 and `factory_onboard.py validate` share this check so both fail closed alike.
    """
    try:
        effective_routing(raw)
    except ValueError as exc:
        return list(dict.fromkeys(part.strip() for part in str(exc).split(" | ") if part.strip()))
    return []


def describe_spawn_routing(
    raw: dict[str, Any],
    role: str = "",
    *,
    harness_config_prefix: str = "",
) -> dict[str, Any]:
    """Returns the gated `scion start` model and harness-config arguments per role (ADR-025).

    Coordinators and eng-managers pass these exact values instead of picking models or
    assembling `-tester-` harness-config names manually. A role without an explicit entry
    inherits `default`. Uses the same effective roster as Stage 03: disabled roles are
    omitted from multi-role listings and fail closed with `gate: blocked` when queried
    explicitly via `--role` (H2, M1).
    """
    diversity, harnesses, routing = effective_routing(raw)
    aliases = load_model_catalog().get("tier_aliases") or {}
    pack = str(raw.get("pack") or "generic")
    tc = raw.get("toolchain") if isinstance(raw.get("toolchain"), dict) else {}
    has_tester_df = bool(tc.get("tester_dockerfile") or raw.get("heavy_test_binaries"))
    _, disabled_roles, _ = resolve_effective_roster(raw, pack=pack)
    disabled_set = set(disabled_roles)

    # Normalize routing keys once so pack-prefixed keys like sw-developer resolve identically to short roles (M1).
    normalized_routing: dict[str, dict[str, Any]] = {}
    for raw_key, spec in routing.items():
        norm_key = "default" if raw_key == "default" else normalize_overlay_role(raw_key, pack)
        normalized_routing[norm_key] = spec

    if role:
        norm_req = "default" if role == "default" else normalize_overlay_role(role, pack)
        if norm_req != "default" and norm_req in disabled_set:
            # Fail closed on explicitly queried disabled roles so coordinators never spawn omitted templates (H2).
            blocked_out: dict[str, Any] = {
                "diversity_profile": diversity,
                "autonomy": str(raw.get("autonomy") or "supervised"),
                "gate": "blocked",
                "reason": f"Role '{norm_req}' is disabled in factory roster.",
                "disabled": True,
                "role": norm_req,
                "roles": {},
            }
            if harness_config_prefix:
                blocked_out["harness_config_prefix"] = harness_config_prefix
            return blocked_out
        target_names = [role]
    else:
        target_names = sorted(normalized_routing)

    roles: dict[str, dict[str, Any]] = {}
    omitted_disabled: list[str] = []
    for name in target_names:
        norm_name = "default" if name == "default" else normalize_overlay_role(name, pack)
        if not role and norm_name != "default" and norm_name in disabled_set:
            omitted_disabled.append(norm_name)
            continue
        spec = normalized_routing.get(norm_name) or normalized_routing["default"]
        harness = str(spec.get("harness") or harnesses["default"])
        resolved = resolve_model(spec, harnesses["default"], aliases)
        entry: dict[str, Any] = {
            "harness": harness,
            "model": str(spec["model"]),
            "thinking_level": spec.get("thinking_level"),
            "resolved_model": resolved["model_id"],
            "family": resolved["family"],
            "source": "routing" if norm_name in normalized_routing else "default",
        }
        if harness_config_prefix:
            # Route qa-tester and test-engineer to the isolated heavy tester harness-config when declared.
            if norm_name in HEAVY_TESTER_ROLES and has_tester_df and harness == "antigravity-vertex":
                entry["harness_config"] = f"{harness_config_prefix}-tester-{harness}"
            else:
                entry["harness_config"] = f"{harness_config_prefix}-{harness}"
        roles[name] = entry
    out: dict[str, Any] = {
        "diversity_profile": diversity,
        "autonomy": str(raw.get("autonomy") or "supervised"),
        "gate": "pass",
        "roles": roles,
    }
    if omitted_disabled:
        out["disabled_roles"] = sorted(set(omitted_disabled))
    if harness_config_prefix:
        out["harness_config_prefix"] = harness_config_prefix
    return out
