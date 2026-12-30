#!/usr/bin/env python3
"""Canary CLI contract verifier for GoogleCloudPlatform/scion releases.

Validates that both the versioned Scion snapshot and optional live `scion` binary preserve every
required subcommand and flag used by Stage 03 bootstrap, Kaizen collection, and FDE doctor checks.
It also checks that the embedded harness-config `model_aliases` match compat.yaml
`models.tier_aliases`, because the cross-model gate resolves tier aliases through that table
(ADR-025).
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import subprocess
import sys

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
FLAG_RE = re.compile(r"(?:^|\s)(--[a-z][a-z0-9-]*|-[a-zA-Z])\b")

REQUIRED_FLAGS: dict[str, tuple[str, ...]] = {
    "root": ("--format", "--hub", "--project", "--non-interactive", "--yes"),
    "start": ("-t", "--never-suspend", "--service-account", "--harness-config", "--image", "--model", "--role", "--label"),
    "list": ("--all", "--running", "--template", "--phase", "--deleted", "--label", "--count", "--sort", "--reverse"),
    "artifact list": ("--all", "--format"),
    "conversation list": ("--json", "--limit", "--project"),
    "conversation messages": ("--after", "--before", "--json", "--limit"),
    "decisions list": ("--all", "--decided", "--json"),
    "schedule list": ("--show",),
    "schedule create-recurring": ("--name", "--cron", "--time-zone", "--type", "--agent", "--wake", "--message"),
    "harness-config sync": ("--scope", "--global"),
    "hub env set": ("--project", "--always"),
    "hub experiments enable": ("--revision",),
    "message": ("--wake", "--artifact", "--decisions"),
    "usage": ("--since", "--by", "--limit", "--json", "--project"),
    "doctor": ("--verbose",),
}

# Scion v0.5.0 promoted --json to list (#6590). In v0.5.0 --json is a global flag accepted by artifact list
# at runtime, while artifact list --help still omits it from its subcommand-local flag block.
FORBIDDEN_FLAGS: dict[str, tuple[str, ...]] = {
    "artifact list": ("--json",),
    "schedule create-recurring": ("--template",),
}


def check_contract_snapshot(
    snapshot_path: pathlib.Path,
    contract_path: pathlib.Path,
    compat_path: pathlib.Path | None = None,
) -> list[str]:
    """Verifies required and forbidden flags against the committed Scion snapshot, contract, and compat.yaml."""
    snap = json.loads(snapshot_path.read_text(encoding="utf-8"))
    contract = json.loads(contract_path.read_text(encoding="utf-8"))
    errors: list[str] = []

    if snap.get("version") != contract.get("scion_version"):
        errors.append(
            f"Snapshot version '{snap.get('version')}' != cli_contract.json scion_version '{contract.get('scion_version')}'."
        )
    if compat_path and compat_path.is_file():
        m_pin = re.search(r"/releases/download/([^/]+)/", compat_path.read_text(encoding="utf-8"))
        if m_pin and m_pin.group(1) != contract.get("scion_version"):
            errors.append(
                f"cli_contract.json scion_version '{contract.get('scion_version')}' != compat.yaml pin '{m_pin.group(1)}'."
            )

    subcommands = snap.get("subcommands") or {}
    for cmd_key, req_flags in REQUIRED_FLAGS.items():
        present = set(subcommands.get(cmd_key) or [])
        for flag in req_flags:
            if flag not in present:
                errors.append(f"Snapshot missing required flag '{flag}' on 'scion {cmd_key}'.")

    for cmd_key, bad_flags in FORBIDDEN_FLAGS.items():
        present = set(subcommands.get(cmd_key) or [])
        for flag in bad_flags:
            if flag in present:
                errors.append(f"Snapshot unexpectedly exposes forbidden flag '{flag}' on 'scion {cmd_key}'.")

    if compat_path and compat_path.is_file():
        errors.extend(compare_model_aliases(snap.get("model_aliases"), compat_path, source="Snapshot"))
    embedded_skills = contract.get("embedded_platform_skills")
    if not isinstance(embedded_skills, list) or not embedded_skills:
        errors.append("cli_contract.json must declare a non-empty 'embedded_platform_skills' list (R2-02).")
    return errors


def _pinned_tier_aliases(compat_path: pathlib.Path) -> dict[str, dict[str, str]]:
    """Reads compat.yaml models.tier_aliases, the table the cross-model gate uses (ADR-025)."""
    import yaml  # Lazy import: the L1 CI job installs PyYAML before it runs this canary.

    data = yaml.safe_load(compat_path.read_text(encoding="utf-8")) or {}
    table = (data.get("models") or {}).get("tier_aliases") if isinstance(data, dict) else None
    return table if isinstance(table, dict) else {}


def compare_model_aliases(observed: object, compat_path: pathlib.Path, *, source: str) -> list[str]:
    """Compares observed Scion harness-config model_aliases with compat.yaml models.tier_aliases."""
    pinned = _pinned_tier_aliases(compat_path)
    if not pinned:
        return ["compat.yaml has no models.tier_aliases table (ADR-025)."]
    seen = observed if isinstance(observed, dict) else {}
    errors: list[str] = []
    for harness, table in sorted(pinned.items()):
        got = seen.get(harness)
        if not isinstance(got, dict):
            errors.append(f"{source} has no model_aliases for Scion harness '{harness}'.")
        elif {str(k): str(v) for k, v in got.items()} != {str(k): str(v) for k, v in table.items()}:
            errors.append(
                f"{source} model_aliases for '{harness}' {dict(got)} differ from compat.yaml "
                f"models.tier_aliases.{harness} {dict(table)}. Refresh compat.yaml (ADR-025)."
            )
    return errors


def read_live_model_aliases(scion_bin: str) -> tuple[dict[str, dict[str, str]], list[str]]:
    """Seeds the embedded harness-configs in a throwaway HOME and reads their model_aliases.

    The working directory stays inside the throwaway HOME because the scion CLI walks up
    from the working directory to find ~/.scion (Q04-B-N1). No real settings are touched.
    """
    import tempfile

    import yaml

    with tempfile.TemporaryDirectory(prefix="scion-aliases-") as tmp:
        home = pathlib.Path(tmp)
        work = home / "work"
        work.mkdir()
        proc = subprocess.run(
            [scion_bin, "init", "--machine"],
            cwd=work,
            env={**os.environ, "HOME": str(home)},
            stdin=subprocess.DEVNULL,
            text=True,
            capture_output=True,
            timeout=120,
            check=False,
        )
        if proc.returncode != 0:
            return {}, [f"'{scion_bin} init --machine' exited {proc.returncode} in a throwaway HOME."]
        aliases: dict[str, dict[str, str]] = {}
        for cfg in sorted((home / ".scion" / "harness-configs").glob("*/config.yaml")):
            data = yaml.safe_load(cfg.read_text(encoding="utf-8"))
            table = data.get("model_aliases") if isinstance(data, dict) else None
            if isinstance(table, dict):
                aliases[cfg.parent.name] = {str(k): str(v) for k, v in table.items()}
    return aliases, []


def check_live_cli(scion_bin: str) -> list[str]:
    """Invokes `<scion_bin> <subcommand> --help` live and verifies every required and forbidden flag."""
    errors: list[str] = []
    for cmd_key, req_flags in REQUIRED_FLAGS.items():
        args = [] if cmd_key == "root" else cmd_key.split()
        proc = subprocess.run(
            [scion_bin, *args, "--help"],
            text=True,
            capture_output=True,
            timeout=20,
            check=False,
        )
        out = ANSI_RE.sub("", proc.stdout + proc.stderr)
        if proc.returncode != 0:
            errors.append(f"'{scion_bin} {cmd_key} --help' exited {proc.returncode}.")
            continue
        present = set(FLAG_RE.findall(out))
        for flag in req_flags:
            if flag not in present:
                errors.append(f"Live scion binary missing required flag '{flag}' on 'scion {cmd_key}'.")
        for bad in FORBIDDEN_FLAGS.get(cmd_key, ()):
            if bad in present:
                errors.append(f"Live scion binary unexpectedly exposes forbidden flag '{bad}' on 'scion {cmd_key}'.")
    return errors


def check_live_schedule_list_json(scion_bin: str) -> list[str]:
    """Verifies live `scion --format json schedule list --show recurring` emits schedules.schedules[].payload JSON (N2)."""
    import http.server
    import tempfile
    import threading

    proj_uuid = "a1b2c3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d"
    expected_msg = "kaizen-contract-probe"
    expected_agent = "sw-coordinator"

    class _ScheduleStub(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
            if "/schedules" in self.path:
                body = {
                    "schedules": [{
                        "id": "sch-contract-1",
                        "projectId": proj_uuid,
                        "name": "daily-kaizen",
                        "cronExpr": "0 0 * * *",
                        "timeZone": "America/Sao_Paulo",
                        "eventType": "message",
                        "payload": json.dumps({"agentName": expected_agent, "message": expected_msg, "wake": True}),
                        "status": "active",
                    }],
                    "totalCount": 1,
                }
            elif "/projects/" in self.path:
                body = {"id": proj_uuid, "slug": "contract-probe", "name": "contract-probe"}
            else:
                body = {"projects": [{"id": proj_uuid, "slug": "contract-probe", "name": "contract-probe"}]}
            payload = json.dumps(body).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(payload)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _ScheduleStub)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        with tempfile.TemporaryDirectory(prefix="scion-sched-contract-") as tmp:
            work = pathlib.Path(tmp) / "work"
            (work / ".scion").mkdir(parents=True)
            (work / ".scion" / "settings.yaml").write_text(
                f'schema_version: "1"\nhub:\n  endpoint: http://127.0.0.1:{port}\n  project_id: {proj_uuid}\n',
                encoding="utf-8",
            )
            proc = subprocess.run(
                [
                    scion_bin, "--format", "json", "schedule", "list", "--show", "recurring",
                    "--project", proj_uuid, "--hub", f"http://127.0.0.1:{port}",
                ],
                cwd=work,
                env={**os.environ, "HOME": tmp, "SCION_HUB_TOKEN": "contract-probe-token"},
                stdin=subprocess.DEVNULL,
                text=True,
                capture_output=True,
                timeout=20,
                check=False,
            )
    finally:
        srv.shutdown()
        srv.server_close()

    if proc.returncode != 0:
        return [f"Live '{scion_bin} --format json schedule list --show recurring' failed (rc={proc.returncode}): {proc.stderr.strip()[:120]}"]
    try:
        parsed = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        return [f"Live schedule list emitted invalid JSON: {exc}"]
    scheds = ((parsed.get("schedules") or {}).get("schedules") if isinstance(parsed, dict) else None)
    if not isinstance(scheds, list) or not scheds:
        return ["Live schedule list JSON missing schedules.schedules array."]
    raw_payload = scheds[0].get("payload")
    if isinstance(raw_payload, str):
        try:
            inner = json.loads(raw_payload)
        except json.JSONDecodeError as exc:
            return [f"Live schedule payload string is not valid JSON: {exc}"]
    elif isinstance(raw_payload, dict):
        inner = raw_payload
    else:
        return [f"Live schedule payload has unexpected type {type(raw_payload).__name__}."]
    if inner.get("agentName") != expected_agent or inner.get("message") != expected_msg:
        return [f"Live schedule payload lost agentName/message fields: {inner!r}"]
    return []


def check_live_stage03_output_shapes(scion_bin: str) -> list[str]:
    """Verifies live Scion v0.4.0 GA JSON output shapes parsed by Stage 03 jq queries.

    Starts one loopback HTTP stub and checks list, project skills list, service-accounts list,
    and hub experiments list so Stage 03 can rely on verified GA envelopes without speculative
    multi-shape jq polyfills.
    """
    import http.server
    import tempfile
    import threading

    proj_uuid = "a1b2c3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d"
    sa_email = "worker@demo-inf.iam.gserviceaccount.com"
    skill_uri = f"skill://scion/project/{proj_uuid}/gcp-kaizen-light@1.0.0"

    class _Stage03Stub(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path == "/healthz":
                body: object = {"status": "ok"}
            elif "/agents" in path:
                body = {"agents": [{"id": "ag-1", "slug": "sw-coordinator", "name": "sw-coordinator", "projectId": proj_uuid, "status": "running"}], "totalCount": 1}
            elif "/injected-skills" in path:
                body = {"entries": [{"skillUri": skill_uri}]}
            elif "/gcp-service-accounts" in path:
                body = {"items": [{"id": "sa-1", "email": sa_email, "displayName": "factory-worker", "verified": True}]}
            elif "/admin/experiments" in path:
                body = {"revision": 1, "experiments": [{"name": "lifecycle.never_suspend", "enabled": True}]}
            elif "/projects/" in path:
                body = {"id": proj_uuid, "slug": "contract-probe", "name": "contract-probe"}
            else:
                body = {"projects": [{"id": proj_uuid, "slug": "contract-probe", "name": "contract-probe"}]}
            payload = json.dumps(body).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(payload)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Stage03Stub)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    hub = f"http://127.0.0.1:{port}"
    errors: list[str] = []
    try:
        with tempfile.TemporaryDirectory(prefix="scion-stage03-contract-") as tmp:
            work = pathlib.Path(tmp) / "work"
            (work / ".scion").mkdir(parents=True)
            (work / ".scion" / "settings.yaml").write_text(
                f'schema_version: "1"\nhub:\n  linked: true\n  endpoint: {hub}\n  project_id: {proj_uuid}\n',
                encoding="utf-8",
            )
            env = {**os.environ, "HOME": tmp, "SCION_HUB_TOKEN": "contract-probe-token"}

            def _run_json(cmd_args: list[str], label: str) -> object | None:
                proc = subprocess.run(
                    [scion_bin, *cmd_args],
                    cwd=work,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    text=True,
                    capture_output=True,
                    timeout=20,
                    check=False,
                )
                if proc.returncode != 0:
                    errors.append(f"Live '{label}' failed (rc={proc.returncode}): {proc.stderr.strip()[:120]}")
                    return None
                try:
                    return json.loads(proc.stdout)
                except json.JSONDecodeError as exc:
                    errors.append(f"Live '{label}' emitted invalid JSON: {exc}")
                    return None

            agents = _run_json(["--format", "json", "list", "--project", proj_uuid, "--hub", hub], "list")
            if agents is not None and not (isinstance(agents, list) and agents and agents[0].get("name") == "sw-coordinator"):
                errors.append(f"Live 'list' JSON shape drifted: {agents!r}")

            skills = _run_json(["--format", "json", "project", "skills", "list", "--project", proj_uuid, "--hub", hub], "project skills list")
            entries = skills.get("entries") if isinstance(skills, dict) else None
            if skills is not None and not (isinstance(entries, list) and entries and entries[0].get("skillUri") == skill_uri):
                errors.append(f"Live 'project skills list' JSON shape drifted: {skills!r}")

            sas = _run_json(["--format", "json", "service-accounts", "list", "--global", "--hub", hub], "service-accounts list")
            if sas is not None and not (isinstance(sas, list) and sas and sas[0].get("email") == sa_email):
                errors.append(f"Live 'service-accounts list' JSON shape drifted: {sas!r}")

            exps = _run_json(["hub", "experiments", "list", "--format", "json", "--hub", hub], "hub experiments list")
            exp_list = exps.get("experiments") if isinstance(exps, dict) else None
            if exps is not None and not (
                isinstance(exps.get("revision"), int)
                and isinstance(exp_list, list)
                and exp_list
                and exp_list[0].get("name") == "lifecycle.never_suspend"
            ):
                errors.append(f"Live 'hub experiments list' JSON shape drifted: {exps!r}")
    finally:
        srv.shutdown()
        srv.server_close()
    return errors


def check_live_operator_feedback_shapes(scion_bin: str) -> list[str]:
    """Verifies live Scion v0.4.0 JSON shapes for conversation list, messages, and agent-mode decisions.

    Uses a loopback HTTP stub matching upstream Scion v0.4.0 (commit 8333e761) endpoints and confirms
    that omitting `--project` sends `include_project_groups` so direct messages stay visible.
    """
    import http.server
    import tempfile
    import threading
    import urllib.parse

    proj_uuid = "a1b2c3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d"
    conv_id = "c1a2b3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d"
    list_queries: list[dict[str, list[str]]] = []

    class _FeedbackStub(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
            parsed_url = urllib.parse.urlsplit(self.path)
            path = parsed_url.path
            if path == "/healthz":
                body: object = {"status": "ok"}
            elif path == "/api/v1/conversations":
                list_queries.append(urllib.parse.parse_qs(parsed_url.query))
                body = {
                    "conversations": [{
                        "id": conv_id,
                        "projectId": proj_uuid,
                        "kind": "group",
                        "surface": "native",
                        "displayName": "wave-2",
                        "driftState": "active",
                        "lastActivityAt": "2026-12-15T17:00:00Z",
                        "createdAt": "2026-12-15T10:00:00Z",
                    }],
                    "total": 1,
                    "truncated": False,
                }
            elif path == f"/api/v1/conversations/{conv_id}/messages":
                # Upstream ListMessages orders by created_at DESC and applies limit server-side.
                qs = urllib.parse.parse_qs(parsed_url.query)
                all_items = [
                    {
                        "id": "msg-probe-2",
                        "projectId": proj_uuid,
                        "sender": "agent:sw-developer",
                        "senderId": "ag-dev-1",
                        "recipient": "agent:sw-coordinator",
                        "recipientId": "ag-probe-1",
                        "msg": "Progress update after PO guidance.",
                        "type": "chat",
                        "read": True,
                        "agentId": "ag-probe-1",
                        "conversationId": conv_id,
                        "createdAt": "2026-12-15T17:02:00Z",
                    },
                    {
                        "id": "msg-probe-1",
                        "projectId": proj_uuid,
                        "sender": "user:po@example.com",
                        "senderId": "usr-probe-1",
                        "recipient": "agent:sw-coordinator",
                        "recipientId": "ag-probe-1",
                        "msg": "Validate external prerequisites early in the wave.",
                        "type": "instruction",
                        "read": True,
                        "agentId": "ag-probe-1",
                        "conversationId": conv_id,
                        "createdAt": "2026-12-15T17:00:00Z",
                    },
                ]
                lim = int(qs.get("limit", [str(len(all_items))])[0])
                sliced = all_items[:lim]
                body = {"items": sliced, "totalCount": len(all_items), "nextCursor": "cur-2" if lim < len(all_items) else ""}
            elif path == "/api/v1/agent/decisions":
                body = {
                    "items": [{
                        "rowId": "row-probe-1",
                        "key": "rollout-order",
                        "ref": "D1",
                        "version": 1,
                        "status": "decided",
                        "question": "Run checks in parallel?",
                        "choices": [],
                        "conversationId": conv_id,
                        "promptMessageId": "msg-probe-0",
                        "createdAt": "2026-12-15T16:50:00Z",
                        "decidedAt": "2026-12-15T17:00:00Z",
                        "answer": {
                            "choiceId": "other",
                            "label": "Other",
                            "otherText": "Yes, alongside PR-1",
                            "answeredByUserId": "usr-probe-1",
                            "answeredByName": "PO",
                            "provenance": "direct",
                            "surface": "native",
                            "responseMessageId": "msg-probe-1",
                            "at": "2026-12-15T17:00:00Z",
                        },
                    }],
                }
            else:
                body = {"id": proj_uuid, "slug": "contract-probe", "name": "contract-probe"}
            payload = json.dumps(body).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(payload)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FeedbackStub)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    hub = f"http://127.0.0.1:{port}"
    errors: list[str] = []
    try:
        with tempfile.TemporaryDirectory(prefix="scion-feedback-contract-") as tmp:
            work = pathlib.Path(tmp) / "work"
            (work / ".scion").mkdir(parents=True)
            (work / ".scion" / "settings.yaml").write_text(
                f'schema_version: "1"\nhub:\n  linked: true\n  endpoint: {hub}\n  project_id: {proj_uuid}\n',
                encoding="utf-8",
            )
            env = {
                **os.environ,
                "HOME": tmp,
                "SCION_AUTH_TOKEN": "contract-probe-agent-token",
                "SCION_CLI_MODE": "agent",
            }
            env.pop("SCION_HUB_TOKEN", None)

            def _run_json(cmd_args: list[str], label: str) -> object | None:
                proc = subprocess.run(
                    [scion_bin, *cmd_args],
                    cwd=work,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    text=True,
                    capture_output=True,
                    timeout=20,
                    check=False,
                )
                if proc.returncode != 0:
                    errors.append(f"Live '{label}' failed (rc={proc.returncode}): {proc.stderr.strip()[:120]}")
                    return None
                try:
                    return json.loads(proc.stdout)
                except json.JSONDecodeError as exc:
                    errors.append(f"Live '{label}' emitted invalid JSON: {exc}")
                    return None

            convs = _run_json(["conversation", "list", "--limit", "10", "--json", "--hub", hub], "conversation list")
            conv_items = convs.get("conversations") if isinstance(convs, dict) else None
            if convs is not None and not (isinstance(conv_items, list) and conv_items and conv_items[0].get("id") == conv_id):
                errors.append(f"Live 'conversation list' JSON shape drifted: {convs!r}")
            if list_queries and list_queries[0].get("include_project_groups") != [proj_uuid]:
                errors.append(f"Live 'conversation list' did not send include_project_groups: {list_queries[0]!r}")

            msgs = _run_json(
                [
                    "conversation", "messages", conv_id,
                    "--after", "2026-12-15T00:00:00Z",
                    "--before", "2026-12-15T18:00:00Z",
                    "--limit", "1", "--json", "--hub", hub,
                ],
                "conversation messages",
            )
            msg_items = msgs.get("items") if isinstance(msgs, dict) else None
            if msgs is not None and not (
                isinstance(msg_items, list)
                and len(msg_items) == 1
                and msg_items[0].get("id") == "msg-probe-2"
                and msgs.get("truncated") is True
                and msgs.get("nextCursor") == "cur-2"
            ):
                errors.append(f"Live 'conversation messages' JSON DESC/truncation shape drifted: {msgs!r}")

            decs = _run_json(["decisions", "list", "--decided", "--json", "--hub", hub], "decisions list --decided")
            dec_items = decs.get("items") if isinstance(decs, dict) else None
            if decs is not None and not (
                isinstance(dec_items, list)
                and dec_items
                and dec_items[0].get("key") == "rollout-order"
                and isinstance(dec_items[0].get("answer"), dict)
            ):
                errors.append(f"Live 'decisions list --decided' JSON shape drifted: {decs!r}")
    finally:
        srv.shutdown()
        srv.server_close()
    return errors


def check_live_prerelease_skills_and_settings_unset(scion_bin: str) -> list[str]:
    """Starts an ephemeral local Hub to verify live prerelease skill isolation, add/remove, template sync, and project settings unset (H3, M-F2-b)."""
    import socket
    import tempfile
    import time
    import urllib.request

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    hub_url = f"http://127.0.0.1:{port}"
    errors: list[str] = []

    with tempfile.TemporaryDirectory(prefix="scion-live-skills-canary-") as td:
        td_path = pathlib.Path(td)
        home_dir, work_dir, storage_dir = td_path / "home", td_path / "work", td_path / "storage"
        for d in (home_dir, work_dir, storage_dir):
            d.mkdir()
        env = {
            **os.environ,
            "HOME": str(home_dir),
            "XDG_CONFIG_HOME": str(home_dir / ".config"),
            "SCION_HUB_ENDPOINT": hub_url,
        }
        env.pop("SCION_HUB_PROJECT_ID", None)
        env.pop("SCION_HUB_TOKEN", None)
        log_path = td_path / "hub.log"
        with log_path.open("w", encoding="utf-8") as log_fh:
            srv = subprocess.Popen(
                [
                    scion_bin, "server", "start",
                    "--enable-hub", "--enable-web=false", "--enable-runtime-broker=false", "--dev-auth",
                    "--host", "127.0.0.1", "--port", str(port),
                    "--db", str(td_path / "hub.db"),
                    "--storage-dir", str(storage_dir),
                    "--foreground",
                ],
                cwd=work_dir,
                env=env,
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                text=True,
            )
        try:
            ready = False
            for _ in range(40):
                if srv.poll() is not None:
                    break
                try:
                    with urllib.request.urlopen(f"{hub_url}/healthz", timeout=2) as resp:
                        if resp.status == 200:
                            ready = True
                            break
                except Exception:
                    time.sleep(0.25)
            if not ready:
                return [f"Ephemeral live Hub failed to boot: {log_path.read_text(encoding='utf-8', errors='ignore')[:200]}"]

            tok = next((p.read_text(encoding="utf-8").strip() for p in home_dir.rglob("*token*") if p.is_file()), "")
            if not tok:
                m_tok = re.search(r"scion_dev_[A-Za-z0-9_-]+", log_path.read_text(encoding="utf-8", errors="ignore"))
                tok = m_tok.group(0) if m_tok else ""
            if not tok:
                return ["Ephemeral live Hub started without a discoverable dev-auth token."]
            env["SCION_HUB_TOKEN"] = tok

            def _run(args: list[str], label: str) -> subprocess.CompletedProcess[str]:
                proc = subprocess.run(
                    [scion_bin, *args],
                    cwd=work_dir,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    text=True,
                    capture_output=True,
                    timeout=20,
                    check=False,
                )
                if proc.returncode != 0:
                    errors.append(f"Live canary '{label}' failed (rc={proc.returncode}): {(proc.stderr or proc.stdout).strip()[:160]}")
                return proc

            sk = td_path / "canary-skill"
            sk.mkdir()
            (sk / "SKILL.md").write_text("---\nname: canary-skill\ndescription: v1\n---\n# v1\n", encoding="utf-8")
            _run(["skills", "publish", str(sk), "--scope", "global", "--version", "1.0.0", "--hub", hub_url], "publish 1.0.0")
            (sk / "SKILL.md").write_text("---\nname: canary-skill\ndescription: v2\n---\n# v2\n", encoding="utf-8")
            _run(["skills", "publish", str(sk), "--scope", "global", "--version", "1.0.0-c1a2b3c4d5e6", "--hub", hub_url], "publish prerelease")

            r_lat = _run(["skills", "resolve", "skill://scion/global/canary-skill", "--format", "json", "--hub", hub_url], "resolve latest")
            r_pre = _run(["skills", "resolve", "skill://scion/global/canary-skill@1.0.0-c1a2b3c4d5e6", "--format", "json", "--hub", hub_url], "resolve prerelease")
            if r_lat.returncode == 0:
                lat_ver = json.loads(r_lat.stdout).get("resolvedVersion")
                if lat_ver != "1.0.0":
                    errors.append(f"Prerelease hijacked unversioned latest resolution: got '{lat_ver}', expected '1.0.0'.")
            if r_pre.returncode == 0:
                pre_ver = json.loads(r_pre.stdout).get("resolvedVersion")
                if pre_ver != "1.0.0-c1a2b3c4d5e6":
                    errors.append(f"Exact prerelease resolution failed: got '{pre_ver}'.")

            req = urllib.request.Request(
                f"{hub_url}/api/v1/projects",
                data=json.dumps({"name": "canary-live-proj"}).encode("utf-8"),
                headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                proj_id = json.loads(resp.read().decode("utf-8"))["id"]

            _run(["project", "skills", "add", "skill://scion/global/canary-skill@1.0.0", "--project", proj_id, "--hub", hub_url], "project skills add v1")
            _run(["project", "skills", "add", "skill://scion/global/canary-skill@1.0.0-c1a2b3c4d5e6", "--project", proj_id, "--hub", hub_url], "project skills add prerelease")
            r_ls = _run(["--format", "json", "project", "skills", "list", "--project", proj_id, "--hub", hub_url], "project skills list")
            if r_ls.returncode == 0:
                entries = json.loads(r_ls.stdout).get("entries") or []
                old_ids = [e["id"] for e in entries if e.get("skillUri") == "skill://scion/global/canary-skill@1.0.0"]
                if not old_ids:
                    errors.append("Expected v1 entry in live project skills list before removal.")
                for oid in old_ids:
                    _run(["project", "skills", "remove", oid, "--project", proj_id, "--hub", hub_url], "project skills remove by id")

            tpl = td_path / "tpl"
            tpl.mkdir()
            (tpl / "scion-agent.yaml").write_text(
                "schema_version: '1'\ndescription: canary\nmax_duration: 2h\nmax_turns: 60\nmax_model_calls: 150\n"
                "skills:\n  - uri: skill://scion/global/canary-skill@1.0.0-c1a2b3c4d5e6\n",
                encoding="utf-8",
            )
            _run(["templates", "sync", str(tpl), "--name", "sw-canary", "--scope", "project", "--project", proj_id, "--hub", hub_url], "templates sync prerelease URI")

            _run(["project", "settings", "set", "--project", proj_id, "default_max_turns", "20", "--hub", hub_url], "project settings set")
            _run(["project", "settings", "unset", "--project", proj_id, "default_max_turns", "default_max_duration", "default_max_model_calls", "--hub", hub_url], "project settings unset")
            r_get = _run(["project", "settings", "get", "--project", proj_id, "--format", "json", "--hub", hub_url], "project settings get after unset")
            if r_get.returncode == 0:
                after = json.loads(r_get.stdout)
                if after.get("defaultMaxTurns") is not None:
                    errors.append(f"project settings unset did not clear defaultMaxTurns: {after!r}")
        finally:
            srv.terminate()
            try:
                srv.wait(timeout=5)
            except subprocess.TimeoutExpired:
                srv.kill()
    return errors


def check_live_embedded_platform_skills(scion_bin: str, contract_path: pathlib.Path) -> list[str]:
    """Verifies embedded platform skills in the live scion binary match cli_contract.json (R2-02)."""
    contract = json.loads(contract_path.read_text(encoding="utf-8"))
    expected = sorted({str(s).strip() for s in (contract.get("embedded_platform_skills") or []) if str(s).strip()})
    if not expected:
        return ["cli_contract.json is missing embedded_platform_skills."]
    bin_path = pathlib.Path(scion_bin)
    if not bin_path.is_file():
        return [f"Scion binary path not found for embedded skill check: {scion_bin}"]
    raw = bin_path.read_bytes()
    fm_names = {m.group(1).decode("ascii") for m in re.finditer(rb"---\r?\nname:\s*([a-z0-9-]+)\r?\n", raw)}
    path_names = {m.group(1).decode("ascii") for m in re.finditer(rb"skills/([a-z0-9-]+)/SKILL\.md", raw)}
    observed = sorted(fm_names & path_names)
    if not observed:
        return [
            f"Could not inspect embedded platform skills from '{scion_bin}' "
            "(ensure --live-scion points to the unpacked scion executable, not a wrapper script)."
        ]
    if observed != expected:
        return [
            f"Live scion binary embedded_platform_skills drifted: observed={observed}, expected={expected}. "
            "Update canaries/scion/cli_contract.json embedded_platform_skills."
        ]
    return []


def check_live_version_and_commit(
    scion_bin: str,
    snapshot_path: pathlib.Path,
    contract_path: pathlib.Path,
) -> list[str]:
    """Verifies `scion version --format json` matches the pinned version and snapshot commit prefix.

    Scion `version --format json` omits `downgrade_floor`, so pin bumps verify `downgrade_floor`
    against `pkg/version/downgrade_floor.go` at the pinned commit.
    """
    import tempfile

    with tempfile.TemporaryDirectory(prefix="scion-version-") as tmp:
        proc = subprocess.run(
            [scion_bin, "version", "--format", "json"],
            cwd=tmp,
            env={**os.environ, "HOME": tmp},
            text=True,
            capture_output=True,
            timeout=20,
            check=False,
        )
    if proc.returncode != 0:
        return [f"'{scion_bin} version --format json' exited {proc.returncode}."]
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        return [f"'{scion_bin} version --format json' returned invalid JSON: {exc}"]
    snap = json.loads(snapshot_path.read_text(encoding="utf-8"))
    contract = json.loads(contract_path.read_text(encoding="utf-8"))
    errors: list[str] = []
    expected_ver = str(contract.get("scion_version") or "").strip()
    expected_commit = str(snap.get("commit") or "").strip()
    if str(payload.get("version") or "").strip() != expected_ver:
        errors.append(f"Live scion version '{payload.get('version')}' != pinned '{expected_ver}'.")
    got_commit = str(payload.get("commit") or "").strip()
    if not expected_commit:
        errors.append(f"Snapshot {snapshot_path.name} is missing a pinned 'commit' field.")
    elif not got_commit.startswith(expected_commit):
        errors.append(f"Live scion commit '{got_commit}' does not start with snapshot commit '{expected_commit}'.")
    return errors


_FATAL_PREFLIGHT_CODES = frozenset({"settings.transport_proxy.config_not_loaded"})


def check_live_preflight_settings(scion_bin: str, repo_root: pathlib.Path) -> list[str]:
    """Runs `scion server preflight --settings-only --hosted --format json` on rendered lite-vm settings.yaml.

    Uses the literal filename `settings.yaml` because Scion v0.5.0 falls back to its legacy
    parser when given another filename. Parses the JSON report because `preflight` exits 0 even
    when `config_not_loaded` is emitted as a warning.
    """
    import tempfile
    import textwrap

    tpl_path = repo_root / "deploy/02-factory-runtime/lite-vm/cloud-init.tftpl"
    if not tpl_path.is_file():
        return [f"Missing cloud-init template for preflight check: {tpl_path}"]
    raw = tpl_path.read_text(encoding="utf-8")
    m = re.search(r"cat > /home/scion/\.scion/settings\.yaml <<'EOF'\n(.*?)\n    EOF", raw, re.DOTALL)
    if not m:
        return ["Could not locate settings.yaml heredoc inside cloud-init.tftpl."]
    # Strip column-0 Terraform template directives before dedent so the 4-space YAML base indent collapses cleanly.
    stripped_lines = [line for line in m.group(1).splitlines() if not re.match(r"^\s*%\{.*\}\s*$", line)]
    body = textwrap.dedent("\n".join(stripped_lines))
    rendered = "\n".join(re.sub(r"\$\{[^}]+\}", "example.com", line) for line in body.splitlines()) + "\n"
    rendered = rendered.replace('public_url: "example.com"', 'public_url: "https://hub.example.com"')
    rendered = rendered.replace('gcp_iam_deny_unknown_policy: "example.com"', 'gcp_iam_deny_unknown_policy: "fail-open"')
    rendered = rendered.replace('default_user_role: "example.com"', 'default_user_role: "viewer"')
    rendered = rendered.replace('user_access_mode: "example.com"', 'user_access_mode: "domain_restricted"')
    rendered = rendered.replace('audience: "example.com"', 'audience: "/projects/123456/locations/us-central1/services/fac-iap-proxy"')
    rendered = rendered.replace('image_registry: "example.com"', 'image_registry: "us-central1-docker.pkg.dev/demo/repo"')
    rendered = rendered.replace('gcp_project_id: "example.com"', 'gcp_project_id: "demo-hub"')
    rendered = rendered.replace('- "example.com"', '- "admin@example.com"')
    with tempfile.TemporaryDirectory(prefix="scion-preflight-") as tmp:
        cfg_file = pathlib.Path(tmp) / "settings.yaml"
        cfg_file.write_text(rendered, encoding="utf-8")
        proc = subprocess.run(
            [scion_bin, "server", "preflight", "--config", str(cfg_file), "--settings-only", "--hosted", "--format", "json"],
            cwd=tmp,
            env={**os.environ, "HOME": tmp},
            text=True,
            capture_output=True,
            timeout=30,
            check=False,
        )
        if proc.returncode != 0:
            out = (proc.stdout + "\n" + proc.stderr).strip()
            return [f"scion server preflight failed (rc={proc.returncode}): {out[-600:]}"]
        try:
            report = json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            return [f"scion server preflight returned invalid JSON: {exc}"]
        if not isinstance(report, dict):
            return ["scion server preflight returned a non-object JSON payload."]
        for req_key in ("version", "checks", "findings", "blocking"):
            if req_key not in report:
                return [f"scion server preflight JSON report missing required field '{req_key}'."]
        if not isinstance(report["checks"], list) or not report["checks"]:
            return ["scion server preflight JSON report reported zero executed checks."]
        if not isinstance(report["findings"], list):
            return ["scion server preflight JSON report field 'findings' is not a list."]
        blocking = report.get("blocking")
        if isinstance(blocking, bool) or not isinstance(blocking, int) or blocking != 0:
            return [f"scion server preflight reported blocking={blocking!r}: {json.dumps(report['findings'])[-400:]}"]
        errors: list[str] = []
        for finding in report["findings"]:
            if not isinstance(finding, dict):
                errors.append("scion server preflight returned a non-object finding entry.")
                continue
            code = str(finding.get("code") or "").strip()
            sev = str(finding.get("severity") or "").strip().lower()
            if code in _FATAL_PREFLIGHT_CODES or sev in ("block", "blocking", "error"):
                errors.append(
                    f"scion server preflight fatal finding [{sev}] {code}: {str(finding.get('message') or '').strip()}"
                )
        if "server config does not load" in proc.stderr.lower():
            errors.append("scion server preflight stderr reported 'server config does not load'.")
        return errors


def main(argv: list[str] | None = None) -> int:
    """Runs snapshot validation and optional live scion binary contract validation."""
    base_dir = pathlib.Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description="Validate Scion CLI contract flags.")
    parser.add_argument(
        "--snapshot",
        type=pathlib.Path,
        default=base_dir / "scion_v0.5.0_cli_contract.json",
    )
    parser.add_argument(
        "--contract",
        type=pathlib.Path,
        default=base_dir / "cli_contract.json",
    )
    parser.add_argument("--live-scion", default="", help="Optional path to live scion binary.")
    args = parser.parse_args(argv)

    compat_path = base_dir.parent.parent / "compat.yaml"
    errors = check_contract_snapshot(args.snapshot, args.contract, compat_path=compat_path)
    if args.live_scion:
        errors.extend(check_live_version_and_commit(args.live_scion, args.snapshot, args.contract))
        errors.extend(check_live_cli(args.live_scion))
        errors.extend(check_live_preflight_settings(args.live_scion, base_dir.parent.parent))
        errors.extend(check_live_embedded_platform_skills(args.live_scion, args.contract))
        errors.extend(check_live_schedule_list_json(args.live_scion))
        errors.extend(check_live_stage03_output_shapes(args.live_scion))
        errors.extend(check_live_operator_feedback_shapes(args.live_scion))
        errors.extend(check_live_prerelease_skills_and_settings_unset(args.live_scion))
        live_aliases, alias_errors = read_live_model_aliases(args.live_scion)
        errors.extend(alias_errors)
        if not alias_errors:
            errors.extend(compare_model_aliases(live_aliases, compat_path, source="Live scion binary"))
    if errors:
        for err in errors:
            print(f"SCION CLI CONTRACT FAIL: {err}", file=sys.stderr)
        return 1
    print("SCION CLI CONTRACT PASS.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
