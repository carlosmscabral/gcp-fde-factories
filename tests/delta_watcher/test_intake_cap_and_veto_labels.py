"""Regression tests for intake concurrency ceiling 20 (#106), veto_labels floor (#108), and ci_gate hardening (#122)."""
from __future__ import annotations

import importlib.util
import inspect
import json
import logging
import pathlib
import re
import shutil
import subprocess
import sys
from typing import Any

import pytest
import yaml

from scripts.lib.ci_gate import HYGIENE_CHECK_NAMES, inspect_managed_workflow, render_generic_l1_ci_workflow
from scripts.lib.github_preset import _EPIC_ALIASES
from scripts.lib.io_utils import format_hcl_string, format_hcl_string_list
from scripts.lib.onboard_roles import propose_roles
from scripts.lib.onboard_summary import build_blueprint_summary, render_blueprint_markdown
from scripts.lib.onboard_validator import check_v2_readiness, merge_default_veto_labels, validate_intake_config
from scripts.lib.prereqs_generator import generate_prereqs_plan
from scripts.lib.prereqs_tfvars import render_stage02_tfvars
from tests.helpers.paths import REPO_ROOT

DW_DIR = REPO_ROOT / "scripts" / "delta-watcher"
if str(DW_DIR) not in sys.path:
    sys.path.insert(0, str(DW_DIR))

from intake_filter import evaluate_tick  # noqa: E402
from intake_models import (  # noqa: E402
    DEFAULT_CONCURRENT_ISSUES,
    DEFAULT_VETO_LABELS,
    MAX_CONCURRENT_ISSUES_CEILING,
    IntakePolicy,
    WatcherState,
    WorkItem,
    parse_intake_yaml_block,
)
from watcher import apply_repo_intake_overrides, build_runtime_from_env  # noqa: E402


def _load_parser() -> Any:
    """Imports Stage 03 parse_hub_project.py the same way bootstrap-hub-project.sh runs it."""
    spec = importlib.util.spec_from_file_location(
        "parse_hub_project_pr_c2",
        REPO_ROOT / "deploy" / "03-hub-bootstrap" / "parse_hub_project.py",
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["parse_hub_project_pr_c2"] = mod
    spec.loader.exec_module(mod)
    return mod


def _extract_tf_var_block(path: pathlib.Path, var_name: str) -> str:
    """Extracts a Terraform variable block body for parity assertions."""
    txt = path.read_text(encoding="utf-8")
    m = re.search(rf'variable\s+"{re.escape(var_name)}"\s*\{{(.*?)\n\}}', txt, re.DOTALL)
    assert m, f"Missing variable {var_name} in {path}"
    return m.group(1)


@pytest.mark.regression("ISSUE-106")
def test_concurrency_ceiling_default_and_veto_labels_parity() -> None:
    """Locks ceiling 20, default 4, and DEFAULT_VETO_LABELS parity across schema, Terraform, parser, labels, and runtime."""
    assert MAX_CONCURRENT_ISSUES_CEILING == 20
    assert DEFAULT_CONCURRENT_ISSUES == 4

    schema = json.loads((REPO_ROOT / "schemas" / "factory.schema.json").read_text(encoding="utf-8"))
    intake_props = schema["properties"]["intake"]["properties"]
    assert intake_props["max_concurrent_issues"]["minimum"] == 1
    assert intake_props["max_concurrent_issues"]["maximum"] == MAX_CONCURRENT_ISSUES_CEILING
    assert intake_props["max_concurrent_issues"]["default"] == DEFAULT_CONCURRENT_ISSUES
    assert tuple(intake_props["veto_labels"]["default"]) == DEFAULT_VETO_LABELS

    labels_yaml = yaml.safe_load((REPO_ROOT / "core-gcp-fde" / "data" / "github-labels.yaml").read_text(encoding="utf-8"))
    label_names = {entry["name"] for entry in labels_yaml["labels"]}
    assert {"type:epic", "owner:human"}.issubset(label_names)
    assert set(DEFAULT_VETO_LABELS) == {"type:epic", "owner:human"} | set(_EPIC_ALIASES)

    for tf_path in (
        REPO_ROOT / "deploy" / "modules" / "delta-watcher" / "variables.tf",
        REPO_ROOT / "deploy" / "02-factory-runtime" / "lite-vm" / "variables.tf",
    ):
        blk = _extract_tf_var_block(tf_path, "delta_watcher_max_concurrent_issues")
        assert f"default     = {DEFAULT_CONCURRENT_ISSUES}" in blk
        assert f"<= {MAX_CONCURRENT_ISSUES_CEILING}" in blk
        assert "floor(var.delta_watcher_max_concurrent_issues) == var.delta_watcher_max_concurrent_issues" in blk
        vblk = _extract_tf_var_block(tf_path, "delta_watcher_veto_labels")
        for lbl in DEFAULT_VETO_LABELS:
            assert f'"{lbl}"' in vblk

    parser = _load_parser()
    defaults = parser.build_default_config()
    assert defaults["intake"]["max_concurrent_issues"] == DEFAULT_CONCURRENT_ISSUES
    assert tuple(defaults["intake"]["veto_labels"]) == DEFAULT_VETO_LABELS
    assert IntakePolicy().max_concurrent_issues == DEFAULT_CONCURRENT_ISSUES
    assert IntakePolicy().veto_labels == DEFAULT_VETO_LABELS


@pytest.mark.regression("ISSUE-108")
def test_veto_labels_immutable_floor_additive_and_case_insensitive(monkeypatch: pytest.MonkeyPatch) -> None:
    """Confirms DELTA_WATCHER_VETO_LABELS is an immutable JSON floor and repo overrides only append labels."""
    monkeypatch.setenv("DELTA_WATCHER_REPO", "org/repo")
    monkeypatch.setenv("DELTA_WATCHER_VETO_LABELS", "not-json")
    with pytest.raises(ValueError, match="DELTA_WATCHER_VETO_LABELS"):
        build_runtime_from_env()

    monkeypatch.setenv("DELTA_WATCHER_VETO_LABELS", '["type:epic", "owner:human"]')
    monkeypatch.delenv("DELTA_WATCHER_MAX_CONCURRENT_ISSUES", raising=False)
    rt = build_runtime_from_env()
    assert rt.policy.max_concurrent_issues == 4
    assert rt.policy.veto_labels == ("type:epic", "owner:human")

    # Empty list or boolean concurrency from repo never weakens floor or accepts bool.
    after_empty = apply_repo_intake_overrides(rt.policy, {"veto_labels": [], "max_concurrent_issues": True})
    assert after_empty.veto_labels == ("type:epic", "owner:human")
    assert after_empty.max_concurrent_issues == 4

    # Block YAML list and flow YAML list append case-insensitively.
    block_parsed = parse_intake_yaml_block("intake:\n  max_concurrent_issues: 12\n  veto_labels:\n    - OWNER:HUMAN\n    - spike\n")
    assert block_parsed["max_concurrent_issues"] == 12
    assert block_parsed["veto_labels"] == ["OWNER:HUMAN", "spike"]
    flow_parsed = parse_intake_yaml_block('intake:\n  veto_labels: ["manual-only", "rfc"]\n')
    assert flow_parsed["veto_labels"] == ["manual-only", "rfc"]

    merged = apply_repo_intake_overrides(rt.policy, block_parsed)
    assert merged.veto_labels == ("type:epic", "owner:human", "spike")
    assert merged.max_concurrent_issues == 12

    items = [
        WorkItem("1", 1, "Epic", "", "OPEN", ("factory:ready", "TYPE:EPIC"), "po", "https://example/1", "2026-12-30T00:00:00Z"),
        WorkItem("2", 2, "Spike", "", "OPEN", ("factory:ready", "Spike"), "po", "https://example/2", "2026-12-30T00:00:00Z"),
        WorkItem("3", 3, "Task", "", "OPEN", ("factory:ready",), "po", "https://example/3", "2026-12-30T00:00:00Z"),
    ]
    decision = evaluate_tick(merged, WatcherState(), items, [], [])
    assert decision.metrics["dispatched_ids"] == [3]
    assert decision.metrics["skipped_reasons"]["vetoed_boundary_label"] == 2


@pytest.mark.regression("ISSUE-106")
def test_validator_warns_non_blocking_for_high_concurrency_and_quota_overlap() -> None:
    """Confirms max_concurrent_issues > 4 (supervised) and >= max_agents_per_project warn without blocking."""
    schema_path = REPO_ROOT / "schemas" / "factory.schema.json"
    profile: dict[str, Any] = {
        "schema_version": "2",
        "slug": "conc-demo",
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
        "roster": {"preset": "lean", "reviewer_replicas": 2},
        "limits": {"max_agents_per_project": 6},
        "intake": {"enabled": True, "max_concurrent_issues": 6},
    }
    res = check_v2_readiness(profile, schema_path)
    assert res["ready"] is True
    assert any("autonomy=supervised" in w for w in res["warnings"])
    assert any("limits.max_agents_per_project" in w for w in res["warnings"])

    # Explicit 0 (unlimited) does not emit the quota overlap warning.
    unlimited = {**profile, "limits": {"max_agents_per_project": 0}}
    res_unlim = check_v2_readiness(unlimited, schema_path)
    assert res_unlim["ready"] is True
    assert not any("limits.max_agents_per_project" in w for w in res_unlim["warnings"])


@pytest.mark.regression("ISSUE-122")
def test_ci_gate_pr_hygiene_branches_concurrency_and_hash_integrity(tmp_path: pathlib.Path) -> None:
    """Locks pr-hygiene exclusion, pull_request.branches, per-factory+PR concurrency, and tamper detection."""
    assert "pr-hygiene" in HYGIENE_CHECK_NAMES
    cfg: dict[str, Any] = {
        "schema_version": "2",
        "slug": "billing",
        "pack": "generic",
        "git_flow": {
            "base_branch": "develop",
            "branch_pattern": "feat/<issue>",
            "commit_convention": "conventional-commits",
            "ci_platform": "github-actions",
        },
        "commands": {"lint": "true", "test": "pytest -q"},
        "monorepo": {"enabled": True, "agent_prefix": "pay", "subdir": "services/pay"},
    }
    rendered = render_generic_l1_ci_workflow(cfg)
    wf = tmp_path / "generic-pay-l1-ci.yml"
    wf.write_bytes(rendered)
    info = inspect_managed_workflow(wf)
    assert info["is_managed"] is True and info["unmodified"] is True and info["gate_kind"] == "l1-only"

    wf.write_bytes(rendered + b"\n# human edit\n")
    tampered = inspect_managed_workflow(wf)
    assert tampered["has_marker"] is True and tampered["unmodified"] is False and tampered["is_managed"] is False

    doc = yaml.safe_load(rendered.decode("utf-8"))
    on_block = doc.get("on", doc.get(True))
    assert on_block["pull_request"]["branches"] == ["develop"]
    assert "pay" in doc["concurrency"]["group"]
    assert "github.event.pull_request.number" in doc["concurrency"]["group"]
    assert doc["concurrency"]["cancel-in-progress"] == "${{ github.event_name == 'pull_request' }}"


@pytest.mark.regression("C2-R1")
def test_prereqs_and_stage03_emit_union_veto_floor_and_reject_invalid_intake(tmp_path: pathlib.Path) -> None:
    """Locks C2-R1 F1/G4: prereqs and Stage 03 preserve the 5-label floor as a union and reject floats/blanks."""
    schema_path = REPO_ROOT / "schemas" / "factory.schema.json"
    base_profile: dict[str, Any] = {
        "schema_version": "2",
        "slug": "floor-demo",
        "pack": "generic",
        "pack_version": "0.12.0",
        "confirmed_by": "Ana Silva",
        "mode": "ci-only",
        "deploy_target": "none",
        "diversity_profile": "cross-model",
        "autonomy": "standard",
        "git_flow": {
            "base_branch": "main",
            "branch_pattern": "feat/<issue>",
            "commit_convention": "conventional-commits",
            "ci_platform": "github-actions",
        },
        "commands": {"lint": "true", "test": "pytest -q"},
        "roster": {"preset": "lean", "reviewer_replicas": 2},
    }
    parser = _load_parser()

    for repo_veto, expected in (
        ([], list(DEFAULT_VETO_LABELS)),
        (["spike"], [*DEFAULT_VETO_LABELS, "spike"]),
        (["TYPE:EPIC", "spike"], [*DEFAULT_VETO_LABELS, "spike"]),
    ):
        prof = {**base_profile, "intake": {"enabled": True, "veto_labels": repo_veto}}
        assert check_v2_readiness(prof, schema_path)["ready"] is True
        plan = generate_prereqs_plan(REPO_ROOT, prof)
        assert plan["delta_watcher"]["veto_labels"] == expected
        tfvars = render_stage02_tfvars(plan)
        assert f"delta_watcher_veto_labels      = {format_hcl_string_list(expected)}" in tfvars

        repo = tmp_path / f"repo-{len(repo_veto)}-{repo_veto[0] if repo_veto else 'empty'}"
        (repo / ".factory").mkdir(parents=True, exist_ok=True)
        (repo / ".factory" / "factory.yaml").write_text(yaml.safe_dump(prof, sort_keys=False), encoding="utf-8")
        parsed = parser.parse_hub_project(repo, expected_pack="generic")
        assert parsed["intake"]["veto_labels"] == expected

    for bad_intake in (
        {"max_concurrent_issues": 1.0},
        {"max_concurrent_issues": 4.0},
        {"max_concurrent_issues": 20.0},
        {"max_concurrent_issues": "20"},
        {"max_concurrent_issues": True},
        {"max_concurrent_issues": 0},
        {"max_concurrent_issues": 21},
        {"max_concurrent_issues": None},
        {"veto_labels": ["   "]},
        {"veto_labels": ["\u200b"]},
        {"veto_labels": ["<!-- hidden -->"]},
        {"veto_labels": ["a" * 65]},
    ):
        bad_prof = {**base_profile, "intake": {"enabled": True, **bad_intake}}
        assert validate_intake_config(bad_prof)
        assert check_v2_readiness(bad_prof, schema_path)["ready"] is False
        with pytest.raises(ValueError):
            generate_prereqs_plan(REPO_ROOT, bad_prof)


@pytest.mark.regression("C2-R1")
def test_shared_veto_normalization_truncated_labels_and_blank_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Locks C2-R1 F3/G1/G2/G4: NFKC veto matching (exact opt-in), truncated_labels fail-closed, blank env rejection."""
    from github import OPEN_ISSUES_QUERY, build_open_issues_by_numbers_query, parse_issue_node

    assert "labels(first: 100) { pageInfo { hasNextPage endCursor } nodes { name } }" in OPEN_ISSUES_QUERY
    batch_q = build_open_issues_by_numbers_query([7])
    assert "labels(first: 100) { pageInfo { hasNextPage endCursor } nodes { name } }" in batch_q

    tricky_labels = ("phase  two", "ＡＢＣ", "needs human…", "🧑‍💻 owner", "ＥＰＩＣ", "™ epic", "e\u0301pico")
    for lbl in tricky_labels:
        monkeypatch.setenv("DELTA_WATCHER_REPO", "org/repo")
        monkeypatch.setenv("DELTA_WATCHER_VETO_LABELS", json.dumps([lbl]))
        rt = build_runtime_from_env()
        item = WorkItem("1", 1, "T", "", "OPEN", ("factory:ready", lbl), "po", "https://example/1", "2026-12-30T00:00:00Z")
        dec = evaluate_tick(rt.policy, WatcherState(), [item], [], [])
        assert dec.metrics["dispatched_ids"] == [], f"Label {lbl!r} bypassed veto (floor={rt.policy.veto_labels!r})"
        assert dec.metrics["skipped_reasons"] == {"vetoed_boundary_label": 1}

    # Opt-in release_label matching stays exact (not widened by NFKC).
    fw_item = WorkItem("2", 2, "T", "", "OPEN", ("ｆａｃｔｏｒｙ:ｒｅａｄｙ",), "po", "https://example/2", "2026-12-30T00:00:00Z")
    dec_fw = evaluate_tick(IntakePolicy(), WatcherState(), [fw_item], [], [])
    assert dec_fw.metrics["dispatched_ids"] == []
    assert dec_fw.metrics["skipped_reasons"] == {"missing_release_label": 1}

    # Truncated GraphQL label page fails closed when no visible label already excludes the issue.
    trunc_item, _ = parse_issue_node({
        "number": 9,
        "title": "Many labels",
        "labels": {"pageInfo": {"hasNextPage": True}, "nodes": [{"name": "factory:ready"}]},
    })
    assert trunc_item.labels_truncated is True
    dec_trunc = evaluate_tick(IntakePolicy(), WatcherState(), [trunc_item], [], [])
    assert dec_trunc.metrics["dispatched_ids"] == []
    assert dec_trunc.metrics["skipped_reasons"] == {"truncated_labels": 1}

    # Visible veto still takes precedence over truncated_labels.
    trunc_veto, _ = parse_issue_node({
        "number": 10,
        "title": "Many labels vetoed",
        "labels": {"pageInfo": {"hasNextPage": True}, "nodes": [{"name": "factory:ready"}, {"name": "owner:human"}]},
    })
    dec_tv = evaluate_tick(IntakePolicy(), WatcherState(), [trunc_veto], [], [])
    assert dec_tv.metrics["skipped_reasons"] == {"vetoed_boundary_label": 1}

    # Explicit empty env array stays (), while whitespace-only or invisible-only entries fail closed.
    monkeypatch.setenv("DELTA_WATCHER_VETO_LABELS", "[]")
    assert build_runtime_from_env().policy.veto_labels == ()
    for bad_env in ('["   "]', '["\\u200b"]', '[""]'):
        monkeypatch.setenv("DELTA_WATCHER_VETO_LABELS", bad_env)
        with pytest.raises(ValueError, match="DELTA_WATCHER_VETO_LABELS"):
            build_runtime_from_env()


@pytest.mark.regression("C2-R1")
def test_stdlib_yaml_parser_quotes_comments_multiline_and_warnings(caplog: pytest.LogCaptureFixture) -> None:
    """Locks C2-R1 F7/G4/G5: quote/escape/comment-aware YAML parsing, multi-line flow lists, and quoted-int rejection."""
    caplog.set_level(logging.WARNING, logger="delta_watcher")
    yaml_blob = (
        "intake:\n"
        '  max_concurrent_issues: "20"\n'
        '  "veto_labels":  # inline note\n'
        '    - "manual #1" # keep hash\n'
        '    - "review \\"A\\""\n'
        "    - 'it''s fine'\n"
        "    - false\n"
        "    - 5\n"
        "    - null\n"
    )
    parsed = parse_intake_yaml_block(yaml_blob)
    assert "max_concurrent_issues" not in parsed
    assert parsed["veto_labels"] == ["manual #1", 'review "A"', "it's fine"]
    assert any("delta_watcher_invalid_intake_field" in rec.message for rec in caplog.records)

    flow_blob = 'intake:\n  veto_labels: ["manual #1", "review \\"A\\"", false, 5, null, "5"] # trailing\n'
    assert parse_intake_yaml_block(flow_blob)["veto_labels"] == ["manual #1", 'review "A"', "5"]

    unquoted_flow = "intake:\n  veto_labels: [false, 5, null, spike, 'two words']\n"
    assert parse_intake_yaml_block(unquoted_flow)["veto_labels"] == ["spike", "two words"]

    multiline_flow = (
        "intake:\n"
        "  veto_labels: [\n"
        '    "manual #1", # note\n'
        "    spike,\n"
        "  ]\n"
    )
    assert parse_intake_yaml_block(multiline_flow)["veto_labels"] == ["manual #1", "spike"]


@pytest.mark.regression("C2-R1")
def test_hcl_escaping_roles_default_summary_ci_note_and_standalone_watcher(tmp_path: pathlib.Path) -> None:
    """Locks C2-R1 F2/F5/F6/F10/F11/G3/G7/G8 and standalone flat-dir watcher execution."""
    # F2: SKILL.md preserves Scion v0.5.0 IAP admin promote guidance.
    skill_text = (REPO_ROOT / "core-gcp-fde" / "skills" / "factory-onboard" / "SKILL.md").read_text(encoding="utf-8")
    assert "scion admin promote" in skill_text
    assert "omitting `--hub` unless overriding `hub_public_url`" in skill_text

    # F5/G7: propose_roles defaults to 4 -> reviewer_replicas=2.
    assert inspect.signature(propose_roles).parameters["max_concurrent_issues"].default == DEFAULT_CONCURRENT_ISSUES
    proposed = propose_roles({}, pack="generic", deploy_target="none")
    assert proposed["reviewer_replicas"] == 2
    assert propose_roles({}, pack="generic", deploy_target="none", max_concurrent_issues=2)["reviewer_replicas"] == 1

    # F6/G3: shared HCL formatter preserves UTF-8 emoji, escapes quotes/backslashes/templates/control chars identically.
    special = ['review "A"', r"team\ops", "${version}", "%{if true}", "🚩 review", "a\nb", "\b", r"\b"]
    hcl_list = format_hcl_string_list(special)
    assert r"\"A\"" in hcl_list and r"\\ops" in hcl_list
    assert "$${version}" in hcl_list and "%%{if true}" in hcl_list
    assert "🚩 review" in hcl_list and r"\ud83d" not in hcl_list
    assert format_hcl_string("\b") == r'"\u0008"' and format_hcl_string(r"\b") == r'"\\b"'

    parser = _load_parser()
    env_out = parser.render_cfg_shell_env({"intake": {"veto_labels": special}}, keys=["CFG_INTAKE_VETO_LABELS_JSON"])
    assert hcl_list in env_out
    assert merge_default_veto_labels([]) == list(DEFAULT_VETO_LABELS)

    # F10/G8: Blueprint Summary prints effective defaults and veto floor for omitted, [], and custom lists.
    base_summary = build_blueprint_summary({
        "schema_version": "2",
        "slug": "demo",
        "pack": "generic",
        "pack_version": "0.12.0",
        "mode": "ci-only",
        "deploy_target": "none",
        "diversity_profile": "cross-model",
        "autonomy": "standard",
        "commands": {"lint": "true", "test": "pytest -q"},
        "git_flow": {"base_branch": "main", "ci_platform": "github-actions"},
        "intake": {"enabled": True},
    })
    for intake_cfg, needle in (
        ({"enabled": True}, "`4` (default)"),
        ({"enabled": True, "veto_labels": []}, "repo `[]` -> floor union (5)"),
        ({"enabled": True, "veto_labels": ["manual-only"]}, "floor union (5 default + 1 extra)"),
    ):
        summary_copy = {**base_summary, "cost_and_limits": {**base_summary["cost_and_limits"], "intake": intake_cfg}}
        md = render_blueprint_markdown(summary_copy)
        assert needle in md
        assert "Delta Watcher Veto Floor" in md
        assert "`None`" not in md

    # F11: newline in base_branch stays trapped inside the # NOTE comment.
    rendered = render_generic_l1_ci_workflow({
        "slug": "demo",
        "pack": "generic",
        "git_flow": {"base_branch": "main\nenv: {EVIL: 1}\n# x"},
        "commands": {"lint": "true", "test": "pytest -q"},
    }).decode("utf-8")
    doc = yaml.safe_load(rendered)
    assert "env" not in doc

    # Standalone flat-dir container check with python -B -S (no scripts.lib, no site-packages).
    flat = tmp_path / "flat-dw"
    flat.mkdir()
    for fname in ("watcher.py", "github.py", "intake_filter.py", "intake_models.py", "runtime_io.py"):
        shutil.copy2(DW_DIR / fname, flat / fname)
    proc = subprocess.run(
        [sys.executable, "-B", "-S", str(flat / "watcher.py"), "--help"],
        cwd=str(flat),
        env={"PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


@pytest.mark.regression("C2-R2")
def test_pyyaml_safe_dump_escapes_midword_apostrophe_unclosed_flow_and_64_char_boundary() -> None:
    """Locks C2-R2 G5-R2/R2-1/R2-2: PyYAML \\xHH/\\UHHHHHHHH escapes, 1e3 string, apostrophe, and 64-char cut stability."""
    day2_labels = ["revisão manual", "🚩 review", "café", "1e3", "1.0e3", "0o7", r"team\ops", 'review "A"', "a\\nb"]
    # Use the exact emitter serializer (yaml.safe_dump with default allow_unicode=False).
    dumped = yaml.safe_dump({"intake": {"veto_labels": day2_labels}}, sort_keys=False)
    assert r"\xE3" in dumped or r"\xe3" in dumped
    assert r"\U0001F6A9" in dumped
    parsed = parse_intake_yaml_block(dumped)
    assert parsed["veto_labels"] == [lbl for lbl in day2_labels]

    # End-to-end: each emitted Day-2 label added on top of an older floor blocks dispatch.
    base_policy = IntakePolicy(veto_labels=("type:epic",))
    updated = apply_repo_intake_overrides(base_policy, parsed)
    for idx, lbl in enumerate(day2_labels, start=1):
        item = WorkItem(str(idx), idx, "T", "", "OPEN", ("factory:ready", lbl), "po", f"https://example/{idx}", "2026-12-30T00:00:00Z")
        dec = evaluate_tick(updated, WatcherState(), [item], [], [])
        assert dec.metrics["dispatched_ids"] == [], f"PyYAML Day-2 label {lbl!r} bypassed veto"
        assert dec.metrics["skipped_reasons"] == {"vetoed_boundary_label": 1}

    # Mid-word apostrophe inside a flow list never swallows following paused: true, and inline comments still strip.
    apostrophe_yaml = "intake:\n  veto_labels: [a, rock 'n roll]\n  paused: true\n  max_concurrent_issues: 1\n"
    ap = parse_intake_yaml_block(apostrophe_yaml)
    assert ap == {"veto_labels": ["a", "rock 'n roll"], "paused": True, "max_concurrent_issues": 1}
    assert parse_intake_yaml_block("intake:\n  veto_labels:\n    - rock 'n roll # note\n")["veto_labels"] == ["rock 'n roll"]

    # Unclosed flow list recovers at the next known intake key so paused: true stays active.
    unclosed = "intake:\n  veto_labels: [\n    a,\n  paused: true\n"
    assert parse_intake_yaml_block(unclosed) == {"paused": True}

    # 64-char NFKC expansion ending on a trailing space at index 63 stays idempotent through yaml.safe_dump end-to-end.
    boundary_lbl = ("…" * 21) + " x"
    wrapped_labels = [
        boundary_lbl,
        "顧客承認が必要な手動レビューチケット",
        "🔒 注文処理には手動承認が必要です",
        ("café " * 12).strip(),
        "revisão " * 4 + "\\ trailing",
        "a'b'c'd'e'f'g'h'i'j'k'l'm'n'o'p'q'r's't'u'v'w'x'y'z'0'1'2'3'4'5",
    ]
    wrapped_yaml = yaml.safe_dump({"intake": {"veto_labels": wrapped_labels}}, sort_keys=False)
    assert wrapped_yaml.count("\n") > len(wrapped_labels) + 2
    wrapped_parsed = parse_intake_yaml_block(wrapped_yaml)
    pol = apply_repo_intake_overrides(IntakePolicy(veto_labels=()), wrapped_parsed)
    for idx, lbl in enumerate(wrapped_labels, start=100):
        dec_w = evaluate_tick(
            pol,
            WatcherState(),
            [WorkItem(str(idx), idx, "T", "", "OPEN", ("factory:ready", lbl), "po", f"https://example/{idx}", "2026-12-30T00:00:00Z")],
            [],
            [],
        )
        assert dec_w.metrics["dispatched_ids"] == [], f"Wrapped PyYAML label {lbl!r} bypassed veto"
        assert dec_w.metrics["skipped_reasons"] == {"vetoed_boundary_label": 1}

    # Flow sequence keeps PyYAML 1.1 strings (1e3, 1.0e3) and rejects non-ASCII-hex escapes without raising.
    assert parse_intake_yaml_block("intake:\n  veto_labels: [1e3, 1.0e3, 1.0e+3]\n")["veto_labels"] == ["1e3", "1.0e3"]
    assert parse_intake_yaml_block('intake:\n  veto_labels:\n    - "\\x-1"\n    - "\\x+1"\n    - "\\u1_23"\n    - "\\x 1"\n')["veto_labels"] == []
