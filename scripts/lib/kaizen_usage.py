"""Optional Scion native Track 1 Tokenomics usage, agent-metadata, and PR attribution adapters (ADR-021, ADR-023).

Queries `scion usage --by model --json`, `scion usage --by agent,model --json`,
`scion --format json list --deleted --sort created --reverse`, and open/single GitHub PR metadata
so Kaizen snapshots and pre-merge PR reports capture deterministic per-work-item telemetry.
Degrades cleanly to None when `scion` is absent or `tokenomics.usage_ledger` is disabled.
"""
from __future__ import annotations

import json
import pathlib
from typing import Any

from scripts.lib.kaizen_gh_compat import run_gh_json
from scripts.lib.kaizen_repo_sources import RunCmdFn, clean_token_str
from scripts.lib.kaizen_sources import default_run_cmd

_LEDGER_DISABLED_HINTS = (
    "tokenomics.usage_ledger",
    "experiment is not enabled",
    "unknown command",
    "unknown flag",
    "not implemented",
)
_PR_ATTR_FIELDS = "number,title,body,headRefName,closingIssuesReferences,reviews"


def _run_scion_usage_query(
    hub_url: str,
    project_id: str,
    *,
    since: str,
    group_by: str,
    limit: int | None,
    error_prefix: str,
    run_cmd: RunCmdFn,
) -> tuple[str, dict[str, Any] | None, list[str]]:
    """Executes one `scion usage --json` query and normalizes disabled and error states."""
    if not hub_url:
        return "skipped", None, []

    cmd = ["scion", "usage", "--since", since, "--by", group_by, "--json", "--hub", hub_url]
    if limit is not None and limit > 0:
        cmd.extend(["--limit", str(limit)])
    if project_id:
        cmd.extend(["--project", project_id])

    rc, out, err = run_cmd(cmd, None)
    if rc == 127:
        return "skipped", None, []

    if rc != 0:
        combined = f"{err} {out}".lower()
        if any(hint in combined for hint in _LEDGER_DISABLED_HINTS):
            return "skipped", None, []
        return "error", None, [f"{error_prefix}: scion usage failed (rc={rc}): {clean_token_str(err or out, 120)}"]

    try:
        parsed = json.loads(out)
    except json.JSONDecodeError:
        return "error", None, [f"{error_prefix}: invalid JSON from scion usage"]

    if isinstance(parsed, dict):
        return "ok", parsed, []
    if isinstance(parsed, list):
        return "ok", {"rows": parsed, "window": since}, []
    return "error", None, [f"{error_prefix}: unexpected JSON root type from scion usage"]


def collect_tokenomics_usage(
    hub_url: str,
    project_id: str = "",
    *,
    since: str = "7d",
    run_cmd: RunCmdFn = default_run_cmd,
) -> tuple[str, dict[str, Any] | None, list[str]]:
    """Queries `scion usage --since <window> --by model --json` and degrades cleanly when disabled."""
    return _run_scion_usage_query(
        hub_url,
        project_id,
        since=since,
        group_by="model",
        limit=None,
        error_prefix="tokenomics_usage",
        run_cmd=run_cmd,
    )


def collect_agent_model_usage(
    hub_url: str,
    project_id: str = "",
    *,
    since: str = "7d",
    limit: int = 500,
    run_cmd: RunCmdFn = default_run_cmd,
) -> tuple[str, dict[str, Any] | None, list[str]]:
    """Queries `scion usage --since <window> --by agent,model --limit <N> --json` for work-item attribution."""
    return _run_scion_usage_query(
        hub_url,
        project_id,
        since=since,
        group_by="agent,model",
        limit=limit,
        error_prefix="unit_economics",
        run_cmd=run_cmd,
    )


def collect_agents_with_deleted(
    hub_url: str,
    project_id: str = "",
    *,
    count: int = 500,
    run_cmd: RunCmdFn = default_run_cmd,
) -> tuple[str, list[dict[str, Any]], list[str]]:
    """Lists active and soft-deleted Scion agents newest-first with labels and created timestamps."""
    if not hub_url:
        return "skipped", [], []

    cmd = [
        "scion", "--format", "json", "list", "--deleted",
        "--count", str(count), "--sort", "created", "--reverse", "--hub", hub_url,
    ]
    if project_id:
        cmd.extend(["--project", project_id])

    rc, out, err = run_cmd(cmd, None)
    if rc == 127:
        return "skipped", [], []
    if rc != 0:
        combined = f"{err} {out}".lower()
        if any(hint in combined for hint in _LEDGER_DISABLED_HINTS):
            return "skipped", [], []
        return "error", [], [f"unit_economics: scion list --deleted failed (rc={rc}): {clean_token_str(err or out, 120)}"]

    try:
        raw = json.loads(out)
    except json.JSONDecodeError:
        return "error", [], ["unit_economics: invalid JSON from scion list --deleted"]

    agents = raw if isinstance(raw, list) else (raw.get("agents", []) if isinstance(raw, dict) else [])
    if not isinstance(agents, list):
        return "error", [], ["unit_economics: unexpected JSON root type from scion list --deleted"]

    normalized: list[dict[str, Any]] = []
    for item in agents:
        if not isinstance(item, dict):
            continue
        raw_labels = item.get("labels")
        labels = (
            {str(k): str(v) for k, v in raw_labels.items() if str(k).strip()}
            if isinstance(raw_labels, dict)
            else {}
        )
        normalized.append({
            "id": clean_token_str(item.get("id") or "", 80),
            "slug": clean_token_str(item.get("slug") or "", 80),
            "name": clean_token_str(item.get("name") or "", 80),
            "template": clean_token_str(item.get("template") or "", 80),
            "phase": clean_token_str(item.get("phase") or "", 40),
            "created": clean_token_str(item.get("created") or item.get("createdAt") or "", 64),
            "labels": labels,
        })
    return "ok", normalized, []


def collect_github_prs_for_attribution(
    repo_dir: pathlib.Path | None,
    *,
    pr_number: int | None = None,
    merged_prs: list[dict[str, Any]] | None = None,
    run_cmd: RunCmdFn = default_run_cmd,
) -> list[dict[str, Any]]:
    """Collects open and target GitHub PRs so pre-merge Unit Economics resolves Issue-PR links (H7)."""
    by_num: dict[int, dict[str, Any]] = {}
    for pr in merged_prs or []:
        if isinstance(pr, dict) and isinstance(pr.get("number"), int):
            by_num[int(pr["number"])] = pr
    if not (repo_dir and repo_dir.exists()):
        return list(by_num.values())

    if pr_number is not None and pr_number >= 1:
        rc, out, _ = run_gh_json(run_cmd, ["gh", "pr", "view", str(pr_number)], _PR_ATTR_FIELDS, repo_dir)
        if rc == 0:
            try:
                parsed = json.loads(out)
                if isinstance(parsed, dict) and isinstance(parsed.get("number"), int):
                    by_num[int(parsed["number"])] = parsed
            except json.JSONDecodeError:
                pass
        return list(by_num.values())

    rc, out, _ = run_gh_json(run_cmd, ["gh", "pr", "list", "--state", "open", "--limit", "25"], _PR_ATTR_FIELDS, repo_dir)
    if rc == 0:
        try:
            open_prs = json.loads(out)
            if isinstance(open_prs, list):
                for pr in open_prs:
                    if isinstance(pr, dict) and isinstance(pr.get("number"), int):
                        by_num.setdefault(int(pr["number"]), pr)
        except json.JSONDecodeError:
            pass
    return list(by_num.values())
