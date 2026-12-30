"""Domain and adversarial regression tests for work-item anchoring and per-PR cost estimation (ADR-023, W1-2b)."""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys

import pytest
import yaml

from scripts.lib.kaizen_collector import build_kaizen_snapshot, write_validated_snapshot
from scripts.lib.kaizen_usage import (
    collect_agent_model_usage,
    collect_agents_with_deleted,
    collect_github_prs_for_attribution,
)
from scripts.lib.pr_cost_estimate import (
    PR_COST_COMMENT_MARKER,
    PRICING_BASIS,
    build_unit_economics,
    estimate_row_cost_usd,
    load_pricing_card,
    lookup_model_rates,
    normalize_model_name,
    post_pr_cost_comments,
    render_pr_unit_economics_markdown,
    select_work_item,
    validate_unit_economics_payload,
)
from tests.helpers.paths import REPO_ROOT

SNAPSHOT_SCHEMA = REPO_ROOT / "schemas/kaizen-snapshot.schema.json"
PRICING_FILE = REPO_ROOT / "core-gcp-fde/data/model-pricing.yaml"


@pytest.mark.regression("ISSUE-22")
def test_work_item_anchoring_and_label_policy_present_across_all_packs() -> None:
    """Confirms Rule 7 (incl. anti-double-dispatch & rework), all 6 pack deltas, and Delta Watcher hints."""
    guardrails = (REPO_ROOT / "core-gcp-fde/skills/gcp-fde-guardrails/SKILL.md").read_text(encoding="utf-8")
    assert "## Rule 7" in guardrails
    assert "--label work_item=" in guardrails
    assert "--label work_phase=" in guardrails
    assert "Closes #" in guardrails
    assert "Pure Q&A" in guardrails
    assert "Never apply `factory:ready` to Coordinator self-created" in guardrails
    assert "work_phase=rework" in guardrails

    for pack in ("generic", "adk", "gecx"):
        coord = (REPO_ROOT / f"packs/{pack}/templates/coordinator/delta.md").read_text(encoding="utf-8")
        em = (REPO_ROOT / f"packs/{pack}/templates/eng-manager/delta.md").read_text(encoding="utf-8")
        assert "--label work_item=" in coord and "--label work_phase=" in coord
        assert "Closes #" in coord and ("Pure Q&A" in coord or "pure Q&A" in coord)
        assert "never applying `factory:ready`" in coord
        assert "--label work_item=" in em and "--label work_phase=" in em

    sys.path.insert(0, str(REPO_ROOT / "scripts/delta-watcher"))
    from intake_models import WakeupEvent  # type: ignore[import-not-found]
    from runtime_io import format_wakeup_message  # type: ignore[import-not-found]

    msg = format_wakeup_message(
        "org/repo",
        "github",
        [WakeupEvent(kind="new_issue", issue_number=42, pr_number=None, title="Add retry", url="https://example.invalid/42", summary="s")],
    )
    assert "work_item=issue-42" in msg


@pytest.mark.regression("ISSUE-22")
def test_pricing_clean_room_sku_isolation_subset_math_and_partial_detection(tmp_path: pathlib.Path) -> None:
    """Locks public pricing card metadata, SKU isolation, effort suffixes, subset math, and partial flags."""
    raw_yaml = yaml.safe_load(PRICING_FILE.read_text(encoding="utf-8"))
    for key, spec in raw_yaml["models"].items():
        assert str(spec.get("source") or "").startswith("https://cloud.google.com/")
        assert spec.get("as_of")
        if key.startswith("gemini-"):
            assert "cache_write" not in spec and "cache_write_1h" not in spec

    card = load_pricing_card()
    assert card["pricing_basis"] == PRICING_BASIS
    assert normalize_model_name("publishers/google/models/gemini-4-neon-high@001") == "gemini-4-neon-high"

    hydro_cost, hydro_priced, hydro_partial, _ = estimate_row_cost_usd(
        "gemini-4-hydrogen-low", {"input": 1_000_000, "output": 1_000_000}, card
    )
    assert hydro_priced is True and hydro_partial is False and hydro_cost == pytest.approx(9.00, abs=1e-6)
    img_cost, img_priced, _, _ = estimate_row_cost_usd(
        "publishers/google/models/gemini-4-hydrogen-image-preview", {"input": 100_000, "output": 50_000}, card
    )
    assert img_priced is False and img_cost is None
    lite_cost, lite_priced, _, _ = estimate_row_cost_usd(
        "gemini-4-hydrogen-lite", {"input": 100_000, "output": 50_000}, card
    )
    assert lite_priced is False and lite_cost is None

    ver_cost, ver_priced, ver_partial, _ = estimate_row_cost_usd(
        "gemini-4-neon-high-20261201", {"input": 1_000_000.0, "output": 100_000.0}, card
    )
    assert ver_priced is True and ver_partial is False and ver_cost == pytest.approx(4.50, abs=1e-6)
    prev_cost, prev_priced, prev_partial, _ = estimate_row_cost_usd(
        "gemini-4-neon-preview-12-01", {"input": 1_000_000.0, "output": 100_000.0}, card
    )
    assert prev_priced is True and prev_partial is False and prev_cost == pytest.approx(4.50, abs=1e-6)

    cost, priced, partial, note = estimate_row_cost_usd(
        "publishers/anthropic/models/claude-sonnet-5-5@20261101",
        {"input": 1_000_000, "output": 500_000, "reasoning": 200_000, "cache_read": 1_000_000, "cache_write": 1_000_000, "cache_write_1h": 400_000},
        card,
    )
    assert priced is True and partial is False and note is None and cost == pytest.approx(10.20, abs=1e-6)

    p_cost, p_priced, p_partial, _ = estimate_row_cost_usd("gemini-4-neon-high", {"input": 1000, "output": None}, card)
    assert p_priced is True and p_partial is True and p_cost == pytest.approx(0.003, abs=1e-6)

    _, _, anom_partial, anom_note = estimate_row_cost_usd(
        "claude-sonnet-5-5", {"input": 100, "output": 100, "cache_write": 100, "cache_write_1h": 1_000_000}, card
    )
    assert anom_partial is True and anom_note is not None and "cache_write_1h > cache_write" in anom_note

    custom_path = tmp_path / "custom.yaml"
    custom_path.write_text(
        yaml.safe_dump({
            "effective_date": "2026-12-04",
            "aliases": {"custom-preview-high": "custom-base"},
            "models": {"custom-base": {"input": 2.0, "output": 12.0}},
        }),
        encoding="utf-8",
    )
    c_cost, c_priced, c_partial, _ = estimate_row_cost_usd(
        "custom-preview-high", {"input": 500_000, "output": 250_000}, load_pricing_card(custom_path)
    )
    assert c_priced is True and c_partial is False and c_cost == pytest.approx(4.0, abs=1e-6)


@pytest.mark.regression("ISSUE-36")
def test_compat_yaml_models_have_full_rate_card_parity() -> None:
    """Verifies every active model in root compat.yaml resolves in model-pricing.yaml (INV-25)."""
    card = load_pricing_card()
    compat_path = REPO_ROOT / "compat.yaml"
    data = yaml.safe_load(compat_path.read_text(encoding="utf-8"))
    models_block = data.get("models") or {}
    missing: list[str] = []
    for key, value in models_block.items():
        if isinstance(value, str):
            if lookup_model_rates(value, card) is None:
                missing.append(f"compat.yaml:models.{key}={value}")
        elif key == "tier_aliases" and isinstance(value, dict):
            for harness, tiers in value.items():
                if not isinstance(tiers, dict):
                    continue
                for tier_name, model_id in tiers.items():
                    if lookup_model_rates(str(model_id), card) is None:
                        missing.append(f"compat.yaml:models.tier_aliases.{harness}.{tier_name}={model_id}")
    assert missing == [], f"Active compat.yaml models missing from model-pricing.yaml: {missing}"


@pytest.mark.regression("ISSUE-22")
def test_unit_economics_deterministic_join_pr_crosslink_and_zero_regex_overhead() -> None:
    """Confirms strict agent_id label join, phase buckets, PR cross-linking, rework ratio, and unlabeled overhead."""
    usage_payload = {
        "measurement_status": "measured",
        "truncated": False,
        "stale_agents": 0,
        "window": {"since": "2026-11-26T00:00:00Z", "until": "2026-12-03T23:59:59Z"},
        "groups": [
            {"agent_id": "uuid-dev-1", "model": "gemini-4-neon-high", "calls": 10, "error_calls": 1, "null_token_events": 0, "tokens": {"input": 200_000, "output": 50_000, "cache_read": 0, "cache_write": 0, "summable_tokens": 250_000}},
            {"agent_id": "uuid-rev-1", "model": "claude-sonnet-5-5", "calls": 4, "error_calls": 0, "null_token_events": 0, "tokens": {"input": 100_000, "output": 20_000, "cache_read": 0, "cache_write": 0, "summable_tokens": 120_000}},
            {"agent_id": "uuid-rework-1", "model": "gemini-4-neon-high", "calls": 5, "error_calls": 0, "null_token_events": 0, "tokens": {"input": 80_000, "output": 20_000, "cache_read": 0, "cache_write": 0, "summable_tokens": 100_000}},
            {"agent_id": "uuid-eval-1", "model": "gemini-4-hydrogen-medium", "calls": 3, "error_calls": 0, "null_token_events": 0, "tokens": {"input": 25_000, "output": 5_000, "cache_read": 0, "cache_write": 0, "summable_tokens": 30_000}},
            {"agent_id": "uuid-coord-1", "model": "gemini-4-neon-high", "calls": 6, "error_calls": 0, "null_token_events": 0, "tokens": {"input": 40_000, "output": 10_000, "cache_read": 0, "cache_write": 0, "summable_tokens": 50_000}},
        ],
    }
    agents = [
        {"id": "uuid-dev-1", "slug": "sw-i42-dev", "created": "2026-12-01T10:00:00Z", "labels": {"work_item": "Issue-42", "work_phase": "build"}},
        {"id": "uuid-rev-1", "slug": "sw-i42-rev-1", "created": "2026-12-01T11:00:00Z", "labels": {"work_item": "issue-42", "work_phase": "review", "pr_number": "17"}},
        {"id": "uuid-rework-1", "slug": "sw-i42-rework-1", "created": "2026-12-01T12:00:00Z", "labels": {"work_item": "issue-42", "work_phase": "rework"}},
        {"id": "uuid-eval-1", "slug": "sw-i42-eval", "created": "2026-12-01T13:00:00Z", "labels": {"work_item": "issue-42", "work_phase": "eval"}},
        {"id": "uuid-coord-1", "slug": "sw-i42-unlabeled-coord", "created": "2026-12-01T09:00:00Z", "labels": {}},
    ]
    prs = [
        {"number": 17, "title": "feat: retry", "body": "Closes #42", "headRefName": "feat/issue-42-retry", "closingIssuesReferences": {"nodes": [{"number": 42}]}, "reviews": [{"state": "CHANGES_REQUESTED"}, {"state": "APPROVED"}]},
        {"number": 99, "title": "chore: arch", "body": "", "headRefName": "release/i386", "closingIssuesReferences": {"nodes": []}, "reviews": []},
    ]

    ue = build_unit_economics(usage_payload, agents, prs, since="7d")
    assert ue is not None
    assert ue["measurement_status"] == "measured" and ue["totals"]["tokens_complete"] is True
    assert ue["totals"]["attributed_work_items"] == 1 and ue["totals"]["attributed_agents"] == 4
    assert ue["unattributed_overhead"]["summable_tokens"] == 50_000

    item = select_work_item(ue, pr_number=17)
    assert item is not None and item["work_item"] == "issue-42" and item["tokens_complete"] is True
    assert item["build_tokens"] == 250_000 and item["review_tokens"] == 120_000 and item["rework_tokens"] == 100_000
    assert item["total_tokens"] == 500_000 and item["review_rounds"] == 2 and item["rework_ratio"] == pytest.approx(0.2, abs=1e-4)


@pytest.mark.regression("ISSUE-22")
def test_adversarial_h1_h2_h3_h6_h7_m1_m3_m8_guards(tmp_path: pathlib.Path) -> None:
    """Locks adversarial review guards for partial rows, hostile labels, markdown sanitization, and PR lookup."""
    ue_partial = build_unit_economics(
        {
            "measurement_status": "measured",
            "window": {"since": "2026-12-01T00:00:00Z"},
            "groups": [
                {"agent_id": "a-build", "model": "gemini-4-neon-high", "calls": 50, "error_calls": 0, "null_token_events": 50, "tokens": {"input": None, "output": None, "summable_tokens": None}},
                {"agent_id": "a-rework", "model": "gemini-4-neon-high", "calls": 1, "error_calls": 0, "null_token_events": 0, "tokens": {"input": 100, "output": None, "summable_tokens": 100}},
                {"agent_id": "a-evil", "model": "gemini-4-neon-high", "calls": 2, "error_calls": 0, "null_token_events": 0, "tokens": {"input": 50, "output": 50, "summable_tokens": 100}},
            ],
        },
        [
            {"id": "a-build", "slug": "i5-dev", "created": "2026-11-20T00:00:00Z", "labels": {"work_item": "issue-5", "work_phase": "build"}},
            {"id": "a-rework", "slug": "i5-rework-1", "created": "2026-12-02T00:00:00Z", "labels": {"work_item": "issue-5", "work_phase": "rework"}},
            {"id": "a-evil", "slug": "evil-ag", "created": "2026-12-02T00:00:00Z", "labels": {"work_item": "x` @admins <img src=x>", "work_phase": "build", "pr_number": "²"}},
        ],
    )
    assert ue_partial is not None
    assert ue_partial["measurement_status"] == "partial"
    assert ue_partial["totals"]["tokens_complete"] is False
    row5 = select_work_item(ue_partial, work_item="issue-5")
    assert row5 is not None and row5["measurement_status"] == "partial" and row5["tokens_complete"] is False
    assert row5["pricing_completeness"] == "partial"
    assert row5["rework_ratio"] is None
    assert ue_partial["unattributed_overhead"]["model_calls"] == 2
    assert any("non-canonical work_item" in n for n in ue_partial["source_notes"])
    assert any("window-clipped" in n for n in ue_partial["source_notes"])

    md_evil = render_pr_unit_economics_markdown({"work_item": "x` @admins <img src=x> | evil", "measurement_status": "BAD", "model_calls": 1})
    assert "<!-- scion-factory -->" in md_evil
    assert "@admins" not in md_evil and "<img" not in md_evil and "`BAD`" not in md_evil

    ue_err = build_unit_economics(
        {"measurement_status": "measured", "truncated": False, "groups": [{"agent_id": "missing-1", "model": "gemini-4-neon-high", "calls": 3, "tokens": {"input": 10, "output": 10}}]},
        [],
        agents_status="error",
        usage_limit=1,
    )
    assert ue_err is not None and ue_err["measurement_status"] == "partial" and ue_err["truncated"] is True
    assert any("unavailable" in n for n in ue_err["source_notes"]) and any("no matching agent" in n for n in ue_err["source_notes"])

    seen: list[list[str]] = []

    def fake_gh(cmd: list[str], cwd: pathlib.Path | None) -> tuple[int, str, str]:
        seen.append(cmd)
        return 0, json.dumps({"number": 77, "body": "Closes #5", "headRefName": "feat/issue-5", "closingIssuesReferences": {"nodes": [{"number": 5}]}, "reviews": []}), ""

    prs = collect_github_prs_for_attribution(tmp_path, pr_number=77, run_cmd=fake_gh)
    assert len(prs) == 1 and prs[0]["number"] == 77 and seen[0][:4] == ["gh", "pr", "view", "77"]


@pytest.mark.regression("ISSUE-22")
def test_kaizen_snapshot_validates_unit_economics_and_pr_cli_shallow_and_symlink_safe(tmp_path: pathlib.Path) -> None:
    """Confirms Kaizen snapshot schema validation, shallow /opt/gcp-fde PR cost CLI, and symlink refusal."""
    def fake_run(cmd: list[str], cwd: pathlib.Path | None) -> tuple[int, str, str]:
        if cmd[:2] == ["scion", "usage"] and "agent,model" in cmd:
            return 0, json.dumps({
                "measurement_status": "measured", "truncated": False,
                "groups": [{"agent_id": "a-1", "model": "gemini-4-neon-high", "calls": 8, "error_calls": 0, "null_token_events": 0, "tokens": {"input": 100_000, "output": 20_000, "summable_tokens": 120_000}}],
            }), ""
        if cmd[:2] == ["scion", "usage"]:
            return 0, json.dumps({"measurement_status": "measured", "calls": 8, "groups": []}), ""
        if cmd[:4] == ["scion", "--format", "json", "list"] and "--deleted" in cmd:
            return 0, json.dumps([{"id": "a-1", "slug": "i7-dev", "created": "2026-12-02T10:00:00Z", "labels": {"work_item": "issue-7", "work_phase": "build"}}]), ""
        if cmd[:4] == ["scion", "--format", "json", "list"]:
            return 0, "[]", ""
        return 127, "", "not found"

    snap = build_kaizen_snapshot(
        hub_url="http://127.0.0.1:8080", project_id="proj-1", agent_token="tok",
        include_drift=False, http_get=lambda u, h: (200, {"mostUsedTools": []}), run_cmd=fake_run,
    )
    snap_path = tmp_path / "snapshot.json"
    assert write_validated_snapshot(snap, snap_path, SNAPSHOT_SCHEMA) == []
    assert snap["unit_economics"]["by_work_item"][0]["work_item"] == "issue-7"

    shallow = tmp_path / "opt-fde"
    shallow.mkdir()
    shutil.copy2(REPO_ROOT / "core-gcp-fde/scripts/pr_unit_economics.py", shallow / "pr_unit_economics.py")
    shutil.copytree(REPO_ROOT / "scripts/lib", shallow / "scripts/lib", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    shutil.copytree(REPO_ROOT / "core-gcp-fde/data", shallow / "data")
    shutil.copytree(REPO_ROOT / "schemas", shallow / "schemas")

    out_md = tmp_path / "pr-comment.md"
    clean_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    res = subprocess.run(
        [
            sys.executable, str(shallow / "pr_unit_economics.py"),
            "--snapshot", str(snap_path), "--issue-number", "7", "--out-md", str(out_md),
        ],
        env=clean_env, capture_output=True, text=True, check=False,
    )
    assert res.returncode == 0, res.stderr
    assert "<!-- scion-factory -->" in out_md.read_text(encoding="utf-8")

    victim = tmp_path / "victim.txt"
    victim.write_text("original", encoding="utf-8")
    evil_link = tmp_path / "evil-out.md"
    evil_link.symlink_to(victim)
    res_sym = subprocess.run(
        [sys.executable, str(shallow / "pr_unit_economics.py"), "--snapshot", str(snap_path), "--issue-number", "7", "--out-md", str(evil_link)],
        env=clean_env, capture_output=True, text=True, check=False,
    )
    assert res_sym.returncode == 1 and "symlink" in res_sym.stderr.lower()
    assert victim.read_text(encoding="utf-8") == "original"

    bad_snap = tmp_path / "bad-snap.json"
    bad_snap.write_text(json.dumps({"unit_economics": {"by_work_item": [{"work_item": "BAD!!"}]}}), encoding="utf-8")
    res_bad = subprocess.run(
        [sys.executable, str(shallow / "pr_unit_economics.py"), "--snapshot", str(bad_snap), "--issue-number", "7"],
        env=clean_env, capture_output=True, text=True, check=False,
    )
    assert res_bad.returncode == 1 and "Traceback" not in res_bad.stderr

    assert collect_agent_model_usage("http://127.0.0.1:8080", "p", run_cmd=lambda c, w: (1, "", "tokenomics.usage_ledger not enabled")) == ("skipped", None, [])
    assert collect_agents_with_deleted("http://127.0.0.1:8080", "p", run_cmd=lambda c, w: (127, "", "missing")) == ("skipped", [], [])


@pytest.mark.regression("Q-02")
def test_q02_live_golden_fixtures_soft_delete_and_pat_review_rounds() -> None:
    """Locks real scion v0.4.0-preview.5 wire fixtures, soft-delete label join, and PAT review rounds."""
    from scripts.lib.kaizen_sources import collect_control_plane

    fixtures = REPO_ROOT / "canaries" / "scion" / "fixtures"
    usage = json.loads((fixtures / "usage_by_agent_model_v0.4.0-preview.5.json").read_text(encoding="utf-8"))
    agents = json.loads((fixtures / "list_deleted_v0.4.0-preview.5.json").read_text(encoding="utf-8"))
    assert any(a.get("slug") == "i1-rev-1" and a.get("deletedAt", "").startswith("2026-") for a in agents)

    prs = [{"number": 2, "headRefName": "feat/1-check-service-health", "closingIssuesReferences": [{"number": 1}], "reviews": []}]
    ue = build_unit_economics(usage, agents, prs, since="7d")
    assert ue is not None
    validate_unit_economics_payload(ue, REPO_ROOT / "schemas" / "kaizen-snapshot.schema.json")
    assert ue["measurement_status"] == "calls_only"
    assert ue["totals"]["tokens_complete"] is False
    assert ue["totals"]["summable_tokens"] is None
    assert ue["totals"]["estimated_cost_usd"] is None
    assert ue["totals"]["model_calls"] == 66

    by_wi = {item["work_item"]: item for item in ue["by_work_item"]}
    assert "issue-1" in by_wi
    item = by_wi["issue-1"]
    assert item["pr_numbers"] == [2]
    assert item["agents"] == ["i1-rev-1", "i1-sec-probe"]
    assert item["review_rounds"] == 1
    assert item["phase_calls"]["review"] == 12
    assert item["phase_calls"]["eval_deploy"] == 4
    assert item["estimated_cost_usd"] is None
    assert ue["unattributed_overhead"]["model_calls"] == 50
    assert any("no matching agent metadata" in n for n in ue["source_notes"])

    md = render_pr_unit_economics_markdown(item, pricing_effective_date=ue["pricing_effective_date"])
    assert "<!-- scion-factory -->" in md and "calls_only" in md and "not a Cloud Billing invoice" in md

    seen_cmds: list[list[str]] = []

    def _fake_run(cmd: list[str], cwd: pathlib.Path | None = None) -> tuple[int, str, str]:
        seen_cmds.append(list(cmd))
        return (0, json.dumps(agents), "") if "list" in cmd else (0, "[]", "")

    status, cp, ids, errs = collect_control_plane("http://127.0.0.1:18080", run_cmd=_fake_run, project_id="proj-uuid-q02")
    assert status == "ok" and errs == [] and cp["agent_count"] == 3 and len(ids) == 3
    assert ["--project", "proj-uuid-q02"] == seen_cmds[0][-2:]


@pytest.mark.regression("Q06-F1")
def test_q06_f1_claude_code_auxiliary_haiku_45_prices_cleanly() -> None:
    """Locks Q06-F1: Claude Code harness auxiliary claude-haiku-4-5-20251001 calls resolve in model-pricing.yaml."""
    pricing = load_pricing_card()
    rates = lookup_model_rates("claude-haiku-4-5-20251001", pricing)
    assert rates is not None and rates["input"] == 1.00 and rates["output"] == 5.00
    cost, was_priced, is_partial, note = estimate_row_cost_usd(
        "claude-haiku-4-5-20251001",
        {"input": 794, "output": 27, "cache_read": 0, "cache_write": 0, "cache_write_1h": None},
        pricing,
    )
    assert was_priced is True and is_partial is False and note is None
    assert cost is not None and abs(cost - 0.000929) < 1e-6


@pytest.mark.regression("W2-4A")
def test_pr_cost_comment_posting_is_idempotent_and_fails_safe(tmp_path: pathlib.Path) -> None:
    """Locks Trade-off 4A: daily Kaizen PR cost posting creates, skips unchanged, updates in place, and degrades safely."""
    ue = {
        "pricing_effective_date": "2026-12-04",
        "by_work_item": [
            {
                "work_item": "issue-42",
                "issue_number": 42,
                "pr_numbers": [17, 18, 19],
                "measurement_status": "measured",
                "model_calls": 12,
                "build_tokens": 100_000,
                "review_tokens": 20_000,
                "rework_tokens": 5_000,
                "eval_deploy_tokens": 0,
                "total_tokens": 125_000,
                "phase_calls": {"build": 8, "review": 3, "rework": 1, "eval_deploy": 0},
                "review_rounds": 1,
                "estimated_cost_usd": 0.42,
            }
        ],
    }
    expected_body = render_pr_unit_economics_markdown(ue["by_work_item"][0], pricing_effective_date="2026-12-04")
    assert "<!-- scion-factory -->" in expected_body
    assert PR_COST_COMMENT_MARKER in expected_body

    calls: list[list[str]] = []

    def fake_gh(cmd: list[str], cwd: pathlib.Path | None) -> tuple[int, str, str]:
        calls.append(cmd)
        if cmd[:3] == ["gh", "repo", "view"]:
            return 0, "acme/demo-app\n", ""
        if cmd[:3] == ["gh", "api", "repos/acme/demo-app/issues/17/comments?per_page=100"]:
            return 0, "[]", ""
        if cmd[:3] == ["gh", "api", "repos/acme/demo-app/issues/18/comments?per_page=100"]:
            return 0, json.dumps([{"id": 801, "body": expected_body}]), ""
        if cmd[:3] == ["gh", "api", "repos/acme/demo-app/issues/19/comments?per_page=100"]:
            return 0, json.dumps([{"id": 901, "body": f"<!-- scion-factory -->\n{PR_COST_COMMENT_MARKER}\nold body"}]), ""
        if cmd[:3] == ["gh", "pr", "comment"]:
            return 0, "", ""
        if cmd[:4] == ["gh", "api", "-X", "PATCH"]:
            return 0, "{}", ""
        return 1, "", f"unexpected: {cmd}"

    summary = post_pr_cost_comments(ue, tmp_path, run_cmd=fake_gh)
    assert summary["status"] == "ok"
    assert summary["created"] == 1 and summary["unchanged"] == 1 and summary["updated"] == 1 and summary["failed"] == 0
    assert any(c[:4] == ["gh", "pr", "comment", "17"] for c in calls)
    assert any(c[:5] == ["gh", "api", "-X", "PATCH", "repos/acme/demo-app/issues/comments/901"] for c in calls)
    assert not any("801" in " ".join(c) for c in calls)

    # Missing gh CLI degrades safely to skipped without raising.
    skipped = post_pr_cost_comments(ue, tmp_path, run_cmd=lambda c, w: (127, "", "gh not found"))
    assert skipped["status"] == "skipped" and skipped["created"] == 0 and skipped["warnings"]


@pytest.mark.regression("ISSUE-114")
def test_issue_link_parsing_parity_precedence_and_negative_branches() -> None:
    """Verifies PR-hygiene keyword parity, strict Refs/ID bounds, and anchored branch fallback."""
    import hashlib

    from scripts.lib.github_preset import render_pr_hygiene_workflow
    from scripts.lib.pr_cost_estimate import _index_prs

    wf_bytes = render_pr_hygiene_workflow()
    assert hashlib.sha256(wf_bytes).hexdigest() == "7b72544a42aed1e5dc2cc3242d341765a7496e6adb26c09a8d06f812d6508d27"
    wf_text = wf_bytes.decode("utf-8")
    expected_regex_line = '            r"\\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?|refs?)\\s*(?::\\s*|\\s+)#(\\d{1,10})\\b",'
    assert expected_regex_line in wf_text.splitlines()

    def _pr(num: int, body: str = "", branch: str = "chore/misc", closing: list[int] | None = None) -> dict[str, object]:
        return {
            "number": num,
            "body": body,
            "headRefName": branch,
            "closingIssuesReferences": {"nodes": [{"number": n} for n in (closing or [])]},
            "reviews": [],
        }

    def _linked_issues(pr: dict[str, object]) -> set[int]:
        by_issue, _ = _index_prs([pr])
        return set(by_issue)

    assert _linked_issues(_pr(1, "Closes #17")) == {17}
    assert _linked_issues(_pr(2, "Closes: #17")) == {17}
    assert _linked_issues(_pr(3, "Refs #17")) == {17}
    assert _linked_issues(_pr(4, "Ref: #17 and refs #17")) == {17}
    assert _linked_issues(_pr(5, "Refs #17, Refs #18")) == set()
    assert _linked_issues(_pr(6, "Closes #17\nRefs #18")) == {17}
    assert _linked_issues(_pr(7, "Refs #18", closing=[42])) == {42}
    assert _linked_issues(_pr(8, "fixes #0")) == set()
    assert _linked_issues(_pr(9, "fixes #017")) == set()
    assert _linked_issues(_pr(10, "fixes #10000000000")) == set()
    assert _linked_issues(_pr(11, "", branch="feat/17-example")) == {17}
    assert _linked_issues(_pr(12, "", branch="fix/17")) == {17}
    assert _linked_issues(_pr(13, "", branch="release/2026-12-foo")) == set()
    assert _linked_issues(_pr(14, "", branch="v2/10-bar")) == set()
    assert _linked_issues(_pr(15, "", branch="release/i386")) == set()
    assert _linked_issues(_pr(16, "", branch="nested/feat/17-example")) == set()

    # feat/404-page must not attach or fabricate a row without a matching active issue-404 work item.
    ue = build_unit_economics(
        {
            "measurement_status": "measured",
            "window": {"since": "2026-12-01T00:00:00Z"},
            "groups": [{"agent_id": "a-1", "model": "gemini-4-neon-high", "calls": 1, "error_calls": 0, "null_token_events": 0, "tokens": {"input": 100, "output": 50, "summable_tokens": 150}}],
        },
        [{"id": "a-1", "slug": "dev-17", "created": "2026-12-02T00:00:00Z", "labels": {"work_item": "issue-17", "work_phase": "build"}}],
        [_pr(404, "", branch="feat/404-page"), _pr(170, "", branch="feat/17-example")],
        since="7d",
    )
    assert ue is not None
    assert [row["work_item"] for row in ue["by_work_item"]] == ["issue-17"]
    assert ue["by_work_item"][0]["pr_numbers"] == [170]

