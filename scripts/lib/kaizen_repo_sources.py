"""Repository-local and GitHub telemetry adapters for the 0-token Kaizen collector (v0.3.0).

Collects merged PR review rounds, lead times, CI failures, hygiene issues, validated Verdict counts,
per-PR verdicts, scratchpad ledger/events, modernization backlog counts, and expiring workarounds.
"""
from __future__ import annotations

import datetime as dt
import json
import math
import pathlib
from typing import Any, Callable
from zoneinfo import ZoneInfo

import yaml

from scripts.lib.ci_gate import HYGIENE_CHECK_NAMES
from scripts.lib.io_utils import parse_iso_utc

RunCmdFn = Callable[[list[str], pathlib.Path | None], tuple[int, str, str]]

# Fields that newer gh releases expose but gh 2.46.0 rejects (Q04-B-F4).
OPTIONAL_GH_JSON_FIELDS: tuple[str, ...] = ("closingIssuesReferences", "statusCheckRollup")
MAX_CI_RUNS_FOR_JOBS = 10
MAX_PRS_FOR_TIMELINE = 25


def _percentile(values: list[float], pct: float) -> float | None:
    """Computes nearest-rank percentile (0..100) rounded to 2 decimals, or None for empty input."""
    if not values:
        return None
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil((pct / 100.0) * len(ordered)) - 1))
    return round(ordered[idx], 2)


def _median(values: list[float]) -> float | None:
    """Computes median rounded to 2 decimals, or None for empty input."""
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2 == 1:
        return round(ordered[mid], 2)
    return round((ordered[mid - 1] + ordered[mid]) / 2.0, 2)


def _summarize_durations(values: list[float]) -> dict[str, float | None] | None:
    """Returns median, p90, and max summary in minutes, or None when no valid timings exist."""
    if not values:
        return None
    return {"median": _median(values), "p90": _percentile(values, 90.0), "max": round(max(values), 2)}


def _first_approved_at(pr: dict[str, Any]) -> dt.datetime | None:
    """Returns the earliest valid UTC timestamp of an APPROVED review on pr, or None."""
    reviews = pr.get("reviews") if isinstance(pr.get("reviews"), list) else []
    approved: list[dt.datetime] = []
    for rev in reviews:
        if not isinstance(rev, dict) or str(rev.get("state") or "").upper() != "APPROVED":
            continue
        ts = _parse_iso(rev.get("submittedAt") or rev.get("createdAt"))
        if ts is not None:
            approved.append(ts)
    return min(approved) if approved else None


def _resolve_repo_slug(repo_dir: pathlib.Path | None, run_cmd: RunCmdFn) -> tuple[str, str] | None:
    """Resolves (owner, name) via gh repo view, returning None when unavailable."""
    rc, out, _ = run_cmd(["gh", "repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner"], repo_dir)
    if rc != 0:
        return None
    slug = (out or "").strip().splitlines()[0].strip() if (out or "").strip() else ""
    parts = slug.split("/")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        return None
    return parts[0], parts[1]


def _collect_pr_force_pushes(
    owner: str,
    name: str,
    pr_numbers: list[int],
    repo_dir: pathlib.Path | None,
    run_cmd: RunCmdFn,
) -> dict[int, int] | None:
    """Queries HEAD_REF_FORCE_PUSHED_EVENT counts for up to MAX_PRS_FOR_TIMELINE PRs in one GraphQL call."""
    bounded = pr_numbers[:MAX_PRS_FOR_TIMELINE]
    if not bounded:
        return None
    aliases = "\n".join(
        f"p{n}: pullRequest(number: {n}) {{ timelineItems(first: 1, itemTypes: [HEAD_REF_FORCE_PUSHED_EVENT]) {{ filteredCount }} }}"
        for n in bounded
    )
    query = f"query($owner: String!, $name: String!) {{ repository(owner: $owner, name: $name) {{ {aliases} }} }}"
    rc, out, _ = run_cmd(
        ["gh", "api", "graphql", "-f", f"query={query}", "-f", f"owner={owner}", "-f", f"name={name}"],
        repo_dir,
    )
    if rc != 0:
        return None
    try:
        parsed = json.loads(out or "{}")
    except json.JSONDecodeError:
        return None
    repo_node = (parsed.get("data") or {}).get("repository") if isinstance(parsed, dict) else None
    if not isinstance(repo_node, dict):
        return None
    counts: dict[int, int] = {}
    for n in bounded:
        pr_node = repo_node.get(f"p{n}")
        if not isinstance(pr_node, dict):
            continue
        # Read filteredCount because GitHub timelineItems.totalCount ignores itemTypes (C4-1).
        total = (pr_node.get("timelineItems") or {}).get("filteredCount")
        if isinstance(total, int) and not isinstance(total, bool) and total >= 0:
            counts[n] = total
    return counts or None


def _collect_ci_job_durations(
    owner: str,
    name: str,
    run_ids: list[int],
    repo_dir: pathlib.Path | None,
    run_cmd: RunCmdFn,
) -> tuple[dict[str, float | None] | None, dict[str, float | None] | None]:
    """Queries bounded first-page Actions jobs for up to MAX_CI_RUNS_FOR_JOBS runs and summarizes queue/exec minutes."""
    queue_waits: list[float] = []
    exec_mins: list[float] = []
    for rid in run_ids[:MAX_CI_RUNS_FOR_JOBS]:
        rc, out, _ = run_cmd(
            ["gh", "api", f"repos/{owner}/{name}/actions/runs/{rid}/jobs?per_page=100"],
            repo_dir,
        )
        if rc != 0:
            continue
        try:
            parsed = json.loads(out or "{}")
        except json.JSONDecodeError:
            continue
        jobs = parsed.get("jobs") if isinstance(parsed, dict) else None
        if not isinstance(jobs, list):
            continue
        for job in jobs:
            if not isinstance(job, dict):
                continue
            job_name = str(job.get("name") or "").strip().lower()
            if job_name in HYGIENE_CHECK_NAMES:
                continue
            concl = str(job.get("conclusion") or "").strip().upper()
            # Exclude skipped/neutral jobs because GitHub reports created_at == started_at == completed_at (C4-4).
            if concl in _CI_IGNORED_CONCLUSIONS:
                continue
            job_status = str(job.get("status") or "").strip().lower()
            created = _parse_iso(job.get("created_at"))
            started = _parse_iso(job.get("started_at"))
            completed = _parse_iso(job.get("completed_at"))
            if created and started and started >= created:
                queue_waits.append((started - created).total_seconds() / 60.0)
            if job_status == "completed" and started and completed and completed >= started:
                exec_mins.append((completed - started).total_seconds() / 60.0)
    return _summarize_durations(queue_waits), _summarize_durations(exec_mins)


def count_pr_review_rounds(pr: dict[str, Any]) -> int:
    """Counts review rounds for one PR across repo, verifier, and cost-estimation adapters."""
    reviews = pr.get("reviews") if isinstance(pr.get("reviews"), list) else []
    changes = sum(1 for r in reviews if isinstance(r, dict) and str(r.get("state", "")).upper() == "CHANGES_REQUESTED")
    return changes + (1 if reviews else 0)


_CI_PASS_CONCLUSIONS = frozenset({"SUCCESS"})
_CI_IGNORED_CONCLUSIONS = frozenset({"SKIPPED", "NEUTRAL"})

ALLOWED_VERDICTS = frozenset({
    "live-gcp-verified",
    "not-verifiable-in-sandbox",
    "unit-test-verified",
    "static-check-only",
    "verifier-blocked",
    "verifier-failed",
})


def run_gh_json(
    run_cmd: RunCmdFn,
    args: list[str],
    fields: str,
    repo_dir: pathlib.Path | None,
) -> tuple[int, str, str]:
    """Runs `gh <args> --json <fields>` and retries once without optional fields on old gh releases."""
    rc, out, err = run_cmd([*args, "--json", fields], repo_dir)
    requested = [f for f in fields.split(",") if f]
    optional = [f for f in requested if f in OPTIONAL_GH_JSON_FIELDS]
    # Retry only for the specific unknown-field rejection so auth and network errors stay visible.
    if rc == 0 or not optional or "Unknown JSON field" not in str(err or ""):
        return rc, out, err
    reduced = ",".join(f for f in requested if f not in OPTIONAL_GH_JSON_FIELDS)
    return run_cmd([*args, "--json", reduced], repo_dir)


def clean_token_str(raw: Any, max_len: int = 80) -> str:
    """Normalizes an external string to a single line with bounded length."""
    return " ".join(str(raw or "").split())[:max_len]


_parse_iso = parse_iso_utc


def _pr_status_rollup_passed(pr: dict[str, Any]) -> bool | None:
    """Returns True when a PR's server-side statusCheckRollup has >=1 SUCCESS and zero failures (R3-3)."""
    rollup = pr.get("statusCheckRollup")
    if not isinstance(rollup, list) or not rollup:
        return None
    seen_success = 0
    seen_any = 0
    for item in rollup:
        if not isinstance(item, dict):
            continue
        check_name = str(item.get("name") or item.get("context") or "").strip().lower()
        if check_name in HYGIENE_CHECK_NAMES:
            continue
        concl = str(item.get("conclusion") or "").strip().upper()
        state = str(item.get("state") or item.get("status") or "").strip().upper()
        if not concl and not state:
            continue
        seen_any += 1
        if concl:
            if concl in _CI_IGNORED_CONCLUSIONS:
                continue
            if concl in _CI_PASS_CONCLUSIONS:
                seen_success += 1
            else:
                return False
        elif state == "SUCCESS":
            seen_success += 1
        else:
            return False
    if seen_any == 0:
        return None
    return seen_success > 0


def collect_github_ci(
    repo_dir: pathlib.Path | None,
    run_cmd: RunCmdFn,
) -> tuple[str, dict[str, Any], list[dict[str, Any]], list[str]]:
    """Collects merged PR review rounds, lead times, server-verified CI pass rates, hygiene issues, and PR metadata."""
    empty = {
        "merged_prs": 0,
        "avg_review_rounds": None,
        "avg_lead_time_hours": None,
        "failed_ci_runs": 0,
        "passed_ci_runs": 0,
        "ci_verified_prs": 0,
        "pr_ci_pass_rate": None,
        "hygiene_issues_open": 0,
        "merged_pr_numbers": [],
        "open_to_first_approve_minutes": None,
        "first_approve_to_merge_minutes": None,
        "force_push_count_per_pr": None,
        "ci_queue_wait_minutes": None,
        "ci_exec_minutes": None,
        "rework_reason": None,
        "pr_rework_reasons": [],
    }
    if not (repo_dir and repo_dir.exists()):
        return "skipped", empty, [], []

    # Cap merged PR pagination at 25 so GitHub GraphQL nested connections (reviews + commits)
    # stay below GitHub's hard 500,000-node query ceiling on real repositories.
    # run_gh_json retries without optional fields on gh 2.46.0 agent images (Q04-B-F4).
    rc, pr_out, err = run_gh_json(
        run_cmd,
        ["gh", "pr", "list", "--state", "merged", "--limit", "25"],
        "number,title,body,headRefName,closingIssuesReferences,statusCheckRollup,createdAt,mergedAt,mergeCommit,reviews,commits",
        repo_dir,
    )
    if rc == 127:
        return "skipped", empty, [], []
    if rc != 0:
        return "error", empty, [], [f"github_ci: gh pr list failed (rc={rc}): {clean_token_str(err, 120)}"]

    try:
        prs = json.loads(pr_out)
    except json.JSONDecodeError:
        return "error", empty, [], ["github_ci: invalid JSON from gh pr list"]
    if not isinstance(prs, list):
        return "error", empty, [], ["github_ci: expected JSON array from gh pr list"]

    valid_prs = [pr for pr in prs if isinstance(pr, dict)]
    lead_hours: list[float] = []
    review_rounds: list[int] = []
    open_to_approve: list[float] = []
    approve_to_merge: list[float] = []
    ci_verified_prs = 0
    prs_with_ci = 0
    for pr in valid_prs:
        created = _parse_iso(pr.get("createdAt"))
        merged = _parse_iso(pr.get("mergedAt"))
        first_app = _first_approved_at(pr)
        if created and merged and merged >= created:
            lead_hours.append((merged - created).total_seconds() / 3600.0)
        if created and first_app and first_app >= created:
            open_to_approve.append((first_app - created).total_seconds() / 60.0)
        if first_app and merged and merged >= first_app:
            approve_to_merge.append((merged - first_app).total_seconds() / 60.0)
        review_rounds.append(count_pr_review_rounds(pr))
        ci_ok = _pr_status_rollup_passed(pr)
        if ci_ok is not None:
            prs_with_ci += 1
            if ci_ok:
                ci_verified_prs += 1

    failed_runs = 0
    passed_runs = 0
    run_ids: list[int] = []
    rc_run, run_out, _ = run_cmd(["gh", "run", "list", "--limit", "30", "--json", "databaseId,conclusion"], repo_dir)
    if rc_run != 0:
        rc_run, run_out, _ = run_cmd(["gh", "run", "list", "--limit", "30", "--json", "conclusion"], repo_dir)
    if rc_run == 0:
        try:
            runs = json.loads(run_out)
            if isinstance(runs, list):
                failed_runs = sum(1 for r in runs if isinstance(r, dict) and str(r.get("conclusion", "")).lower() == "failure")
                passed_runs = sum(1 for r in runs if isinstance(r, dict) and str(r.get("conclusion", "")).lower() == "success")
                run_ids = [
                    r["databaseId"]
                    for r in runs
                    if isinstance(r, dict) and isinstance(r.get("databaseId"), int) and not isinstance(r.get("databaseId"), bool) and r["databaseId"] >= 1
                ]
        except json.JSONDecodeError:
            pass

    hygiene_open = 0
    rc_iss, iss_out, _ = run_cmd(
        ["gh", "issue", "list", "--state", "open", "--label", "priority:hygiene", "--json", "number"],
        repo_dir,
    )
    if rc_iss == 0:
        try:
            issues = json.loads(iss_out)
            if isinstance(issues, list):
                hygiene_open = len(issues)
        except json.JSONDecodeError:
            pass

    merged_pr_numbers = sorted(
        {
            pr["number"]
            for pr in valid_prs
            if isinstance(pr.get("number"), int) and not isinstance(pr.get("number"), bool) and pr["number"] >= 1
        },
        reverse=True,
    )[:25]

    force_push_counts: dict[int, int] | None = None
    ci_queue_wait: dict[str, float | None] | None = None
    ci_exec: dict[str, float | None] | None = None
    if merged_pr_numbers or run_ids:
        slug_pair = _resolve_repo_slug(repo_dir, run_cmd)
        if slug_pair is not None:
            owner, name = slug_pair
            if merged_pr_numbers:
                force_push_counts = _collect_pr_force_pushes(owner, name, merged_pr_numbers, repo_dir, run_cmd)
            if run_ids:
                ci_queue_wait, ci_exec = _collect_ci_job_durations(owner, name, run_ids, repo_dir, run_cmd)

    rework_counts = {"rebase": 0, "defect": 0}
    rework_observable = (len(merged_pr_numbers) == 0) or (force_push_counts is not None)
    pr_rework_reasons: list[dict[str, Any]] = []
    for pr in valid_prs:
        pnum = pr.get("number")
        if not isinstance(pnum, int) or isinstance(pnum, bool) or pnum < 1:
            continue
        reviews = pr.get("reviews") if isinstance(pr.get("reviews"), list) else []
        has_changes_req = any(isinstance(r, dict) and str(r.get("state") or "").upper() == "CHANGES_REQUESTED" for r in reviews)
        fp = (force_push_counts or {}).get(pnum)
        reason: str | None = None
        if has_changes_req:
            reason = "defect"
            rework_counts["defect"] += 1
        elif fp is not None and fp > 0:
            reason = "rebase"
            rework_counts["rebase"] += 1
        elif fp is None:
            rework_observable = False
        pr_rework_reasons.append({"pr_number": pnum, "rework_reason": reason})
    pr_rework_reasons = sorted(pr_rework_reasons, key=lambda r: r["pr_number"], reverse=True)[:25]
    rework_summary: dict[str, int] | None = rework_counts if rework_observable else None

    force_push_avg = (
        round(sum(force_push_counts.values()) / len(force_push_counts), 2)
        if force_push_counts is not None and len(force_push_counts) > 0
        else None
    )
    return "ok", {
        "merged_prs": len(valid_prs),
        "avg_review_rounds": round(sum(review_rounds) / len(review_rounds), 2) if review_rounds else None,
        "avg_lead_time_hours": round(sum(lead_hours) / len(lead_hours), 2) if lead_hours else None,
        "failed_ci_runs": failed_runs,
        "passed_ci_runs": passed_runs,
        "ci_verified_prs": ci_verified_prs,
        "pr_ci_pass_rate": round(ci_verified_prs / prs_with_ci, 4) if prs_with_ci > 0 else None,
        "hygiene_issues_open": hygiene_open,
        "merged_pr_numbers": merged_pr_numbers,
        "open_to_first_approve_minutes": _median(open_to_approve),
        "first_approve_to_merge_minutes": _median(approve_to_merge),
        "force_push_count_per_pr": force_push_avg,
        "ci_queue_wait_minutes": ci_queue_wait,
        "ci_exec_minutes": ci_exec,
        "rework_reason": rework_summary,
        "pr_rework_reasons": pr_rework_reasons,
    }, valid_prs, []


def collect_scratchpad(
    scratchpad_dir: pathlib.Path | None,
    verdicts_dir: pathlib.Path | None,
    workarounds_path: pathlib.Path | None,
    backlog_path: pathlib.Path | None = None,
    today: dt.date | None = None,
    time_zone: str = "America/Sao_Paulo",
    expiring_window_days: int = 15,
) -> tuple[str, dict[str, Any], dict[int, str], list[str]]:
    """Aggregates validated Verdict counts, per-PR verdicts, ledger/events, backlog gaps, and workarounds."""
    ref_day = today or dt.datetime.now(ZoneInfo(time_zone)).date()
    verdict_counts: dict[str, int] = {}
    verdicts_by_pr: dict[int, str] = {}
    seen_verdict_keys: set[str] = set()
    ledger_count = 0
    events_count = 0
    backlog_open = 0
    errors: list[str] = []
    files_read = 0

    verdict_files: list[pathlib.Path] = []
    if verdicts_dir and verdicts_dir.is_dir():
        verdict_files.extend(sorted(verdicts_dir.glob("pr-*.json")))
    if scratchpad_dir and scratchpad_dir.is_dir():
        verdict_files.extend(sorted(scratchpad_dir.rglob("*verdict*.json")))

    for vf in verdict_files:
        files_read += 1
        try:
            data = json.loads(vf.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            verdict_counts["invalid"] = verdict_counts.get("invalid", 0) + 1
            errors.append(f"scratchpad: malformed verdict {vf.name}: {clean_token_str(exc, 100)}")
            continue
        if not isinstance(data, dict):
            verdict_counts["invalid"] = verdict_counts.get("invalid", 0) + 1
            errors.append(f"scratchpad: verdict {vf.name} is not a JSON object")
            continue
        dedup_key = f"{data.get('pr_number', vf.name)}:{data.get('commit_sha', '')}"
        if dedup_key in seen_verdict_keys:
            continue
        seen_verdict_keys.add(dedup_key)
        lvl = str(data.get("verdict", ""))
        bucket = lvl if lvl in ALLOWED_VERDICTS else "invalid"
        verdict_counts[bucket] = verdict_counts.get(bucket, 0) + 1
        if isinstance(data.get("pr_number"), int) and bucket != "invalid":
            verdicts_by_pr[int(data["pr_number"])] = bucket

    if scratchpad_dir and scratchpad_dir.is_dir():
        for fname, target in (("sandbox-ledger.jsonl", "ledger"), ("kaizen-events.jsonl", "events")):
            fpath = scratchpad_dir / fname
            if fpath.is_file():
                files_read += 1
                try:
                    count = sum(1 for ln in fpath.read_text(encoding="utf-8").splitlines() if ln.strip())
                    if target == "ledger":
                        ledger_count = count
                    else:
                        events_count = count
                except (OSError, UnicodeDecodeError) as exc:
                    errors.append(f"scratchpad: unreadable {fname}: {clean_token_str(exc, 100)}")

    if backlog_path and backlog_path.is_file():
        files_read += 1
        try:
            bdata = yaml.safe_load(backlog_path.read_text(encoding="utf-8"))
            if isinstance(bdata, dict) and isinstance(bdata.get("gaps"), list):
                backlog_open = sum(1 for g in bdata["gaps"] if isinstance(g, dict) and g.get("status", "open") == "open")
        except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
            errors.append(f"scratchpad: malformed modernization-backlog.yaml: {clean_token_str(exc, 100)}")

    expiring: list[dict[str, Any]] = []
    if workarounds_path and workarounds_path.is_file():
        files_read += 1
        try:
            cfg = yaml.safe_load(workarounds_path.read_text(encoding="utf-8"))
            if not isinstance(cfg, dict):
                raise ValueError("WORKAROUNDS.yaml root must be a mapping")
            for item in cfg.get("workarounds") or []:
                if not isinstance(item, dict) or "expires_date" not in item:
                    raise ValueError("workaround entry missing expires_date")
                expires = dt.date.fromisoformat(str(item["expires_date"]))
                remaining = (expires - ref_day).days
                if remaining <= expiring_window_days:
                    expiring.append({
                        "id": clean_token_str(item.get("id", "unknown"), 40),
                        "component": clean_token_str(item.get("component", "unknown"), 64),
                        "days_remaining": remaining,
                    })
        except (OSError, UnicodeDecodeError, ValueError, yaml.YAMLError) as exc:
            errors.append(f"scratchpad: invalid WORKAROUNDS.yaml: {clean_token_str(exc, 100)}")

    status = "error" if (errors and files_read == len(errors)) else ("ok" if files_read > 0 else "skipped")
    return status, {
        "verdict_counts": verdict_counts,
        "sandbox_ledger_entries": ledger_count,
        "kaizen_events_count": events_count,
        "backlog_open_count": backlog_open,
        "workarounds_expiring_soon": expiring,
    }, verdicts_by_pr, errors
