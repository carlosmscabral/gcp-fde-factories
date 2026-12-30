"""Unified PR and Issue cost estimation engine for zero-token Kaizen reporting (ADR-023, ADR-026).

This module consolidates Vertex AI public list-price rate-card lookup, nullable Track 1 token
aggregation, per-work-item rollup, and Markdown PR comment rendering into one cohesive unit.
It preserves null buckets without fabricating zero USD and matches effort-tier suffixes
(-low, -medium, -high) while rejecting unrelated SKU siblings (-lite, -image).
"""
from __future__ import annotations

import json
import pathlib
import re
from typing import Any

import yaml

from scripts.lib.io_utils import ISSUE_CLOSING_KEYWORDS_PATTERN, ISSUE_REF_KEYWORDS_PATTERN, parse_iso_utc, safe_nonneg_int
from scripts.lib.kaizen_repo_sources import clean_token_str, count_pr_review_rounds

PRICING_BASIS = "public_list_estimate_not_invoice"
PR_COST_COMMENT_MARKER = "<!-- scion-factory-cost -->"
_GH_SLUG_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
_ONE_MILLION = 1_000_000.0
_VERTEX_PREFIX_MARKER = "/models/"
# Allow effort-tier (-low/-medium/-high) and date/version suffixes while rejecting SKU siblings (-lite/-image).
_VERSION_SUFFIX_RE = re.compile(
    r"^(?:(?:-(?:low|medium|high))?(?:-\d{3,8}|-preview-\d{2}-\d{2}|-exp-\d{2}-\d{2})|-(?:low|medium|high))$"
)
BUCKETS: tuple[str, ...] = ("build", "review", "rework", "eval_deploy", "other")
PHASE_TO_BUCKET: dict[str, str] = {
    "build": "build", "review": "review", "rework": "rework",
    "security": "eval_deploy", "qa": "eval_deploy", "eval": "eval_deploy", "deploy": "eval_deploy",
}
WORK_ITEM_PATTERN = (
    r"^(?:issue|pr)-[1-9]\d{0,9}$"
    r"|^wave-\d{1,4}-[a-z0-9]{1,16}$"
    r"|^(?:daily-)?kaizen-(?:[0-9]{8}|[0-9]{4}-[0-9]{2}-[0-9]{2})$"
    r"|^v\d+-rc\d+-deploy$"
)
WORK_ITEM_RE = re.compile(WORK_ITEM_PATTERN, re.ASCII)
_ASCII_POS_INT_RE = re.compile(r"^[1-9]\d{0,9}$")
_ISSUE_ANCHOR_RE = re.compile(r"^issue-([1-9]\d{0,9})$")
_PR_ANCHOR_RE = re.compile(r"^pr-([1-9]\d{0,9})$")
_CLOSING_ISSUE_RE = re.compile(rf"\b(?:{ISSUE_CLOSING_KEYWORDS_PATTERN})\s*(?::\s*|\s+)#([1-9]\d{{0,9}})\b", re.IGNORECASE)
_REF_ISSUE_RE = re.compile(rf"\b(?:{ISSUE_REF_KEYWORDS_PATTERN})\s*(?::\s*|\s+)#([1-9]\d{{0,9}})\b", re.IGNORECASE)
_BRANCH_ISSUE_RE = re.compile(r"(?:^|/)issue-([1-9]\d{0,9})(?:[-_/]|$)|^(?:feat|fix|docs|chore|refactor|test|ci|perf|build)/([1-9]\d{0,9})(?:[-_/]|$)", re.IGNORECASE)
_STATUS_SEVERITY = {"unmeasured": 0, "calls_only": 1, "partial": 2, "stale": 3, "measured": 4}
_ALLOWED_STATUSES = frozenset(_STATUS_SEVERITY)
_MD_UNSAFE_RE = re.compile(r"[`|<>[\]@\r\n\\]")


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
    """Loads and normalizes the YAML rate card, returning an empty card when absent."""
    resolved = pricing_path or default_pricing_path()
    empty: dict[str, Any] = {"pricing_basis": PRICING_BASIS, "effective_date": "1970-01-01", "models": {}, "aliases": {}}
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
        parsed_rates = {
            bucket: float(val)
            for bucket in ("input", "output", "cache_read", "cache_write", "cache_write_1h")
            if isinstance((val := rates.get(bucket)), (int, float)) and not isinstance(val, bool) and val >= 0
        }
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
    """Strips Vertex AI publisher paths and @revision suffixes to produce a lowercase key."""
    text = str(model_id or "").strip().lower()
    if not text:
        return ""
    if _VERTEX_PREFIX_MARKER in text:
        text = text.rsplit(_VERTEX_PREFIX_MARKER, 1)[-1]
    if "@" in text:
        text = text.split("@", 1)[0]
    return text.strip()


def lookup_model_rates(model_id: str | None, pricing_card: dict[str, Any]) -> dict[str, float] | None:
    """Matches model_id via exact key, alias, effort tier, or version suffix only (ADR-026)."""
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
    """Returns a non-negative integer for whole-number token counts, or None when unmeasured."""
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
    """Estimates USD list cost for one Scion usage row without double-counting subsets.

    Returns (estimated_cost_usd_or_None, model_was_priced, cost_is_partial, anomaly_note).
    Scion defines cache_write_1h as a subset of cache_write and reasoning as a subset of output.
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

    partial = (in_tok is None) or (out_tok is None) or bool(isinstance(unknown_ev, dict) and any(unknown_ev.values()))
    note: str | None = None
    cost = 0.0
    for tok_val, rate_key, require_pos in ((in_tok, "input", False), (out_tok, "output", False), (cr_tok, "cache_read", True)):
        if tok_val is not None and (tok_val > 0 or not require_pos):
            if rate_key in rates:
                cost += (tok_val / _ONE_MILLION) * rates[rate_key]
            elif tok_val > 0:
                partial = True

    # Never invent a Gemini cache_write rate when the rate card omits cache_write.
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


_safe_int = safe_nonneg_int
_parse_iso_utc = parse_iso_utc


def _extract_summable_tokens(tokens: dict[str, Any] | None) -> tuple[int | None, bool]:
    """Returns (summable_tokens_or_None, row_has_null_bucket) preserving core-bucket nullity."""
    if not isinstance(tokens, dict):
        return None, True
    in_tok, out_tok = opt_nonneg_int(tokens.get("input")), opt_nonneg_int(tokens.get("output"))
    cr_tok, cw_tok = opt_nonneg_int(tokens.get("cache_read")), opt_nonneg_int(tokens.get("cache_write"))
    unknown_ev = tokens.get("unknown_events")
    has_unknown_map = isinstance(unknown_ev, dict) and any(unknown_ev.values())
    direct = opt_nonneg_int(tokens.get("summable_tokens"))
    known = [v for v in (in_tok, out_tok, cr_tok, cw_tok) if v is not None]
    summable = direct if direct is not None else (sum(known) if known else None)
    return summable, (summable is None) or (in_tok is None) or (out_tok is None) or has_unknown_map


def _index_prs(prs: list[dict[str, Any]]) -> tuple[dict[int, list[dict[str, Any]]], dict[int, dict[str, Any]]]:
    """Maps GitHub Issue and PR numbers to PR metadata using closing references and branch names."""
    by_issue: dict[int, list[dict[str, Any]]] = {}
    by_pr: dict[int, dict[str, Any]] = {}
    for pr in prs:
        if not isinstance(pr, dict) or (pr_num := opt_nonneg_int(pr.get("number"))) is None or pr_num < 1:
            continue
        by_pr[pr_num] = pr
        linked: set[int] = set()
        refs = pr.get("closingIssuesReferences")
        nodes = refs.get("nodes", []) if isinstance(refs, dict) else (refs if isinstance(refs, list) else [])
        for node in nodes:
            if isinstance(node, dict) and (num := opt_nonneg_int(node.get("number"))) and num >= 1:
                linked.add(num)
        body = str(pr.get("body") or "")
        linked.update(int(m.group(1)) for m in _CLOSING_ISSUE_RE.finditer(body))
        if not linked and len(body_refs := {int(m.group(1)) for m in _REF_ISSUE_RE.finditer(body)}) == 1:
            linked.update(body_refs)
        if not linked and (m_br := _BRANCH_ISSUE_RE.search(str(pr.get("headRefName") or ""))):
            linked.add(int(m_br.group(1) or m_br.group(2)))
        for iss in sorted(linked):
            by_issue.setdefault(iss, []).append(pr)
    return by_issue, by_pr


def resolve_auto_since(agents: list[dict[str, Any]], work_item: str, issue_num: int | None, pr_num: int | None) -> str:
    """Computes earliest YYYY-MM-DD creation date across matching labeled agents for --since auto."""
    target = work_item.strip().lower() or (f"issue-{issue_num}" if issue_num else (f"pr-{pr_num}" if pr_num else ""))
    dates: list[str] = []
    for ag in agents:
        labels = ag.get("labels") if isinstance(ag.get("labels"), dict) else {}
        wi = str(labels.get("work_item") or "").strip().lower()
        pr_lbl = str(labels.get("pr_number") or "").strip()
        if (target and wi == target) or (pr_num is not None and pr_lbl == str(pr_num)):
            created = str(ag.get("created") or "").strip()
            if len(created) >= 10 and created[4] == "-" and created[7] == "-":
                dates.append(created[:10])
    return min(dates) if dates else "7d"


class WorkItemAccumulator:
    """Accumulates nullable token buckets, model calls, and list-price cost for one work item."""

    def __init__(self) -> None:
        """Initializes empty per-phase token, call, null-presence, and cost accumulators."""
        self.tokens: dict[str, int] = {b: 0 for b in BUCKETS}
        self.known: dict[str, bool] = {b: False for b in BUCKETS}
        self.has_null: dict[str, bool] = {b: False for b in BUCKETS}
        self.calls_by_bucket: dict[str, int] = {b: 0 for b in BUCKETS}
        self.model_calls = self.error_calls = self.null_events = 0
        self.cost_sum = 0.0
        self.priced_rows = self.incomplete_cost_rows = 0
        self.window_clipped = False
        self.agents: set[str] = set()
        self.models: set[str] = set()
        self.review_agents: set[str] = set()
        self.labeled_prs: set[int] = set()

    def add(
        self, bucket: str, slug: str, model: str, calls: int, err_calls: int, null_ev: int,
        summable: int | None, row_has_null: bool, cost: float | None, cost_partial: bool,
        pr_lbl: int | None = None, window_clipped: bool = False,
    ) -> None:
        """Records one usage row while preserving null-bucket and partial-pricing signals."""
        self.model_calls += calls
        self.error_calls += err_calls
        self.null_events += null_ev
        self.calls_by_bucket[bucket] += calls
        self.window_clipped = self.window_clipped or window_clipped
        if slug:
            self.agents.add(slug)
        if model:
            self.models.add(model)
        if bucket == "review" and slug:
            self.review_agents.add(slug)
        if pr_lbl is not None and pr_lbl >= 1:
            self.labeled_prs.add(pr_lbl)
        if summable is not None:
            self.tokens[bucket] += summable
            self.known[bucket] = True
            if row_has_null or null_ev > 0:
                self.has_null[bucket] = True
        else:
            self.has_null[bucket] = True
        if cost is not None:
            self.cost_sum += cost
            self.priced_rows += 1
            if cost_partial:
                self.incomplete_cost_rows += 1
        else:
            self.incomplete_cost_rows += 1

    def bucket_val(self, bucket: str) -> int | None:
        """Returns summed tokens for bucket, None when all rows were unmeasured, or 0 when unused."""
        if self.known[bucket]:
            return self.tokens[bucket]
        return None if self.has_null[bucket] else 0

    def total_tokens(self) -> int | None:
        """Returns sum across all measured buckets, or None when zero buckets had measured tokens."""
        return sum(self.tokens[b] for b in BUCKETS if self.known[b]) if any(self.known.values()) else None

    def tokens_complete(self) -> bool:
        """Reports True only when at least one bucket is measured and zero null or clipped events exist."""
        return any(self.known.values()) and not (any(self.has_null.values()) or self.null_events > 0 or self.window_clipped)

    def status(self) -> str:
        """Derives Track 1 measurement_status without masking partial buckets or clipped windows."""
        has_known = any(self.known.values())
        has_missing = any(self.has_null.values()) or self.null_events > 0 or self.window_clipped
        if has_known and has_missing:
            return "partial"
        if has_known:
            return "measured"
        return "calls_only" if self.model_calls > 0 else "unmeasured"

    def rework_ratio(self) -> float | None:
        """Computes token rework share only when token coverage is complete."""
        if not self.tokens_complete():
            return None
        total, rework = self.total_tokens(), self.bucket_val("rework")
        return round(rework / total, 4) if (total and total > 0 and rework is not None) else None

    def rework_call_ratio(self) -> float | None:
        """Computes model-call rework share so calls_only runs retain honest rework visibility."""
        return round(self.calls_by_bucket["rework"] / self.model_calls, 4) if self.model_calls > 0 else None

    def cost_summary(self) -> tuple[float | None, str]:
        """Returns (estimated_cost_usd, pricing_completeness) accounting for partial and unpriced rows."""
        if self.priced_rows == 0:
            return None, "unmeasured"
        comp = "complete" if (self.incomplete_cost_rows == 0 and not self.window_clipped) else "partial"
        return round(self.cost_sum, 6), comp


def _worse_status(first: str, second: str) -> str:
    """Returns the more conservative measurement_status so upstream status cannot mask local gaps."""
    if first not in _STATUS_SEVERITY:
        return second if second in _STATUS_SEVERITY else "unmeasured"
    if second not in _STATUS_SEVERITY:
        return first
    return first if _STATUS_SEVERITY[first] <= _STATUS_SEVERITY[second] else second


def _build_work_item_entry(
    wi_key: str, acc: WorkItemAccumulator,
    prs_by_issue: dict[int, list[dict[str, Any]]], prs_by_num: dict[int, dict[str, Any]],
) -> dict[str, Any]:
    """Finalizes one attributed work_item rollup dictionary matching kaizen-snapshot.schema.json."""
    m_iss, m_pr = _ISSUE_ANCHOR_RE.match(wi_key), _PR_ANCHOR_RE.match(wi_key)
    issue_num = int(m_iss.group(1)) if m_iss else None
    pr_nums: set[int] = set(acc.labeled_prs) | ({int(m_pr.group(1))} if m_pr else set())
    linked_prs = list(prs_by_issue.get(issue_num, [])) if issue_num is not None else []
    pr_nums.update(int(p["number"]) for p in linked_prs)
    for pn in sorted(pr_nums):
        if pn in prs_by_num and prs_by_num[pn] not in linked_prs:
            linked_prs.append(prs_by_num[pn])
    # Take max of GitHub reviews and executed review-phase agents so PAT self-PR comments count accurately (Q02-F4).
    pr_rounds = sum(count_pr_review_rounds(p) for p in linked_prs) if linked_prs else None
    rev_agents = len(acc.review_agents)
    review_rounds = max(pr_rounds or 0, rev_agents) if (pr_rounds is not None or rev_agents > 0) else None
    est_cost, comp = acc.cost_summary()
    return {
        "work_item": wi_key, "issue_number": issue_num, "pr_numbers": sorted(pr_nums),
        "measurement_status": acc.status(), "tokens_complete": acc.tokens_complete(),
        "pricing_basis": PRICING_BASIS, "pricing_completeness": comp,
        "build_tokens": acc.bucket_val("build"), "review_tokens": acc.bucket_val("review"),
        "rework_tokens": acc.bucket_val("rework"), "eval_deploy_tokens": acc.bucket_val("eval_deploy"),
        "other_phase_tokens": acc.bucket_val("other"), "total_tokens": acc.total_tokens(),
        "model_calls": acc.model_calls, "error_calls": acc.error_calls,
        "phase_calls": dict(acc.calls_by_bucket), "review_rounds": review_rounds,
        "rework_ratio": acc.rework_ratio(), "rework_call_ratio": acc.rework_call_ratio(),
        "estimated_cost_usd": est_cost, "agents": sorted(acc.agents)[:40], "models": sorted(acc.models)[:20],
    }


def _is_standing_agent_identity(
    ag: dict[str, Any] | None,
    slug: str,
    standing_ids: set[str],
    standing_slugs: set[str],
) -> bool:
    """Identifies standing coordinators or Kaizen analysts from trusted Hub metadata, never work_item labels."""
    if ag is not None:
        for key in ("id",):
            val = str(ag.get(key) or "").strip().lower()
            if val and val in standing_ids:
                return True
        # Match template strictly against fixed standing patterns so one agent cannot contaminate a worker template (C4-3).
        tmpl = str(ag.get("template") or "").strip().lower()
        if tmpl and (
            tmpl == "coordinator"
            or tmpl.endswith("-coordinator")
            or tmpl.startswith("kaizen-")
            or "kaizen-analyst" in tmpl
        ):
            return True
        for key in ("slug", "name"):
            val = str(ag.get(key) or "").strip().lower()
            if not val:
                continue
            if val in standing_slugs:
                return True
            if val == "coordinator" or val.endswith("-coordinator") or val.startswith("kaizen-") or "kaizen-analyst" in val:
                return True
    norm_slug = slug.strip().lower()
    if norm_slug and (
        norm_slug in standing_slugs
        or norm_slug == "coordinator"
        or norm_slug.endswith("-coordinator")
        or norm_slug.startswith("kaizen-")
        or "kaizen-analyst" in norm_slug
    ):
        return True
    return False


def _format_overhead_bucket(acc: WorkItemAccumulator, slugs: set[str]) -> dict[str, Any]:
    """Serializes an overhead accumulator with nullable token/USD fields."""
    return {
        "summable_tokens": acc.total_tokens(),
        "model_calls": acc.model_calls,
        "error_calls": acc.error_calls,
        "estimated_cost_usd": acc.cost_summary()[0],
        "agent_count": len(slugs),
        "agent_slugs": sorted(acc.agents)[:40],
    }


def build_unit_economics(
    usage_payload: dict[str, Any] | None,
    agents: list[dict[str, Any]],
    prs: list[dict[str, Any]] | None = None,
    *,
    since: str = "7d",
    pricing_path: pathlib.Path | None = None,
    agents_status: str = "ok",
    usage_limit: int = 500,
    agents_count_limit: int = 500,
    standing_agent_ids: set[str] | None = None,
    standing_agent_slugs: set[str] | None = None,
) -> dict[str, Any] | None:
    """Joins agent-model usage rows with agent labels and PR metadata into a schema-valid rollup."""
    if not isinstance(usage_payload, dict):
        return None
    card = load_pricing_card(pricing_path)
    raw_rows = usage_payload.get("groups") if isinstance(usage_payload.get("groups"), list) else (
        usage_payload.get("rows") if isinstance(usage_payload.get("rows"), list) else []
    )
    by_id: dict[str, dict[str, Any]] = {}
    by_slug: dict[str, dict[str, Any]] = {}
    for ag in agents:
        if not isinstance(ag, dict):
            continue
        if aid := str(ag.get("id") or "").strip():
            by_id[aid] = ag
        for alt in (str(ag.get("slug") or "").strip(), str(ag.get("name") or "").strip()):
            if alt and alt not in by_slug:
                by_slug[alt] = ag
    prs_by_issue, prs_by_num = _index_prs(prs or [])
    win_since = _parse_iso_utc((usage_payload.get("window") or {}).get("since") if isinstance(usage_payload.get("window"), dict) else None)

    items: dict[str, WorkItemAccumulator] = {}
    overhead = WorkItemAccumulator()
    standing_overhead = WorkItemAccumulator()
    worker_overhead = WorkItemAccumulator()
    norm_standing_ids = {s.strip().lower() for s in (standing_agent_ids or set()) if s and s.strip()}
    norm_standing_slugs = {s.strip().lower() for s in (standing_agent_slugs or set()) if s and s.strip()}
    unpriced, attr_agents, unattr_agents, standing_agents, worker_unattr_agents = set(), set(), set(), set(), set()
    notes: list[str] = []
    unresolved_rows = invalid_wi_rows = clipped_agents = 0

    for row in raw_rows:
        if not isinstance(row, dict):
            continue
        aid, model_raw = str(row.get("agent_id") or "").strip(), str(row.get("model") or "").strip()
        calls, err_calls, null_ev = _safe_int(row.get("calls")), _safe_int(row.get("error_calls")), _safe_int(row.get("null_token_events"))
        tokens = row.get("tokens") if isinstance(row.get("tokens"), dict) else None
        summable, row_has_null = _extract_summable_tokens(tokens)
        row_cost, priced, cost_partial, row_note = estimate_row_cost_usd(model_raw, tokens, card)
        if model_raw and not priced:
            unpriced.add(normalize_model_name(model_raw) or model_raw)
        if row_note and row_note not in notes:
            notes.append(row_note)

        ag = by_id.get(aid) or by_slug.get(aid)
        if ag is None and (calls > 0 or summable is not None):
            unresolved_rows += 1
        created_utc = _parse_iso_utc((ag or {}).get("created"))
        clipped = bool(win_since and created_utc and created_utc < win_since)
        if clipped:
            clipped_agents += 1

        labels = ag.get("labels", {}) if isinstance(ag, dict) and isinstance(ag.get("labels"), dict) else {}
        slug = clean_token_str((ag or {}).get("slug") or (ag or {}).get("name") or aid, 80)
        # Validate work_item length and absence of CR/LF before normalizing or truncating (G9).
        wi_orig = labels.get("work_item")
        wi_str = wi_orig if isinstance(wi_orig, str) else ""
        wi_raw = wi_str.strip().lower()
        wi_has_crlf = ("\n" in wi_str) or ("\r" in wi_str)
        wi_valid = bool(wi_raw) and not wi_has_crlf and len(wi_raw) <= 64 and bool(WORK_ITEM_RE.fullmatch(wi_raw))
        phase = str(labels.get("work_phase") or "").strip().lower()
        pr_raw = str(labels.get("pr_number") or "").strip()
        pr_lbl = int(pr_raw) if _ASCII_POS_INT_RE.fullmatch(pr_raw) else None

        if wi_valid:
            attr_agents.add(slug or aid)
            items.setdefault(wi_raw, WorkItemAccumulator()).add(
                PHASE_TO_BUCKET.get(phase, "other"), slug, model_raw, calls, err_calls, null_ev,
                summable, row_has_null, row_cost, cost_partial, pr_lbl, clipped,
            )
        else:
            if wi_raw:
                invalid_wi_rows += 1
            unattr_agents.add(slug or aid or "unknown")
            overhead.add("other", slug, model_raw, calls, err_calls, null_ev, summable, row_has_null, row_cost, cost_partial, None, clipped)
            if _is_standing_agent_identity(ag, slug or aid, norm_standing_ids, norm_standing_slugs):
                standing_agents.add(slug or aid or "unknown")
                standing_overhead.add("other", slug, model_raw, calls, err_calls, null_ev, summable, row_has_null, row_cost, cost_partial, None, clipped)
            else:
                worker_unattr_agents.add(slug or aid or "unknown")
                worker_overhead.add("other", slug, model_raw, calls, err_calls, null_ev, summable, row_has_null, row_cost, cost_partial, None, clipped)

    by_wi = [_build_work_item_entry(k, items[k], prs_by_issue, prs_by_num) for k in sorted(items)]
    all_accs = [*items.values(), overhead]
    known_tok = [t for a in all_accs if (t := a.total_tokens()) is not None]
    known_usd = [c for a in all_accs if (c := a.cost_summary()[0]) is not None]
    truncated = bool(usage_payload.get("truncated", False)) or (len(raw_rows) >= usage_limit) or (len(agents) >= agents_count_limit)
    meta_incomplete = (agents_status != "ok") or truncated or (unresolved_rows > 0)

    local_st = (
        "partial" if (known_tok and (meta_incomplete or any(not a.tokens_complete() for a in all_accs if a.model_calls > 0 or a.total_tokens() is not None)))
        else ("measured" if known_tok else ("calls_only" if sum(a.model_calls for a in all_accs) > 0 else "unmeasured"))
    )
    up_st = str(usage_payload.get("measurement_status") or "").strip().lower()
    overall_st = _worse_status(up_st, local_st) if up_st in _STATUS_SEVERITY else local_st
    if _safe_int(usage_payload.get("stale_agents", 0)) > 0:
        overall_st = _worse_status(overall_st, "stale")
        notes.append("Upstream Scion reported stale_agents > 0 in this window.")
    if agents_status != "ok":
        notes.append(f"Agent label metadata was unavailable (status={agents_status}). Attribution is incomplete.")
    if truncated:
        notes.append("Usage or agent listing reached query limit. Narrow the time window or split queries.")
    if unresolved_rows > 0:
        notes.append(f"{unresolved_rows} usage row(s) had no matching agent metadata and fell into unattributed_overhead.")
    if invalid_wi_rows > 0:
        notes.append(f"{invalid_wi_rows} row(s) carried non-canonical work_item labels and routed to unattributed_overhead.")
    if clipped_agents > 0:
        notes.append(f"{clipped_agents} usage row(s) belong to agents created before the query window (window-clipped).")
    if unpriced:
        notes.append(f"Unpriced models left as null USD: {', '.join(sorted(unpriced)[:8])}.")

    tokens_complete = bool(known_tok) and (not meta_incomplete) and all(
        a.tokens_complete() for a in all_accs if (a.model_calls > 0 or a.total_tokens() is not None)
    )
    return {
        "window": clean_token_str(since, 32), "pricing_basis": PRICING_BASIS,
        "pricing_effective_date": card["effective_date"], "measurement_status": overall_st,
        "truncated": truncated,
        "totals": {
            "summable_tokens": sum(known_tok) if known_tok else None, "tokens_complete": tokens_complete,
            "model_calls": sum(a.model_calls for a in all_accs), "error_calls": sum(a.error_calls for a in all_accs),
            "estimated_cost_usd": round(sum(known_usd), 6) if known_usd else None,
            "attributed_work_items": len(by_wi), "attributed_agents": len(attr_agents), "unattributed_agents": len(unattr_agents),
        },
        "unattributed_overhead": _format_overhead_bucket(overhead, unattr_agents),
        "standing_coordinator_overhead": _format_overhead_bucket(standing_overhead, standing_agents),
        "unattributed_worker_overhead": _format_overhead_bucket(worker_overhead, worker_unattr_agents),
        "by_work_item": by_wi, "unpriced_models": sorted(unpriced)[:20], "source_notes": [n[:240] for n in notes[:12]],
    }


def select_work_item(
    unit_economics: dict[str, Any] | None, *, work_item: str = "", issue_number: int | None = None, pr_number: int | None = None,
) -> dict[str, Any] | None:
    """Finds one attributed work-item entry by canonical work_item, issue_number, or pr_number."""
    rows = (unit_economics or {}).get("by_work_item")
    if not isinstance(rows, list):
        return None
    target_wi = work_item.strip().lower()
    if target_wi:
        return next((r for r in rows if isinstance(r, dict) and str(r.get("work_item") or "").lower() == target_wi), None)
    if issue_number is not None:
        return next((r for r in rows if isinstance(r, dict) and r.get("issue_number") == issue_number), None)
    if pr_number is not None:
        return next((r for r in rows if isinstance(r, dict) and pr_number in (r.get("pr_numbers") or [])), None)
    return None


def validate_unit_economics_payload(ue: Any, schema_path: pathlib.Path | None) -> list[str]:
    """Validates a loaded unit_economics object against kaizen-snapshot.schema.json sub-schema."""
    if not isinstance(ue, dict):
        return ["unit_economics payload must be a JSON object."]
    if schema_path and schema_path.is_file():
        import jsonschema

        full_schema = json.loads(schema_path.read_text(encoding="utf-8"))
        ue_sub = (full_schema.get("properties") or {}).get("unit_economics")
        if isinstance(ue_sub, dict):
            sub_schema = {
                "$schema": full_schema.get("$schema", "https://json-schema.org/draft/2020-12/schema"),
                **({"$defs": full_schema["$defs"]} if isinstance(full_schema.get("$defs"), dict) else {}),
                **ue_sub,
            }
            validator = jsonschema.Draft202012Validator(sub_schema, format_checker=jsonschema.FormatChecker())
            return [
                f"{schema_path.name} [unit_economics.{'.'.join(str(p) for p in e.path) or '<root>'}]: {e.message}"
                for e in sorted(validator.iter_errors(ue), key=lambda err: list(err.path))
            ]
    return [] if isinstance(ue.get("by_work_item"), list) else ["unit_economics missing by_work_item list."]


def render_pr_unit_economics_markdown(item: dict[str, Any], *, pricing_effective_date: str = "") -> str:
    """Renders a Markdown-safe PR cost estimate table carrying <!-- scion-factory --> (INV-19)."""
    def _esc(raw: Any, max_len: int = 64) -> str:
        return _MD_UNSAFE_RE.sub("", " ".join(str(raw or "").split())[:max_len])

    def _fmt_tok(val: Any) -> str:
        parsed = opt_nonneg_int(val)
        return "—" if parsed is None else f"{parsed:,}"

    def _fmt_usd(val: Any) -> str:
        if val is None or isinstance(val, bool) or not isinstance(val, (int, float)) or val < 0:
            return "—"
        return f"${float(val):.4f}"

    safe_wi = _esc(item.get("work_item"), 64) or "unknown"
    raw_status = str(item.get("measurement_status") or "").strip().lower()
    safe_status = raw_status if raw_status in _ALLOWED_STATUSES else "unmeasured"
    safe_date = _esc(pricing_effective_date, 16)
    pr_ints = [n for n in (item.get("pr_numbers") or []) if isinstance(n, int) and not isinstance(n, bool) and n >= 1]
    prs = ", ".join(f"#{n}" for n in pr_ints) or "—"
    pc = item.get("phase_calls") if isinstance(item.get("phase_calls"), dict) else {}
    rounds = opt_nonneg_int(item.get("review_rounds"))
    rounds_str = str(rounds) if rounds is not None else "—"
    card_note = f" (rate card `{safe_date}`)" if safe_date else ""
    return "\n".join([
        "<!-- scion-factory -->",
        PR_COST_COMMENT_MARKER,
        f"### Estimated Cost — `{safe_wi}` (PR: {prs})",
        "",
        f"- **Measurement Status:** `{safe_status}` · **Review Rounds:** `{rounds_str}` · **Estimated Cost (Public List):** {_fmt_usd(item.get('estimated_cost_usd'))}",
        "",
        "| Phase | Tokens | Model Calls |",
        "| :--- | ---: | ---: |",
        f"| Build | {_fmt_tok(item.get('build_tokens'))} | {opt_nonneg_int(pc.get('build')) or 0} |",
        f"| Review | {_fmt_tok(item.get('review_tokens'))} | {opt_nonneg_int(pc.get('review')) or 0} |",
        f"| Rework | {_fmt_tok(item.get('rework_tokens'))} | {opt_nonneg_int(pc.get('rework')) or 0} |",
        f"| Eval / Deploy | {_fmt_tok(item.get('eval_deploy_tokens'))} | {opt_nonneg_int(pc.get('eval_deploy')) or 0} |",
        f"| **Total** | **{_fmt_tok(item.get('total_tokens'))}** | **{opt_nonneg_int(item.get('model_calls')) or 0}** |",
        "",
        f"> *Pricing basis: `{PRICING_BASIS}`{card_note}. Public Google Cloud Vertex AI list-price estimate only — not a Cloud Billing invoice.*",
    ]) + "\n"


def post_pr_cost_comments(
    unit_economics: dict[str, Any],
    repo_dir: pathlib.Path,
    *,
    run_cmd: Any,
    items: list[dict[str, Any]] | None = None,
    max_prs: int = 20,
) -> dict[str, Any]:
    """Posts or updates idempotent PR cost comments via gh CLI, degrading safely when gh is unavailable.

    Uses <!-- scion-factory --> (INV-19 anti-echo) and <!-- scion-factory-cost --> so repeated daily
    Kaizen cycles edit the existing comment in place instead of spamming PR threads.
    """
    rows = items if items is not None else (unit_economics.get("by_work_item") or [])
    by_pr: dict[int, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        calls = _safe_int(row.get("model_calls"))
        total_tok = opt_nonneg_int(row.get("total_tokens"))
        if calls <= 0 and total_tok is None:
            continue
        for raw_pr in row.get("pr_numbers") or []:
            pr_num = opt_nonneg_int(raw_pr)
            if pr_num is None or pr_num < 1:
                continue
            prev = by_pr.get(pr_num)
            if prev is None or calls >= _safe_int(prev.get("model_calls")):
                by_pr[pr_num] = row

    summary: dict[str, Any] = {
        "status": "ok",
        "repo": "",
        "created": 0,
        "updated": 0,
        "unchanged": 0,
        "failed": 0,
        "results": [],
        "warnings": [],
    }
    if not by_pr:
        summary["status"] = "skipped"
        summary["warnings"].append("No attributed work items with PR numbers to comment on.")
        return summary

    rc_slug, out_slug, err_slug = run_cmd(
        ["gh", "repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner"],
        repo_dir,
    )
    repo_slug = out_slug.strip().splitlines()[0].strip() if out_slug.strip() else ""
    if rc_slug != 0 or not _GH_SLUG_RE.fullmatch(repo_slug):
        summary["status"] = "skipped"
        detail = (err_slug or out_slug or f"rc={rc_slug}").strip()[:160]
        summary["warnings"].append(f"Skipping PR cost comments: gh repo resolution unavailable ({detail}).")
        return summary
    summary["repo"] = repo_slug

    pricing_date = str(unit_economics.get("pricing_effective_date") or "")
    for pr_num in sorted(by_pr)[:max(1, max_prs)]:
        item = by_pr[pr_num]
        wi = str(item.get("work_item") or "unknown")
        body = render_pr_unit_economics_markdown(item, pricing_effective_date=pricing_date)
        rc_list, out_list, err_list = run_cmd(
            ["gh", "api", f"repos/{repo_slug}/issues/{pr_num}/comments?per_page=100"],
            repo_dir,
        )
        existing_id: int | None = None
        existing_body = ""
        if rc_list == 0:
            try:
                parsed = json.loads(out_list or "[]")
            except json.JSONDecodeError:
                parsed = []
            if isinstance(parsed, list):
                for comment in parsed:
                    if not isinstance(comment, dict):
                        continue
                    c_body = str(comment.get("body") or "")
                    c_id = opt_nonneg_int(comment.get("id"))
                    if PR_COST_COMMENT_MARKER in c_body and c_id and c_id >= 1:
                        existing_id = c_id
                        existing_body = c_body
        else:
            summary["warnings"].append(
                f"PR #{pr_num}: could not inspect existing comments ({(err_list or f'rc={rc_list}').strip()[:120]})."
            )

        if existing_id is not None:
            if existing_body.strip() == body.strip():
                summary["unchanged"] += 1
                summary["results"].append({"pr_number": pr_num, "work_item": wi, "action": "unchanged"})
                continue
            rc_upd, _, err_upd = run_cmd(
                ["gh", "api", "-X", "PATCH", f"repos/{repo_slug}/issues/comments/{existing_id}", "-f", f"body={body}"],
                repo_dir,
            )
            if rc_upd == 0:
                summary["updated"] += 1
                summary["results"].append({"pr_number": pr_num, "work_item": wi, "action": "updated", "comment_id": existing_id})
            else:
                summary["failed"] += 1
                msg = (err_upd or f"rc={rc_upd}").strip()[:160]
                summary["warnings"].append(f"PR #{pr_num}: comment update failed ({msg}).")
                summary["results"].append({"pr_number": pr_num, "work_item": wi, "action": "failed", "error": msg})
            continue

        rc_add, _, err_add = run_cmd(["gh", "pr", "comment", str(pr_num), "--body", body], repo_dir)
        if rc_add == 0:
            summary["created"] += 1
            summary["results"].append({"pr_number": pr_num, "work_item": wi, "action": "created"})
        else:
            summary["failed"] += 1
            msg = (err_add or f"rc={rc_add}").strip()[:160]
            summary["warnings"].append(f"PR #{pr_num}: comment create failed ({msg}).")
            summary["results"].append({"pr_number": pr_num, "work_item": wi, "action": "failed", "error": msg})
    return summary
