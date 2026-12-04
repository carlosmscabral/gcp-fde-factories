"""Public Vertex AI list-price estimator for Kaizen unit economics (ADR-023, ADR-026).

This module loads per-1M-token public rates from core-gcp-fde/data/model-pricing.yaml.
The lookup normalizes Vertex AI model paths and accepts exact keys, aliases, effort tiers
(-low, -medium, -high), or date/version suffixes only. It rejects unrelated SKU siblings
such as -lite or -image, avoids double-counting Scion subset buckets (reasoning and
cache_write_1h), and flags partial pricing when any billable bucket is missing.
"""
from __future__ import annotations

import pathlib
import re
from typing import Any

import yaml

PRICING_BASIS = "public_list_estimate_not_invoice"
_ONE_MILLION = 1_000_000.0
_VERTEX_PREFIX_MARKER = "/models/"
# Allow effort-tier (-low/-medium/-high) and date/version suffixes while rejecting SKU siblings (-lite/-image).
_VERSION_SUFFIX_RE = re.compile(
    r"^(?:(?:-(?:low|medium|high))?(?:-\d{3,8}|-preview-\d{2}-\d{2}|-exp-\d{2}-\d{2})|-(?:low|medium|high))$"
)


def default_pricing_path() -> pathlib.Path | None:
    """Resolves the bundled public list-price rate card inside the repo or /opt/gcp-fde."""
    here = pathlib.Path(__file__).resolve()
    candidates: list[pathlib.Path] = [pathlib.Path("/opt/gcp-fde/data/model-pricing.yaml")]
    if len(here.parents) > 2:
        candidates.insert(0, here.parents[2] / "core-gcp-fde" / "data" / "model-pricing.yaml")
    if len(here.parents) > 1:
        candidates.append(here.parents[1] / "data" / "model-pricing.yaml")
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def load_pricing_card(pricing_path: pathlib.Path | None = None) -> dict[str, Any]:
    """Loads and normalizes the YAML rate card, returning an empty card when no file exists."""
    resolved = pricing_path or default_pricing_path()
    empty: dict[str, Any] = {
        "pricing_basis": PRICING_BASIS,
        "effective_date": "1970-01-01",
        "models": {},
        "aliases": {},
    }
    if resolved is None or not resolved.is_file():
        return empty

    raw = yaml.safe_load(resolved.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Pricing rate card '{resolved}' must contain a YAML mapping.")
    models_raw = raw.get("models")
    if not isinstance(models_raw, dict):
        raise ValueError(f"Pricing rate card '{resolved}' must define a 'models' mapping.")

    models: dict[str, dict[str, float]] = {}
    for model_key, rates in models_raw.items():
        if not isinstance(rates, dict):
            continue
        parsed_rates: dict[str, float] = {}
        for bucket in ("input", "output", "cache_read", "cache_write", "cache_write_1h"):
            val = rates.get(bucket)
            if isinstance(val, (int, float)) and not isinstance(val, bool) and val >= 0:
                parsed_rates[bucket] = float(val)
        if parsed_rates:
            models[str(model_key).strip().lower()] = parsed_rates

    raw_aliases = raw.get("aliases")
    aliases = (
        {str(k).strip().lower(): str(v).strip().lower() for k, v in raw_aliases.items() if str(k).strip() and str(v).strip()}
        if isinstance(raw_aliases, dict)
        else {}
    )
    return {
        "pricing_basis": PRICING_BASIS,
        "effective_date": str(raw.get("effective_date") or "1970-01-01").strip(),
        "models": models,
        "aliases": aliases,
    }


def normalize_model_name(model_id: str | None) -> str:
    """Strips Vertex AI publisher paths and @revision suffixes to produce a lowercase model key."""
    text = str(model_id or "").strip().lower()
    if not text:
        return ""
    if _VERTEX_PREFIX_MARKER in text:
        text = text.rsplit(_VERTEX_PREFIX_MARKER, 1)[-1]
    if "@" in text:
        text = text.split("@", 1)[0]
    return text.strip()


def lookup_model_rates(model_id: str | None, pricing_card: dict[str, Any]) -> dict[str, float] | None:
    """Matches model_id via exact key, alias, effort tier, or version suffix only (H4, ADR-026)."""
    norm = normalize_model_name(model_id)
    if not norm:
        return None
    models = pricing_card.get("models")
    aliases = pricing_card.get("aliases") if isinstance(pricing_card.get("aliases"), dict) else {}
    if not isinstance(models, dict):
        return None
    if norm in aliases and aliases[norm] in models:
        return models[aliases[norm]]
    if norm in models:
        return models[norm]

    for key in sorted(models, key=len, reverse=True):
        if norm.startswith(key) and _VERSION_SUFFIX_RE.fullmatch(norm[len(key):]):
            return models[key]
    return None


def opt_nonneg_int(value: Any) -> int | None:
    """Returns a non-negative integer for whole-number token counts, or None when unmeasured (L6)."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int) and value >= 0:
        return value
    if isinstance(value, float) and value.is_integer() and value >= 0:
        return int(value)
    return None


def estimate_row_cost_usd(
    model_id: str | None,
    tokens: dict[str, Any] | None,
    pricing_card: dict[str, Any],
) -> tuple[float | None, bool, bool, str | None]:
    """Estimates USD list cost for one Track 1 usage row without double-counting subsets.

    Returns (estimated_cost_usd_or_None, model_was_priced, cost_is_partial, anomaly_note).
    Scion defines input as uncached input (pkg/telemetrycontract/usage_event.go), reasoning as a
    subset of output, and cache_write_1h as a subset of cache_write (handlers_usage_read.go §3.1).
    """
    rates = lookup_model_rates(model_id, pricing_card)
    if rates is None:
        return None, False, True, None
    if not isinstance(tokens, dict):
        return None, True, True, None

    in_tok = opt_nonneg_int(tokens.get("input"))
    out_tok = opt_nonneg_int(tokens.get("output"))
    cr_tok = opt_nonneg_int(tokens.get("cache_read"))
    cw_tok = opt_nonneg_int(tokens.get("cache_write"))
    cw1h_tok = opt_nonneg_int(tokens.get("cache_write_1h"))
    unknown_ev = tokens.get("unknown_events")

    if all(v is None for v in (in_tok, out_tok, cr_tok, cw_tok, cw1h_tok)):
        return None, True, True, None

    # Flag partial pricing if either core bucket (input/output) or any unknown_events counter is unmeasured (H1).
    partial = (in_tok is None) or (out_tok is None) or bool(isinstance(unknown_ev, dict) and any(unknown_ev.values()))
    note: str | None = None
    cost = 0.0

    if in_tok is not None:
        if "input" in rates:
            cost += (in_tok / _ONE_MILLION) * rates["input"]
        elif in_tok > 0:
            partial = True
    if out_tok is not None:
        if "output" in rates:
            cost += (out_tok / _ONE_MILLION) * rates["output"]
        elif out_tok > 0:
            partial = True
    if cr_tok is not None and cr_tok > 0:
        if "cache_read" in rates:
            cost += (cr_tok / _ONE_MILLION) * rates["cache_read"]
        else:
            partial = True

    # Never invent a Gemini cache_write rate when the rate card intentionally omits cache_write (H5).
    if cw_tok is not None and cw1h_tok is not None:
        if cw1h_tok > cw_tok:
            partial = True
            note = f"Row for '{normalize_model_name(model_id)}' reported cache_write_1h > cache_write. Marked partial."
        if "cache_write" in rates:
            billed_1h = min(cw1h_tok, cw_tok)
            billed_5m = max(0, cw_tok - billed_1h)
            cost += (billed_5m / _ONE_MILLION) * rates["cache_write"]
            cost += (billed_1h / _ONE_MILLION) * rates.get("cache_write_1h", rates["cache_write"])
        elif cw_tok > 0 or cw1h_tok > 0:
            partial = True
    elif cw_tok is not None and cw_tok > 0:
        if "cache_write" in rates:
            cost += (cw_tok / _ONE_MILLION) * rates["cache_write"]
        else:
            partial = True
    elif cw1h_tok is not None and cw1h_tok > 0:
        if "cache_write_1h" in rates or "cache_write" in rates:
            cost += (cw1h_tok / _ONE_MILLION) * rates.get("cache_write_1h", rates["cache_write"])
        else:
            partial = True

    return round(cost, 6), True, partial, note
