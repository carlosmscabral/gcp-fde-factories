"""gh CLI JSON-field compatibility shim for the Kaizen GitHub collectors (Q04-B-F4).

The Debian trixie agent runtime image ships gh 2.46.0. That gh release rejects the
`closingIssuesReferences` JSON field with "Unknown JSON field", so in-container Kaizen runs lost
every GitHub PR source. This module retries a rejected query once without the optional fields.
The unit-economics accumulator still links PRs to Issues through `Closes #N` in the PR body.
"""
from __future__ import annotations

import pathlib
from typing import Callable

RunCmdFn = Callable[[list[str], pathlib.Path | None], tuple[int, str, str]]

# Fields that newer gh releases expose but gh 2.46.0 rejects. Callers keep full data on newer gh.
OPTIONAL_GH_JSON_FIELDS: tuple[str, ...] = ("closingIssuesReferences",)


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
    # Retry only for the specific unknown-field rejection, so auth and network errors stay visible.
    if rc == 0 or not optional or "Unknown JSON field" not in str(err or ""):
        return rc, out, err
    reduced = ",".join(f for f in requested if f not in OPTIONAL_GH_JSON_FIELDS)
    return run_cmd([*args, "--json", reduced], repo_dir)
