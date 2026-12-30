"""Regression tests for PR C3 per-project External Delta Watcher for_each and monorepo scope isolation (#92)."""
from __future__ import annotations

import json
import pathlib
import shutil
import sys
from typing import Any

import pytest
import yaml

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
DW_DIR = REPO_ROOT / "scripts" / "delta-watcher"
if str(DW_DIR) not in sys.path:
    sys.path.insert(0, str(DW_DIR))

from github import (  # noqa: E402
    MAX_BODY_REF_BATCHES_PER_TICK,
    MAX_BODY_SCOPE_REFS_PER_PR,
    GitHubTrackerAdapter,
    extract_scope_issue_refs,
)
from intake_filter import evaluate_tick  # noqa: E402
from intake_models import (  # noqa: E402
    CommentEvent,
    IntakePolicy,
    LinkedIssueRef,
    PullRequestEvent,
    WatcherState,
    WorkItem,
)
from runtime_io import LocalFileStateStore  # noqa: E402
from watcher import (  # noqa: E402
    apply_repo_intake_overrides,
    build_runtime_from_env,
    main,
    run_tick,
)

UUID_A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
UUID_B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"


def _item(num: int, labels: tuple[str, ...], *, truncated: bool = False) -> WorkItem:
    return WorkItem(
        id=f"I_{num}",
        number=num,
        title=f"Issue {num}",
        body="",
        state="OPEN",
        labels=labels,
        author="po",
        url=f"https://github.com/acme/mono/issues/{num}",
        updated_at="2026-12-30T00:00:00Z",
        author_association="OWNER",
        labels_truncated=truncated,
    )


class _StubAdapter:
    def __init__(self, items: list[WorkItem], prs: list[PullRequestEvent] | None = None, comments: list[CommentEvent] | None = None) -> None:
        self._items = items
        self._prs = prs or []
        self._comments = comments or []

    def list_open_items(self) -> list[WorkItem]:
        return list(self._items)

    def get_open_items_by_numbers(self, numbers: set[int]) -> list[WorkItem]:
        return [i for i in self._items if i.number in numbers]

    def list_open_prs(self) -> list[PullRequestEvent]:
        return list(self._prs)

    def list_comments(self, item_numbers: set[int]) -> list[CommentEvent]:
        return [c for c in self._comments if c.item_number in item_numbers]

    def get_closed_item_numbers(self, numbers: set[int]) -> set[int]:
        return set()


@pytest.mark.regression("ISSUE-92")
def test_startup_validation_rejects_malformed_sibling_contract(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    """Aborts before HEAD fetch or cursor write on invalid sibling config, .git repo, or unscoped destination."""
    base_env = {
        "DELTA_WATCHER_REPO": "acme/mono",
        "DELTA_WATCHER_SCOPE_LABEL": "scope:a",
        "DELTA_WATCHER_SIBLING_SCOPE_LABELS": '["scope:a","scope:b"]',
        "SCION_HUB_PROJECT_ID": UUID_A,
        "DELTA_WATCHER_COORDINATOR_AGENT": "api-coordinator",
        "DELTA_WATCHER_LOCAL_CURSOR": str(tmp_path / "cursor.json"),
    }
    for k in (
        "DELTA_WATCHER_PROVIDER",
        "DELTA_WATCHER_STATE_BUCKET",
        "SCION_HUB_URL",
        "DELTA_WATCHER_VETO_LABELS",
        "DELTA_WATCHER_CONFIG_PATH",
    ):
        monkeypatch.delenv(k, raising=False)
    for k, v in base_env.items():
        monkeypatch.setenv(k, v)

    rt = build_runtime_from_env(sibling_contract=True)
    assert rt.policy.sibling_scope_labels == ("scope:a", "scope:b")
    assert rt.policy.trusted_env_scope_label == "scope:a"
    assert rt.sibling_contract is True

    bad_cases: list[tuple[dict[str, str | None], bool, str]] = [
        ({"DELTA_WATCHER_SIBLING_SCOPE_LABELS": None}, True, "scope_misconfigured"),
        ({"DELTA_WATCHER_SIBLING_SCOPE_LABELS": "[]"}, True, "scope_misconfigured"),
        ({"DELTA_WATCHER_SIBLING_SCOPE_LABELS": '["scope:a"]'}, False, "at least 2"),
        ({"DELTA_WATCHER_SIBLING_SCOPE_LABELS": "not-json"}, False, "not valid JSON"),
        ({"DELTA_WATCHER_SIBLING_SCOPE_LABELS": '{"a":1}'}, False, "JSON array"),
        ({"DELTA_WATCHER_SIBLING_SCOPE_LABELS": "[1, 2]"}, False, "JSON array of strings"),
        ({"DELTA_WATCHER_SIBLING_SCOPE_LABELS": '["scope:a", " "]'}, False, "empty label"),
        ({"DELTA_WATCHER_SIBLING_SCOPE_LABELS": '["scope:a", "scope:café"]'}, False, "non-ASCII"),
        ({"DELTA_WATCHER_SIBLING_SCOPE_LABELS": '["scope:a", "SCOPE:A"]'}, False, "duplicate"),
        ({"DELTA_WATCHER_SCOPE_LABEL": "scope:c"}, False, "included in"),
        ({"DELTA_WATCHER_SCOPE_LABEL": ""}, False, "included in"),
        ({"SCION_HUB_PROJECT_ID": ""}, True, "SCION_HUB_PROJECT_ID"),
        ({"DELTA_WATCHER_COORDINATOR_AGENT": ""}, True, "DELTA_WATCHER_COORDINATOR_AGENT"),
        ({"DELTA_WATCHER_REPO": "acme/mono.git"}, True, ".git"),
    ]
    for overrides, req_sib, match in bad_cases:
        for k, v in base_env.items():
            monkeypatch.setenv(k, v)
        for k, v in overrides.items():
            if v is None:
                monkeypatch.delenv(k, raising=False)
            else:
                monkeypatch.setenv(k, v)
        with pytest.raises(ValueError, match=match):
            build_runtime_from_env(sibling_contract=req_sib)
    assert not (tmp_path / "cursor.json").exists()


@pytest.mark.regression("ISSUE-92")
def test_head_override_cannot_clear_or_change_pinned_env_scope(caplog: pytest.LogCaptureFixture) -> None:
    """Rejects divergent or empty HEAD scope_label when trusted_env_scope_label is pinned; keeps singleton compat when empty."""
    pinned_sib = IntakePolicy(
        scope_label="scope:a",
        trusted_env_scope_label="scope:a",
        sibling_scope_labels=("scope:a", "scope:b"),
    )
    assert apply_repo_intake_overrides(pinned_sib, {"scope_label": "SCOPE:A"}).scope_label == "scope:a"
    with caplog.at_level("WARNING", logger="delta_watcher"):
        changed = apply_repo_intake_overrides(pinned_sib, {"scope_label": "scope:b"})
        cleared = apply_repo_intake_overrides(pinned_sib, {"scope_label": ""})
    assert changed.scope_label == "scope:a" and cleared.scope_label == "scope:a"
    assert caplog.text.count("delta_watcher_scope_override_rejected") == 2

    pinned_solo = IntakePolicy(scope_label="scope:a", trusted_env_scope_label="scope:a")
    assert apply_repo_intake_overrides(pinned_solo, {"scope_label": ""}).scope_label == "scope:a"

    unpinned_solo = IntakePolicy(scope_label="", trusted_env_scope_label="")
    assert apply_repo_intake_overrides(unpinned_solo, {"scope_label": "scope:x"}).scope_label == "scope:x"
    assert apply_repo_intake_overrides(unpinned_solo, {"scope_label": ""}).scope_label == ""


@pytest.mark.regression("ISSUE-92")
def test_candidate_and_active_scope_recheck_matrices() -> None:
    """Enforces exact-1 sibling scope, active re-check, label truncation, and scope_misconfigured defense-in-depth."""
    policy = IntakePolicy(
        scope_label="scope:a",
        trusted_env_scope_label="scope:a",
        sibling_scope_labels=("scope:a", "scope:b"),
        max_concurrent_issues=10,
    )
    state = WatcherState(
        dispatched_issues={
            "10": {"title": "Own active", "url": "u", "updated_at": "t"},
            "11": {"title": "Missing scope active", "url": "u", "updated_at": "t"},
            "12": {"title": "Ambiguous active", "url": "u", "updated_at": "t"},
            "13": {"title": "Transferred active", "url": "u", "updated_at": "t"},
            "14": {"title": "Truncated active", "url": "u", "updated_at": "t"},
        }
    )
    items = [
        # Active issues (note #10 lacks factory:ready and still forwards per H2).
        _item(10, ("scope:a",)),
        _item(11, ()),
        _item(12, ("scope:a", "scope:b")),
        _item(13, ("scope:b",)),
        _item(14, ("scope:a",), truncated=True),
        # Candidates.
        _item(20, ("factory:ready",)),
        _item(21, ("factory:ready", "scope:b")),
        _item(22, ("factory:ready", "scope:a", "scope:b")),
        _item(23, ("factory:ready", "SCOPE:A")),
        _item(24, ("factory:ready", "scope:a"), truncated=True),
    ]
    comments = [
        CommentEvent(f"C{n}", n, "issue", "alice", "hello", f"u{n}", "2026-12-30T00:01:00Z", "OWNER")
        for n in (10, 11, 12, 13, 14)
    ]
    dec = evaluate_tick(policy, state, items, comments, [], repo_slug="acme/mono")

    assert dec.metrics["dispatched_ids"] == [23]
    assert dec.metrics["active_dispatched"] == [10, 11, 12, 14, 23]
    assert [(e.kind, e.issue_number) for e in dec.events] == [("new_issue", 23), ("human_comment", 10)]
    # Suspended/transferred active comments are NOT marked delivered.
    assert "C10" in dec.next_state.seen_comment_ids
    for cid in ("C11", "C12", "C13", "C14"):
        assert cid not in dec.next_state.seen_comment_ids
    sr = dec.metrics["skipped_reasons"]
    assert sr["active_missing_scope"] == 1
    assert sr["scope_transferred"] == 1
    assert sr["ambiguous_scope_label"] == 2
    assert sr["truncated_labels"] == 2
    assert sr["missing_scope_label"] == 1
    assert sr["other_scope"] == 1

    # Defense-in-depth when trusted_env_scope_label is absent even if policy.scope_label was tampered.
    bad_pol = IntakePolicy(scope_label="scope:a", trusted_env_scope_label="", sibling_scope_labels=("scope:a", "scope:b"))
    bad_dec = evaluate_tick(bad_pol, state, items, comments, [], repo_slug="acme/mono")
    assert bad_dec.events == []
    assert bad_dec.metrics["skipped_reasons"]["scope_misconfigured"] == 5


@pytest.mark.regression("ISSUE-92")
def test_cross_scope_pr_gate_and_github_adapter_pagination_and_slug_check() -> None:
    """Skips cross-scope, cross-repo, truncated, and unresolved PRs without marking comments or signals seen."""
    policy = IntakePolicy(
        scope_label="scope:a",
        trusted_env_scope_label="scope:a",
        sibling_scope_labels=("scope:a", "scope:b"),
    )
    state = WatcherState(dispatched_issues={"1": {"title": "Own", "url": "u", "updated_at": "t"}})
    items = [_item(1, ("scope:a",))]
    prs = [
        PullRequestEvent(100, "Truncated", "OPEN", "dev", "u", "t1", (1,), "FAILURE", "", "MEMBER", closing_issues_truncated=True),
        PullRequestEvent(101, "Cross-repo", "OPEN", "dev", "u", "t1", (1,), "FAILURE", "", "MEMBER", linked_issue_metadata=(LinkedIssueRef(9, repo_slug="other/repo", labels=("scope:a",)),)),
        PullRequestEvent(102, "Unresolved", "OPEN", "dev", "u", "t1", (1,), "FAILURE", "", "MEMBER", linked_issue_metadata=(LinkedIssueRef(9, repo_slug="acme/mono", unresolved=True),)),
        PullRequestEvent(103, "Sibling", "OPEN", "dev", "u", "t1", (1, 2), "FAILURE", "", "MEMBER", linked_issue_metadata=(LinkedIssueRef(2, repo_slug="acme/mono", labels=("scope:b",)),)),
        PullRequestEvent(104, "Clean own", "OPEN", "dev", "u", "t1", (1,), "FAILURE", "", "MEMBER", linked_issue_metadata=(LinkedIssueRef(1, repo_slug="acme/mono", labels=("scope:a",)), LinkedIssueRef(3, repo_slug="acme/mono", labels=()))),
    ]
    comments = [
        CommentEvent("PC_103", 1, "pr", "alice", "fix", "u", "2026-12-30T00:02:00Z", "OWNER", pr_number=103),
        CommentEvent("PC_104", 1, "pr", "alice", "fix", "u", "2026-12-30T00:03:00Z", "OWNER", pr_number=104),
    ]
    dec = evaluate_tick(policy, state, items, comments, prs, repo_slug="acme/mono")
    assert [(e.kind, e.pr_number) for e in dec.events] == [("human_comment", None), ("pr_action_needed", 104)]
    assert dec.next_state.seen_comment_ids == ["PC_104"]
    assert list(dec.next_state.seen_pr_signals) == ["104"]
    assert dec.metrics["skipped_reasons"]["cross_scope_pr"] == 4

    # Adapter slug mismatch fails closed.
    def wrong_repo_post(_u: str, _p: dict[str, Any], _h: dict[str, str], _t: float) -> dict[str, Any]:
        return {"data": {"repository": {"nameWithOwner": "acme/renamed", "issues": {"nodes": []}}}}

    with pytest.raises(RuntimeError, match="slug mismatch"):
        GitHubTrackerAdapter("acme/mono", token="tok", http_post=wrong_repo_post).list_open_items()

    # Adapter paginates labels and flags truncation past max_label_pages.
    def label_page_post(_u: str, payload: dict[str, Any], _h: dict[str, str], _t: float) -> dict[str, Any]:
        q = payload["query"]
        if "issues(states: OPEN" in q:
            return {
                "data": {
                    "repository": {
                        "nameWithOwner": "acme/mono",
                        "issues": {
                            "pageInfo": {"hasNextPage": False},
                            "nodes": [
                                {"id": "I1", "number": 1, "title": "A", "labels": {"pageInfo": {"hasNextPage": True, "endCursor": "c1"}, "nodes": [{"name": "factory:ready"}]}},
                                {"id": "I2", "number": 2, "title": "B", "labels": {"pageInfo": {"hasNextPage": True, "endCursor": "c2"}, "nodes": [{"name": "factory:ready"}]}},
                            ],
                        },
                    }
                }
            }
        num = payload["variables"]["number"]
        if num == 1:
            return {"data": {"repository": {"nameWithOwner": "acme/mono", "issue": {"labels": {"pageInfo": {"hasNextPage": False}, "nodes": [{"name": "scope:a"}]}}}}}
        return {"data": {"repository": {"nameWithOwner": "acme/mono", "issue": {"labels": {"pageInfo": {"hasNextPage": True, "endCursor": "c3"}, "nodes": [{"name": "x"}]}}}}}

    adapter = GitHubTrackerAdapter("acme/mono", token="tok", http_post=label_page_post, max_label_pages=2)
    fetched = {i.number: i for i in adapter.list_open_items()}
    assert fetched[1].labels == ("factory:ready", "scope:a") and fetched[1].labels_truncated is False
    assert fetched[2].labels_truncated is True


@pytest.mark.regression("ISSUE-92")
def test_cursor_owner_metadata_and_migrate_owner_cli(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """Enforces cursor owner metadata fail-closed and updates atomically via --migrate-owner."""
    cursor = tmp_path / "cursor.json"
    store = LocalFileStateStore(cursor)
    store.save({"dispatched_issues": {}, "seen_comment_ids": [], "seen_pr_signals": {}}, "0")

    pol_a = IntakePolicy(scope_label="scope:a", trusted_env_scope_label="scope:a")
    with caplog.at_level("WARNING", logger="delta_watcher"):
        run_tick(_StubAdapter([]), store, pol_a, "acme/mono", owner_project_id=UUID_A, owner_coordinator="api-coord")
    assert "cursor_owner_initialized" in caplog.text
    saved = json.loads(cursor.read_text(encoding="utf-8"))
    assert saved["owner_repo"] == "acme/mono" and saved["owner_project_id"] == UUID_A and saved["owner_scope_label"] == "scope:a"

    with pytest.raises(ValueError, match="owner_repo mismatch"):
        run_tick(_StubAdapter([]), store, pol_a, "acme/other", owner_project_id=UUID_A, owner_coordinator="api-coord")
    with pytest.raises(ValueError, match="owner_project_id mismatch"):
        run_tick(_StubAdapter([]), store, pol_a, "acme/mono", owner_project_id=UUID_B, owner_coordinator="api-coord")

    monkeypatch.setenv("DELTA_WATCHER_REPO", "acme/mono")
    monkeypatch.setenv("DELTA_WATCHER_SCOPE_LABEL", "scope:b")
    monkeypatch.delenv("DELTA_WATCHER_SIBLING_SCOPE_LABELS", raising=False)
    monkeypatch.setenv("SCION_HUB_PROJECT_ID", UUID_B)
    monkeypatch.setenv("DELTA_WATCHER_COORDINATOR_AGENT", "web-coord")
    monkeypatch.setenv("DELTA_WATCHER_LOCAL_CURSOR", str(cursor))
    monkeypatch.delenv("DELTA_WATCHER_STATE_BUCKET", raising=False)

    # Missing expected prior values fails closed.
    assert main(["--migrate-owner"]) == 1
    # Matching prior values succeeds without polling.
    assert (
        main(
            [
                "--migrate-owner",
                "--expect-owner-project-id",
                UUID_A,
                "--expect-owner-coordinator",
                "api-coord",
                "--expect-owner-scope-label",
                "scope:a",
            ]
        )
        == 0
    )
    migrated = json.loads(cursor.read_text(encoding="utf-8"))
    assert migrated["owner_project_id"] == UUID_B and migrated["owner_scope_label"] == "scope:b"


@pytest.mark.regression("ISSUE-92")
def test_validator_and_doctor_allow_distinct_ascii_scopes_and_check_live_jobs(tmp_path: pathlib.Path) -> None:
    """Allows 2+ intake-enabled siblings with distinct ASCII scope_label and verifies post-hub live job parity."""
    from scripts.lib.doctor import _detect_sibling_collisions, check_post_hub_delta_watchers
    from scripts.lib.onboard_validator import check_monorepo_sibling_collisions

    repo = tmp_path / "mono"
    (repo / ".factory" / "api").mkdir(parents=True)
    (repo / ".factory" / "web").mkdir(parents=True)
    api = {"slug": "api", "pack": "generic", "monorepo": {"enabled": True, "agent_prefix": "api"}, "intake": {"enabled": True, "scope_label": "Scope:API"}}
    web = {"slug": "web", "pack": "generic", "monorepo": {"enabled": True, "agent_prefix": "web"}, "intake": {"enabled": True, "scope_label": "scope:web"}}
    (repo / ".factory" / "api" / "factory.yaml").write_text(yaml.safe_dump(api), encoding="utf-8")
    (repo / ".factory" / "web" / "factory.yaml").write_text(yaml.safe_dump(web), encoding="utf-8")

    assert check_monorepo_sibling_collisions(repo) == []
    cols, _, _ = _detect_sibling_collisions(repo, web, profile_path=repo / ".factory" / "web" / "factory.yaml")
    assert cols == []

    # Duplicate case-insensitive fails closed.
    dup = {**web, "intake": {"enabled": True, "scope_label": "scope:api"}}
    assert any("duplicate intake.scope_label" in e for e in check_monorepo_sibling_collisions(repo, pending_config=(".factory/web/factory.yaml", dup)))
    cols_dup, _, _ = _detect_sibling_collisions(repo, dup, profile_path=repo / ".factory" / "web" / "factory.yaml")
    assert len(cols_dup) == 1

    # Post-hub doctor check detects missing --sibling-contract=1 and drifted sibling scopes; empty map does 0 calls.
    calls: list[list[str]] = []
    assert check_post_hub_delta_watchers({}, {"hub_project_id": {"value": "h"}}, run_fn=lambda c: (calls.append(c) or (0, "{}", ""))) == []
    assert calls == []

    def _job_json_v1(
        scope: str,
        sibs: str,
        args: list[str],
        obj: str,
        *,
        command: list[str] | None = None,
        repo_slug: str = "acme/mono",
        project_id: str = UUID_A,
        coord: str = "coord",
        cfg_path: str = ".factory/factory.yaml",
        secret_name: str = "my-tok",
        req_scoped: bool = True,
    ) -> str:
        env = [
            {"name": "DELTA_WATCHER_REPO", "value": repo_slug},
            {"name": "DELTA_WATCHER_SCOPE_LABEL", "value": scope},
            {"name": "SCION_HUB_PROJECT_ID", "value": project_id},
            {"name": "DELTA_WATCHER_COORDINATOR_AGENT", "value": coord},
            {"name": "DELTA_WATCHER_STATE_OBJECT", "value": obj},
            {"name": "DELTA_WATCHER_CONFIG_PATH", "value": cfg_path},
            {"name": "GITHUB_TOKEN", "valueFrom": {"secretKeyRef": {"name": secret_name, "key": "latest"}}},
        ]
        if sibs:
            env.append({"name": "DELTA_WATCHER_SIBLING_SCOPE_LABELS", "value": sibs})
        if req_scoped:
            env.append({"name": "DELTA_WATCHER_REQUIRE_SCOPED_DESTINATION", "value": "true"})
        container: dict[str, Any] = {"args": args, "env": env}
        if command is not None:
            container["command"] = command
        return json.dumps({"spec": {"template": {"spec": {"template": {"spec": {"containers": [container]}}}}}})

    s02 = {
        "delta_watchers": {
            "value": {
                "api": {
                    "job_name": "fac-api-delta-watcher",
                    "tracker_repo": "acme/mono",
                    "project_id": UUID_A,
                    "coordinator_agent": "coord",
                    "config_path": ".factory/api/factory.yaml",
                    "state_object": "delta-watcher/api/cursor.json",
                    "scope_label": "scope:api",
                    "sibling_scope_labels": ["scope:api", "scope:web"],
                    "token_secret_id": "my-tok",
                    "require_scoped_destination": True,
                },
                "web": {
                    "job_name": "fac-web-delta-watcher",
                    "tracker_repo": "acme/mono",
                    "project_id": UUID_A,
                    "coordinator_agent": "coord",
                    "config_path": ".factory/web/factory.yaml",
                    "state_object": "delta-watcher/web/cursor.json",
                    "scope_label": "scope:web",
                    "sibling_scope_labels": ["scope:api", "scope:web"],
                    "token_secret_id": "my-tok",
                    "require_scoped_destination": True,
                },
            }
        }
    }
    lz = {"hub_project_id": {"value": "h"}, "region": {"value": "us-central1"}, "delta_watcher_token_secret_ids": {"value": ["my-tok"]}}

    def fake_ok(cmd: list[str]) -> tuple[int, str, str]:
        if "fac-api-delta-watcher" in cmd:
            return 0, _job_json_v1("scope:api", '["scope:api","scope:web"]', ["--sibling-contract=1"], "delta-watcher/api/cursor.json", command=["python3", "/app/watcher.py"], cfg_path=".factory/api/factory.yaml"), ""
        return 0, _job_json_v1("scope:web", '["scope:api","scope:web"]', ["--sibling-contract=1"], "delta-watcher/web/cursor.json", command=["python3", "/app/watcher.py"], cfg_path=".factory/web/factory.yaml"), ""

    ok_checks = check_post_hub_delta_watchers(s02, lz, run_fn=fake_ok)
    assert all(c["status"] == "pass" for c in ok_checks), ok_checks

    def fake_drift(cmd: list[str]) -> tuple[int, str, str]:
        if "fac-api-delta-watcher" in cmd:
            return 0, _job_json_v1("scope:api", '["scope:api","scope:web"]', [], "delta-watcher/api/cursor.json", command=None, cfg_path=".factory/api/factory.yaml", project_id="not-a-uuid"), ""
        return 0, _job_json_v1("scope:web", '["scope:web","scope:z"]', ["--sibling-contract=1"], "delta-watcher/api/cursor.json", command=["python3", "/app/watcher.py"], cfg_path=".factory/api/factory.yaml", secret_name="missing-sec"), ""

    bad_checks = check_post_hub_delta_watchers(s02, lz, run_fn=fake_drift)
    fails = [c["detail"] for c in bad_checks if c["status"] == "fail"]
    warns = [c["detail"] for c in bad_checks if c["status"] == "warn"]
    assert any("--sibling-contract=1" in m for m in fails)
    assert any("command live=" in m for m in fails)
    assert any("non-UUID" in m for m in fails)
    assert any("drifted" in m for m in fails)
    assert any("shares cursor object" in m for m in fails)
    assert any("shares config_path" in m for m in fails)
    assert any("missing-sec" in m for m in warns)

    # Unrecognized JSON envelope emits warn rather than false missing-env fail.
    bad_shape = check_post_hub_delta_watchers({"delta_watchers": {"value": {"x": {"job_name": "j"}}}}, lz, run_fn=lambda _c: (0, '{"unexpected": true}', ""))
    assert len(bad_shape) == 1 and bad_shape[0]["status"] == "warn" and "unrecognized" in bad_shape[0]["detail"]

    # Stale --sibling-contract=1 fails when Stage 02 sibling_scope_labels is empty.
    sole_s02 = {"delta_watchers": {"value": {"api": {"job_name": "j", "tracker_repo": "acme/mono", "project_id": UUID_A, "coordinator_agent": "coord", "config_path": ".factory/factory.yaml", "state_object": "delta-watcher/api/cursor.json", "scope_label": "scope:api", "sibling_scope_labels": [], "token_secret_id": "my-tok", "require_scoped_destination": True}}}}
    stale_checks = check_post_hub_delta_watchers(sole_s02, lz, run_fn=lambda _c: (0, _job_json_v1("scope:api", "", ["--sibling-contract=1"], "delta-watcher/api/cursor.json"), ""))
    assert any("stale '--sibling-contract=1'" in c["detail"] for c in stale_checks if c["status"] == "fail")


@pytest.mark.regression("C3-R1")
def test_github_null_repo_missing_metadata_not_found_isolation_and_scope_refs() -> None:
    """Locks C3-R1 G1/G2/F9/F2/G14/G3/F8 in GitHubTrackerAdapter."""
    from github import extract_scope_issue_refs

    # G3/F8/N2: dedicated scope ref extractor captures keyword-led lists, colons, qualified same-repo, and cross-repo refs.
    same, cross, overflow = extract_scope_issue_refs("Refs #1, #2\nCloses: #3\nRefs acme/mono#4", "acme/mono")
    assert same == {1, 2, 3, 4} and cross is False and overflow is False
    same_x, cross_x, overflow_x = extract_scope_issue_refs("Refs #1 and other/repo#2", "acme/mono")
    assert same_x == {1} and cross_x is True and overflow_x is False

    # G1: null repository raises instead of wiping active state.
    with pytest.raises(RuntimeError, match="null or missing repository"):
        GitHubTrackerAdapter("acme/mono", token="tok", http_post=lambda *_a: {"data": {"repository": None}}).list_open_items()

    # G2/F9: follow-up label page returning issue: null marks labels_truncated=True.
    def null_page_post(_u: str, payload: dict[str, Any], _h: dict[str, str], _t: float) -> dict[str, Any]:
        if "issues(states: OPEN" in payload["query"]:
            return {"data": {"repository": {"nameWithOwner": "acme/mono", "issues": {"pageInfo": {"hasNextPage": False}, "nodes": [{"id": "I1", "number": 1, "title": "A", "labels": {"pageInfo": {"hasNextPage": True, "endCursor": "c1"}, "nodes": [{"name": "factory:ready"}]}}]}}}}
        return {"data": {"repository": {"nameWithOwner": "acme/mono", "issue": None}}}

    items = GitHubTrackerAdapter("acme/mono", token="tok", http_post=null_page_post).list_open_items()
    assert items[0].labels_truncated is True

    # F2/G14: per-alias NOT_FOUND error does not poison unrelated refs in the same batch; FORBIDDEN stays unresolved.
    def partial_post(_u: str, payload: dict[str, Any], _h: dict[str, str], _t: float) -> dict[str, Any]:
        q = payload["query"]
        if "pullRequests(states: OPEN" in q:
            return {
                "data": {
                    "repository": {
                        "nameWithOwner": "acme/mono",
                        "pullRequests": {
                            "pageInfo": {"hasNextPage": False},
                            "nodes": [
                                {"number": 10, "title": "OK", "body": "Refs #1, #999999", "state": "OPEN", "url": "u", "updatedAt": "t", "reviewDecision": "CHANGES_REQUESTED", "authorAssociation": "MEMBER", "author": {"login": "dev"}, "closingIssuesReferences": {"pageInfo": {"hasNextPage": False}, "nodes": []}, "commits": {"nodes": []}, "comments": {"nodes": []}},
                                {"number": 11, "title": "Cross", "body": "Refs #1 and other/repo#2", "state": "OPEN", "url": "u", "updatedAt": "t", "reviewDecision": "CHANGES_REQUESTED", "authorAssociation": "MEMBER", "author": {"login": "dev"}, "closingIssuesReferences": {"pageInfo": {"hasNextPage": False}, "nodes": []}, "commits": {"nodes": []}, "comments": {"nodes": []}},
                                {"number": 12, "title": "NullNode", "body": "Refs #1", "state": "OPEN", "url": "u", "updatedAt": "t", "reviewDecision": "CHANGES_REQUESTED", "authorAssociation": "MEMBER", "author": {"login": "dev"}, "closingIssuesReferences": {"pageInfo": {"hasNextPage": False}, "nodes": [None]}, "commits": {"nodes": []}, "comments": {"nodes": []}},
                                {"number": 13, "title": "Forbidden", "body": "Refs #1, #77", "state": "OPEN", "url": "u", "updatedAt": "t", "reviewDecision": "CHANGES_REQUESTED", "authorAssociation": "MEMBER", "author": {"login": "dev"}, "closingIssuesReferences": {"pageInfo": {"hasNextPage": False}, "nodes": []}, "commits": {"nodes": []}, "comments": {"nodes": []}},
                                {"number": 14, "title": "MissingMeta", "body": "Refs #1", "state": "OPEN", "url": "u", "updatedAt": "t", "reviewDecision": "CHANGES_REQUESTED", "authorAssociation": "MEMBER", "author": {"login": "dev"}, "closingIssuesReferences": {"nodes": []}, "commits": {"nodes": []}, "comments": {"nodes": []}},
                            ],
                        },
                    }
                }
            }
        return {
            "data": {
                "repository": {
                    "nameWithOwner": "acme/mono",
                    "i1": {"__typename": "Issue", "number": 1, "labels": {"pageInfo": {"hasNextPage": False}, "nodes": [{"name": "scope:a"}]}},
                    "i77": None,
                    "i999999": None,
                }
            },
            "errors": [
                {"type": "NOT_FOUND", "path": ["repository", "i999999"], "message": "not found"},
                {"type": "FORBIDDEN", "path": ["repository", "i77"], "message": "denied"},
            ],
        }

    adapter = GitHubTrackerAdapter("acme/mono", token="tok", http_post=partial_post, resolve_pr_issue_labels=True)
    prs = adapter.list_open_prs()
    pol = IntakePolicy(scope_label="scope:a", trusted_env_scope_label="scope:a", sibling_scope_labels=("scope:a", "scope:b"))
    dec = evaluate_tick(pol, WatcherState(dispatched_issues={"1": {"title": "Own", "url": "u", "updated_at": "t"}}), [_item(1, ("scope:a",))], [], prs, repo_slug="acme/mono")
    assert [e.pr_number for e in dec.events] == [10]
    assert dec.metrics["skipped_reasons"]["cross_scope_pr"] == 4


@pytest.mark.regression("C3-R1")
def test_owner_scope_head_only_day0_placeholder_reverse_clear_and_uuid_guard(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Locks C3-R1 F4/G8 (HEAD scope not stamped), F5 (Day-0 coordinator), G4 (implicit clear blocked), G11 (UUID/scoped)."""
    cursor = tmp_path / "cursor.json"
    store = LocalFileStateStore(cursor)
    store.save({"dispatched_issues": {}, "seen_comment_ids": [], "seen_pr_signals": {}}, "0")

    # F5: pre-Stage-03 tick with default 'coordinator' and empty project_id does not stamp owner_coordinator.
    run_tick(_StubAdapter([]), store, IntakePolicy(scope_label="scope:a"), "acme/mono", owner_project_id="", owner_coordinator="coordinator")
    saved = json.loads(cursor.read_text(encoding="utf-8"))
    assert saved.get("owner_coordinator") is None
    # F4/G8: HEAD scope_label ('scope:a') without trusted_env_scope_label is never stamped, so changing to 'scope:b' succeeds.
    assert saved.get("owner_scope_label") is None
    run_tick(_StubAdapter([]), store, IntakePolicy(scope_label="scope:b"), "acme/mono", owner_project_id=UUID_A, owner_coordinator="api-coord")
    saved2 = json.loads(cursor.read_text(encoding="utf-8"))
    assert saved2["owner_project_id"] == UUID_A and saved2["owner_coordinator"] == "api-coord" and saved2.get("owner_scope_label") is None

    # G4: implicit non-empty -> empty clear fails closed until explicit --migrate-owner --clear-owner-*.
    with pytest.raises(ValueError, match="owner_project_id mismatch"):
        run_tick(_StubAdapter([]), store, IntakePolicy(), "acme/mono", owner_project_id="", owner_coordinator="")

    monkeypatch.setenv("DELTA_WATCHER_REPO", "acme/mono")
    monkeypatch.setenv("DELTA_WATCHER_LOCAL_CURSOR", str(cursor))
    monkeypatch.delenv("DELTA_WATCHER_STATE_BUCKET", raising=False)
    monkeypatch.delenv("DELTA_WATCHER_SIBLING_SCOPE_LABELS", raising=False)
    monkeypatch.delenv("DELTA_WATCHER_SCOPE_LABEL", raising=False)
    monkeypatch.delenv("DELTA_WATCHER_REQUIRE_SCOPED_DESTINATION", raising=False)
    monkeypatch.setenv("SCION_HUB_PROJECT_ID", "")
    monkeypatch.setenv("DELTA_WATCHER_COORDINATOR_AGENT", "")
    assert main(["--migrate-owner", "--expect-owner-project-id", UUID_A, "--expect-owner-coordinator", "api-coord", "--clear-owner-project-id", "--clear-owner-coordinator"]) == 0
    cleared = json.loads(cursor.read_text(encoding="utf-8"))
    assert "owner_project_id" not in cleared and "owner_coordinator" not in cleared

    # G11: DELTA_WATCHER_REQUIRE_SCOPED_DESTINATION rejects empty or non-UUID project_id even with empty S.
    monkeypatch.setenv("DELTA_WATCHER_REQUIRE_SCOPED_DESTINATION", "true")
    monkeypatch.setenv("DELTA_WATCHER_COORDINATOR_AGENT", "api-coord")
    for bad_pid in ("", "not-a-uuid"):
        monkeypatch.setenv("SCION_HUB_PROJECT_ID", bad_pid)
        assert main([]) == 1


@pytest.mark.regression("C3-R1")
def test_prereqs_delta_preserves_secret_and_stage03_hcl_hint_and_sibling_check(tmp_path: pathlib.Path) -> None:
    """Locks C3-R1 G7/F12 (prereqs delta secret preservation), F10 (valid HCL2 map hint), and G9 (Stage 03 sibling gate)."""
    import importlib.util
    import subprocess
    import sys

    from scripts.lib.prereqs_generator import generate_prereqs_plan
    from scripts.lib.prereqs_tfvars import render_stage01_delta_tfvars

    prof = {
        "schema_version": "2",
        "slug": "web-factory",
        "pack": "generic",
        "pack_version": "0.12.0",
        "confirmed_by": "Ana Silva",
        "mode": "ci-only",
        "deploy_target": "none",
        "existing_hub": True,
        "diversity_profile": "cross-model",
        "intake": {"enabled": True, "provider": "github", "release_label": "ship", "hold_label": "pause", "cadence_cron": "*/12 * * * *", "paused": True, "scope_label": "scope:web"},
    }
    plan = generate_prereqs_plan(REPO_ROOT, prof, strict_project_ids=False, github_repo="acme/web")
    delta_tf = render_stage01_delta_tfvars(plan)
    assert "\ndelta_watcher_token_secret_id =" not in f"\n{delta_tf}"
    assert "delta_watcher_token_secret_ids" in delta_tf
    assert "delta_watchers = {" in delta_tf
    assert "First watcher on this shared Hub" in delta_tf

    # F10: HCL2 map hint contains all configured fields and valid block shape without requiring terraform on PATH.
    spec = importlib.util.spec_from_file_location("php_c3r1", REPO_ROOT / "deploy" / "03-hub-bootstrap" / "parse_hub_project.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    hint = mod.render_delta_watcher_hcl_map_hint(
        {**prof, "config_rel_path": ".factory/web/factory.yaml", "kaizen": {"coordinator_agent": "web-coord"}},
        pack_prefix="sw",
        project_id=UUID_A,
        name_prefix="hub",
        repo_slug="acme/web",
    )
    uncommented = "\n".join(ln.removeprefix("  # ").removeprefix("  #") for ln in hint.splitlines())
    assert 'delta_watchers = {' in uncommented
    assert 'release_label = "ship"' in uncommented and 'hold_label = "pause"' in uncommented
    assert 'cadence_cron = "*/12 * * * *"' in uncommented and "paused = true" in uncommented

    # G9 + R2-G9: Stage 03 --check-sibling-collisions rejects duplicate scope_label in .factory/ and custom --config paths.
    repo = tmp_path / "mono"
    (repo / ".factory" / "a").mkdir(parents=True)
    (repo / ".factory" / "b").mkdir(parents=True)
    (repo / ".factory" / "a" / "factory.yaml").write_text(yaml.safe_dump({"slug": "a", "intake": {"enabled": True, "scope_label": "api"}}), encoding="utf-8")
    (repo / ".factory" / "b" / "factory.yaml").write_text(yaml.safe_dump({"slug": "b", "intake": {"enabled": True, "paused": True, "scope_label": "API"}}), encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "deploy" / "03-hub-bootstrap" / "parse_hub_project.py"), "--check-sibling-collisions", "--repo", str(repo)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 1 and "duplicate intake.scope_label" in proc.stderr
    (repo / ".factory" / "b" / "factory.yaml").unlink()
    (repo / "custom").mkdir(parents=True)
    custom_cfg = repo / "custom" / "web.yaml"
    custom_cfg.write_text(yaml.safe_dump({"slug": "web", "intake": {"enabled": True, "paused": True, "scope_label": "API"}}), encoding="utf-8")
    proc_custom = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "deploy" / "03-hub-bootstrap" / "parse_hub_project.py"),
            "--check-sibling-collisions",
            "--repo",
            str(repo),
            "--config",
            str(custom_cfg),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_custom.returncode == 1 and "duplicate intake.scope_label" in proc_custom.stderr


@pytest.mark.regression("C3-R2")
@pytest.mark.skipif(shutil.which("terraform") is None, reason="terraform CLI not installed on PATH")
def test_hcl_map_hint_passes_terraform_fmt(tmp_path: pathlib.Path) -> None:
    """R2-G10 & T1: validates uncommented Stage 03 HCL2 map hint via file argument with closed stdin and timeout."""
    import importlib.util
    import subprocess

    spec = importlib.util.spec_from_file_location("php_c3r2_fmt", REPO_ROOT / "deploy" / "03-hub-bootstrap" / "parse_hub_project.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    hint = mod.render_delta_watcher_hcl_map_hint(
        {
            "slug": "123-web_factory",
            "config_rel_path": ".factory/web/factory.yaml",
            "kaizen": {"coordinator_agent": "web-coord"},
            "intake": {"release_label": "ship", "hold_label": "pause", "cadence_cron": "*/12 * * * *", "paused": True, "veto_labels": ["type:epic", 'q"x', "${var}"]},
        },
        pack_prefix="sw",
        project_id=UUID_A,
        name_prefix="hub",
        repo_slug="acme/web",
    )
    uncommented = "\n".join(ln.removeprefix("  # ").removeprefix("  #") for ln in hint.splitlines())
    assert '"web-factory" =' in uncommented
    hint_file = tmp_path / "hint.tfvars"
    hint_file.write_text(uncommented + "\n", encoding="utf-8")
    fmt = subprocess.run(
        ["terraform", "fmt", "-no-color", str(hint_file)],
        stdin=subprocess.DEVNULL,
        text=True,
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert fmt.returncode == 0, fmt.stderr


@pytest.mark.regression("C3-R2")
def test_scope_ref_extractor_keyword_only_and_bounded() -> None:
    """N1 & N2: extracts keyword-led link lists outside comments/code blocks and bounds digit length and count."""
    assert extract_scope_issue_refs("Refs #1, #2 and acme/mono#3", "acme/mono") == ({1, 2, 3}, False, False)
    assert extract_scope_issue_refs("Closes: #4, other/repo#5", "acme/mono") == ({4}, True, False)
    assert extract_scope_issue_refs("Refs #1 and other/repo#2", "external/cross-repo") == ({1}, True, False)
    for benign in (
        "Closes #1. Workaround for GoogleCloudPlatform/scion#812",
        "Closes #1. See docs/setup.md#3",
        "Closes #1. Covers AC #2 of the spec",
        "Closes #1\n```\nRefs #2\n```",
        "Closes #1 <!-- template: Refs #2 -->",
        "Closes #1 `Refs #2`",
        "Closes #1. Refs #" + "9" * 5000,
    ):
        assert extract_scope_issue_refs(benign, "acme/mono") == ({1}, False, False), benign
    many = "Refs " + ", ".join(f"#{i}" for i in range(1, MAX_BODY_SCOPE_REFS_PER_PR + 2))
    assert extract_scope_issue_refs(many, "acme/mono") == (set(), False, True)


@pytest.mark.regression("C3-R2")
def test_body_ref_resolver_bounds_malformed_alias_and_no_slug_sentinel() -> None:
    """N1, R2-G2, R2-G3: skips irrelevant PRs, caps batches, rejects malformed aliases, and avoids repo-slug sentinels."""
    calls: list[str] = []

    def _pr_node(num: int, body: str) -> dict[str, Any]:
        return {
            "number": num,
            "title": f"PR {num}",
            "body": body,
            "state": "OPEN",
            "url": f"https://example.invalid/pr/{num}",
            "updatedAt": "2026-12-30T00:00:00Z",
            "reviewDecision": "",
            "authorAssociation": "MEMBER",
            "author": {"login": "dev"},
            "closingIssuesReferences": {"pageInfo": {"hasNextPage": False}, "nodes": []},
            "commits": {"nodes": [{"commit": {"statusCheckRollup": {"state": "FAILURE"}}}]},
            "comments": {"nodes": []},
        }

    # R2-G2: malformed Issue alias without number -> unresolved=True; PullRequest -> None.
    def post_malformed(_url: str, payload: dict[str, Any], _headers: dict[str, str], _timeout: float) -> dict[str, Any]:
        q = payload["query"]
        if "pullRequests(" in q:
            return {"data": {"repository": {"nameWithOwner": "external/cross-repo", "pullRequests": {"pageInfo": {"hasNextPage": False}, "nodes": [
                _pr_node(10, "Refs #1, #2, #3, #4"),
                _pr_node(11, "Refs #1 and other/repo#9"),
                _pr_node(12, "Refs #999"),
            ]}}}}
        calls.append(q)
        return {"data": {"repository": {
            "nameWithOwner": "external/cross-repo",
            "i1": {"__typename": "Issue", "number": 1, "labels": {"pageInfo": {"hasNextPage": False}, "nodes": [{"name": "a"}]}},
            "i2": {"__typename": "Issue", "labels": {"pageInfo": {"hasNextPage": False}, "nodes": [{"name": "b"}]}},
            "i3": {"__typename": "PullRequest", "number": 3},
            "i4": {"number": 4},
        }}}

    ad = GitHubTrackerAdapter("external/cross-repo", token="tok", http_post=post_malformed, resolve_pr_issue_labels=True)
    prs = ad.list_open_prs(relevant_issue_numbers={1})
    by_num = {p.number: p for p in prs}
    assert len(calls) == 1 and "i999:" not in calls[0]
    pol = IntakePolicy(scope_label="a", trusted_env_scope_label="a", sibling_scope_labels=("a", "b"))
    dec = evaluate_tick(pol, WatcherState(dispatched_issues={"1": {}}), [_item(1, ("factory:ready", "a"))], [], [by_num[10]], repo_slug="external/cross-repo")
    assert dec.events == [] and dec.metrics["skipped_reasons"] == {"cross_scope_pr": 1}
    dec_cross = evaluate_tick(pol, WatcherState(dispatched_issues={"1": {}}), [_item(1, ("factory:ready", "a"))], [], [by_num[11]], repo_slug="external/cross-repo")
    assert dec_cross.events == [] and dec_cross.metrics["skipped_reasons"] == {"cross_scope_pr": 1}
    assert all(r.repo_slug == "" and r.unresolved for r in by_num[11].linked_issue_metadata)

    # N1: batch cap limits total GraphQL calls per tick.
    batch_calls = 0

    def post_cap(_url: str, _payload: dict[str, Any], _headers: dict[str, str], _timeout: float) -> dict[str, Any]:
        nonlocal batch_calls
        batch_calls += 1
        return {"data": {"repository": {"nameWithOwner": "acme/mono"}}}

    ad_cap = GitHubTrackerAdapter("acme/mono", token="tok", http_post=post_cap, resolve_pr_issue_labels=True)
    out = ad_cap._resolve_body_issue_refs(set(range(1, (MAX_BODY_REF_BATCHES_PER_TICK + 5) * 50 + 1)))
    assert batch_calls == MAX_BODY_REF_BATCHES_PER_TICK
    assert all(v is not None and v.unresolved for v in out.values())


@pytest.mark.regression("C3-R2")
def test_doctor_partial_describe_failure_does_not_false_fail_siblings() -> None:
    """N3: when 1 of 3 siblings fails describe, the 2 healthy siblings do not get a false sibling-group fail."""
    from scripts.lib.doctor import check_post_hub_delta_watchers

    u3 = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
    sibs = ["a", "b", "c"]
    def _mk_v1(repo: str, scope: str, pid: str, coord: str, obj: str, cfg: str) -> dict[str, Any]:
        env = [
            {"name": "DELTA_WATCHER_REPO", "value": repo},
            {"name": "DELTA_WATCHER_SCOPE_LABEL", "value": scope},
            {"name": "SCION_HUB_PROJECT_ID", "value": pid},
            {"name": "DELTA_WATCHER_COORDINATOR_AGENT", "value": coord},
            {"name": "DELTA_WATCHER_STATE_OBJECT", "value": obj},
            {"name": "DELTA_WATCHER_CONFIG_PATH", "value": cfg},
            {"name": "DELTA_WATCHER_SIBLING_SCOPE_LABELS", "value": json.dumps(sibs)},
        ]
        return {"apiVersion": "run.googleapis.com/v1", "spec": {"template": {"spec": {"template": {"spec": {"containers": [{"command": ["python3", "/app/watcher.py"], "args": ["--sibling-contract=1"], "env": env}]}}}}}}

    jobs = {
        "j-a": _mk_v1("acme/mono", "a", UUID_A, "ca", "dw/a.json", ".factory/a/factory.yaml"),
        "j-b": _mk_v1("acme/mono", "b", UUID_B, "cb", "dw/b.json", ".factory/b/factory.yaml"),
    }

    def run_fn(cmd: list[str]) -> tuple[int, str, str]:
        name = cmd[cmd.index("describe") + 1]
        if name == "j-c":
            return 1, "", "transient RPC error"
        return 0, json.dumps(jobs[name]), ""

    s02 = {"delta_watchers": {
        "a": {"job_name": "j-a", "tracker_repo": "acme/mono", "project_id": UUID_A, "coordinator_agent": "ca", "scope_label": "a", "sibling_scope_labels": sibs, "config_path": ".factory/a/factory.yaml", "state_object": "dw/a.json"},
        "b": {"job_name": "j-b", "tracker_repo": "acme/mono", "project_id": UUID_B, "coordinator_agent": "cb", "scope_label": "b", "sibling_scope_labels": sibs, "config_path": ".factory/b/factory.yaml", "state_object": "dw/b.json"},
        "c": {"job_name": "j-c", "tracker_repo": "acme/mono", "project_id": u3, "coordinator_agent": "cc", "scope_label": "c", "sibling_scope_labels": sibs, "config_path": ".factory/c/factory.yaml", "state_object": "dw/c.json"},
    }}
    checks = check_post_hub_delta_watchers(s02, {"hub_project_id": "h", "region": "us-central1"}, run_fn=run_fn)
    assert any(c["name"] == "post_hub_delta_watcher:c" and c["status"] == "warn" for c in checks)
    assert not any(c["status"] == "fail" for c in checks), checks


@pytest.mark.regression("C3-R3")
def test_extract_linked_issues_matches_stripped_scope_and_alias_pages_share_budget() -> None:
    """R3-G1, R3-G2, T2: delivery links ignore comments/code, alias label pages share budget and stop on timeout."""
    from github import extract_linked_issues

    for hidden in ("<!-- Refs #1 and Refs #2 -->", "```\nRefs #1 and Refs #2\n```", "`Refs #1`"):
        assert extract_linked_issues({"body": hidden, "closingIssuesReferences": {"nodes": []}}) == ()
    # Unclosed repeated HTML comments stay visible without quadratic scanning.
    assert extract_scope_issue_refs(("<!-- " * 4000) + "Refs #7", "acme/mono") == ({7}, False, False)

    # R3-G2: 12 aliases each requesting a second label page stop at MAX_BODY_REF_BATCHES_PER_TICK total calls.
    calls = 0

    def post_paged(_u: str, payload: dict[str, Any], _h: dict[str, str], _t: float) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        q = payload["query"]
        if "issueOrPullRequest" in q:
            repo: dict[str, Any] = {"nameWithOwner": "acme/mono"}
            for n in range(1, 13):
                repo[f"i{n}"] = {"__typename": "Issue", "number": n, "labels": {"pageInfo": {"hasNextPage": True, "endCursor": f"c{n}"}, "nodes": [{"name": "a"}]}}
            return {"data": {"repository": repo}}
        return {"data": {"repository": {"nameWithOwner": "acme/mono", "issue": {"labels": {"pageInfo": {"hasNextPage": False}, "nodes": [{"name": "ok"}]}}}}}

    ad = GitHubTrackerAdapter("acme/mono", token="tok", http_post=post_paged, resolve_pr_issue_labels=True)
    res = ad._resolve_body_issue_refs(set(range(1, 13)))
    assert calls == MAX_BODY_REF_BATCHES_PER_TICK
    assert sum(1 for v in res.values() if v is not None and not v.labels_truncated) == MAX_BODY_REF_BATCHES_PER_TICK - 1
    assert sum(1 for v in res.values() if v is not None and v.labels_truncated) == 12 - (MAX_BODY_REF_BATCHES_PER_TICK - 1)

    # R3-G2: TimeoutError on the first follow-up label page halts remaining alias pages immediately.
    to_calls = 0

    def post_timeout(_u: str, payload: dict[str, Any], _h: dict[str, str], _t: float) -> dict[str, Any]:
        nonlocal to_calls
        to_calls += 1
        if "issueOrPullRequest" in payload["query"]:
            return {"data": {"repository": {
                "nameWithOwner": "acme/mono",
                "i1": {"__typename": "Issue", "number": 1, "labels": {"pageInfo": {"hasNextPage": True, "endCursor": "c1"}, "nodes": []}},
                "i2": {"__typename": "Issue", "number": 2, "labels": {"pageInfo": {"hasNextPage": True, "endCursor": "c2"}, "nodes": []}},
                "i3": {"__typename": "Issue", "number": 3, "labels": {"pageInfo": {"hasNextPage": True, "endCursor": "c3"}, "nodes": []}},
            }}}
        raise TimeoutError("simulated timeout")

    ad_to = GitHubTrackerAdapter("acme/mono", token="tok", http_post=post_timeout, resolve_pr_issue_labels=True)
    res_to = ad_to._resolve_body_issue_refs({1, 2, 3})
    assert to_calls == 2
    assert all(v is not None and v.labels_truncated for v in res_to.values())
