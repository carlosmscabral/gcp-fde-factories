"""Regression tests for Stage 03 native Scion token budget reconciliation (ADR-026, ISSUE-36).

Tests parser strict typing and range checks, fail-closed enforcement (H1), declarative cap
removal on null/omitted blocks (M1), no client-side creation of system-seeded limit names (M3),
upstream `items` JSON envelopes (L5), If-Match + HTTP 412/428 retry and missing-updatedAt guard
(L2), Hub ID/timestamp injection validation (L3), and visible INV-18 403 diagnostics (L1).
"""
from __future__ import annotations

import http.server
import importlib.util
import json
import os
import pathlib
import stat
import subprocess
import sys
import threading
from typing import Any

import pytest
import yaml

from tests.helpers.paths import REPO_ROOT

HUB_API_SH = REPO_ROOT / "deploy" / "03-hub-bootstrap" / "lib" / "hub_api.sh"
HUB_TB_SH = REPO_ROOT / "deploy" / "03-hub-bootstrap" / "lib" / "hub_token_budgets.sh"


def _load_parser() -> Any:
    """Imports deploy/03-hub-bootstrap/parse_hub_project.py the same way Stage 03 runs it."""
    spec = importlib.util.spec_from_file_location(
        "parse_hub_project_issue36",
        REPO_ROOT / "deploy" / "03-hub-bootstrap" / "parse_hub_project.py",
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["parse_hub_project_issue36"] = mod
    spec.loader.exec_module(mod)
    return mod


def _start_budget_hub(state: dict[str, Any]) -> tuple[http.server.ThreadingHTTPServer, int]:
    """Starts a stateful loopback mock Hub matching Scion v0.4.0-preview.5 `items` JSON envelopes."""

    class BudgetHubHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _respond(self, code: int, payload: Any) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:  # noqa: N802
            state["calls"].append(("GET", self.path, None, self.headers.get("If-Match")))
            if self.path == "/api/v1/admin/limits":
                code = int(state.get("limits_get_status", 200))
                if code != 200:
                    self._respond(code, {"error": "forbidden"})
                    return
                self._respond(200, {"items": state["limits"]})
                return
            if self.path.startswith("/api/v1/admin/limits/") and self.path.endswith("/entitlements"):
                lid = self.path.split("/")[5]
                self._respond(200, {"items": state["entitlements"].get(lid, [])})
                return
            if self.path.endswith("/usage/budgets"):
                self._respond(200, {"budgets": state.get("usage_budgets", [])})
                return
            self._respond(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            state["calls"].append(("POST", self.path, payload, self.headers.get("If-Match")))
            if self.path.startswith("/api/v1/admin/limits/") and self.path.endswith("/entitlements"):
                if int(state.get("post_ent_status", 201)) != 201:
                    self._respond(int(state["post_ent_status"]), {"error": "forbidden"})
                    return
                lid = self.path.split("/")[5]
                if lid in set(state.get("reject_token_action_limits", ())) and "tokenAction" in payload:
                    self._respond(400, {"error": "tokenAction is rejected for non-token limits"})
                    return
                eid = f"ent-{lid}-{len(state['entitlements'].get(lid, [])) + 1}"
                rec = {"id": eid, "updatedAt": "2026-12-04T15:00:00Z", **payload}
                state["entitlements"].setdefault(lid, []).append(rec)
                self._respond(201, rec)
                return
            self._respond(404, {"error": "not found"})

        def do_PUT(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            if_match = self.headers.get("If-Match")
            state["calls"].append(("PUT", self.path, payload, if_match))
            if self.path.startswith("/api/v1/admin/entitlements/"):
                eid = self.path.rsplit("/", 1)[-1]
                if int(state.get("put_ent_status", 200)) != 200:
                    self._respond(int(state["put_ent_status"]), {"error": "forbidden"})
                    return
                if not if_match:
                    self._respond(428, {"error": "If-Match header is required for updates"})
                    return
                if state.get("fail_next_put_412"):
                    state["fail_next_put_412"] = False
                    for rows in state["entitlements"].values():
                        for row in rows:
                            if row["id"] == eid:
                                row["updatedAt"] = "2026-12-04T15:05:00Z"
                    self._respond(412, {"error": "precondition failed"})
                    return
                if state.get("fail_next_put_412_and_delete"):
                    state["fail_next_put_412_and_delete"] = False
                    for lid, rows in list(state["entitlements"].items()):
                        state["entitlements"][lid] = [r for r in rows if r["id"] != eid]
                    self._respond(412, {"error": "precondition failed"})
                    return
                for lid, rows in state["entitlements"].items():
                    for row in rows:
                        if row["id"] == eid:
                            if lid in set(state.get("reject_token_action_limits", ())) and "tokenAction" in payload:
                                self._respond(400, {"error": "tokenAction is rejected for non-token limits"})
                                return
                            expected = f'"{row["updatedAt"]}"'
                            if if_match != expected:
                                self._respond(412, {"error": "etag mismatch"})
                                return
                            row.update(payload)
                            row["updatedAt"] = "2026-12-04T15:10:00Z"
                            self._respond(200, row)
                            return
                self._respond(404, {"error": "not found"})
                return
            self._respond(404, {"error": "not found"})

        def do_DELETE(self) -> None:  # noqa: N802
            state["calls"].append(("DELETE", self.path, None, self.headers.get("If-Match")))
            if self.path.startswith("/api/v1/admin/entitlements/"):
                eid = self.path.rsplit("/", 1)[-1]
                del_status = int(state.get("delete_ent_status", 204))
                if del_status not in (200, 204):
                    self._respond(del_status, {"error": "delete error"})
                    return
                if not state.get("keep_entitlement_after_delete"):
                    for lid, rows in list(state["entitlements"].items()):
                        state["entitlements"][lid] = [r for r in rows if r["id"] != eid]
                self.send_response(del_status)
                self.end_headers()
                return
            self._respond(404, {"error": "not found"})

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), BudgetHubHandler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, port


def _run_reconcile(
    hub_url: str,
    repo_cfg: dict[str, Any],
    proj_id: str,
    bin_dir: pathlib.Path,
    *,
    token: str = "dummy-hub-token",
    allow_missing: bool = False,
    project_slug: str = "",
) -> subprocess.CompletedProcess[str]:
    """Sources hub_api.sh and hub_token_budgets.sh and runs reconcile_project_token_budgets."""
    cfg_json = json.dumps(repo_cfg)
    env = dict(
        os.environ,
        PATH=f"{bin_dir}:{os.environ.get('PATH', '')}",
        TOKEN_BUDGETS_SEED_POLL_SECONDS="0",
    )
    if token:
        env["SCION_HUB_TOKEN"] = token
    else:
        env.pop("SCION_HUB_TOKEN", None)
    snippet = (
        f'set -euo pipefail\n'
        f'HUB_URL="{hub_url}"\n'
        f'PROJECT_SLUG="{project_slug}"\n'
        f'ALLOW_MISSING_PROJECT_LIMITS="{"true" if allow_missing else "false"}"\n'
        f'source "{HUB_API_SH}"\n'
        f'source "{HUB_TB_SH}"\n'
        f'reconcile_project_token_budgets \'{cfg_json}\' "{proj_id}"\n'
    )
    return subprocess.run(["bash", "-c", snippet], env=env, text=True, capture_output=True, timeout=20)


def _write_scion_settings_stub(bin_dir: pathlib.Path, log_path: pathlib.Path) -> None:
    """Writes a minimal scion CLI stub logging project settings set calls."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    stub = bin_dir / "scion"
    stub.write_text(f'#!/usr/bin/env bash\necho "$*" >> "{log_path}"\nexit 0\n', encoding="utf-8")
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)


@pytest.mark.regression("ISSUE-36")
def test_parser_normalizes_token_budgets_and_enforces_strict_int_bounds(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Confirms Stage 03 parser normalizes valid budgets, rejects floats/strings/bools/overflow, and warns monthly<daily."""
    parser = _load_parser()
    repo = tmp_path / "repo"
    (repo / ".factory").mkdir(parents=True)
    base = {
        "schema_version": "2",
        "slug": "budget-demo",
        "pack": "generic",
        "pack_version": "0.8.0",
        "confirmed_by": "Ana Silva",
        "mode": "ci-only",
        "deploy_target": "none",
        "diversity_profile": "cross-model",
        "autonomy": "supervised",
        "git_flow": {
            "base_branch": "main",
            "branch_pattern": "feat/<issue>-<slug>",
            "commit_convention": "conventional-commits",
            "ci_platform": "github-actions",
        },
        "commands": {"lint": "ruff check .", "test": "pytest -q"},
        "limits": {
            "default_max_duration": "2h",
            "default_max_turns": 60,
            "default_max_model_calls": 150,
            "auto_suspend_idle": True,
            "token_budgets": {
                "project_daily_tokens": 25_000_000,
                "project_monthly_tokens": 10_000_000,
                "action": "suspend_and_pause",
                "unmeasured_harness_policy": "deny",
            },
        },
    }
    (repo / ".factory/factory.yaml").write_text(yaml.safe_dump(base, sort_keys=False), encoding="utf-8")
    parsed = parser.parse_hub_project(repo, expected_pack="generic")
    assert parsed["limits"]["token_budgets"] == {
        "configured": True,
        "project_daily_tokens": 25_000_000,
        "project_monthly_tokens": 10_000_000,
        "action": "suspend_and_pause",
        "unmeasured_harness_policy": "deny",
    }
    assert "lower than project_daily_tokens" in capsys.readouterr().err

    for bad_val in (True, 12.5, "25M", -1, 10**13):
        bad = yaml.safe_load(yaml.safe_dump(base))
        bad["limits"]["token_budgets"]["project_daily_tokens"] = bad_val
        (repo / ".factory/factory.yaml").write_text(yaml.safe_dump(bad, sort_keys=False), encoding="utf-8")
        with pytest.raises(ValueError, match=r"limits[./]token_budgets"):
            parser.parse_hub_project(repo, expected_pack="generic")

    base["limits"]["token_budgets"] = None
    (repo / ".factory/factory.yaml").write_text(yaml.safe_dump(base, sort_keys=False), encoding="utf-8")
    assert parser.parse_hub_project(repo, expected_pack="generic")["limits"]["token_budgets"]["configured"] is False


@pytest.mark.regression("ISSUE-36")
def test_reconcile_token_budgets_fail_closed_idempotent_412_and_declarative_clear(tmp_path: pathlib.Path) -> None:
    """Locks H1 fail-closed, M1 declarative removal, M3 no reserved POST, L1-L3 guards, L5 items envelope, and L9 slug."""
    proj_id = "11111111-aaaa-4bbb-8ccc-555555555555"
    bin_dir = tmp_path / "bin"
    scion_log = tmp_path / "scion.log"
    _write_scion_settings_stub(bin_dir, scion_log)

    state: dict[str, Any] = {
        "calls": [],
        "limits": [
            {"id": "lim-day", "name": "llm_tokens_per_project_day", "resourceType": "llm_tokens"},
            {"id": "lim-month", "name": "llm_tokens_per_project_month", "resourceType": "llm_tokens"},
        ],
        "entitlements": {"lim-day": [], "lim-month": []},
        "usage_budgets": [
            {
                "id": "bgt-day-1",
                "limit_name": "llm_tokens_per_project_day",
                "state": "ok",
                "token_action": "pause_new",
                "consumed": 43564,
                "cap": 25_000_000,
                "window_end_utc": "2026-12-05T00:00:00Z",
            },
        ],
    }
    server, port = _start_budget_hub(state)
    hub_url = f"http://127.0.0.1:{port}"
    try:
        cfg = {
            "limits": {
                "token_budgets": {
                    "configured": True,
                    "project_daily_tokens": 25_000_000,
                    "project_monthly_tokens": 300_000_000,
                    "action": "pause_new",
                    "unmeasured_harness_policy": "allow",
                }
            }
        }
        # 1. H1: Unset SCION_HUB_TOKEN fails closed when caps are declared, unless override is passed.
        r_no_tok = _run_reconcile(hub_url, cfg, proj_id, bin_dir, token="", project_slug="demo-slug")
        assert r_no_tok.returncode == 1
        assert "TOKEN BUDGETS: FAILED" in r_no_tok.stdout
        assert "SCION_HUB_TOKEN is unset" in r_no_tok.stderr
        assert "project settings set --project=demo-slug usageUnmeasuredPolicy allow" in scion_log.read_text(encoding="utf-8")

        r_override = _run_reconcile(hub_url, cfg, proj_id, bin_dir, token="", allow_missing=True)
        assert r_override.returncode == 0
        assert "TOKEN BUDGETS: NOT ENFORCED (override)" in r_override.stdout

        # 2. Initial apply creates entitlements under system-seeded limits (never POSTs /api/v1/admin/limits, M3).
        r1 = _run_reconcile(hub_url, cfg, proj_id, bin_dir, project_slug="demo-slug")
        assert r1.returncode == 0, r1.stderr
        assert not any(m == "POST" and p == "/api/v1/admin/limits" for m, p, _, _ in state["calls"])
        assert "SET TOKEN BUDGET: llm_tokens_per_project_day=25000000 action=pause_new" in r1.stdout
        assert "SET TOKEN BUDGET: llm_tokens_per_project_month=300000000 action=pause_new" in r1.stdout
        assert "action=pause_new consumed=43564/25000000" in r1.stdout
        assert "id=bgt-day-1" in r1.stdout
        assert "TOKEN BUDGETS: ENFORCED" in r1.stdout

        # 3. Second apply is a pure no-op (zero POST/PUT).
        state["calls"].clear()
        r2 = _run_reconcile(hub_url, cfg, proj_id, bin_dir)
        assert r2.returncode == 0, r2.stderr
        assert "SKIP token budget: llm_tokens_per_project_day=25000000" in r2.stdout
        assert not any(m in ("POST", "PUT") for m, _, _, _ in state["calls"])

        # 4. Update with HTTP 412 refreshes If-Match; concurrent delete during 412 re-POSTs (L2).
        state["calls"].clear()
        state["fail_next_put_412"] = True
        cfg_upd = {
            "limits": {
                "token_budgets": {
                    "configured": True,
                    "project_daily_tokens": 50_000_000,
                    "project_monthly_tokens": 0,
                    "action": "suspend_and_pause",
                    "unmeasured_harness_policy": "deny",
                }
            }
        }
        r3 = _run_reconcile(hub_url, cfg_upd, proj_id, bin_dir)
        assert r3.returncode == 0, r3.stderr
        assert "HTTP 412 precondition mismatch" in r3.stderr
        assert "UPDATED TOKEN BUDGET: llm_tokens_per_project_day=50000000 action=suspend_and_pause" in r3.stdout
        assert "CLEARED TOKEN BUDGET: llm_tokens_per_project_month=0" in r3.stdout
        puts = [c for c in state["calls"] if c[0] == "PUT"]
        assert puts[0][3] == '"2026-12-04T15:00:00Z"' and puts[1][3] == '"2026-12-04T15:05:00Z"'

        # Concurrent delete during 412 race re-creates via POST instead of sending headerless PUT (L2).
        state["calls"].clear()
        state["fail_next_put_412_and_delete"] = True
        cfg_upd["limits"]["token_budgets"]["project_daily_tokens"] = 60_000_000
        r_repost = _run_reconcile(hub_url, cfg_upd, proj_id, bin_dir)
        assert r_repost.returncode == 0, r_repost.stderr
        assert any(m == "POST" and p.endswith("/entitlements") for m, p, _, _ in state["calls"])

        # 5. M1: Removing token_budgets declaratively clears stale positive caps back to 0 (and fails closed on 403).
        state["put_ent_status"] = 403
        r_stale_403 = _run_reconcile(hub_url, {"limits": {"token_budgets": {"configured": False}}}, proj_id, bin_dir)
        assert r_stale_403.returncode == 1
        assert "STALE TOKEN BUDGET STILL ENFORCED" in r_stale_403.stderr and "quota:update" in r_stale_403.stderr

        state["put_ent_status"] = 200
        r_clear = _run_reconcile(hub_url, {"limits": {"token_budgets": {"configured": False}}}, proj_id, bin_dir)
        assert r_clear.returncode == 0, r_clear.stderr
        assert "CLEARED TOKEN BUDGET: llm_tokens_per_project_day=0" in r_clear.stdout
        assert "TOKEN BUDGETS: UNLIMITED (declaratively cleared)" in r_clear.stdout

        # 6. L3: Unsafe Hub-returned updatedAt (CR/LF or malformed) is rejected before sending PUT.
        state["entitlements"]["lim-day"][0]["updatedAt"] = "not-a-timestamp"
        r_bad_ts = _run_reconcile(hub_url, cfg, proj_id, bin_dir)
        assert r_bad_ts.returncode == 1
        assert "refusing PUT without If-Match" in r_bad_ts.stderr

        # 7. M3: Missing system-seeded limit fails closed without calling POST /api/v1/admin/limits.
        state["limits"] = []
        state["calls"].clear()
        r_unseeded = _run_reconcile(hub_url, cfg, proj_id, bin_dir)
        assert r_unseeded.returncode == 1
        assert "System-seeded Hub limit" in r_unseeded.stderr
        assert not any(m == "POST" for m, _, _, _ in state["calls"])

        # 8. H1 + L1: HTTP 403 on GET /admin/limits fails closed naming quota:read (INV-18) and passes with override.
        state["limits_get_status"] = 403
        r_403 = _run_reconcile(hub_url, cfg, proj_id, bin_dir)
        assert r_403.returncode == 1
        assert "HTTP 403" in r_403.stderr and "quota:read" in r_403.stderr and "INV-18" in r_403.stderr
        r_403_ov = _run_reconcile(hub_url, cfg, proj_id, bin_dir, allow_missing=True)
        assert r_403_ov.returncode == 0 and "TOKEN BUDGETS: NOT ENFORCED (override)" in r_403_ov.stdout
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.regression("WK-008")
def test_post_hub_doctor_warns_on_wk008_antigravity_deny_policy() -> None:
    """Locks WK-008 doctor warning strictly to remote Hubs verified below v0.5.0."""
    from scripts.lib.doctor import check_hub_token_budgets_readiness

    def _run_ok(_cmd: list[str]) -> tuple[int, str, str]:
        return 0, json.dumps([
            {"key": "tokenomics.usage_ledger", "enabled": True},
            {"key": "tokenomics.token_budgets", "enabled": True},
        ]), ""

    def _http_ok(_url: str, _headers: dict[str, str]) -> tuple[int, dict[str, Any]]:
        return 200, {"items": [{"name": "llm_tokens_per_project_day"}, {"name": "llm_tokens_per_project_month"}]}

    deny_profile = {
        "harnesses": {"default": "antigravity-vertex"},
        "limits": {"token_budgets": {"project_daily_tokens": 25_000_000, "unmeasured_harness_policy": "deny"}},
    }
    legacy_doc = {"hub": {"version": "v0.4.0"}}
    v050_doc = {"hub": {"version": "v0.5.0"}}

    res = check_hub_token_budgets_readiness(
        "scion", "https://hub.example", profile=deny_profile, run_fn=_run_ok, http_get_fn=_http_ok, hub_token="tok", native_doctor=legacy_doc
    )
    by_name = {c["name"]: c for c in res}
    assert by_name["post_hub_wk008_agy_unmeasured_policy"]["status"] == "warn"
    assert "WK-008" in by_name["post_hub_wk008_agy_unmeasured_policy"]["detail"]

    res_v050 = check_hub_token_budgets_readiness(
        "scion", "https://hub.example", profile=deny_profile, run_fn=_run_ok, http_get_fn=_http_ok, hub_token="tok", native_doctor=v050_doc
    )
    assert "post_hub_wk008_agy_unmeasured_policy" not in {c["name"] for c in res_v050}

    res_v050_build = check_hub_token_budgets_readiness(
        "scion", "https://hub.example", profile=deny_profile, run_fn=_run_ok, http_get_fn=_http_ok, hub_token="tok", native_doctor={"hub": {"version": "v0.5.0+34e6741a"}}
    )
    assert "post_hub_wk008_agy_unmeasured_policy" not in {c["name"] for c in res_v050_build}

    res_v050_pre = check_hub_token_budgets_readiness(
        "scion", "https://hub.example", profile=deny_profile, run_fn=_run_ok, http_get_fn=_http_ok, hub_token="tok", native_doctor={"hub": {"version": "v0.5.0-preview.2"}}
    )
    pre_detail = {c["name"]: c for c in res_v050_pre}["post_hub_wk008_agy_unmeasured_policy"]["detail"]
    assert "pre-GA Scion v0.5.0" in pre_detail
    assert "Confirm live measured telemetry" in pre_detail

    for malformed in (
        "v00.04.00",
        "v0.05.0",
        "v0.4.00",
        "v0.5.0-01",
        "v0.5.0-preview.01",
        "v0.5.0-",
        "v0.5.0+",
        "v0.4.1\u0661",
        "v0.5.0-1\u0661",
        "v0.4.2\n",
        "v" + ("1" * 5000) + ".0.0",
    ):
        res_bad = check_hub_token_budgets_readiness(
            "scion", "https://hub.example", profile=deny_profile, run_fn=_run_ok, http_get_fn=_http_ok, hub_token="tok", native_doctor={"hub": {"version": malformed}}
        )
        assert "post_hub_wk008_agy_unmeasured_policy" not in {c["name"] for c in res_bad}, malformed

    res_unknown = check_hub_token_budgets_readiness(
        "scion", "https://hub.example", profile=deny_profile, run_fn=_run_ok, http_get_fn=_http_ok, hub_token="tok"
    )
    assert "post_hub_wk008_agy_unmeasured_policy" not in {c["name"] for c in res_unknown}

    res_no_dup = check_hub_token_budgets_readiness(
        "scion",
        "https://hub.example",
        profile=deny_profile,
        run_fn=_run_ok,
        http_get_fn=_http_ok,
        auth_mode="iap-sa",
        hub_admin_sa="hub-admin@proj.iam.gserviceaccount.com",
        sign_fn=lambda *_a, **_kw: "hdr.pay.sig",
        native_doctor={"hub": {"version": "v0.5.0", "auth": {"source": "transport"}}},
        check_cli_auth_source=False,
    )
    assert "post_hub_iap_cli_auth_source" not in {c["name"] for c in res_no_dup}
    assert "post_hub_wk008_agy_unmeasured_policy" not in {c["name"] for c in res_no_dup}

    allow_profile = {
        "harnesses": {"default": "antigravity-vertex"},
        "limits": {"token_budgets": {"project_daily_tokens": 25_000_000, "unmeasured_harness_policy": "allow"}},
    }
    res_allow = check_hub_token_budgets_readiness(
        "scion", "https://hub.example", profile=allow_profile, run_fn=_run_ok, http_get_fn=_http_ok, hub_token="tok", native_doctor=legacy_doc
    )
    assert "post_hub_wk008_agy_unmeasured_policy" not in {c["name"] for c in res_allow}


def _run_reconcile_agent_quotas(
    hub_url: str,
    repo_cfg: dict[str, Any],
    proj_id: str,
    *,
    token: str = "dummy-hub-token",
    allow_missing: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Sources hub_api.sh and hub_token_budgets.sh and runs reconcile_project_agent_quotas."""
    cfg_json = json.dumps(repo_cfg)
    env = dict(os.environ, TOKEN_BUDGETS_SEED_POLL_SECONDS="0")
    if token:
        env["SCION_HUB_TOKEN"] = token
    else:
        env.pop("SCION_HUB_TOKEN", None)
    snippet = (
        f'set -euo pipefail\n'
        f'HUB_URL="{hub_url}"\n'
        f'ALLOW_MISSING_PROJECT_LIMITS="{"true" if allow_missing else "false"}"\n'
        f'source "{HUB_API_SH}"\n'
        f'source "{HUB_TB_SH}"\n'
        f'reconcile_project_agent_quotas \'{cfg_json}\' "{proj_id}"\n'
    )
    return subprocess.run(["bash", "-c", snippet], env=env, text=True, capture_output=True, timeout=20)


@pytest.mark.regression("ISSUE-92")
def test_agent_quotas_parser_three_states_and_legacy_max_wip_rejection(tmp_path: pathlib.Path) -> None:
    """Locks omitted/clear/set parsing for agent quotas and immediate rejection of removed roster.max_wip."""
    from scripts.lib.onboard_validator import check_v2_readiness

    parser = _load_parser()
    schema_path = REPO_ROOT / "schemas" / "factory.schema.json"
    repo = tmp_path / "repo"
    (repo / ".factory").mkdir(parents=True)
    base: dict[str, Any] = {
        "schema_version": "2",
        "slug": "quota-demo",
        "pack": "generic",
        "pack_version": "0.12.0",
        "confirmed_by": "Ana Silva",
        "mode": "ci-only",
        "deploy_target": "none",
        "diversity_profile": "cross-model",
        "autonomy": "supervised",
        "git_flow": {
            "base_branch": "main",
            "branch_pattern": "feat/<issue>",
            "commit_convention": "conventional-commits",
            "ci_platform": "github-actions",
        },
        "commands": {"lint": "true", "test": "pytest -q"},
        "limits": {
            "max_agents_per_project": 0,
            "max_never_suspend_agents_per_project": None,
        },
    }
    (repo / ".factory" / "factory.yaml").write_text(yaml.safe_dump(base, sort_keys=False), encoding="utf-8")
    parsed = parser.parse_hub_project(repo, expected_pack="generic")
    assert parsed["limits"]["agent_quotas"] == {
        "max_agents_per_project": {"state": "set", "value": 0},
        "max_never_suspend_agents_per_project": {"state": "clear", "value": None},
    }
    assert "max_wip" not in parsed["roster"]

    # Omitted keys stay distinct from null and 0.
    omitted = yaml.safe_load(yaml.safe_dump(base))
    omitted.pop("limits")
    (repo / ".factory" / "factory.yaml").write_text(yaml.safe_dump(omitted, sort_keys=False), encoding="utf-8")
    parsed_omitted = parser.parse_hub_project(repo, expected_pack="generic")
    assert parsed_omitted["limits"]["agent_quotas"] == {
        "max_agents_per_project": {"state": "omitted", "value": None},
        "max_never_suspend_agents_per_project": {"state": "omitted", "value": None},
    }

    # Invalid values (including booleans and negatives) fail closed.
    for bad_val in (True, False, -1, 10001, 2.5, "8"):
        bad = yaml.safe_load(yaml.safe_dump(base))
        bad["limits"]["max_agents_per_project"] = bad_val
        (repo / ".factory" / "factory.yaml").write_text(yaml.safe_dump(bad, sort_keys=False), encoding="utf-8")
        with pytest.raises(ValueError, match="max_agents_per_project"):
            parser.parse_hub_project(repo, expected_pack="generic")

    # Legacy v0.9.0/v0.12.0 roster.max_wip fails with the explicit migration message in both parser and validator.
    legacy = yaml.safe_load(yaml.safe_dump(base))
    legacy["roster"] = {"preset": "lean", "max_wip": 3, "reviewer_replicas": 1}
    readiness = check_v2_readiness(legacy, schema_path)
    assert readiness["ready"] is False
    assert any(
        "roster.max_wip" in msg
        and "limits.max_agents_per_project" in msg
        and "intake.max_concurrent_issues" in msg
        for msg in readiness["missing_or_weak"]
    )
    (repo / ".factory" / "factory.yaml").write_text(yaml.safe_dump(legacy, sort_keys=False), encoding="utf-8")
    with pytest.raises(ValueError, match="limits\\.max_agents_per_project.*intake\\.max_concurrent_issues"):
        parser.parse_hub_project(repo, expected_pack="generic")


@pytest.mark.regression("ISSUE-92")
def test_reconcile_agent_quotas_lifecycle_zero_omitted_412_and_403() -> None:
    """Locks N -> M -> DELETE, explicit 0 POST/PUT, omitted no-op, no tokenAction, 412 retry, and 403 fail-closed."""
    proj_id = "22222222-aaaa-4bbb-8ccc-666666666666"
    state: dict[str, Any] = {
        "calls": [],
        "limits": [
            {"id": "lim-agents", "name": "max_agents_per_project"},
            {"id": "lim-ns", "name": "max_never_suspend_agents_per_project"},
        ],
        "reject_token_action_limits": ["lim-agents", "lim-ns"],
        "entitlements": {
            "lim-agents": [
                {
                    "id": "ent-manual",
                    "scopeType": "project",
                    "scopeId": proj_id,
                    "subjectType": "system_default",
                    "subjectId": "",
                    "value": 9,
                    "updatedAt": "2026-12-30T10:00:00Z",
                }
            ],
            "lim-ns": [],
        },
    }
    server, port = _start_budget_hub(state)
    hub_url = f"http://127.0.0.1:{port}"
    try:
        # 1. Omitted sends zero HTTP requests and leaves manual entitlements untouched (even without token).
        omitted_cfg = {
            "limits": {
                "agent_quotas": {
                    "max_agents_per_project": {"state": "omitted", "value": None},
                    "max_never_suspend_agents_per_project": {"state": "omitted", "value": None},
                }
            }
        }
        r_omit = _run_reconcile_agent_quotas(hub_url, omitted_cfg, proj_id, token="")
        assert r_omit.returncode == 0 and "AGENT QUOTAS: UNMANAGED" in r_omit.stdout
        assert state["calls"] == []
        assert state["entitlements"]["lim-agents"][0]["value"] == 9

        # 2. Explicit 0 on absent lim-ns POSTs value=0 without tokenAction; explicit 12 updates lim-agents via 412 retry.
        state["fail_next_put_412"] = True
        set_cfg = {
            "limits": {
                "agent_quotas": {
                    "max_agents_per_project": {"state": "set", "value": 12},
                    "max_never_suspend_agents_per_project": {"state": "set", "value": 0},
                }
            }
        }
        r_set = _run_reconcile_agent_quotas(hub_url, set_cfg, proj_id)
        assert r_set.returncode == 0, r_set.stderr
        assert "AGENT QUOTAS: ENFORCED" in r_set.stdout
        assert state["entitlements"]["lim-agents"][0]["value"] == 12
        assert len(state["entitlements"]["lim-ns"]) == 1 and state["entitlements"]["lim-ns"][0]["value"] == 0
        assert all("tokenAction" not in (p or {}) for m, _, p, _ in state["calls"] if m in ("POST", "PUT"))

        # 3. Idempotent re-run issues zero POST/PUT/DELETE calls.
        state["calls"].clear()
        r_idem = _run_reconcile_agent_quotas(hub_url, set_cfg, proj_id)
        assert r_idem.returncode == 0
        assert not any(m in ("POST", "PUT", "DELETE") for m, _, _, _ in state["calls"])

        # 4. Explicit null fails closed on DELETE 403 and on lingering post-delete row, then deletes cleanly.
        clear_cfg = {
            "limits": {
                "agent_quotas": {
                    "max_agents_per_project": {"state": "clear", "value": None},
                    "max_never_suspend_agents_per_project": {"state": "omitted", "value": None},
                }
            }
        }
        state["delete_ent_status"] = 403
        r_del_403 = _run_reconcile_agent_quotas(hub_url, clear_cfg, proj_id)
        assert r_del_403.returncode == 1 and "quota:delete" in r_del_403.stderr and "INV-18" in r_del_403.stderr

        state["delete_ent_status"] = 204
        state["keep_entitlement_after_delete"] = True
        r_linger = _run_reconcile_agent_quotas(hub_url, clear_cfg, proj_id)
        assert r_linger.returncode == 1 and "remained present after DELETE" in r_linger.stderr

        state["keep_entitlement_after_delete"] = False
        r_del = _run_reconcile_agent_quotas(hub_url, clear_cfg, proj_id)
        assert r_del.returncode == 0, r_del.stderr
        assert "AGENT QUOTAS: CLEARED" in r_del.stdout
        assert state["entitlements"]["lim-agents"] == []
        # lim-ns was omitted during clear and must remain untouched.
        assert state["entitlements"]["lim-ns"][0]["value"] == 0

        # 5. Missing auth fails closed unless --allow-missing-project-limits is set.
        r_no_tok = _run_reconcile_agent_quotas(hub_url, set_cfg, proj_id, token="")
        assert r_no_tok.returncode == 1 and "AGENT QUOTAS: FAILED" in r_no_tok.stdout
        r_no_tok_ov = _run_reconcile_agent_quotas(hub_url, set_cfg, proj_id, token="", allow_missing=True)
        assert r_no_tok_ov.returncode == 0 and "AGENT QUOTAS: NOT ENFORCED (override)" in r_no_tok_ov.stdout
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.regression("ISSUE-92")
def test_doctor_post_hub_agent_quotas_and_day2_merge(tmp_path: pathlib.Path) -> None:
    """Locks doctor post_hub_agent_quotas reporting (pass/warn/fail) and Day-2 merge preservation of optional quotas."""
    from scripts.lib.doctor import check_hub_token_budgets_readiness
    from scripts.lib.onboard_factory_v2 import merge_factory_v2_config

    proj_id = "33333333-aaaa-4bbb-8ccc-777777777777"
    repo = tmp_path / "repo"
    (repo / ".scion").mkdir(parents=True)
    (repo / ".scion" / "settings.yaml").write_text(f"hub:\n  project_id: {proj_id}\n", encoding="utf-8")

    def _run_ok(_cmd: list[str]) -> tuple[int, str, str]:
        return 0, json.dumps([
            {"key": "tokenomics.usage_ledger", "enabled": True},
            {"key": "tokenomics.token_budgets", "enabled": True},
        ]), ""

    def _http_sync(url: str, _headers: dict[str, str]) -> tuple[int, dict[str, Any]]:
        if url.endswith("/api/v1/admin/limits"):
            return 200, {
                "items": [
                    {"id": "l1", "name": "llm_tokens_per_project_day"},
                    {"id": "l2", "name": "llm_tokens_per_project_month"},
                    {"id": "la", "name": "max_agents_per_project"},
                ]
            }
        if url.endswith("/api/v1/admin/limits/la/entitlements"):
            return 200, {
                "items": [
                    {"id": "e1", "scopeType": "project", "scopeId": proj_id, "subjectType": "system_default", "subjectId": "", "value": 8}
                ]
            }
        return 404, {}

    prof = {"limits": {"max_agents_per_project": 8}}
    checks_ok = {
        c["name"]: c
        for c in check_hub_token_budgets_readiness(
            "scion", "https://hub.example", profile=prof, target_repo=repo, run_fn=_run_ok, http_get_fn=_http_sync, hub_token="tok"
        )
    }
    assert checks_ok["post_hub_agent_quotas"]["status"] == "pass"

    checks_drift = {
        c["name"]: c
        for c in check_hub_token_budgets_readiness(
            "scion", "https://hub.example", profile={"limits": {"max_agents_per_project": 12}}, target_repo=repo, run_fn=_run_ok, http_get_fn=_http_sync, hub_token="tok"
        )
    }
    assert checks_drift["post_hub_agent_quotas"]["status"] == "warn"

    checks_missing = {
        c["name"]: c
        for c in check_hub_token_budgets_readiness(
            "scion", "https://hub.example", profile={"limits": {"max_never_suspend_agents_per_project": 2}}, target_repo=repo, run_fn=_run_ok, http_get_fn=_http_sync, hub_token="tok"
        )
    }
    assert checks_missing["post_hub_agent_quotas"]["status"] == "fail"

    # Unseeded Day-2 merge keeps existing max_agents_per_project and respects explicit null in profile.
    (repo / ".factory").mkdir(parents=True)
    existing_cfg = {
        "schema_version": "2",
        "slug": "quota-demo",
        "pack": "generic",
        "pack_version": "0.12.0",
        "confirmed_by": "Ana Silva",
        "mode": "ci-only",
        "deploy_target": "none",
        "diversity_profile": "cross-model",
        "autonomy": "supervised",
        "git_flow": {"base_branch": "main", "branch_pattern": "feat/<issue>", "commit_convention": "conventional-commits", "ci_platform": "github-actions"},
        "commands": {"lint": "true", "test": "pytest -q"},
        "limits": {"max_agents_per_project": 10, "max_never_suspend_agents_per_project": 2},
    }
    (repo / ".factory" / "factory.yaml").write_text(yaml.safe_dump(existing_cfg, sort_keys=False), encoding="utf-8")
    incoming = yaml.safe_load(yaml.safe_dump(existing_cfg))
    incoming["limits"] = {"max_never_suspend_agents_per_project": None}
    merged, _, notes, _ = merge_factory_v2_config(
        repo, incoming, factory_dir_rel=".factory", conv_dir_rel="skills/quota-demo-repo-conventions"
    )
    assert merged["limits"]["max_agents_per_project"] == 10
    assert merged["limits"]["max_never_suspend_agents_per_project"] is None
    assert any("limits.max_agents_per_project" in n for n in notes)


@pytest.mark.regression("C1-R1")
def test_agent_quotas_r1_adversarial_regressions(tmp_path: pathlib.Path) -> None:
    """Locks PR C1 Round 1 fixes: envelope validation, system-grant override, raw-body redaction, float rejection, and max_wip."""
    from scripts.lib.doctor import check_hub_token_budgets_readiness
    from scripts.lib.onboard_factory_v2 import build_unified_factory_yaml
    from scripts.lib.onboard_questions import build_draft_profile
    from scripts.lib.onboard_validator import LEGACY_MAX_WIP_ERROR, check_v2_readiness

    schema_path = REPO_ROOT / "schemas" / "factory.schema.json"
    base_cfg: dict[str, Any] = {
        "schema_version": "2",
        "slug": "quota-r1",
        "pack": "generic",
        "pack_version": "0.12.0",
        "confirmed_by": "Ana Silva",
        "mode": "ci-only",
        "deploy_target": "none",
        "diversity_profile": "cross-model",
        "autonomy": "supervised",
        "git_flow": {"base_branch": "main", "branch_pattern": "feat/<issue>", "commit_convention": "conventional-commits", "ci_platform": "github-actions"},
        "commands": {"lint": "true", "test": "pytest -q"},
    }
    # G-3 / C-F11: reject whole-number floats (0.0, 1.0) and fractional 1.5, and keep sibling unknown roster keys visible.
    for bad_val in (0.0, 1.0, 1.5, True, False):
        cfg = yaml.safe_load(yaml.safe_dump(base_cfg))
        cfg["limits"] = {"max_agents_per_project": bad_val}
        assert not check_v2_readiness(cfg, schema_path)["ready"]
    cfg_mix = yaml.safe_load(yaml.safe_dump(base_cfg))
    cfg_mix["roster"] = {"preset": "lean", "max_wip": 3, "unexpected_key": 1}
    res_mix = check_v2_readiness(cfg_mix, schema_path)
    assert not res_mix["ready"]
    assert LEGACY_MAX_WIP_ERROR in res_mix["missing_or_weak"]
    assert any("unexpected_key" in e for e in res_mix["missing_or_weak"])

    # G-2 / C-F6: preset switch preserves legacy max_wip for explicit migration error, and unseeded emit rejects with migration message.
    scan_facts = {"repo_name": "quota-r1", "languages": ["python"], "has_tests": True}
    seeded = yaml.safe_load(yaml.safe_dump(base_cfg))
    seeded["roster"] = {"preset": "lean", "max_wip": 3}
    switched = build_draft_profile(scan_facts, pack="generic", roster_preset="full", existing_config=seeded)
    assert "max_wip" in switched["roster"]
    assert not check_v2_readiness(switched, schema_path)["ready"]

    repo = tmp_path / "repo"
    (repo / ".factory").mkdir(parents=True)
    disk_full = yaml.safe_load(yaml.safe_dump(base_cfg))
    disk_full["roster"] = {"preset": "full", "max_wip": 5}
    (repo / ".factory" / "factory.yaml").write_text(yaml.safe_dump(disk_full, sort_keys=False), encoding="utf-8")
    clean_draft = yaml.safe_load(yaml.safe_dump(base_cfg))
    clean_draft["roster"] = {"preset": "lean"}
    with pytest.raises(ValueError, match="roster.max_wip was removed"):
        build_unified_factory_yaml(
            repo, clean_draft, factory_dir_rel=".factory", conv_dir_rel="skills/q-conv",
            skill_ver="1.0.0", core_df_rel=None, tester_df_rel=None, factory_schema_path=schema_path,
        )

    # C-F1 / G-1 / C-F3 / G-6: doctor checks system-scoped grant override, malformed envelopes, missing id, broken YAML, 0 unlimited, and 401/302/500.
    proj_id = "44444444-aaaa-4bbb-8ccc-777777777777"
    (repo / ".scion").mkdir(parents=True)
    (repo / ".scion" / "settings.yaml").write_text(f"hub:\n  project_id: {proj_id}\n", encoding="utf-8")
    run_ok = lambda _c: (0, '[{"key":"tokenomics.usage_ledger","enabled":true},{"key":"tokenomics.token_budgets","enabled":true}]', "")  # noqa: E731
    ok_limits = {"items": [{"id": "l1", "name": "llm_tokens_per_project_day"}, {"id": "l2", "name": "llm_tokens_per_project_month"}, {"id": "la", "name": "max_agents_per_project"}]}
    proj_row = {"id": "e1", "scopeType": "project", "scopeId": proj_id, "subjectType": "system_default", "subjectId": "", "value": 8}

    def _run_doc(prof: dict[str, Any], getter: Any, rpath: pathlib.Path | None = repo) -> dict[str, dict[str, Any]]:
        return {c["name"]: c for c in check_hub_token_budgets_readiness("scion", "https://hub.example", profile=prof, target_repo=rpath, run_fn=run_ok, http_get_fn=getter, hub_token="tok")}

    c_sys = _run_doc({"limits": {"max_agents_per_project": 8}}, lambda u, _h: (200, ok_limits) if u.endswith("/limits") else (200, {"items": [proj_row, {"id": "e2", "scopeType": "system", "scopeId": "", "subjectType": "system_default", "subjectId": "", "value": 0}]}))
    assert c_sys["post_hub_agent_quotas"]["status"] == "warn" and "unlimited" in c_sys["post_hub_agent_quotas"]["detail"]
    c_zero = _run_doc({"limits": {"max_agents_per_project": 0}}, lambda u, _h: (200, ok_limits) if u.endswith("/limits") else (200, {"items": [{**proj_row, "value": 0}]}))
    assert c_zero["post_hub_agent_quotas"]["status"] == "pass" and "unlimited" in c_zero["post_hub_agent_quotas"]["detail"]
    c_mal_l = _run_doc({"limits": {"max_agents_per_project": None}}, lambda u, _h: (200, {"error": "bad"}))
    assert c_mal_l["post_hub_agent_quotas"]["status"] == "fail"
    c_mal_e = _run_doc({"limits": {"max_agents_per_project": None}}, lambda u, _h: (200, ok_limits) if u.endswith("/limits") else (200, {"error": "bad"}))
    assert c_mal_e["post_hub_agent_quotas"]["status"] == "fail"
    c_noid = _run_doc({"limits": {"max_agents_per_project": 8}}, lambda u, _h: (200, {"items": [{"name": "max_agents_per_project"}]}))
    assert c_noid["post_hub_agent_quotas"]["status"] == "fail"
    c_mono = _run_doc({"monorepo": {"enabled": True}, "limits": {"max_agents_per_project": 8}}, lambda u, _h: (200, ok_limits))
    assert c_mono["post_hub_agent_quotas"]["status"] == "warn" and "unresolved" in c_mono["post_hub_agent_quotas"]["detail"]
    for st, want in ((401, "fail"), (302, "fail"), (500, "warn")):
        assert _run_doc({"limits": {"max_agents_per_project": 8}}, lambda u, _h, s=st: (s, {}))["post_hub_agent_quotas"]["status"] == want
    (repo / ".scion" / "settings.yaml").write_text("hub: [\n", encoding="utf-8")
    assert _run_doc({"limits": {"max_agents_per_project": 8}}, lambda u, _h: (200, ok_limits))["post_hub_agent_quotas"]["status"] == "fail"

    # C-F1 / G-4 / G-5 / C-F8 (Bash): system override warning, repeated null -> CLEARED, 0 -> UNLIMITED, load_cfg_env fail, and no raw HTTP body leak.
    hub_api = REPO_ROOT / "deploy" / "03-hub-bootstrap" / "lib" / "hub_api.sh"
    hub_tb = REPO_ROOT / "deploy" / "03-hub-bootstrap" / "lib" / "hub_token_budgets.sh"
    def _bash(snippet: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["bash", "-c", f'set -euo pipefail; source "{hub_api}"; source "{hub_tb}"; {snippet}'], capture_output=True, text=True, timeout=15)

    r_sys = _bash(
        f'has_hub_api_auth() {{ return 0; }}; '
        f'load_cfg_env() {{ echo "CFG_AQ_MAX_AGENTS_STATE=set CFG_AQ_MAX_AGENTS_VALUE=3 CFG_AQ_MAX_NEVER_SUSPEND_STATE=omitted CFG_AQ_MAX_NEVER_SUSPEND_VALUE="; }}; '
        f'hub_api_request() {{ HUB_HTTP_STATUS=200; if [[ "$2" == "/api/v1/admin/limits" ]]; then HUB_HTTP_BODY=\'{{"items":[{{"id":"la","name":"max_agents_per_project"}}]}}\'; else HUB_HTTP_BODY=\'{{"items":[{{"id":"e1","scopeType":"project","scopeId":"{proj_id}","subjectType":"system_default","subjectId":"","value":3}},{{"id":"e2","scopeType":"system","scopeId":"","subjectType":"system_default","subjectId":"","value":10}}]}}\'; fi; }}; '
        f'reconcile_project_agent_quotas "{{}}" "{proj_id}"'
    )
    assert r_sys.returncode == 0 and "RECONCILED (OVERRIDDEN BY SYSTEM GRANT)" in r_sys.stdout and "effective=10" in r_sys.stderr
    r_clr = _bash(
        f'has_hub_api_auth() {{ return 0; }}; '
        f'load_cfg_env() {{ echo "CFG_AQ_MAX_AGENTS_STATE=clear CFG_AQ_MAX_AGENTS_VALUE= CFG_AQ_MAX_NEVER_SUSPEND_STATE=omitted CFG_AQ_MAX_NEVER_SUSPEND_VALUE="; }}; '
        f'hub_api_request() {{ HUB_HTTP_STATUS=200; if [[ "$2" == "/api/v1/admin/limits" ]]; then HUB_HTTP_BODY=\'{{"items":[{{"id":"la","name":"max_agents_per_project"}}]}}\'; else HUB_HTTP_BODY=\'{{"items":[]}}\'; fi; }}; '
        f'reconcile_project_agent_quotas "{{}}" "{proj_id}"'
    )
    assert r_clr.returncode == 0 and "AGENT QUOTAS: CLEARED" in r_clr.stdout
    r_zero = _bash(
        f'has_hub_api_auth() {{ return 0; }}; '
        f'load_cfg_env() {{ echo "CFG_AQ_MAX_AGENTS_STATE=set CFG_AQ_MAX_AGENTS_VALUE=0 CFG_AQ_MAX_NEVER_SUSPEND_STATE=omitted CFG_AQ_MAX_NEVER_SUSPEND_VALUE="; }}; '
        f'hub_api_request() {{ HUB_HTTP_STATUS=200; if [[ "$2" == "/api/v1/admin/limits" ]]; then HUB_HTTP_BODY=\'{{"items":[{{"id":"la","name":"max_agents_per_project"}}]}}\'; else HUB_HTTP_BODY=\'{{"items":[{{"id":"e1","scopeType":"project","scopeId":"{proj_id}","subjectType":"system_default","subjectId":"","value":0}}]}}\'; fi; }}; '
        f'reconcile_project_agent_quotas "{{}}" "{proj_id}"'
    )
    assert r_zero.returncode == 0 and "AGENT QUOTAS: UNLIMITED" in r_zero.stdout
    r_cfg = _bash(f'load_cfg_env() {{ return 1; }}; if ! reconcile_project_agent_quotas "{{}}" "{proj_id}"; then exit 42; fi')
    assert r_cfg.returncode == 42 and "AGENT QUOTAS: FAILED" in r_cfg.stdout
    r_err = _bash(
        f'has_hub_api_auth() {{ return 0; }}; '
        f'load_cfg_env() {{ echo "CFG_AQ_MAX_AGENTS_STATE=set CFG_AQ_MAX_AGENTS_VALUE=3 CFG_AQ_MAX_NEVER_SUSPEND_STATE=omitted CFG_AQ_MAX_NEVER_SUSPEND_VALUE="; }}; '
        f'hub_api_request() {{ HUB_HTTP_STATUS=400; HUB_HTTP_BODY=\'SYNTHETIC_SECRET_MARKER\'; }}; '
        f'if ! reconcile_project_agent_quotas "{{}}" "{proj_id}"; then exit 43; fi'
    )
    assert r_err.returncode == 43 and "SYNTHETIC_SECRET_MARKER" not in r_err.stdout + r_err.stderr
    r_mal = _bash(
        f'has_hub_api_auth() {{ return 0; }}; '
        f'load_cfg_env() {{ echo "CFG_AQ_MAX_AGENTS_STATE=clear CFG_AQ_MAX_AGENTS_VALUE= CFG_AQ_MAX_NEVER_SUSPEND_STATE=omitted CFG_AQ_MAX_NEVER_SUSPEND_VALUE="; }}; '
        f'hub_api_request() {{ HUB_HTTP_STATUS=200; HUB_HTTP_BODY=\'{{"error":"bad"}}\'; }}; '
        f'if ! reconcile_project_agent_quotas "{{}}" "{proj_id}"; then exit 44; fi'
    )
    assert r_mal.returncode == 44 and "AGENT QUOTAS: FAILED" in r_mal.stdout

    # R2-A / R2-B: system-scoped grant with non-empty scopeId="global" (0 and 10) still supersedes. Scalar item fails closed.
    for sys_val, expect_eff in ((0, "unlimited"), (10, "10")):
        (repo / ".scion" / "settings.yaml").write_text(f"hub:\n  project_id: {proj_id}\n", encoding="utf-8")
        c_sg = _run_doc({"limits": {"max_agents_per_project": 8}}, lambda u, _h, sv=sys_val: (200, ok_limits) if u.endswith("/limits") else (200, {"items": [proj_row, {"id": "eg", "scopeType": "system", "scopeId": "global", "subjectType": "system_default", "subjectId": "", "value": sv}]}))
        assert c_sg["post_hub_agent_quotas"]["status"] == "warn" and f"effective={expect_eff}" in c_sg["post_hub_agent_quotas"]["detail"]
        r_sg = _bash(
            f'has_hub_api_auth() {{ return 0; }}; '
            f'load_cfg_env() {{ echo "CFG_AQ_MAX_AGENTS_STATE=set CFG_AQ_MAX_AGENTS_VALUE=8 CFG_AQ_MAX_NEVER_SUSPEND_STATE=omitted CFG_AQ_MAX_NEVER_SUSPEND_VALUE="; }}; '
            f'hub_api_request() {{ HUB_HTTP_STATUS=200; if [[ "$2" == "/api/v1/admin/limits" ]]; then HUB_HTTP_BODY=\'{{"items":[{{"id":"la","name":"max_agents_per_project"}}]}}\'; else HUB_HTTP_BODY=\'{{"items":[{{"id":"e1","scopeType":"project","scopeId":"{proj_id}","subjectType":"system_default","subjectId":"","value":8}},{{"id":"eg","scopeType":"system","scopeId":"global","subjectType":"system_default","subjectId":"","value":{sys_val}}}]}}\'; fi; }}; '
            f'reconcile_project_agent_quotas "{{}}" "{proj_id}"'
        )
        assert r_sg.returncode == 0 and "RECONCILED (OVERRIDDEN BY SYSTEM GRANT)" in r_sg.stdout and f"effective={expect_eff}" in r_sg.stderr
    r_scalar = _bash(
        f'has_hub_api_auth() {{ return 0; }}; '
        f'load_cfg_env() {{ echo "CFG_AQ_MAX_AGENTS_STATE=clear CFG_AQ_MAX_AGENTS_VALUE= CFG_AQ_MAX_NEVER_SUSPEND_STATE=omitted CFG_AQ_MAX_NEVER_SUSPEND_VALUE="; }}; '
        f'hub_api_request() {{ HUB_HTTP_STATUS=200; if [[ "$2" == "/api/v1/admin/limits" ]]; then HUB_HTTP_BODY=\'{{"items":[{{"id":"la","name":"max_agents_per_project"}}]}}\'; else HUB_HTTP_BODY=\'{{"items":[42]}}\'; fi; }}; '
        f'if ! reconcile_project_agent_quotas "{{}}" "{proj_id}"; then exit 45; fi'
    )
    assert r_scalar.returncode == 45 and "AGENT QUOTAS: FAILED" in r_scalar.stdout
