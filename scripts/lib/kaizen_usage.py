"""Optional Scion native Track 1 Tokenomics usage adapter for the 0-token Kaizen collector (ADR-021).

Runs `scion usage --since 7d --by model --json` against the Hub so daily Kaizen snapshots
capture native LLM token telemetry without duplicating Scion upstream ledgers.
Degrades cleanly to None when `scion` is absent or `tokenomics.usage_ledger` is disabled.
"""
from __future__ import annotations

import json
from typing import Any

from scripts.lib.kaizen_repo_sources import RunCmdFn, clean_token_str
from scripts.lib.kaizen_sources import default_run_cmd

_LEDGER_DISABLED_HINTS = (
    "tokenomics.usage_ledger",
    "experiment is not enabled",
    "unknown command",
    "not implemented",
)


def collect_tokenomics_usage(
    hub_url: str,
    project_id: str = "",
    *,
    since: str = "7d",
    run_cmd: RunCmdFn = default_run_cmd,
) -> tuple[str, dict[str, Any] | None, list[str]]:
    """Queries `scion usage --since <window> --by model --json` and degrades cleanly when disabled."""
    if not hub_url:
        return "skipped", None, []

    cmd = ["scion", "usage", "--since", since, "--by", "model", "--json", "--hub", hub_url]
    if project_id:
        cmd.extend(["--project", project_id])

    rc, out, err = run_cmd(cmd, None)
    if rc == 127:
        return "skipped", None, []

    if rc != 0:
        combined = f"{err} {out}".lower()
        # Degrade silently when the Hub runs without tokenomics.usage_ledger or on older Scion builds.
        if any(hint in combined for hint in _LEDGER_DISABLED_HINTS):
            return "skipped", None, []
        return "error", None, [f"tokenomics_usage: scion usage failed (rc={rc}): {clean_token_str(err or out, 120)}"]

    try:
        parsed = json.loads(out)
    except json.JSONDecodeError:
        return "error", None, ["tokenomics_usage: invalid JSON from scion usage"]

    if isinstance(parsed, dict):
        return "ok", parsed, []
    if isinstance(parsed, list):
        return "ok", {"rows": parsed, "window": since}, []
    return "error", None, ["tokenomics_usage: unexpected JSON root type from scion usage"]
