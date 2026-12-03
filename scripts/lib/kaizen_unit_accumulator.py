"""Nullable Track 1 tokenomics accumulator for per-work-item and overhead rollups (ADR-023).

Extracted from kaizen_unit_economics.py (L1) to keep each module concise with explicit
ASD-STE100 Why-docstrings while enforcing H1 (row-level null propagation), H2 (no distorted
rework_ratio on partial totals), and M1 (window-clipping detection).
"""
from __future__ import annotations

import re
from typing import Any

from scripts.lib.kaizen_pricing import opt_nonneg_int

BUCKETS: tuple[str, ...] = ("build", "review", "rework", "eval_deploy", "other")
_CLOSING_ISSUE_RE = re.compile(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+#(\d+)\b", re.IGNORECASE)
_BRANCH_ISSUE_RE = re.compile(r"(?:^|/)issue-([1-9]\d{0,9})(?:[-_/]|$)", re.IGNORECASE)


def pr_review_rounds(pr: dict[str, Any]) -> int:
    """Computes review rounds for a PR matching kaizen_repo_sources.py semantics."""
    reviews = pr.get("reviews") if isinstance(pr.get("reviews"), list) else []
    changes = sum(1 for r in reviews if isinstance(r, dict) and str(r.get("state", "")).upper() == "CHANGES_REQUESTED")
    return changes + (1 if reviews else 0)


def index_prs(prs: list[dict[str, Any]]) -> tuple[dict[int, list[dict[str, Any]]], dict[int, dict[str, Any]]]:
    """Maps GitHub Issue and PR numbers to PR metadata using GraphQL closing references."""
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
        linked.update(int(m.group(1)) for m in _CLOSING_ISSUE_RE.finditer(str(pr.get("body") or "")))
        if not linked and (m_br := _BRANCH_ISSUE_RE.search(str(pr.get("headRefName") or ""))):
            linked.add(int(m_br.group(1)))
        for iss in sorted(linked):
            by_issue.setdefault(iss, []).append(pr)
    return by_issue, by_pr


def resolve_auto_since(agents: list[dict[str, Any]], work_item: str, issue_num: int | None, pr_num: int | None) -> str:
    """Computes earliest YYYY-MM-DD creation date across matching labeled agents for --since auto (M1)."""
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
        self.model_calls = 0
        self.error_calls = 0
        self.null_events = 0
        self.cost_sum = 0.0
        self.priced_rows = 0
        self.incomplete_cost_rows = 0
        self.window_clipped = False
        self.agents: set[str] = set()
        self.models: set[str] = set()
        self.review_agents: set[str] = set()
        self.labeled_prs: set[int] = set()

    def add(
        self,
        bucket: str,
        slug: str,
        model: str,
        calls: int,
        err_calls: int,
        null_ev: int,
        summable: int | None,
        row_has_null: bool,
        cost: float | None,
        cost_partial: bool,
        pr_lbl: int | None = None,
        window_clipped: bool = False,
    ) -> None:
        """Records one usage row while preserving null-bucket and partial-pricing signals."""
        self.model_calls += calls
        self.error_calls += err_calls
        self.null_events += null_ev
        self.calls_by_bucket[bucket] += calls
        if window_clipped:
            self.window_clipped = True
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
        if self.has_null[bucket]:
            return None
        return 0

    def total_tokens(self) -> int | None:
        """Returns sum across all measured buckets, or None when zero buckets had measured tokens."""
        if any(self.known.values()):
            return sum(self.tokens[b] for b in BUCKETS if self.known[b])
        return None

    def tokens_complete(self) -> bool:
        """Reports True only when at least one bucket is measured and zero null or clipped events exist."""
        has_known = any(self.known.values())
        has_missing = any(self.has_null.values()) or self.null_events > 0 or self.window_clipped
        return has_known and not has_missing

    def status(self) -> str:
        """Derives Track 1 measurement_status without masking partial buckets or clipped windows."""
        has_known = any(self.known.values())
        has_missing = any(self.has_null.values()) or self.null_events > 0 or self.window_clipped
        if has_known and has_missing:
            return "partial"
        if has_known:
            return "measured"
        if self.model_calls > 0:
            return "calls_only"
        return "unmeasured"

    def rework_ratio(self) -> float | None:
        """Computes token rework share only when token coverage is complete to prevent 1.0 skew (H2)."""
        if not self.tokens_complete():
            return None
        total = self.total_tokens()
        rework = self.bucket_val("rework")
        if total is None or total <= 0 or rework is None:
            return None
        return round(rework / total, 4)

    def rework_call_ratio(self) -> float | None:
        """Computes model-call rework share so calls_only runs retain honest rework visibility."""
        if self.model_calls <= 0:
            return None
        return round(self.calls_by_bucket["rework"] / self.model_calls, 4)

    def cost_summary(self) -> tuple[float | None, str]:
        """Returns (estimated_cost_usd, pricing_completeness) accounting for partial and unpriced rows."""
        if self.priced_rows == 0:
            return None, "unmeasured"
        completeness = "complete" if (self.incomplete_cost_rows == 0 and not self.window_clipped) else "partial"
        return round(self.cost_sum, 6), completeness
