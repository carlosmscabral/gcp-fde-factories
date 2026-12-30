"""Regression tests for intake concurrency ceiling 20 (#106), veto_labels floor (#108), and ci_gate hardening (#122)."""
from __future__ import annotations

import importlib.util
import json
import pathlib
import re
import sys
from typing import Any

import pytest
import yaml

from scripts.lib.ci_gate import HYGIENE_CHECK_NAMES, inspect_managed_workflow, render_generic_l1_ci_workflow
from scripts.lib.github_preset import _EPIC_ALIASES
from scripts.lib.onboard_validator import check_v2_readiness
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
