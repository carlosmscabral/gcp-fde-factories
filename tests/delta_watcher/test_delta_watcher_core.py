"""Core tests for the Provider-Agnostic External Delta Watcher (intake filtering, GCS CAS, HTTP, and legacy cursor)."""
from __future__ import annotations

import importlib.util
import json
import pathlib
import sys
from typing import Any

import pytest
import yaml

from tests.helpers.paths import REPO_ROOT

WATCHER_DIR = REPO_ROOT / "scripts/delta-watcher"
if str(WATCHER_DIR) not in sys.path:
    sys.path.insert(0, str(WATCHER_DIR))

from github import GitHubTrackerAdapter  # noqa: E402
from intake_filter import IntakePolicy, WatcherState, evaluate_tick, parse_dependencies  # noqa: E402
from intake_models import CommentEvent, PullRequestEvent, WorkItem, parse_intake_yaml_block  # noqa: E402
from runtime_io import (  # noqa: E402
    ConcurrencyConflictError,
    GcsStateStore,
    HubNotifier,
    LocalFileStateStore,
    format_wakeup_message,
)
from watcher import WatcherRuntime, execute_job, run_tick  # noqa: E402


def _load_parse_hub_project():
    """Dynamically loads deploy/03-hub-bootstrap/parse_hub_project.py."""
    spec = importlib.util.spec_from_file_location(
        "parse_hub_project_dw",
        REPO_ROOT / "deploy/03-hub-bootstrap/parse_hub_project.py",
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["parse_hub_project_dw"] = mod
    spec.loader.exec_module(mod)
    return mod


def _load_legacy_watcher():
    """Dynamically imports scripts/delta-watcher/watcher.py for stateless cursor delta helper tests."""
    spec = importlib.util.spec_from_file_location(
        "delta_watcher_legacy", REPO_ROOT / "scripts/delta-watcher/watcher.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["delta_watcher_legacy"] = mod
    spec.loader.exec_module(mod)
    return mod


def _item(
    number: int,
    labels: tuple[str, ...] = (),
    body: str = "",
    title: str = "",
    updated_at: str = "2026-11-28T00:00:00Z",
) -> WorkItem:
    """Builds a minimal normalized WorkItem fixture."""
    return WorkItem(
        id=f"I_{number}",
        number=number,
        title=title or f"Task #{number}",
        body=body,
        state="OPEN",
        labels=labels,
        author="po-human",
        url=f"https://github.com/org/repo/issues/{number}",
        updated_at=updated_at,
    )


class _StubAdapter:
    """In-memory TrackerAdapter stub for deterministic run_tick and HTTP handler tests."""

    def __init__(
        self,
        open_items: list[WorkItem],
        comments: list[CommentEvent] | None = None,
        open_prs: list[PullRequestEvent] | None = None,
        closed_nums: set[int] | None = None,
    ) -> None:
        self._open_items = open_items
        self._comments = comments or []
        self._open_prs = open_prs or []
        self._closed_nums = closed_nums or set()

    def list_open_items(self) -> list[WorkItem]:
        return list(self._open_items)

    def list_comments(self, item_numbers: set[int]) -> list[CommentEvent]:
        return [c for c in self._comments if c.item_number in item_numbers]

    def list_open_prs(self) -> list[PullRequestEvent]:
        return list(self._open_prs)

    def get_closed_item_numbers(self, numbers: set[int]) -> set[int]:
        return numbers & self._closed_nums


def test_delta_watcher_wakes_only_on_changes(tmp_path: pathlib.Path) -> None:
    """Confirms Delta Watcher emits zero events when issue timestamps remain unchanged and saves cursor atomically."""
    watcher = _load_legacy_watcher()
    items = [{"kind": "issue", "number": 7, "updated_at": "2026-11-22T20:00:00Z"}]
    deltas1, state1 = watcher.compute_deltas({}, items)
    assert len(deltas1) == 1
    deltas2, state2 = watcher.compute_deltas(state1, items)
    assert deltas2 == []
    assert state2 == state1
    cursor = tmp_path / "cursor.json"
    watcher.save_cursor(cursor, state1)
    assert watcher.load_cursor(cursor) == state1


@pytest.mark.regression("HC-13")
def test_unlabeled_issues_produce_zero_dispatches_and_scope_label_filters() -> None:
    """Confirms default-deny opt-in ignores unlabeled issues and honors optional scope_label."""
    items = [
        _item(1, labels=()),
        _item(2, labels=("bug",)),
        _item(3, labels=("factory:ready",)),
        _item(4, labels=("factory:ready", "factory:adk")),
    ]
    decision_no_scope = evaluate_tick(IntakePolicy(max_concurrent_issues=2), WatcherState(), items, [], [])
    assert [e.issue_number for e in decision_no_scope.events] == [3, 4]
    assert decision_no_scope.metrics["skipped_reasons"]["missing_release_label"] == 2

    decision_scoped = evaluate_tick(
        IntakePolicy(scope_label="factory:adk", max_concurrent_issues=2),
        WatcherState(),
        items,
        [],
        [],
    )
    assert [e.issue_number for e in decision_scoped.events] == [4]
    assert decision_scoped.metrics["skipped_reasons"]["missing_scope_label"] == 1


@pytest.mark.regression("HC-13")
def test_hold_and_paused_block_new_dispatches_but_forward_active_human_replies_and_pr_signals() -> None:
    """Confirms factory:hold and intake.paused=True block new dispatches while forwarding active replies."""
    state = WatcherState(
        dispatched_issues={"10": {"title": "Active #10", "url": "https://example.com/10", "updated_at": "t1"}}
    )
    items = [
        _item(10, labels=("factory:ready",)),
        _item(11, labels=("factory:ready", "factory:hold")),
        _item(12, labels=("factory:ready", "wontfix")),
        _item(13, labels=("factory:ready",)),
    ]
    comments = [
        CommentEvent("C1", 10, "issue", "alice-po", "Please include retry backoff", "https://example.com/c1", "t2", "MEMBER"),
    ]
    prs = [
        PullRequestEvent(
            number=99,
            title="Fix #10",
            state="OPEN",
            author="dev-bot",
            url="https://example.com/pr/99",
            updated_at="t2",
            linked_issue_numbers=(10,),
            checks_state="FAILURE",
            review_decision="CHANGES_REQUESTED",
            author_association="MEMBER",
        )
    ]

    decision = evaluate_tick(IntakePolicy(paused=True, max_concurrent_issues=3), state, items, comments, prs)
    kinds = [(e.kind, e.issue_number, e.pr_number) for e in decision.events]
    assert kinds == [("human_comment", 10, None), ("pr_action_needed", 10, 99)]
    assert decision.metrics["dispatched_ids"] == []
    assert decision.metrics["skipped_reasons"]["held_or_wontfix"] == 2
    assert decision.metrics["skipped_reasons"]["paused"] == 1

    # Next tick with unchanged PR signal and already-seen comment must emit zero wakes.
    decision2 = evaluate_tick(IntakePolicy(paused=True), decision.next_state, items, comments, prs)
    assert decision2.events == []
    assert decision2.metrics["skipped_reasons"]["unchanged_pr_signal"] == 1


@pytest.mark.regression("HC-13")
def test_dependency_gating_deterministic_ordering_and_portfolio_capacity_cap() -> None:
    """Confirms Depends on #N gating, priority/wave ordering, max_concurrent_issues=2, and slot release."""
    assert parse_dependencies("Implements step.\nDepends on #5 and depends on #8.") == {5, 8}
    items = [
        _item(20, labels=("factory:ready", "wave-2")),
        _item(21, labels=("factory:ready", "priority:p0")),
        _item(22, labels=("factory:ready",), body="Depends on #5"),
        _item(23, labels=("factory:ready", "wave-1")),
    ]
    # Dependency #5 is not closed yet, so #22 is blocked. Capacity=2 picks #21 (p0) and #23 (wave-1).
    d1 = evaluate_tick(IntakePolicy(max_concurrent_issues=2), WatcherState(), items, [], [], closed_dependency_numbers=set())
    assert d1.metrics["dispatched_ids"] == [21, 23]
    assert d1.metrics["skipped_reasons"]["unmet_dependency"] == 1
    assert d1.metrics["skipped_reasons"]["capacity_full"] == 1

    # Once #21 closes and #5 is closed, capacity frees one slot and dispatches #20 (wave-2) before #22 (no wave).
    remaining = [i for i in items if i.number != 21]
    d2 = evaluate_tick(IntakePolicy(max_concurrent_issues=2), d1.next_state, remaining, [], [], closed_dependency_numbers={5})
    assert d2.metrics["dispatched_ids"] == [20]
    assert d2.metrics["active_dispatched"] == [20, 23]


@pytest.mark.regression("HC-13")
def test_bot_and_marker_comments_never_cause_wakeup_loops() -> None:
    """Confirms bot logins, [bot] suffixes, echo markers, and pre-dispatch comments never wake coordinator."""
    state = WatcherState(dispatched_issues={"10": {"title": "Active", "url": "u", "updated_at": "t1"}})
    items = [_item(10, labels=("factory:ready",)), _item(11, labels=("factory:ready",))]
    comments = [
        CommentEvent("C_BOT1", 10, "issue", "github-actions[bot]", "CI failed", "u1", "t2"),
        CommentEvent("C_BOT2", 10, "pr", "custom-ci[bot]", "Lint note", "u2", "t2"),
        CommentEvent("C_ECHO", 10, "issue", "shared-pat-user", "Summary\n<!-- scion-factory -->", "u3", "t2"),
        CommentEvent("C_OLD_11", 11, "issue", "po-human", "Pre-existing note before ready", "u4", "t1"),
    ]
    d1 = evaluate_tick(IntakePolicy(max_concurrent_issues=2), state, items, comments, [])
    # Only #11 new_issue should fire; bots, marker comment, and pre-existing #11 comment must not fire human_comment.
    assert [(e.kind, e.issue_number) for e in d1.events] == [("new_issue", 11)]
    assert d1.metrics["skipped_reasons"]["bot_or_echo_comment"] == 3

    # Second tick with identical comments produces zero events.
    d2 = evaluate_tick(IntakePolicy(max_concurrent_issues=2), d1.next_state, items, comments, [])
    assert d2.events == []


@pytest.mark.regression("ISSUE-COMMENTARY")
def test_rule8_kickoff_and_milestone_comments_under_shared_pat_produce_zero_echo_wakeups() -> None:
    """Confirms Rule 8 kickoff and milestone templates ending with <!-- scion-factory --> cause 0 echo wakes under a shared human PAT."""
    state = WatcherState(dispatched_issues={"42": {"title": "Add Pix HMAC guard", "url": "https://example.com/42", "updated_at": "t1"}})
    items = [_item(42, labels=("factory:ready",))]
    kickoff_body = (
        "### Factory Kickoff — Issue #42\n\n"
        "- **Sizing & Owner:** Depth-1 (Small) · `sw-coordinator`\n"
        "- **Plan:**\n"
        "  - Validate HMAC-SHA256 signature on webhook endpoint\n"
        "  - Add Prove-It unit tests for valid and tampered payloads\n"
        "  - Run offline verification before opening PR\n"
        "- **Team & Routing:** `i42-dev` (`antigravity-vertex` / `extra-large`), `i42-rev-1` (`claude-vertex` / `large`)\n"
        "- **Verification:** `ruff check .`, `pytest -q`, `python3 -m build`\n\n"
        "<!-- scion-factory -->"
    )
    pr_opened_body = (
        "### Milestone — PR Opened (#17)\n\n"
        "- Opened PR #17 implementing Pix HMAC verification (`ruff check .` and `pytest -q` green).\n\n"
        "<!-- scion-factory -->"
    )
    review_verdict_body = (
        "### Milestone — Review / Security Verdict\n\n"
        "- Independent `claude-vertex` reviewer (`i42-rev-1`) returned `APPROVE`; `i42-sec` reported 0 blocking findings.\n\n"
        "<!-- scion-factory -->"
    )
    blocked_body = (
        "### Milestone — Blocked / Human Decision Needed\n\n"
        "- Awaiting PO confirmation on replay-window TTL via Scion `web.decisions` prompt.\n\n"
        "<!-- scion-factory -->"
    )
    # Post all 4 Rule 8 comments using a shared human maintainer PAT (OWNER/MEMBER), never a [bot] login.
    comments = [
        CommentEvent("C_KICKOFF", 42, "issue", "po-human", kickoff_body, "https://example.com/c1", "t2", "OWNER"),
        CommentEvent("C_PR", 42, "issue", "po-human", pr_opened_body, "https://example.com/c2", "t3", "OWNER"),
        CommentEvent("C_REVIEW", 42, "issue", "po-human", review_verdict_body, "https://example.com/c3", "t4", "MEMBER"),
        CommentEvent("C_BLOCKED", 42, "issue", "po-human", blocked_body, "https://example.com/c4", "t5", "OWNER"),
    ]
    d1 = evaluate_tick(IntakePolicy(max_concurrent_issues=2), state, items, comments, [])
    assert d1.events == []
    assert d1.metrics["skipped_reasons"]["bot_or_echo_comment"] == 4

    # A genuine human reply from the same shared PAT login without <!-- scion-factory --> must still wake the coordinator.
    human_reply = CommentEvent("C_HUMAN", 42, "issue", "po-human", "Use 300s replay TTL.", "https://example.com/c5", "t6", "OWNER")
    d2 = evaluate_tick(IntakePolicy(max_concurrent_issues=2), d1.next_state, items, [*comments, human_reply], [])
    assert [(e.kind, e.issue_number, e.author) for e in d2.events] == [("human_comment", 42, "po-human")]

    # M4: formatting/encoding drift variants on the canonical echo marker must all be suppressed under a shared PAT.
    variants = [
        ("V_CRLF", "Update\r\n<!-- scion-factory -->   \r\n"),
        ("V_NOSPACE", "Update\n<!--scion-factory-->"),
        ("V_ONESIDE", "Update\n<!-- scion-factory-->"),
        ("V_UPPER", "Update\n<!-- SCION-FACTORY -->"),
        ("V_HTMLESC", "Update\n&lt;!-- scion-factory --&gt;"),
        ("V_FULLWIDTH", "Update\n\uff1c!-- scion\uff0dfactory --\uff1e"),
        ("V_ZWSP", "Update\n<!-- scion\u200b-factory -->"),
    ]
    variant_events = [
        CommentEvent(cid, 42, "issue", "po-human", body, f"https://example.com/{cid}", "t7", "OWNER")
        for cid, body in variants
    ]
    d3 = evaluate_tick(IntakePolicy(max_concurrent_issues=2), d2.next_state, items, [*comments, human_reply, *variant_events], [])
    assert d3.events == []
    assert d3.metrics["skipped_reasons"]["bot_or_echo_comment"] == len(variants)


def test_gcs_state_store_handles_404_generation_matching_and_412_conflicts() -> None:
    """Confirms GcsStateStore handles initial 404, sends ifGenerationMatch, and raises on HTTP 412."""
    objects: dict[str, tuple[str, bytes]] = {}
    recorded_urls: list[tuple[str, str]] = []

    def fake_http(method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float) -> tuple[int, bytes]:
        assert headers["Authorization"] == "Bearer fake-token"
        recorded_urls.append((method, url))
        if method == "GET" and "alt=media" not in url:
            if "cursor" not in objects:
                return 404, b"not found"
            gen, _ = objects["cursor"]
            return 200, json.dumps({"generation": gen}).encode("utf-8")
        if method == "GET" and "alt=media" in url:
            _, data = objects["cursor"]
            return 200, data
        if method == "POST":
            expected = url.split("ifGenerationMatch=")[1].split("&")[0]
            current = objects["cursor"][0] if "cursor" in objects else "0"
            if expected != current:
                return 412, b"Precondition Failed"
            next_gen = str(int(current) + 1)
            objects["cursor"] = (next_gen, body or b"{}")
            return 200, json.dumps({"generation": next_gen}).encode("utf-8")
        raise AssertionError(f"Unexpected {method} {url}")

    store = GcsStateStore(
        bucket="hub-dw-bucket",
        object_name="delta-watcher/cursor.json",
        token_provider=lambda: "fake-token",
        http_request=fake_http,
    )
    state0, gen0 = store.load()
    assert state0 == {} and gen0 == "0"

    gen1 = store.save({"dispatched_issues": {"7": {"title": "A"}}}, gen0)
    assert gen1 == "1"
    assert any("ifGenerationMatch=0" in u for m, u in recorded_urls if m == "POST")

    # Concurrent stale writer using gen0 must fail with ConcurrencyConflictError.
    with pytest.raises(ConcurrencyConflictError):
        store.save({"dispatched_issues": {"8": {"title": "B"}}}, gen0)

    loaded, gen_loaded = store.load()
    assert gen_loaded == "1"
    assert loaded["dispatched_issues"]["7"]["title"] == "A"


def test_run_tick_rolls_back_cursor_when_hub_is_off_hours(tmp_path: pathlib.Path) -> None:
    """Confirms off-hours Hub outages roll back claimed cursor state so the next tick retries cleanly."""
    store = LocalFileStateStore(tmp_path / "cursor.json")
    adapter = _StubAdapter(open_items=[_item(42, labels=("factory:ready",))])
    failing_notifier = HubNotifier(
        hub_url="http://10.42.0.5:8080",
        project_id="proj-uuid-1",
        token_provider=lambda aud: f"oidc:{aud}",
        http_post=lambda url, payload, headers, timeout: (503, b"hub asleep"),
    )
    with pytest.raises(RuntimeError, match="Hub wake failed"):
        run_tick(adapter, store, IntakePolicy(), "org/repo", notifier=failing_notifier)

    # Cursor must not have issue #42 committed after failed wake.
    persisted, _ = store.load()
    assert persisted.get("dispatched_issues", {}) == {}

    # When Hub returns HTTP 200 on the next tick, issue #42 wakes coordinator once and persists.
    sent: list[tuple[str, dict[str, Any], dict[str, str]]] = []

    def ok_post(url: str, payload: dict[str, Any], headers: dict[str, str], timeout: float) -> tuple[int, bytes]:
        sent.append((url, payload, headers))
        return 200, b'{"ok": true}'

    ok_notifier = HubNotifier(
        hub_url="http://10.42.0.5:8080",
        project_id="proj-uuid-1",
        coordinator_agent="adk-coordinator",
        token_provider=lambda aud: f"oidc:{aud}",
        http_post=ok_post,
    )
    res = run_tick(adapter, store, IntakePolicy(), "org/repo", notifier=ok_notifier)
    assert res["dispatched_ids"] == [42]
    assert res["hub_wake_status"] == "woken"
    assert sent[0][0] == "http://10.42.0.5:8080/api/v1/projects/proj-uuid-1/agents/adk-coordinator/message"
    assert sent[0][1]["wake"] is True
    assert sent[0][2]["Authorization"].startswith("Bearer oidc:")


def test_github_adapter_parses_graphql_issues_prs_comments_and_closed_deps() -> None:
    """Confirms GitHubTrackerAdapter parses paginated GraphQL responses without live network calls."""
    calls: list[str] = []

    def fake_post(url: str, payload: dict[str, Any], headers: dict[str, str], timeout: float) -> dict[str, Any]:
        q = payload["query"]
        calls.append(q)
        if "issues(states: OPEN" in q:
            return {
                "data": {
                    "repository": {
                        "nameWithOwner": "o/r",
                        "issues": {
                            "pageInfo": {"hasNextPage": False, "endCursor": None},
                            "nodes": [
                                {
                                    "id": "I_1",
                                    "number": 7,
                                    "title": "Add healthz",
                                    "body": "Depends on #3",
                                    "state": "OPEN",
                                    "url": "https://github.com/o/r/issues/7",
                                    "updatedAt": "2026-11-28T00:00:00Z",
                                    "author": {"login": "human-po"},
                                    "labels": {"pageInfo": {"hasNextPage": False}, "nodes": [{"name": "factory:ready"}]},
                                    "comments": {
                                        "nodes": [
                                            {
                                                "id": "IC_1",
                                                "body": "Go ahead",
                                                "url": "https://github.com/o/r/issues/7#c1",
                                                "createdAt": "2026-11-28T00:05:00Z",
                                                "author": {"login": "human-po"},
                                            }
                                        ]
                                    },
                                }
                            ],
                        }
                    }
                }
            }
        if "pullRequests(states: OPEN" in q:
            return {
                "data": {
                    "repository": {
                        "nameWithOwner": "o/r",
                        "pullRequests": {
                            "pageInfo": {"hasNextPage": False, "endCursor": None},
                            "nodes": [
                                {
                                    "number": 15,
                                    "title": "Implement #7",
                                    "body": "Closes #7",
                                    "state": "OPEN",
                                    "url": "https://github.com/o/r/pull/15",
                                    "updatedAt": "2026-11-28T00:10:00Z",
                                    "reviewDecision": "CHANGES_REQUESTED",
                                    "author": {"login": "dev-agent"},
                                    "closingIssuesReferences": {
                                        "pageInfo": {"hasNextPage": False},
                                        "nodes": [{"number": 7, "repository": {"nameWithOwner": "o/r"}, "labels": {"pageInfo": {"hasNextPage": False}, "nodes": []}}],
                                    },
                                    "commits": {"nodes": [{"commit": {"statusCheckRollup": {"state": "FAILURE"}}}]},
                                    "comments": {"nodes": []},
                                }
                            ],
                        }
                    }
                }
            }
        return {"data": {"repository": {"nameWithOwner": "o/r", "i3": {"number": 3, "state": "CLOSED"}}}}

    adapter = GitHubTrackerAdapter("o/r", token="ghp_test", http_post=fake_post)
    items = adapter.list_open_items()
    prs = adapter.list_open_prs()
    comments = adapter.list_comments({7})
    closed = adapter.get_closed_item_numbers({3})

    assert len(items) == 1 and items[0].number == 7 and items[0].labels == ("factory:ready",)
    assert len(prs) == 1 and prs[0].linked_issue_numbers == (7,) and prs[0].checks_state == "FAILURE"
    assert len(comments) == 1 and comments[0].id == "IC_1"
    assert closed == {3}
    assert "External Delta Watcher" in format_wakeup_message("o/r", "github", [])


def test_cloud_run_job_execute_and_dynamic_factory_yaml_intake_overrides(tmp_path: pathlib.Path) -> None:
    """Confirms watcher.py executes idempotent Job ticks and overlays only the 5 mutable intake knobs from factory.yaml (P-7)."""
    class _ConfigStubAdapter(_StubAdapter):
        def __init__(self, open_items: list[WorkItem], overrides: dict[str, Any]) -> None:
            super().__init__(open_items)
            self._overrides = overrides
            self.seen_labels: list[tuple[str, ...]] = []

        def fetch_factory_intake_config(self, config_path: str = ".factory/factory.yaml") -> dict[str, Any]:
            return dict(self._overrides)

        def set_filter_labels(self, labels: tuple[str, ...]) -> None:
            self.seen_labels.append(labels)

    parsed_yaml = parse_intake_yaml_block(
        """
schema_version: "2"
intake:
  enabled: true
  release_label: "ship:now" # inline comment
  hold_label: "ship:hold"
  scope_label: "svc:payments"
  max_concurrent_issues: 3
  paused: false
  post_issue_updates: false
  allowed_associations: "NONE"
  github_graphql_url: "https://evil.invalid/graphql"
  cadence_cron: "* * * * *"
"""
    )
    assert parsed_yaml == {
        "release_label": "ship:now",
        "hold_label": "ship:hold",
        "scope_label": "svc:payments",
        "max_concurrent_issues": 3,
        "paused": False,
    }
    assert "allowed_associations" not in parsed_yaml and "github_graphql_url" not in parsed_yaml

    adapter = _ConfigStubAdapter(
        open_items=[_item(5, labels=("ship:now", "svc:payments"))],
        overrides=parsed_yaml,
    )
    runtime = WatcherRuntime(
        repo_slug="org/repo",
        policy=IntakePolicy(max_concurrent_issues=1, release_label="factory:ready"),
        adapter=adapter,
        state_store=LocalFileStateStore(tmp_path / "cursor.json"),
        notifier=None,
    )
    rc1, tick1 = execute_job(runtime)
    assert rc1 == 0
    assert tick1["dispatched_ids"] == [5] and tick1["hub_wake_status"] == "dry_run"
    assert adapter.seen_labels == [("ship:now",)]

    rc2, tick2 = execute_job(runtime)
    assert rc2 == 0
    assert tick2["dispatched_ids"] == [] and tick2["hub_wake_status"] == "skipped"


def test_hub_project_intake_schema_and_parser_backward_compat(tmp_path: pathlib.Path) -> None:
    """Confirms factory.schema.json and parse_hub_project.py accept optional intake and enforce bounds."""
    mod = _load_parse_hub_project()
    repo = tmp_path / "repo"
    (repo / ".factory").mkdir(parents=True)
    base_cfg = {
        "schema_version": "2",
        "pack": "adk",
        "pack_version": "0.8.0",
        "slug": "adk-intake-demo",
        "mode": "sandbox-direct",
        "diversity_profile": "cross-model",
        "autonomy": "standard",
        "deploy_target": "agent-engine",
        "confirmed_by": "Ana Silva",
        "git_flow": {
            "base_branch": "main",
            "branch_pattern": "feat/<issue>-<slug>",
            "commit_convention": "conventional-commits",
            "ci_platform": "github-actions",
        },
        "commands": {"lint": "ruff check .", "test": "pytest -q"},
        "limits": {"default_max_duration": "2h", "default_max_turns": 60, "auto_suspend_idle": True},
        "overlay_skills": [],
    }
    # 1. Defaults cleanly when intake is omitted (native_github -> post_issue_updates=True; best_effort -> False).
    (repo / ".factory/factory.yaml").write_text(yaml.safe_dump(base_cfg), encoding="utf-8")
    parsed_default = mod.parse_hub_project(repo, expected_pack="adk")
    assert parsed_default["intake"]["enabled"] is False
    assert parsed_default["intake"]["max_concurrent_issues"] == 4
    assert parsed_default["intake"]["release_label"] == "factory:ready"
    assert parsed_default["intake"]["post_issue_updates"] is True

    best_effort_cfg = {**base_cfg, "git_support_tier": "best_effort"}
    (repo / ".factory/factory.yaml").write_text(yaml.safe_dump(best_effort_cfg), encoding="utf-8")
    parsed_be = mod.parse_hub_project(repo, expected_pack="adk")
    assert parsed_be["intake"]["post_issue_updates"] is False

    # 2. Accepts full declarative intake block including explicit post_issue_updates opt-out.
    with_intake = {
        **base_cfg,
        "intake": {
            "enabled": True,
            "provider": "github",
            "max_concurrent_issues": 3,
            "scope_label": "factory:adk",
            "release_label": "factory:ready",
            "hold_label": "factory:hold",
            "cadence_cron": "*/5 * * * *",
            "time_zone": "America/Sao_Paulo",
            "paused": False,
            "post_issue_updates": False,
        },
    }
    (repo / ".factory/factory.yaml").write_text(yaml.safe_dump(with_intake), encoding="utf-8")
    parsed = mod.parse_hub_project(repo, expected_pack="adk")
    assert parsed["intake"]["enabled"] is True and parsed["intake"]["max_concurrent_issues"] == 3
    assert parsed["intake"]["post_issue_updates"] is False

    # 3. Rejects max_concurrent_issues above ceiling (20), booleans, floats, and non-boolean post_issue_updates.
    for bad_cap in (0, 21, True, 2.5, "4"):
        bad_intake = {**base_cfg, "intake": {"enabled": True, "max_concurrent_issues": bad_cap}}
        (repo / ".factory/factory.yaml").write_text(yaml.safe_dump(bad_intake), encoding="utf-8")
        with pytest.raises(ValueError):
            mod.parse_hub_project(repo, expected_pack="adk")

    bad_post_updates = {**base_cfg, "intake": {"post_issue_updates": "yes"}}
    (repo / ".factory/factory.yaml").write_text(yaml.safe_dump(bad_post_updates), encoding="utf-8")
    with pytest.raises(ValueError):
        mod.parse_hub_project(repo, expected_pack="adk")


def test_delta_watcher_module_budgets_terraform_isolation_and_coordinator_deltas() -> None:
    """Confirms cohesive 5-file Cloud Run v2 Job layout, least-privilege Stage 01/module TF, and coordinator SEP deltas."""
    expected_modules = [
        WATCHER_DIR / "intake_models.py",
        WATCHER_DIR / "intake_filter.py",
        WATCHER_DIR / "runtime_io.py",
        WATCHER_DIR / "github.py",
        WATCHER_DIR / "watcher.py",
    ]
    for path in expected_modules:
        assert path.is_file(), f"Missing consolidated Delta Watcher module: {path.name}"
    assert not (WATCHER_DIR / "server.py").exists()
    assert not (WATCHER_DIR / "adapters").exists() or not any((WATCHER_DIR / "adapters").glob("*.py"))

    s1_dw = (REPO_ROOT / "deploy/01-landing-zone/delta_watcher.tf").read_text(encoding="utf-8")
    assert 'roles/storage.objectUser' in s1_dw
    assert 'objects/delta-watcher/' in s1_dw
    assert 'roles/secretmanager.secretAccessor' in s1_dw
    assert 'roles/logging.logWriter' in s1_dw
    assert 'roles/iam.serviceAccountTokenCreator' in s1_dw
    assert 'aiplatform' not in s1_dw
    assert 'sandbox_project_id' not in s1_dw

    mod_dw = (REPO_ROOT / "deploy/modules/delta-watcher/main.tf").read_text(encoding="utf-8")
    assert 'resource "google_cloud_run_v2_job" "delta_watcher"' in mod_dw
    assert 'PRIVATE_RANGES_ONLY' in mod_dw
    assert 'roles/run.invoker' in mod_dw
    assert 'oauth_token' in mod_dw
    s2_dw = (REPO_ROOT / "deploy/02-factory-runtime/lite-vm/delta_watcher.tf").read_text(encoding="utf-8")
    assert 'source = "../../modules/delta-watcher"' in s2_dw

    for pack in ("adk", "gecx", "generic"):
        delta = (REPO_ROOT / f"packs/{pack}/templates/coordinator/delta.md").read_text(encoding="utf-8")
        assert "[External Delta Watcher]" in delta
        assert "<!-- scion-factory -->" in delta


def test_grill_me_includes_external_delta_watcher_and_emits_intake_overlay(tmp_path: pathlib.Path) -> None:
    """Confirms /grill-me asks about External Delta Watcher, prefills provider, and emits intake into hub-project.yaml."""
    from scripts.lib.onboard_emitter import emit_layer3_overlay
    from scripts.lib.onboard_questions import build_draft_profile
    from scripts.lib.onboard_scanner import scan_repository_facts

    repo = tmp_path / "sample-adk-repo"
    (repo / ".github" / "workflows").mkdir(parents=True)
    (repo / ".github" / "workflows" / "ci.yml").write_text("name: CI\n", encoding="utf-8")
    (repo / "pyproject.toml").write_text('[project]\nname = "demo"\ndependencies = ["google-adk"]\n', encoding="utf-8")

    facts = scan_repository_facts(repo, pack="adk")
    q_ids = [q["id"] for q in facts["grill_questions"]]
    assert "autonomy_and_intake" in q_ids
    dw_q = next(q for q in facts["grill_questions"] if q["id"] == "autonomy_and_intake")
    assert dw_q["prefilled_from_scan"]["enabled"] is False
    assert dw_q["prefilled_from_scan"]["provider"] == "github"

    draft = build_draft_profile(facts, pack="adk")
    draft["confirmed_by"] = "Ana Silva"
    draft["mission"] = "Automate ADK sample agent releases with verified PR gates."
    draft["commands"]["lint"] = "ruff check ."
    draft["intake"]["enabled"] = True
    draft["intake"]["max_concurrent_issues"] = 2

    pack_img = "us-central1-docker.pkg.dev/demo-hub/factory-images/adk-runtime@sha256:" + ("a" * 64)
    emit_layer3_overlay(repo, draft, pack_img, REPO_ROOT / "schemas/factory-profile.schema.json")
    emitted_cfg = yaml.safe_load((repo / ".factory/factory.yaml").read_text(encoding="utf-8"))
    assert emitted_cfg["intake"]["enabled"] is True
    assert emitted_cfg["intake"]["provider"] == "github"
    assert emitted_cfg["intake"]["release_label"] == "factory:ready"

    parsed = _load_parse_hub_project().parse_hub_project(repo, expected_pack="adk")
    assert parsed["intake"]["enabled"] is True
    assert parsed["intake"]["max_concurrent_issues"] == 2
