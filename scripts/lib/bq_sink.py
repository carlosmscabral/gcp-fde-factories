"""Self-contained BigQuery REST v2 batch-load and idempotent MERGE sink (ADR-024, INV-23).

Uses Python stdlib `urllib` exclusively (INV-01). Loads sanitized rows via free batch load jobs
into the isolated `_staging` dataset (H1/L1), executes partition-bounded idempotent MERGE with
`maximumBytesBilled` caps (H2/L2) and transient 429/5xx/concurrent-update retries, and degrades
non-blockingly unless `strict=True`.
"""
from __future__ import annotations

import json, os, pathlib, sys, time, urllib.error, urllib.parse, urllib.request, uuid
from typing import Any, Callable

from scripts.lib.bq_schema import TABLE_SCHEMAS, build_merge_sql, merge_key_tuple, sanitize_bq_row, validate_bq_identifiers
from scripts.lib.kaizen_gcp_obs import resolve_gcp_access_token

BqHttpFn = Callable[[str, str, dict[str, str], bytes | None], tuple[int, dict[str, Any]]]
BQ_API_BASE = "https://bigquery.googleapis.com"
IAM_CRED_URL = "https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/{sa}:generateAccessToken"
DEFAULT_MAX_BYTES_BILLED = 10 * 1024 * 1024 * 1024


def default_bq_http(url: str, method: str, headers: dict[str, str], body: bytes | None = None) -> tuple[int, dict[str, Any]]:
    """Executes one HTTP request against BigQuery or IAM Credentials REST APIs with stdlib urllib."""
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8", errors="replace").strip()
            parsed = json.loads(raw) if raw else {}
            return int(resp.status), parsed if isinstance(parsed, dict) else {"data": parsed}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")[:400] if getattr(exc, "fp", None) else ""
        try:
            parsed = json.loads(raw) if raw.strip() else {"error": raw}
        except json.JSONDecodeError:
            parsed = {"error": raw or str(exc.code)}
        return int(exc.code), parsed if isinstance(parsed, dict) else {"error": raw}
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        return 0, {"error": str(exc)[:300]}


def _http_with_retry(
    http_fn: BqHttpFn, url: str, method: str, headers: dict[str, str], body: bytes | None,
    sleep_fn: Callable[[float], None], retries: int = 3,
) -> tuple[int, dict[str, Any]]:
    """Retries transient HTTP 429/5xx/network failures with bounded backoff (L1)."""
    code, resp = 0, {}
    for attempt in range(retries):
        code, resp = http_fn(url, method, headers, body)
        if code not in (0, 429, 500, 502, 503, 504) or attempt == retries - 1:
            return code, resp
        sleep_fn(0.5 * (attempt + 1))
    return code, resp


def resolve_bq_target(
    *, project_id: str = "", dataset_id: str = "", staging_dataset_id: str = "", location: str = "",
    writer_sa: str = "", stage01_outputs_path: pathlib.Path | None = None, env: dict[str, str] | None = None,
) -> dict[str, str]:
    """Resolves BigQuery coordinates giving explicit flags and env precedence over stage01-outputs.json (L3)."""
    src_env = os.environ if env is None else env
    proj = project_id.strip() or src_env.get("FACTORY_BQ_PROJECT", "").strip()
    ds = dataset_id.strip() or src_env.get("FACTORY_BQ_DATASET", "").strip()
    stg_ds = staging_dataset_id.strip() or src_env.get("FACTORY_BQ_STAGING_DATASET", "").strip()
    loc = location.strip() or src_env.get("FACTORY_BQ_LOCATION", "").strip()
    sa = writer_sa.strip() or src_env.get("FACTORY_BQ_WRITER_SA", "").strip()
    if ds and ("." in ds or ":" in ds):
        p_part, d_part = ds.split(":" if ":" in ds else ".", 1)
        proj, ds = proj or p_part.strip(), d_part.strip()
    explicit_override = bool(proj and ds)
    if stage01_outputs_path is not None and stage01_outputs_path.is_file():
        raw = json.loads(stage01_outputs_path.read_text(encoding="utf-8"))
        entry = raw.get("bigquery_analytics") if isinstance(raw, dict) else None
        bq_out = entry.get("value") if isinstance(entry, dict) and "value" in entry else entry
        if isinstance(bq_out, dict):
            if bq_out.get("enabled") is False and not explicit_override:
                return {"enabled": "false", "project_id": "", "dataset_id": "", "staging_dataset_id": "", "location": "", "writer_sa": ""}
            proj = proj or str(bq_out.get("project_id") or "").strip()
            ds = ds or str(bq_out.get("dataset_id") or "").strip()
            stg_ds = stg_ds or str(bq_out.get("staging_dataset_id") or "").strip()
            loc = loc or str(bq_out.get("location") or "").strip()
            sa = sa or str(bq_out.get("writer_sa_email") or "").strip()
    if ds and not stg_ds:
        stg_ds = f"{ds}_staging"
    return {"enabled": "true" if (proj and ds) else "false", "project_id": proj, "dataset_id": ds, "staging_dataset_id": stg_ds, "location": loc, "writer_sa": sa}


def impersonate_service_account(target_sa: str, base_token: str, *, http_fn: BqHttpFn = default_bq_http) -> str:
    """Mints a short-lived BigQuery-scoped OAuth token for target_sa via IAM Credentials API."""
    url = IAM_CRED_URL.format(sa=urllib.parse.quote(target_sa, safe=""))
    payload = json.dumps({"scope": ["https://www.googleapis.com/auth/bigquery"]}).encode("utf-8")
    code, body = http_fn(url, "POST", {"Authorization": f"Bearer {base_token}", "Content-Type": "application/json"}, payload)
    tok = str(body.get("accessToken") or "").strip()
    if code != 200 or not tok:
        raise RuntimeError(f"IAM impersonation for '{target_sa}' failed (HTTP {code}): {body.get('error') or body}")
    return tok


def _sanitize_and_dedupe(table: str, rows: list[dict[str, Any]], *, fail_fast: bool) -> tuple[list[dict[str, Any]], int]:
    """Sanitizes rows (quarantining invalid rows individually unless fail_fast) and deduplicates by MERGE key (H4)."""
    deduped: dict[tuple[Any, ...], dict[str, Any]] = {}
    rejected = 0
    for idx, raw in enumerate(rows):
        try:
            clean = sanitize_bq_row(table, raw)
            deduped[merge_key_tuple(table, clean)] = clean
        except ValueError as exc:
            if fail_fast:
                raise
            rejected += 1
            print(f"BQ ROW QUARANTINED ({table}[{idx}]): {exc}", file=sys.stderr)
    return list(deduped.values()), rejected


def _build_multipart_load_body(
    project_id: str, staging_dataset_id: str, staging_table: str, table: str, location: str, ndjson_bytes: bytes, boundary: str,
) -> bytes:
    """Constructs a BigQuery multipart/related batch load request payload (never streaming inserts)."""
    meta = {
        "jobReference": {"projectId": project_id, **({"location": location} if location else {})},
        "configuration": {"load": {
            "destinationTable": {"projectId": project_id, "datasetId": staging_dataset_id, "tableId": staging_table},
            "schema": {"fields": TABLE_SCHEMAS[table]}, "sourceFormat": "NEWLINE_DELIMITED_JSON",
            "writeDisposition": "WRITE_TRUNCATE", "createDisposition": "CREATE_IF_NEEDED", "ignoreUnknownValues": False,
        }},
    }
    meta_bytes, b = json.dumps(meta, separators=(",", ":")).encode("utf-8"), boundary.encode("ascii")
    return (
        b"--" + b + b"\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n" + meta_bytes + b"\r\n"
        + b"--" + b + b"\r\nContent-Type: application/octet-stream\r\n\r\n" + ndjson_bytes + b"\r\n--" + b + b"--\r\n"
    )


def _poll_job(
    project_id: str, job_id: str, location: str, headers: dict[str, str],
    *, http_fn: BqHttpFn, sleep_fn: Callable[[float], None], max_polls: int = 45,
) -> dict[str, Any]:
    """Polls a BigQuery job with 429/5xx retry until DONE and raises RuntimeError on errorResult or timeout."""
    loc_q = f"?location={urllib.parse.quote(location, safe='')}" if location else ""
    url = f"{BQ_API_BASE}/bigquery/v2/projects/{urllib.parse.quote(project_id, safe='')}/jobs/{urllib.parse.quote(job_id, safe='')}{loc_q}"
    for attempt in range(max_polls):
        code, body = _http_with_retry(http_fn, url, "GET", headers, None, sleep_fn)
        if code != 200:
            raise RuntimeError(f"BigQuery job poll '{job_id}' failed (HTTP {code}): {body.get('error') or body}")
        status = body.get("status") if isinstance(body.get("status"), dict) else {}
        if str(status.get("state") or "").upper() == "DONE":
            if status.get("errorResult"):
                raise RuntimeError(f"BigQuery job '{job_id}' failed: {status['errorResult']}")
            return body
        sleep_fn(min(2.0, 0.25 * (attempt + 1)))
    raise RuntimeError(f"BigQuery job '{job_id}' did not complete within poll budget.")


def _discover_dataset_location(project_id: str, dataset_id: str, headers: dict[str, str], http_fn: BqHttpFn) -> str:
    """Fetches dataset location from BigQuery metadata when callers omit `--bq-location`."""
    url = f"{BQ_API_BASE}/bigquery/v2/projects/{urllib.parse.quote(project_id, safe='')}/datasets/{urllib.parse.quote(dataset_id, safe='')}"
    code, body = http_fn(url, "GET", headers, None)
    return str(body.get("location") or "").strip() if code == 200 else ""


def export_rows_to_bigquery(
    *, project_id: str, dataset_id: str, table: str, rows: list[dict[str, Any]], staging_dataset_id: str = "",
    location: str = "", access_token: str = "", impersonate_sa: str = "", dry_run: bool = False,
    fail_fast: bool = False, max_bytes_billed: int = DEFAULT_MAX_BYTES_BILLED,
    http_fn: BqHttpFn = default_bq_http, sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Sanitizes, batch-loads into staging dataset, MERGEs with maximumBytesBilled cap, and cleans up staging."""
    stg_ds = staging_dataset_id.strip() or f"{dataset_id}_staging"
    validate_bq_identifiers(project_id, dataset_id, table)
    validate_bq_identifiers(project_id, stg_ds, "_stg_probe")
    clean_rows, rejected = _sanitize_and_dedupe(table, rows, fail_fast=fail_fast)
    staging_table = f"_stg_{table[:24]}_{uuid.uuid4().hex[:12]}"
    dates = [str(r[k])[:10] for r in clean_rows for k in ("snapshot_date", "created_at_utc", "executed_at_utc") if r.get(k)]
    merge_sql = build_merge_sql(project_id, dataset_id, table, staging_table, staging_dataset_id=stg_ds, min_partition_date=min(dates) if dates else "")
    if not clean_rows:
        return {"table": table, "rows_exported": 0, "rows_rejected": rejected, "dry_run": dry_run, "skipped": True}
    if dry_run:
        return {"table": table, "rows_exported": len(clean_rows), "rows_rejected": rejected, "dry_run": True, "staging_dataset": stg_ds, "staging_table": staging_table, "merge_sql": merge_sql, "rows": clean_rows}

    base_tok = access_token.strip() or resolve_gcp_access_token()
    if not base_tok:
        raise RuntimeError("Failed to resolve GCP OAuth access token for BigQuery export.")
    token = impersonate_service_account(impersonate_sa, base_tok, http_fn=http_fn) if impersonate_sa.strip() else base_tok
    auth_headers = {"Authorization": f"Bearer {token}", "x-goog-user-project": project_id}
    eff_loc = location.strip() or _discover_dataset_location(project_id, dataset_id, auth_headers, http_fn)
    ndjson = ("\n".join(json.dumps(r, separators=(",", ":")) for r in clean_rows) + "\n").encode("utf-8")
    boundary = f"bqbatch_{uuid.uuid4().hex}"
    load_body = _build_multipart_load_body(project_id, stg_ds, staging_table, table, eff_loc, ndjson, boundary)
    load_url = f"{BQ_API_BASE}/upload/bigquery/v2/projects/{urllib.parse.quote(project_id, safe='')}/jobs?uploadType=multipart"
    try:
        l_code, l_resp = _http_with_retry(http_fn, load_url, "POST", {**auth_headers, "Content-Type": f"multipart/related; boundary={boundary}"}, load_body, sleep_fn)
        if l_code not in (200, 201):
            raise RuntimeError(f"BigQuery batch load into '{stg_ds}.{staging_table}' failed (HTTP {l_code}): {l_resp.get('error') or l_resp}")
        l_ref = l_resp.get("jobReference") if isinstance(l_resp.get("jobReference"), dict) else {}
        l_job_id, l_loc = str(l_ref.get("jobId") or ""), str(l_ref.get("location") or eff_loc)
        if l_job_id:
            _poll_job(project_id, l_job_id, l_loc, auth_headers, http_fn=http_fn, sleep_fn=sleep_fn)
        q_url = f"{BQ_API_BASE}/bigquery/v2/projects/{urllib.parse.quote(project_id, safe='')}/jobs"
        q_payload = json.dumps({"jobReference": {"projectId": project_id, **({"location": l_loc} if l_loc else {})}, "configuration": {"query": {"query": merge_sql, "useLegacySql": False, "maximumBytesBilled": str(max(1024 * 1024, int(max_bytes_billed)))}}}).encode("utf-8")
        q_job_id = ""
        for merge_try in range(3):
            q_code, q_resp = _http_with_retry(http_fn, q_url, "POST", {**auth_headers, "Content-Type": "application/json"}, q_payload, sleep_fn)
            if q_code not in (200, 201):
                raise RuntimeError(f"BigQuery MERGE job for '{table}' failed (HTTP {q_code}): {q_resp.get('error') or q_resp}")
            q_ref = q_resp.get("jobReference") if isinstance(q_resp.get("jobReference"), dict) else {}
            q_job_id = str(q_ref.get("jobId") or "")
            try:
                if q_job_id:
                    _poll_job(project_id, q_job_id, str(q_ref.get("location") or l_loc), auth_headers, http_fn=http_fn, sleep_fn=sleep_fn)
                break
            except RuntimeError as exc:
                if "concurrent update" in str(exc).lower() and merge_try < 2:
                    sleep_fn(1.0 * (merge_try + 1))
                    continue
                raise
        return {"table": table, "rows_exported": len(clean_rows), "rows_rejected": rejected, "dry_run": False, "load_job_id": l_job_id, "merge_job_id": q_job_id}
    finally:
        try:
            del_url = f"{BQ_API_BASE}/bigquery/v2/projects/{urllib.parse.quote(project_id, safe='')}/datasets/{urllib.parse.quote(stg_ds, safe='')}/tables/{urllib.parse.quote(staging_table, safe='')}"
            http_fn(del_url, "DELETE", auth_headers, None)
        except Exception:
            pass


def export_tables_safely(
    table_rows: dict[str, list[dict[str, Any]]], *, target: dict[str, str], strict: bool = False,
    dry_run: bool = False, access_token: str = "", http_fn: BqHttpFn = default_bq_http, sleep_fn: Callable[[float], None] = time.sleep,
) -> tuple[int, dict[str, Any]]:
    """Exports multiple tables non-blockingly unless strict=True, returning (exit_code, summary)."""
    if target.get("enabled") != "true":
        msg = "BigQuery export skipped because destination project/dataset is disabled or unset."
        print(f"BQ EXPORT WARNING: {msg}", file=sys.stderr)
        return (1 if strict else 0), {"ok": not strict, "skipped": True, "warning": msg, "results": []}
    results, errors = [], []
    for table, rows in table_rows.items():
        if not rows:
            continue
        try:
            results.append(export_rows_to_bigquery(
                project_id=target["project_id"], dataset_id=target["dataset_id"],
                staging_dataset_id=target.get("staging_dataset_id", ""), table=table, rows=rows,
                location=target.get("location", ""), access_token=access_token, impersonate_sa=target.get("writer_sa", ""),
                dry_run=dry_run, fail_fast=strict, http_fn=http_fn, sleep_fn=sleep_fn,
            ))
        except Exception as exc:
            errors.append(f"{table}: {exc}")
            print(f"BQ EXPORT WARNING: {table}: {exc}", file=sys.stderr)
    return (1 if (errors and strict) else 0), {"ok": not errors, "results": results, "errors": errors}
