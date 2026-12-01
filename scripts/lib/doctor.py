"""Preflight diagnostic engine for `fde-factory doctor` (F1).

Follows ADR-001 (upstream-first): delegates host, Hub, and broker diagnostics to native
`scion doctor --format json` when `scion` is installed, and adds factory-specific checks
(compat.yaml pin verification, skills.lock, WORKAROUNDS TTL, repo config, and GCP Org Policies).
"""
from __future__ import annotations

import json
import pathlib
import re
import shutil
import subprocess
from typing import Any, Callable

from scripts.lib.budget_engine import check_workarounds_ttl
from scripts.lib.compat_checks import check_cross_pack_compat_parity
from scripts.lib.io_utils import load_yaml
from scripts.lib.lock_verifier import verify_skills_lock
from scripts.lib.onboard_validator import validate_factory_repo
from scripts.lib.sanitizer import scan_repository

RunFn = Callable[[list[str]], tuple[int, str, str]]
SCION_VER_RE = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.]+)?")
ORG_POLICIES_OF_INTEREST: tuple[tuple[str, str], ...] = (
    ("compute.vmExternalIpAccess", "Confirmed no-external-IP VM required (handled by Lite VM default)."),
    (
        "iam.allowedPolicyMemberDomains",
        "Domain Restricted Sharing active: set enable_budget_pubsub_topic = false unless billing alert SA is permitted.",
    ),
    (
        "gcp.restrictNonCmekServices",
        "CMEK restriction active: set boot_disk_kms_key_self_link and staging_bucket_kms_key_name.",
    ),
)


def default_run(cmd: list[str]) -> tuple[int, str, str]:
    """Runs an external CLI command with a bounded 25-second timeout."""
    try:
        proc = subprocess.run(cmd, text=True, capture_output=True, timeout=25, check=False)
        return proc.returncode, proc.stdout, proc.stderr
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as exc:
        return 127, "", str(exc)


def _check_entry(name: str, status: str, detail: str, data: Any = None) -> dict[str, Any]:
    """Builds a uniform diagnostic check record (`pass`, `warn`, `fail`, or `skip`)."""
    item: dict[str, Any] = {"name": name, "status": status, "detail": detail}
    if data is not None:
        item["data"] = data
    return item


def _check_scion_cli(
    repo_root: pathlib.Path,
    scion_bin: str,
    hub_url: str,
    run_fn: RunFn,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """Checks Scion binary version against compat.yaml and composes native `scion doctor --format json`."""
    checks: list[dict[str, Any]] = []
    resolved = scion_bin or (shutil.which("scion") or "")
    if not resolved:
        checks.append(_check_entry("scion_binary", "warn", "scion CLI not found on PATH; skipped live Scion checks."))
        return checks, None

    rc, out, err = run_fn([resolved, "version"])
    match = SCION_VER_RE.search(out + err)
    detected = match.group(0).rstrip(".") if match else ""
    compat = load_yaml(repo_root / "compat.yaml")
    tested = list((compat.get("scion") or {}).get("tested") or [])

    if rc != 0 or not detected:
        checks.append(_check_entry("scion_version", "fail", f"Could not determine scion version from '{resolved}'."))
    elif detected in tested:
        checks.append(_check_entry("scion_version", "pass", f"scion {detected} matches compat.yaml tested list {tested}."))
    else:
        checks.append(
            _check_entry(
                "scion_version",
                "fail",
                f"scion {detected} is outside compat.yaml closed tested list {tested}.",
            )
        )

    # Compose native upstream `scion doctor --format json` regardless of exit code (ADV-L8).
    doc_cmd = [resolved, "doctor", "--format", "json"]
    if hub_url:
        doc_cmd.extend(["--hub", hub_url])
    d_rc, d_out, d_err = run_fn(doc_cmd)
    native_payload: dict[str, Any] | None = None
    if d_out.strip():
        try:
            parsed = json.loads(d_out)
            if isinstance(parsed, dict):
                native_payload = parsed
                nat_status = str(parsed.get("status") or ("fail" if d_rc != 0 else "unknown")).lower()
                mapped = "pass" if nat_status == "pass" and d_rc == 0 else ("warn" if nat_status == "warn" and d_rc == 0 else "fail")
                checks.append(
                    _check_entry(
                        "scion_native_doctor",
                        mapped,
                        f"Native scion doctor reported status='{nat_status}' (rc={d_rc}).",
                    )
                )
        except json.JSONDecodeError:
            checks.append(
                _check_entry(
                    "scion_native_doctor",
                    "fail" if d_rc != 0 else "warn",
                    f"Native scion doctor returned non-JSON output (rc={d_rc}).",
                )
            )
    else:
        checks.append(
            _check_entry(
                "scion_native_doctor",
                "fail" if d_rc != 0 else "warn",
                f"Native scion doctor did not return JSON (rc={d_rc}): {(d_err or d_out).strip()[:160]}",
            )
        )
    return checks, native_payload


def _check_gcp_project(gcp_project: str, gcloud_config: str, run_fn: RunFn) -> list[dict[str, Any]]:
    """Checks active gcloud authentication and key enterprise Org Policies on gcp_project."""
    checks: list[dict[str, Any]] = []
    gcloud_bin = shutil.which("gcloud")
    if not gcloud_bin:
        return [_check_entry("gcp_gcloud", "fail", "gcloud CLI not found on PATH for --gcp-project check.")]

    base = [gcloud_bin]
    if gcloud_config:
        base.append(f"--configuration={gcloud_config}")

    rc, out, err = run_fn([*base, "auth", "list", "--filter=status:ACTIVE", "--format=value(account)"])
    acct = out.strip().splitlines()[0] if rc == 0 and out.strip() else ""
    if acct:
        checks.append(_check_entry("gcp_auth", "pass", f"Active gcloud identity: {acct}"))
    else:
        checks.append(_check_entry("gcp_auth", "fail", f"No active gcloud account found: {err.strip()[:140]}"))
        return checks

    for constraint, hint in ORG_POLICIES_OF_INTEREST:
        p_rc, p_out, _ = run_fn(
            [
                *base,
                "resource-manager",
                "org-policies",
                "describe",
                constraint,
                f"--project={gcp_project}",
                "--effective",
                "--format=json",
            ]
        )
        if p_rc != 0:
            checks.append(
                _check_entry(
                    f"org_policy:{constraint}",
                    "warn",
                    f"Could not inspect effective policy {constraint} on {gcp_project} (lacks orgpolicy viewer or API disabled).",
                )
            )
            continue
        try:
            pol = json.loads(p_out)
        except json.JSONDecodeError:
            pol = {}
        list_pol = pol.get("listPolicy") if isinstance(pol.get("listPolicy"), dict) else {}
        restrictive_list = (
            str(list_pol.get("allValues") or "").upper() == "DENY"
            or bool(list_pol.get("deniedValues"))
            or (bool(list_pol.get("allowedValues")) and str(list_pol.get("allValues") or "").upper() != "ALLOW")
        )
        enforced = bool((pol.get("booleanPolicy") or {}).get("enforced")) or restrictive_list
        if enforced:
            checks.append(_check_entry(f"org_policy:{constraint}", "warn", f"Enforced on {gcp_project}. {hint}"))
        else:
            checks.append(_check_entry(f"org_policy:{constraint}", "pass", f"Not restricting {gcp_project}."))
    return checks


def run_doctor(
    repo_root: pathlib.Path,
    *,
    target_repo: pathlib.Path | None = None,
    hub_url: str = "",
    gcp_project: str = "",
    gcloud_config: str = "",
    scion_bin: str = "",
    run_sanitize: bool = False,
    run_fn: RunFn = default_run,
) -> dict[str, Any]:
    """Executes all factory preflight diagnostics and returns a structured status report."""
    checks: list[dict[str, Any]] = []

    parity_errs = check_cross_pack_compat_parity(repo_root)
    checks.append(
        _check_entry(
            "compat_parity",
            "pass" if not parity_errs else "fail",
            "All compat.yaml files match root pins." if not parity_errs else "; ".join(parity_errs[:3]),
        )
    )

    lock_errs = verify_skills_lock(repo_root / "skills.lock", compat_path=repo_root / "compat.yaml")
    checks.append(
        _check_entry(
            "skills_lock",
            "pass" if not lock_errs else "fail",
            "skills.lock pins and licenses valid." if not lock_errs else "; ".join(lock_errs[:3]),
        )
    )

    ttl_errs = check_workarounds_ttl(repo_root / "WORKAROUNDS.yaml")
    checks.append(
        _check_entry(
            "workarounds_ttl",
            "pass" if not ttl_errs else "fail",
            "All WORKAROUNDS.yaml entries within 90-day TTL." if not ttl_errs else "; ".join(ttl_errs[:3]),
        )
    )

    if run_sanitize:
        san_errs = scan_repository(repo_root)
        checks.append(
            _check_entry(
                "clean_room_sanitizer",
                "pass" if not san_errs else "fail",
                "0 clean-room violations." if not san_errs else f"{len(san_errs)} violation(s) detected.",
            )
        )

    scion_checks, native_doctor = _check_scion_cli(repo_root, scion_bin, hub_url, run_fn)
    checks.extend(scion_checks)

    if target_repo is not None:
        rep = validate_factory_repo(target_repo, schemas_dir=repo_root / "schemas")
        checks.append(
            _check_entry(
                "target_repo_factory_config",
                "pass" if rep["ok"] else "fail",
                f"Validated {target_repo} factory config." if rep["ok"] else "; ".join(rep.get("errors", [])[:3]),
            )
        )

    if gcp_project:
        checks.extend(_check_gcp_project(gcp_project, gcloud_config, run_fn))

    statuses = {c["status"] for c in checks}
    overall = "fail" if "fail" in statuses else ("warn" if "warn" in statuses else "pass")
    return {
        "ok": overall != "fail",
        "status": overall,
        "checks": checks,
        "scion_doctor": native_doctor,
    }
