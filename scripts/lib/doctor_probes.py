"""Low-level GCP CLI/REST read-only probes shared by `doctor_gcp` and `doctor`.

Provides bounded REST calls with 429/5xx retry, JSON landing-zone null-safe extraction,
and role-scoped Stage 01 IAM/API inspection helpers.
"""
from __future__ import annotations

import http.client
import json
import shutil
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

RunFn = Callable[[list[str]], tuple[int, str, str]]
HttpPostFn = Callable[[str, dict[str, str], dict[str, Any]], tuple[int, dict[str, Any]]]
HttpGetFn = Callable[[str, dict[str, str]], tuple[int, dict[str, Any]]]
CORE_COLD_START_APIS = ("serviceusage.googleapis.com", "cloudresourcemanager.googleapis.com", "iam.googleapis.com")
BASE_BOOTSTRAP_PERMS = (
    "resourcemanager.projects.setIamPolicy",
    "iam.serviceAccounts.create",
    "iam.roles.create",
    "serviceusage.services.enable",
)
HUB_NETWORK_BOOTSTRAP_PERMS = (
    "compute.networks.create",
    "compute.firewalls.create",
)
HUB_DELTA_WATCHER_BOOTSTRAP_PERMS = (
    "secretmanager.secrets.create",
    "secretmanager.secrets.setIamPolicy",
)
HUB_BOOTSTRAP_PERMS = (
    "artifactregistry.repositories.create",
    "storage.buckets.create",
    # Stage 01 sets user_project_override = true with billing_project = hub, so every API call needs
    # serviceusage.services.use on the Hub. A new project can lag on this grant for minutes (Q03-F1).
    "serviceusage.services.use",
)


def make_check(name: str, status: str, detail: str, data: Any = None) -> dict[str, Any]:
    """Builds a uniform diagnostic check record (`pass`, `warn`, `fail`, or `skip`)."""
    item: dict[str, Any] = {"name": name, "status": status, "detail": detail}
    if data is not None:
        item["data"] = data
    return item


def lz_val(landing_zone: dict[str, Any], key: str) -> str:
    """Extracts a trimmed scalar string from Terraform `output -json`, handling JSON null safely."""
    entry = landing_zone.get(key)
    val = entry.get("value") if isinstance(entry, dict) else entry
    return "" if val is None else str(val).strip()


def lz_bool(landing_zone: dict[str, Any], key: str) -> bool | None:
    """Extracts an explicit boolean output from Terraform `output -json`, or None when absent."""
    entry = landing_zone.get(key)
    val = entry.get("value") if isinstance(entry, dict) else entry
    return val if isinstance(val, bool) else None


def lz_obj(landing_zone: dict[str, Any], key: str) -> dict[str, Any]:
    """Extracts an object output from Terraform `output -json`, returning {} when absent or null."""
    entry = landing_zone.get(key)
    val = entry.get("value") if isinstance(entry, dict) and "value" in entry else entry
    return val if isinstance(val, dict) else {}


def default_http_get(url: str, headers: dict[str, str]) -> tuple[int, dict[str, Any]]:
    """Executes one read-only JSON GET request against Google Cloud REST APIs."""
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8", errors="replace").strip()
            body = json.loads(raw) if raw else {}
            return int(resp.status), body if isinstance(body, dict) else {}
    except urllib.error.HTTPError as exc:
        err_raw = exc.read().decode("utf-8", errors="replace")[:240] if getattr(exc, "fp", None) else ""
        return int(exc.code), {"error": err_raw or str(exc.code)}
    except (http.client.HTTPException, urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        return 0, {"error": str(exc)[:180]}


def default_http_post(
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    *,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> tuple[int, dict[str, Any]]:
    """Sends a JSON POST request with one retry on HTTP 429/5xx using stdlib urllib."""
    body_bytes = json.dumps(payload).encode("utf-8")
    for attempt in range(2):
        req = urllib.request.Request(url, data=body_bytes, headers={"Content-Type": "application/json", **headers}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                body = json.loads(raw) if raw.strip() else {}
                return int(resp.status), (body if isinstance(body, dict) else {})
        except urllib.error.HTTPError as exc:
            err_raw = exc.read().decode("utf-8", errors="replace") if getattr(exc, "fp", None) else ""
            err_info: dict[str, Any] = {"error": exc.reason or str(exc.code)}
            try:
                parsed = json.loads(err_raw) if err_raw.strip() else {}
                if isinstance(parsed, dict) and isinstance(parsed.get("error"), dict):
                    err_info["status"] = parsed["error"].get("status") or ""
                    err_info["error"] = parsed["error"].get("message") or err_info["error"]
                    if parsed["error"].get("type"):
                        err_info["error_type"] = parsed["error"].get("type")
                    if parsed.get("request_id"):
                        err_info["request_id"] = parsed.get("request_id")
            except json.JSONDecodeError:
                pass
            if int(exc.code) in (429, 500, 502, 503, 504) and attempt == 0:
                sleep_fn(0.2)
                continue
            return int(exc.code), err_info
        except (http.client.HTTPException, urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            if attempt == 0:
                sleep_fn(0.2)
                continue
            return 0, {"error": str(exc)[:180]}
    return 0, {"error": "Unexpected retry exhaustion"}


def gcloud_base(gcloud_config: str) -> tuple[list[str] | None, dict[str, Any] | None]:
    """Resolves `gcloud` binary and optional configuration flag without mutating host config."""
    gcloud_bin = shutil.which("gcloud")
    if not gcloud_bin:
        return None, make_check("gcp_gcloud", "fail", "gcloud CLI not found on PATH for GCP checks.")
    return ([gcloud_bin, f"--configuration={gcloud_config}"] if gcloud_config else [gcloud_bin]), None


def check_active_gcloud_auth(base: list[str], run_fn: RunFn) -> tuple[bool, dict[str, Any]]:
    """Checks for an active authenticated `gcloud` identity before probing GCP APIs."""
    rc, out, err = run_fn([*base, "auth", "list", "--filter=status:ACTIVE", "--format=value(account)"])
    acct = out.strip().splitlines()[0] if rc == 0 and out.strip() else ""
    if acct:
        return True, make_check("gcp_auth", "pass", f"Active gcloud identity: {acct}")
    return False, make_check("gcp_auth", "fail", f"No active gcloud account found: {err.strip()[:140]}")


def bootstrap_perms_for_roles(
    roles: list[str],
    wif_enabled: bool,
    *,
    create_custom_vpc: bool = True,
    enable_delta_watcher: bool = False,
    existing_inference_predict_role: bool = False,
) -> list[str]:
    """Selects role-specific Stage 01 bootstrap permissions for one project."""
    perms = list(BASE_BOOTSTRAP_PERMS)
    if existing_inference_predict_role and roles == ["inference"]:
        perms = [p for p in perms if p != "iam.roles.create"]
    if "hub" in roles:
        if create_custom_vpc:
            perms.extend(HUB_NETWORK_BOOTSTRAP_PERMS)
        if enable_delta_watcher:
            perms.extend(HUB_DELTA_WATCHER_BOOTSTRAP_PERMS)
        perms.extend(HUB_BOOTSTRAP_PERMS)
    if "sandbox" in roles:
        perms.append("artifactregistry.repositories.create")
        if wif_enabled:
            perms.append("iam.workloadIdentityPools.create")
    return list(dict.fromkeys(perms))


def probe_project_apis_and_iam(
    base: list[str],
    pid: str,
    roles: list[str],
    suffix: str,
    run_fn: RunFn,
    token: str,
    http_post_fn: HttpPostFn,
    wif_enabled: bool,
    *,
    create_custom_vpc: bool = True,
    enable_delta_watcher: bool = False,
    existing_inference_predict_role: bool = False,
) -> list[dict[str, Any]]:
    """Probes cold-start APIs via gcloud and caller Stage 01 IAM permissions via Resource Manager REST."""
    checks: list[dict[str, Any]] = []
    s_rc, s_out, _ = run_fn([*base, "services", "list", "--enabled", f"--project={pid}", "--format=value(config.name)"])
    if s_rc != 0:
        checks.append(make_check(f"cold_start_apis{suffix}", "warn", f"Could not list enabled APIs on {pid} (missing serviceusage.services.list). Verify {list(CORE_COLD_START_APIS)}."))
    else:
        missing = [api for api in CORE_COLD_START_APIS if api not in {line.strip() for line in s_out.splitlines() if line.strip()}]
        checks.append(make_check(f"cold_start_apis{suffix}", "warn" if missing else "pass", f"Missing core APIs on {pid}: {missing}." if missing else f"Core cold-start APIs enabled on {pid}."))

    if not token:
        checks.append(make_check(f"caller_bootstrap_iam{suffix}", "warn", f"Could not obtain gcloud access token for {pid}. Verify Stage 01 permissions before apply."))
        return checks
    needed = bootstrap_perms_for_roles(
        roles,
        wif_enabled,
        create_custom_vpc=create_custom_vpc,
        enable_delta_watcher=enable_delta_watcher,
        existing_inference_predict_role=existing_inference_predict_role,
    )
    url = f"https://cloudresourcemanager.googleapis.com/v3/projects/{urllib.parse.quote(pid, safe='')}:testIamPermissions"
    status, body = http_post_fn(url, {"Authorization": f"Bearer {token}"}, {"permissions": needed})
    if status != 200:
        err_note = f" [{body.get('status')}]" if body.get("status") else ""
        checks.append(make_check(f"caller_bootstrap_iam{suffix}", "warn", f"Could not probe caller IAM permissions on {pid} via Resource Manager API (HTTP {status}{err_note}). Verify Stage 01 permissions before apply."))
    else:
        granted = set(body.get("permissions") or [])
        missing_p = [perm for perm in needed if perm not in granted]
        checks.append(make_check(f"caller_bootstrap_iam{suffix}", "warn" if missing_p else "pass", f"Caller lacks Stage 01 permissions on {pid}: {missing_p}." if missing_p else f"Caller holds the probed bootstrap permissions on {pid}."))
    return checks


def check_iam_inventory(base: list[str], projects: dict[str, str], items: list[dict[str, Any]], cmd_tail: list[str], check_prefix: str, noun: str, key_fn: Callable[[dict[str, Any], str], str], run_fn: RunFn, extract_id: Callable[[str], str]) -> list[dict[str, Any]]:
    """Verifies expected SAs or Custom Roles per project using a single inventory query each."""
    by_proj: dict[str, list[str]] = {}
    for item in items:
        pid = projects.get(item["project_var"].replace("_project_id", ""), "")
        if pid:
            by_proj.setdefault(pid, []).append(key_fn(item, pid))
    out_checks: list[dict[str, Any]] = []
    for pid, expected in by_proj.items():
        rc, out, _ = run_fn([*base, *cmd_tail, f"--project={pid}"])
        if rc != 0:
            out_checks.append(make_check(f"{check_prefix}:{pid}", "warn", f"Could not list {noun} on {pid}."))
        else:
            existing = {extract_id(line.strip()) for line in out.splitlines() if line.strip()}
            missing = [x for x in dict.fromkeys(expected) if x not in existing]
            out_checks.append(make_check(f"{check_prefix}:{pid}", "fail" if missing else "pass", f"Missing {noun} on {pid}: {missing}" if missing else f"All expected {noun} present on {pid}."))
    return out_checks


def platform_health_warnings(parsed: dict[str, Any]) -> list[str]:
    """Collects non-empty warning messages from native scion doctor platformHealth checks (Q10-F11)."""
    plat = parsed.get("platformHealth") if isinstance(parsed.get("platformHealth"), dict) else {}
    warnings: list[str] = []
    for chk in plat.get("checks") or []:
        if not isinstance(chk, dict):
            continue
        if str(chk.get("status") or "").lower() != "warn":
            continue
        msg = str(chk.get("message") or "").strip()
        name = str(chk.get("name") or "").strip()
        if msg:
            warnings.append(f"{name}: {msg}" if name else msg)
    return warnings


def is_remote_hub_local_docker_only_fail(parsed: dict[str, Any]) -> bool:
    """Returns True when a remote Hub is healthy and only local workstation Docker failed (Q01-F2)."""
    plat = parsed.get("platformHealth") if isinstance(parsed.get("platformHealth"), dict) else {}
    if str(plat.get("status") or "").lower() != "pass":
        return False
    for sec_key in ("platformHealth", "hubHealth", "general"):
        sec = parsed.get(sec_key) if isinstance(parsed.get(sec_key), dict) else {}
        if any(str(c.get("status") or "").lower() == "fail" for c in (sec.get("checks") or []) if isinstance(c, dict)):
            return False
    rt = parsed.get("runtime") if isinstance(parsed.get("runtime"), dict) else {}
    rt_fails = [c for c in (rt.get("checks") or []) if isinstance(c, dict) and str(c.get("status") or "").lower() == "fail"]
    return bool(rt_fails) and all(str(c.get("name") or "").lower() == "docker" for c in rt_fails)
