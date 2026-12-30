"""Regression tests for PR C3 per-project External Delta Watcher for_each and monorepo scope isolation (#92)."""
from __future__ import annotations

import json
import pathlib
import sys
from typing import Any

import pytest
import yaml

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
DW_DIR = REPO_ROOT / "scripts" / "delta-watcher"
if str(DW_DIR) not in sys.path:
    sys.path.insert(0, str(DW_DIR))

from github import GitHubTrackerAdapter  # noqa: E402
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

    def _job_json(scope: str, sibs: str, args: list[str], obj: str) -> str:
        return json.dumps({
            "template": {"template": {"containers": [{
                "args": args,
                "env": [
                    {"name": "DELTA_WATCHER_REPO", "value": "acme/mono"},
                    {"name": "DELTA_WATCHER_SCOPE_LABEL", "value": scope},
                    {"name": "DELTA_WATCHER_SIBLING_SCOPE_LABELS", "value": sibs},
                    {"name": "SCION_HUB_PROJECT_ID", "value": UUID_A},
                    {"name": "DELTA_WATCHER_COORDINATOR_AGENT", "value": "coord"},
                    {"name": "DELTA_WATCHER_STATE_OBJECT", "value": obj},
                ],
            }]}}
        })

    s02 = {"delta_watchers": {"value": {"api": {"job_name": "fac-api-delta-watcher"}, "web": {"job_name": "fac-web-delta-watcher"}}}}
    lz = {"hub_project_id": {"value": "h"}, "region": {"value": "us-central1"}}

    def fake_ok(cmd: list[str]) -> tuple[int, str, str]:
        if "fac-api-delta-watcher" in cmd:
            return 0, _job_json("scope:api", '["scope:api","scope:web"]', ["--sibling-contract=1"], "delta-watcher/api/cursor.json"), ""
        return 0, _job_json("scope:web", '["scope:api","scope:web"]', ["--sibling-contract=1"], "delta-watcher/web/cursor.json"), ""

    ok_checks = check_post_hub_delta_watchers(s02, lz, run_fn=fake_ok)
    assert all(c["status"] == "pass" for c in ok_checks), ok_checks

    def fake_drift(cmd: list[str]) -> tuple[int, str, str]:
        if "fac-api-delta-watcher" in cmd:
            return 0, _job_json("scope:api", '["scope:api","scope:web"]', [], "delta-watcher/api/cursor.json"), ""
        return 0, _job_json("scope:web", '["scope:web","scope:z"]', ["--sibling-contract=1"], "delta-watcher/api/cursor.json"), ""

    bad_checks = check_post_hub_delta_watchers(s02, lz, run_fn=fake_drift)
    fails = [c["detail"] for c in bad_checks if c["status"] == "fail"]
    assert any("--sibling-contract=1" in m for m in fails)
    assert any("drifted" in m for m in fails)
    assert any("shares cursor object" in m for m in fails)
