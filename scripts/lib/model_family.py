"""Model family resolution, Claude enablement guidance, and the cross-model gate (ADR-025, INV-24).

Why: `cross-vendor` (Gemini writes, Claude on Vertex reviews) and `cross-model` (1P Gemini
across distinct model families) both forbid same-family author/reviewer pairs without
hardcoding model IDs into presets or customer repos. Scion tier aliases hide the concrete
model, so this module resolves tiers through `compat.yaml` `models.tier_aliases` (verified
against the pinned Scion binary by the L1 canary) and fails closed on every collision.

The module performs zero I/O at import time. It reads `compat.yaml` lazily on demand.
"""
from __future__ import annotations

import functools
import pathlib
import re
from typing import Any

AUTHOR_ROLES = ("default", "developer", "architect", "test-engineer")
REVIEWER_ROLES = ("code-reviewer", "security-auditor")
GATED_PROFILES = ("cross-model", "cross-vendor")

HARNESS_TYPES = {"antigravity-vertex": "antigravity", "claude-vertex": "claude"}
HARNESS_VENDORS = {"antigravity": "google", "claude": "anthropic"}
MODEL_VENDOR_PREFIXES = {"gemini": "google", "claude": "anthropic"}

KNOWN_TIER_ALIASES = frozenset({"small", "medium", "large", "extra-large"})
_ALIAS_SHORTHAND = {"s": "small", "m": "medium", "l": "large", "xl": "extra-large"}
_EFFORT_TOKENS = frozenset({"minimal", "low", "medium", "high", "max", "xhigh"})
_CHANNEL_TOKENS = frozenset({"preview", "exp", "experimental", "latest"})
_NUMERIC_TOKEN = re.compile(r"^\d+$")
_PUBLISHER_PREFIX = re.compile(r"^(?:.*/)?publishers/[^/]+/models/")
_MODEL_GARDEN_BASE = "https://console.cloud.google.com/vertex-ai/publishers/anthropic/model-garden"


def normalize_alias(value: str) -> str:
    """Returns the canonical tier alias for a spec value, or the lowercased value itself."""
    raw = str(value or "").strip().lower()
    return _ALIAS_SHORTHAND.get(raw, raw)


def model_family(model_id: str) -> str:
    """Returns the model family of a concrete model ID.

    Strips publisher paths, `@version` tags, and trailing effort, channel, and numeric tokens.
    Examples: `gemini-4-neon-high` -> `gemini-4-neon`, `claude-opus-5-5` -> `claude-opus`.
    """
    raw = _PUBLISHER_PREFIX.sub("", str(model_id or "").strip().lower()).split("@", 1)[0]
    tokens = [tok for tok in raw.split("-") if tok]
    while len(tokens) > 1 and (
        tokens[-1] in _EFFORT_TOKENS or tokens[-1] in _CHANNEL_TOKENS or _NUMERIC_TOKEN.match(tokens[-1])
    ):
        tokens.pop()
    return "-".join(tokens)


def model_vendor(model_id: str) -> str:
    """Returns the vendor of a concrete model ID from its first token, or `unknown`."""
    first = model_family(model_id).split("-", 1)[0]
    return MODEL_VENDOR_PREFIXES.get(first, "unknown")


def find_compat_path() -> pathlib.Path | None:
    """Finds `compat.yaml` in the catalog repo, a Release Kit, or the runtime image."""
    here = pathlib.Path(__file__).resolve()
    candidates: list[pathlib.Path] = []
    # Guard parents depth so a shallow copy of this module never raises IndexError.
    if len(here.parents) > 2:
        candidates.append(here.parents[2] / "compat.yaml")
    candidates.append(pathlib.Path("/opt/gcp-fde/compat.yaml"))
    return next((cand for cand in candidates if cand.is_file()), None)


@functools.lru_cache(maxsize=8)
def _read_models_block(path_str: str) -> dict[str, Any]:
    """Reads and caches the `models` block of one compat.yaml file."""
    import yaml  # Lazy import keeps module import free of third-party I/O dependencies.

    data = yaml.safe_load(pathlib.Path(path_str).read_text(encoding="utf-8"))
    models = data.get("models") if isinstance(data, dict) else None
    if not isinstance(models, dict):
        raise ValueError(f"{path_str} has no 'models' block (ADR-025).")
    return models


def load_model_catalog(compat_path: pathlib.Path | None = None) -> dict[str, Any]:
    """Returns the pinned `models` block (including `tier_aliases`) from compat.yaml."""
    path = compat_path or find_compat_path()
    if path is None:
        raise ValueError("compat.yaml was not found next to scripts/lib or at /opt/gcp-fde (ADR-025).")
    return dict(_read_models_block(str(path)))


def resolve_claude_review_model(compat_path: pathlib.Path | None = None) -> str:
    """Returns the concrete Claude model behind the `large` tier from compat.yaml."""
    models = load_model_catalog(compat_path)
    aliases = models.get("tier_aliases") if isinstance(models.get("tier_aliases"), dict) else {}
    claude_aliases = aliases.get("claude") if isinstance(aliases.get("claude"), dict) else {}
    model = str(claude_aliases.get("large") or models.get("claude_default") or "").strip()
    if not model:
        raise ValueError("compat.yaml lacks models.tier_aliases.claude.large and models.claude_default (INV-24).")
    return model


def claude_enablement_guidance(
    inference_project: str = "<inference-project-id>",
    *,
    region: str = "global",
    compat_path: pathlib.Path | None = None,
) -> dict[str, Any]:
    """Builds the explicit customer checklist to enable Claude on Vertex or pick 1P Gemini."""
    proj = inference_project.strip() or "<inference-project-id>"
    try:
        model_id = resolve_claude_review_model(compat_path)
        url = f"{_MODEL_GARDEN_BASE}/{model_id}?project={proj}"
    except ValueError:
        model_id = "claude (tier: large from compat.yaml)"
        url = f"{_MODEL_GARDEN_BASE}?project={proj}"
    steps = [
        f"1. Open Vertex AI Model Garden ({url}) on inference project '{proj}' and click Enable for Anthropic Claude.",
        f"2. If Org Policies block partner models, allow 'publishers/anthropic/models/*' on constraints/vertexai.allowedModels and required features on constraints/vertexai.allowedPartnerModelFeatures for '{proj}'.",
        f"3. Run `fde-factory doctor --mode pre-hub --inference-project {proj}` to verify live readiness, then set `harnesses.claude_model_garden_enabled: true` (region `{region}`) and continue.",
    ]
    fallback = (
        "If your organization restricts partner models, switch `diversity_profile` to `cross-model` "
        "(1P Vertex AI Gemini: `extra-large` author vs `medium` reviewer, zero hardcoded model IDs) "
        "or `single-family` (adds a mandatory human review warning on every PR)."
    )
    return {"model_id": model_id, "inference_project": proj, "region": region, "console_url": url, "steps": steps, "gemini_only_fallback": fallback}


def format_claude_enablement_steps(inference_project: str = "<inference-project-id>", *, region: str = "global") -> str:
    """Formats the Claude Model Garden enablement checklist into a single actionable message."""
    g = claude_enablement_guidance(inference_project, region=region)
    return " ".join([*g["steps"], g["gemini_only_fallback"]])


def resolve_model(spec: dict[str, Any], default_harness: str, tier_aliases: dict[str, Any]) -> dict[str, str]:
    """Resolves one routing spec to its concrete model ID, family, and vendor (fail-closed)."""
    harness = str(spec.get("harness") or default_harness)
    harness_type = HARNESS_TYPES.get(harness)
    if harness_type is None:
        raise ValueError(f"unknown harness '{harness}'")
    raw = str(spec.get("model") or "").strip()
    if not raw:
        raise ValueError(f"routing spec for harness '{harness}' has no model")
    alias = normalize_alias(raw)
    if alias in KNOWN_TIER_ALIASES:
        table = tier_aliases.get(harness_type) if isinstance(tier_aliases, dict) else None
        model_id = str((table or {}).get(alias) or "").strip()
        if not model_id:
            raise ValueError(f"tier '{raw}' has no mapping in compat.yaml models.tier_aliases.{harness_type}")
    else:
        model_id = raw
    vendor = model_vendor(model_id)
    harness_vendor = HARNESS_VENDORS[harness_type]
    if vendor not in ("unknown", harness_vendor):
        raise ValueError(f"model '{model_id}' (vendor {vendor}) does not match harness '{harness}' (vendor {harness_vendor})")
    return {"model": raw, "model_id": model_id, "family": model_family(model_id), "vendor": harness_vendor}


def _role_spec(role: str, routing: dict[str, Any]) -> dict[str, Any] | None:
    """Returns the routing spec for a role, falling back to `default`."""
    spec = routing.get(role)
    if not isinstance(spec, dict):
        spec = routing.get("default")
    return spec if isinstance(spec, dict) else None


def check_review_diversity(
    diversity_profile: str,
    harnesses: dict[str, Any],
    routing: dict[str, Any],
    tier_aliases: dict[str, Any] | None = None,
) -> list[str]:
    """Returns every cross-model or cross-vendor collision in an effective routing table."""
    if diversity_profile not in GATED_PROFILES:
        return []
    try:
        aliases = tier_aliases if tier_aliases is not None else load_model_catalog().get("tier_aliases") or {}
    except ValueError as exc:
        return [f"diversity_profile '{diversity_profile}' cannot be verified: {exc}"]
    default_harness = str((harnesses or {}).get("default") or "antigravity-vertex")
    errors: list[str] = []
    resolved: dict[str, dict[str, str]] = {}
    roles = [r for r in AUTHOR_ROLES if r == "default" or r in routing] + list(REVIEWER_ROLES)
    for role in roles:
        spec = routing.get(role) if role in REVIEWER_ROLES else _role_spec(role, routing)
        if not isinstance(spec, dict):
            errors.append(f"diversity_profile '{diversity_profile}' needs model_routing.{role} (ADR-025).")
            continue
        try:
            resolved[role] = resolve_model(spec, default_harness, aliases)
        except ValueError as exc:
            errors.append(f"model_routing.{role}: {exc} (fail closed, ADR-025).")
    key = "vendor" if diversity_profile == "cross-vendor" else "family"
    hint = (
        "route reviewer roles to harness 'claude-vertex' (recommended cross-vendor default) or switch diversity_profile to 'cross-model' for 1P Gemini"
        if key == "vendor"
        else "use a tier from another family (default: 'medium' with thinking_level 100), set an explicit model ID from another family, or upgrade to 'cross-vendor' (Gemini + Claude)"
    )
    for r_role in REVIEWER_ROLES:
        rev = resolved.get(r_role)
        clashes = [a for a in AUTHOR_ROLES if rev and a in resolved and resolved[a][key] == rev[key]]
        if not rev or not clashes:
            continue
        authors = ", ".join(f"model_routing.{a} '{resolved[a]['model_id']}'" for a in clashes)
        errors.append(
            f"diversity_profile '{diversity_profile}' violated: model_routing.{r_role} resolves to "
            f"'{rev['model_id']}' ({key} {rev[key]}), the same {key} as {authors}. "
            f"For model_routing.{r_role}, {hint} (ADR-025)."
        )
    return list(dict.fromkeys(errors))


def check_alias_table_drift(harness_type: str, observed: Any, tier_aliases: dict[str, Any] | None = None) -> str | None:
    """Compares a live or upstream `model_aliases` table with the pinned compat.yaml table."""
    pinned = (tier_aliases if tier_aliases is not None else load_model_catalog().get("tier_aliases") or {}).get(harness_type)
    if not isinstance(pinned, dict) or not isinstance(observed, dict):
        return None
    if {str(k): str(v) for k, v in observed.items()} != {str(k): str(v) for k, v in pinned.items()}:
        return (
            f"Scion harness '{harness_type}' model_aliases {dict(observed)} differ from compat.yaml "
            f"models.tier_aliases.{harness_type} {dict(pinned)}. Refresh compat.yaml (ADR-025)."
        )
    return None
