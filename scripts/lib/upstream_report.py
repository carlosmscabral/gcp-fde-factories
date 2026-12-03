"""Upstream drift PR body renderer and exact WORKAROUNDS.yaml impact matcher (Issue #1).

Matches changed components strictly by component package name (preventing substring false
positives, L7), adds GitHub compare links, and embeds truncated skill content diffs (M4).
"""
from __future__ import annotations

import pathlib
from typing import Any

from scripts.lib.io_utils import load_yaml


def find_impacted_workarounds(repo_root: pathlib.Path, changed_components: list[str]) -> list[dict[str, str]]:
    """Matches changed upstream components exactly against WORKAROUNDS.yaml component prefixes (L7)."""
    wk_path = repo_root / "WORKAROUNDS.yaml"
    if not wk_path.is_file() or not changed_components:
        return []
    cfg = load_yaml(wk_path)
    targets = {comp.lower() for comp in changed_components}
    matched: list[dict[str, str]] = []
    for item in cfg.get("workarounds", []):
        raw_comp = str(item.get("component") or "").strip().lower()
        pkg_name = raw_comp.split("==", 1)[0].split("@", 1)[0].strip()
        if pkg_name in targets:
            matched.append({
                "id": str(item.get("id") or ""),
                "component": str(item.get("component") or ""),
                "summary": str(item.get("summary") or ""),
                "removal_test": str(item.get("removal_test") or ""),
            })
    return matched


def render_drift_pr_body(report: dict[str, Any]) -> str:
    """Renders a review-gated Markdown PR body with compare links, skill diffs, and workaround checks."""
    lines = [
        "## Upstream Dependency Drift Summary",
        "",
        "This automated pull request updates pinned upstream versions without auto-merge.",
        "",
        "| Component | Repository | Current Pin | Latest Upstream | Compare |",
        "| :--- | :--- | :--- | :--- | :--- |",
    ]
    for item in report.get("components", []):
        if not item["changed"]:
            continue
        old_ref = str(item.get("current_compare_ref") or item["current"]).split()[0]
        new_ref = str(item.get("latest_compare_ref") or item["latest"]).split()[0]
        cmp_url = f"https://github.com/{item['repository']}/compare/{old_ref}...{new_ref}"
        lines.append(
            f"| `{item['component']}` | `{item['repository']}` | `{item['current']}` | `{item['latest']}` | [diff]({cmp_url}) |"
        )

    fetch_errors = report.get("fetch_errors") or {}
    if fetch_errors:
        lines.extend(["", "## Component Fetch Warnings"])
        for comp, err in sorted(fetch_errors.items()):
            lines.append(f"- `{comp}`: {err}")

    non_vendored = report.get("non_vendored_skill_diffs") or {}
    if non_vendored:
        lines.extend(["", "## Non-Vendored Skill Content Previews (Truncated)"])
        for key, excerpt in sorted(non_vendored.items()):
            lines.extend([f"### `{key}`", "```text", excerpt, "```"])

    lines.extend(["", "## Impacted `WORKAROUNDS.yaml` Removal Tests"])
    impacted = report.get("impacted_workarounds") or []
    if impacted:
        for wk in impacted:
            lines.append(
                f"- [ ] **{wk['id']}** (`{wk['component']}`): {wk['summary']} — Removal test: {wk['removal_test']}"
            )
    else:
        lines.append("- None of the changed components map to active entries in `WORKAROUNDS.yaml`.")

    lines.extend([
        "",
        "## Required Two-Stage Promotion Gate (`docs/UPGRADE_AND_MAINTENANCE.md`)",
        "- [ ] **Stage 1 (L0 + L1 PR CI):** `validate-catalog` and `l1-containers-and-live-scion` pass at `$0`.",
        "- [ ] **Stage 2 (L2 / L3 Live GCP Qualification):** Re-qualify affected or `STALE` suites in `S1`–`S6` (plus `M2.6` backup/rollback for Scion bumps) before merging.",
    ])
    return "\n".join(lines) + "\n"
