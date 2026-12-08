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
                for rows in state["entitlements"].values():
                    for row in rows:
                        if row["id"] == eid:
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
    """Locks WK-008 doctor warning when Antigravity runs under unmeasured_harness_policy=deny on Scion v0.4.0."""
    from scripts.lib.doctor_hub_budgets import check_hub_token_budgets_readiness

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
    res = check_hub_token_budgets_readiness(
        "scion", "https://hub.example", profile=deny_profile, run_fn=_run_ok, http_get_fn=_http_ok, hub_token="tok"
    )
    by_name = {c["name"]: c for c in res}
    assert by_name["post_hub_wk008_agy_unmeasured_policy"]["status"] == "warn"
    assert "WK-008" in by_name["post_hub_wk008_agy_unmeasured_policy"]["detail"]

    allow_profile = {
        "harnesses": {"default": "antigravity-vertex"},
        "limits": {"token_budgets": {"project_daily_tokens": 25_000_000, "unmeasured_harness_policy": "allow"}},
    }
    res_allow = check_hub_token_budgets_readiness(
        "scion", "https://hub.example", profile=allow_profile, run_fn=_run_ok, http_get_fn=_http_ok, hub_token="tok"
    )
    assert "post_hub_wk008_agy_unmeasured_policy" not in {c["name"] for c in res_allow}
