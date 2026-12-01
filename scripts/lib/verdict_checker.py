"""Anti-forgery Verdict verification engine (Contract 5 — GECX, ADK, and Generic packs).

Verifies JSON Schema conformance, pack match, commit SHA, evals/ tree SHA-256 integrity,
authorized not-verifiable surfaces, and delegates live Sandbox API readback to verdict_live.
"""
from __future__ import annotations

import pathlib
from typing import Any

from scripts.lib.io_utils import load_json, sha256_tree
from scripts.lib.schema_validator import validate_against_schema
from scripts.lib.verdict_live import (
    FetchFn,
    default_sandbox_get,
    project_matches as _project_matches,
    verify_adk_live,
    verify_ces_runs,
    verify_generic_live,
)

__all__ = ["FetchFn", "_project_matches", "default_sandbox_get", "verify_verdict"]


def verify_verdict(
    verdict_path: pathlib.Path,
    schema_path: pathlib.Path,
    expected_commit: str,
    evals_dir: pathlib.Path,
    sandbox_project: str = "",
    expected_evaluator_sa: str = "",
    access_token: str = "",
    fetch_fn: FetchFn = default_sandbox_get,
    expected_pack: str = "",
    expected_pr_number: int | None = None,
    allowed_surfaces: set[str] | None = None,
    require_live: bool = False,
    sandbox_project_number: str = "",
) -> list[str]:
    """Verifies a Verdict file against schema, local git/evals integrity, policy, and live Sandbox APIs."""
    verdict = load_json(verdict_path)
    errors = validate_against_schema(verdict, schema_path)
    if errors:
        return errors

    verdict_pack = str(verdict.get("pack") or "gecx")
    if expected_pack and verdict_pack != expected_pack:
        errors.append(f"Verdict pack '{verdict_pack}' != expected pack '{expected_pack}'.")
    if expected_pr_number is not None and int(verdict["pr_number"]) != expected_pr_number:
        errors.append(f"Verdict pr_number {verdict['pr_number']} != expected PR #{expected_pr_number}.")
    if verdict["commit_sha"] != expected_commit:
        errors.append(f"Commit SHA mismatch: verdict has {verdict['commit_sha']}, PR head is {expected_commit}.")

    actual_evals_hash = sha256_tree(evals_dir)
    if verdict["evals_tree_sha256"] != actual_evals_hash:
        errors.append(
            f"evals/ tree SHA-256 mismatch: verdict has {verdict['evals_tree_sha256']}, repo has {actual_evals_hash}."
        )

    level = verdict["verdict"]
    if level in ("verifier-failed", "verifier-blocked"):
        errors.append(f"Verdict '{level}' blocks PR merge.")
        return errors

    if require_live and level != "live-gcp-verified":
        errors.append(f"CI requires 'live-gcp-verified', but verdict downgraded to '{level}'.")
        return errors

    if level == "not-verifiable-in-sandbox" and allowed_surfaces is not None:
        invalid = [s for s in verdict.get("not_verifiable_surfaces", []) if s not in allowed_surfaces]
        if invalid:
            errors.append(f"Unauthorized not_verifiable_surfaces: {invalid}. Allowed: {sorted(allowed_surfaces)}.")

    if level == "unit-test-verified" and not (verdict.get("gates_executed") or []):
        errors.append("unit-test-verified requires at least one executed test gate in gates_executed.")

    if level == "live-gcp-verified":
        if not access_token or not sandbox_project:
            errors.append("live-gcp-verified requires live Sandbox API verification with access_token and sandbox_project.")
            return errors
        if verdict_pack == "gecx":
            errors.extend(
                verify_ces_runs(
                    verdict,
                    sandbox_project,
                    expected_evaluator_sa,
                    access_token,
                    fetch_fn,
                    sandbox_project_number=sandbox_project_number,
                )
            )
        elif verdict_pack == "adk":
            errors.extend(
                verify_adk_live(
                    verdict,
                    sandbox_project,
                    expected_evaluator_sa,
                    access_token,
                    fetch_fn,
                    sandbox_project_number=sandbox_project_number,
                )
            )
        elif verdict_pack == "generic":
            errors.extend(
                verify_generic_live(
                    verdict,
                    sandbox_project,
                    expected_evaluator_sa,
                    access_token,
                    fetch_fn,
                    sandbox_project_number=sandbox_project_number,
                )
            )
        else:
            errors.append(f"Unsupported pack '{verdict_pack}' for live verification.")

    return errors
