"""Cross-model review premise: zero-hardcode presets, Claude preflight, and family gate (ADR-025, INV-24).

Locks Q04-B-F3: presets never hardcode model IDs. `cross-vendor` (Gemini writes, Claude on Vertex
reviews) is the recommended default with explicit Model Garden enablement guidance. `cross-model`
pairs 1P Gemini `extra-large` authors with `medium` reviewers (distinct families) while rejecting
any same-family collision fail-closed across onboarding, validate, Stage 03, and spawn routing.
Also locks shared persistent inference-project support (`existing_inference_predict_role_id`) and
`audit-silent-403.py --principal-filter`.
"""
from __future__ import annotations

import importlib.util
import json
import pathlib
import shutil
import subprocess
import sys
from typing import Any

import pytest
import yaml

from scripts.lib.doctor_gcp import probe_vertex_claude_readiness
from scripts.lib.gcp_org_policies import evaluate_effective_org_policy
from scripts.lib.model_family import (
    check_alias_table_drift,
    check_review_diversity,
    claude_enablement_guidance,
    load_model_catalog,
    model_family,
    resolve_claude_review_model,
    resolve_model,
)
from scripts.lib.model_routing import (
    LEGACY_CROSS_MODEL_REVIEWER,
    RECOMMENDED_DIVERSITY_PROFILE,
    build_default_harnesses_and_routing,
    describe_spawn_routing,
    upgrade_legacy_reviewer_specs,
    validate_factory_routing,
)
from scripts.lib.prereqs_generator import matches_prereq_when
from tests.helpers.paths import REPO_ROOT

PACKS = ("adk", "gecx", "generic")
TIERS = ("small", "medium", "large", "extra-large")


def _load_module(name: str, rel: str) -> Any:
    """Imports a deploy-time module by path, the same way Stage 03 runs it."""
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / rel)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


split_scoped_principals = _load_module("audit_silent_403_cm_test", "scripts/audit-silent-403.py").split_scoped_principals


@pytest.mark.regression("Q04-B-F3")
def test_family_normalization_and_pinned_alias_resolution() -> None:
    """Locks model-family normalization and tier resolution through compat.yaml models.tier_aliases."""
    assert model_family("gemini-4-neon-high") == model_family("gemini-4-neon-medium") == "gemini-4-neon"
    assert model_family("gemini-4-hydrogen-medium") == "gemini-4-hydrogen"
    assert model_family("claude-opus-5-5") == "claude-opus"
    assert model_family("publishers/google/models/gemini-2.5-pro@001") == "gemini-2.5-pro"
    assert model_family("gemini-2.5-flash-preview-05-20") == "gemini-2.5-flash"

    aliases = load_model_catalog()["tier_aliases"]
    for harness in ("antigravity", "claude"):
        assert sorted(aliases[harness]) == sorted(TIERS)
    xl = resolve_model({"harness": "antigravity-vertex", "model": "xl"}, "antigravity-vertex", aliases)
    large = resolve_model({"harness": "antigravity-vertex", "model": "large"}, "antigravity-vertex", aliases)
    medium = resolve_model({"harness": "antigravity-vertex", "model": "medium"}, "antigravity-vertex", aliases)
    assert xl["family"] == large["family"], "Q04-B-F3: upstream maps large and extra-large to one family"
    assert xl["family"] != medium["family"], "1P cross-model separates author (extra-large) and reviewer (medium)"

    with pytest.raises(ValueError, match="no mapping"):
        resolve_model({"harness": "antigravity-vertex", "model": "large"}, "antigravity-vertex", {})
    with pytest.raises(ValueError, match="does not match harness"):
        resolve_model({"harness": "antigravity-vertex", "model": "claude-opus-5-5"}, "antigravity-vertex", aliases)
    with pytest.raises(ValueError, match="unknown harness"):
        resolve_model({"harness": "codex", "model": "large"}, "antigravity-vertex", aliases)


@pytest.mark.regression("Q04-B-F3")
def test_zero_hardcode_presets_and_fail_closed_family_gate() -> None:
    """Locks zero-hardcode presets (`cross-vendor` recommended + `cross-model` 1P) and collision blocking."""
    assert RECOMMENDED_DIVERSITY_PROFILE == "cross-vendor"
    _, cv_routing = build_default_harnesses_and_routing("cross-vendor", raw_harnesses={"claude_model_garden_enabled": True})
    assert cv_routing["developer"] == {"harness": "antigravity-vertex", "model": "extra-large", "thinking_level": 100}
    assert cv_routing["code-reviewer"] == {"harness": "claude-vertex", "model": "large", "thinking_level": 75}
    assert all(spec["model"] in TIERS for spec in cv_routing.values())

    _, cm_routing = build_default_harnesses_and_routing("cross-model")
    assert cm_routing["developer"]["model"] == "extra-large"
    assert cm_routing["code-reviewer"] == cm_routing["security-auditor"] == {
        "harness": "antigravity-vertex", "model": "medium", "thinking_level": 100,
    }
    assert all(spec["model"] in TIERS for spec in cm_routing.values()), "Built-in presets must never hardcode model IDs"

    # Legacy `large` reviewer collides with `extra-large` author and must fail closed.
    with pytest.raises(ValueError, match="ADR-025") as exc:
        build_default_harnesses_and_routing("cross-model", raw_routing={"code-reviewer": dict(LEGACY_CROSS_MODEL_REVIEWER)})
    assert "gemini-4-neon" in str(exc.value) and "model_routing.developer" in str(exc.value)

    # Explicit same-family override fails; explicit cross-family override passes.
    same_family_id = {"harness": "antigravity-vertex", "model": "gemini-4-neon-low", "thinking_level": 25}
    with pytest.raises(ValueError, match="same family"):
        build_default_harnesses_and_routing("cross-model", raw_routing={"security-auditor": same_family_id})
    other_family_id = {"harness": "antigravity-vertex", "model": "gemini-4-carbon-high", "thinking_level": 100}
    _, ok = build_default_harnesses_and_routing("cross-model", raw_routing={"code-reviewer": other_family_id})
    assert ok["code-reviewer"] == other_family_id

    # INV-10 fail-closed error includes explicit Model Garden steps + 1P fallback.
    with pytest.raises(ValueError) as inv10_exc:
        build_default_harnesses_and_routing("cross-vendor")
    msg = str(inv10_exc.value)
    assert "console.cloud.google.com/vertex-ai/publishers/anthropic/model-garden" in msg
    assert "vertexai.allowedModels" in msg and "cross-model" in msg


@pytest.mark.regression("Q04-B-F3")
def test_cross_vendor_gate_and_single_family_opt_out() -> None:
    """Locks cross-vendor distinct-vendor enforcement and the explicit single-family opt-out."""
    gemini_reviewer = {"harness": "antigravity-vertex", "model": "medium", "thinking_level": 100}
    with pytest.raises(ValueError, match="vendor google"):
        build_default_harnesses_and_routing(
            "cross-vendor",
            raw_harnesses={"claude_model_garden_enabled": True},
            raw_routing={"code-reviewer": gemini_reviewer},
        )
    same = {"harness": "antigravity-vertex", "model": "extra-large"}
    single = {"default": same, "developer": same, "code-reviewer": same, "security-auditor": same}
    assert check_review_diversity("single-family", {"default": "antigravity-vertex"}, single) == []


@pytest.mark.regression("Q04-B-F3")
@pytest.mark.regression("W2-7")
def test_onboard_summary_sha_and_expect_sha_fail_closed_with_cross_vendor(tmp_path) -> None:
    """Locks W2-7 --expect-sha PO sign-off gate and zero-hardcode cross-vendor emit via CLI."""
    import hashlib

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "pyproject.toml").write_text("[project]\nname='demo'\nversion='0.1.0'\n", encoding="utf-8")

    onboard_cli = REPO_ROOT / "core-gcp-fde" / "scripts" / "factory_onboard.py"
    draft_path = tmp_path / "draft.yaml"
    r_scan = subprocess.run(
        [sys.executable, str(onboard_cli), "scan", "--repo", str(repo), "--pack", "generic", "--roster-preset", "lean", "--emit-draft", str(draft_path)],
        capture_output=True, text=True, check=False,
    )
    assert r_scan.returncode == 0, r_scan.stderr

    draft = yaml.safe_load(draft_path.read_text(encoding="utf-8"))
    draft.update({
        "slug": "demo-cv",
        "mission": "Ship verified APIs.",
        "non_goals": ["No production writes."],
        "confirmed_by": "Ana Silva <ana@example.com>",
        "diversity_profile": "cross-vendor",
        "harnesses": {**(draft.get("harnesses") or {}), "claude_model_garden_enabled": True},
        "commands": {"build": "", "lint": "ruff check .", "test": "pytest -q", "e2e": ""},
    })
    draft_path.write_text(yaml.safe_dump(draft, sort_keys=False), encoding="utf-8")

    r_sum = subprocess.run(
        [sys.executable, str(onboard_cli), "summary", "--profile", str(draft_path), "--repo", str(repo), "--json"],
        capture_output=True, text=True, check=False,
    )
    assert r_sum.returncode == 0, r_sum.stderr
    signed_sha = json.loads(r_sum.stdout)["profile_sha256"]
    assert signed_sha == hashlib.sha256(draft_path.read_bytes()).hexdigest()

    # Mismatched --expect-sha fails closed before writing any files (W2-7).
    r_bad = subprocess.run(
        [sys.executable, str(onboard_cli), "emit", "--repo", str(repo), "--profile", str(draft_path), "--expect-sha", "0" * 64],
        capture_output=True, text=True, check=False,
    )
    assert r_bad.returncode == 1
    assert "checksum mismatch" in r_bad.stdout
    assert not (repo / ".factory" / "factory.yaml").exists()

    # Matching --expect-sha emits cross-vendor claude-vertex reviewer with zero hardcoded model IDs.
    r_ok = subprocess.run(
        [sys.executable, str(onboard_cli), "emit", "--repo", str(repo), "--profile", str(draft_path), "--expect-sha", signed_sha],
        capture_output=True, text=True, check=False,
    )
    assert r_ok.returncode == 0, r_ok.stdout + r_ok.stderr
    cfg = yaml.safe_load((repo / ".factory/factory.yaml").read_text(encoding="utf-8"))
    assert cfg["diversity_profile"] == "cross-vendor"
    assert cfg["harnesses"]["claude_model_garden_enabled"] is True
    assert cfg["model_routing"]["code-reviewer"] == {"harness": "claude-vertex", "model": "large", "thinking_level": 75}


@pytest.mark.regression("Q04-B-F3")
def test_doctor_zero_token_claude_probe_and_org_policy_allowlist() -> None:
    """Locks $0 Anthropic rawPredict readiness probe and v1/v2 Org Policy evaluation."""
    # Anthropic invalid_request_error (both raw and doctor_probes-normalized) proves Claude is enabled at $0.
    chk_norm = probe_vertex_claude_readiness(
        "inf-proj", "tok", required=True,
        http_post_fn=lambda u, h, p: (400, {"error": "messages: at least one message is required", "error_type": "invalid_request_error", "request_id": "req_vrtx_123"}),
    )
    assert chk_norm["status"] == "pass" and "zero token cost" in chk_norm["detail"]

    chk_raw = probe_vertex_claude_readiness(
        "inf-proj", "tok", required=True,
        http_post_fn=lambda u, h, p: (400, {"type": "error", "error": {"type": "invalid_request_error", "message": "messages required"}}),
    )
    assert chk_raw["status"] == "pass"

    # HTTP 404 (not enabled) fails when cross-vendor is required, warns when advisory.
    chk_404_req = probe_vertex_claude_readiness("inf-proj", "tok", required=True, http_post_fn=lambda u, h, p: (404, {"error": "Publisher model not found"}))
    assert chk_404_req["status"] == "fail" and "model-garden" in chk_404_req["detail"] and "cross-model" in chk_404_req["detail"]
    chk_404_adv = probe_vertex_claude_readiness("inf-proj", "tok", required=False, http_post_fn=lambda u, h, p: (404, {"error": "Publisher model not found"}))
    assert chk_404_adv["status"] == "warn"

    # HTTP 403 (Org Policy / IAM) fails when required and cites allowedModels.
    chk_403 = probe_vertex_claude_readiness("inf-proj", "tok", required=True, http_post_fn=lambda u, h, p: (403, {"error": "PERMISSION_DENIED"}))
    assert chk_403["status"] == "fail" and "vertexai.allowedModels" in chk_403["detail"]

    # Org Policy v2 allowAll and Anthropic allowlist must pass without false warnings.
    assert evaluate_effective_org_policy("vertexai.allowedModels", json.dumps({"spec": {"rules": [{"allowAll": True}]}}))[0] is False
    assert evaluate_effective_org_policy("vertexai.allowedModels", json.dumps({"listPolicy": {"allowedValues": ["publishers/anthropic/models/*"]}}))[0] is False
    assert evaluate_effective_org_policy("vertexai.allowedModels", json.dumps({"listPolicy": {"allowedValues": ["publishers/google/models/*"]}}))[0] is True
    assert claude_enablement_guidance("inf-proj")["model_id"] == resolve_claude_review_model()


@pytest.mark.regression("Q04-B-F3")
def test_legacy_upgrade_parser_spawn_resolver_and_shared_inference_tf(tmp_path) -> None:
    """Locks legacy upgrade (`large` -> `medium`), Stage 03 parser, spawn CLI, shared inference TF, and INV-18 scope."""
    legacy = {"code-reviewer": dict(LEGACY_CROSS_MODEL_REVIEWER), "security-auditor": dict(LEGACY_CROSS_MODEL_REVIEWER)}
    upgraded, notes = upgrade_legacy_reviewer_specs("cross-model", legacy)
    assert {spec["model"] for spec in upgraded.values()} == {"medium"} and len(notes) == 2

    parser = _load_module("parse_hub_project_adr025", "deploy/03-hub-bootstrap/parse_hub_project.py")
    repo = tmp_path / "repo"
    (repo / ".factory").mkdir(parents=True)
    cfg = {
        "schema_version": "2", "pack": "adk", "pack_version": "0.8.0", "slug": "adk-demo",
        "mode": "sandbox-direct", "diversity_profile": "cross-model", "autonomy": "standard",
        "deploy_target": "agent-engine", "confirmed_by": "Ana Silva",
        "git_flow": {
            "base_branch": "main",
            "branch_pattern": "feat/<issue>-<slug>",
            "commit_convention": "conventional-commits",
            "ci_platform": "github-actions",
        },
        "commands": {"lint": "ruff check .", "test": "pytest -q"},
        "overlay_skills": [],
        "limits": {"default_max_duration": "2h", "default_max_turns": 60, "auto_suspend_idle": True},
    }
    (repo / ".factory/factory.yaml").write_text(yaml.safe_dump({**cfg, "model_routing": legacy}), encoding="utf-8")
    with pytest.raises(ValueError, match="ADR-025"):
        parser.parse_hub_project(repo, expected_pack="adk")

    # Spawn resolver CLI returns `medium` (different family) and rejects `large`.
    shutil.copy2(REPO_ROOT / "packs/generic/repo-scaffold/.factory/factory.yaml", repo / ".factory/factory.yaml")
    cli = [sys.executable, str(REPO_ROOT / "core-gcp-fde/scripts/factory_onboard.py"), "routing", "--repo", str(repo), "--config", ".factory/factory.yaml"]
    ok = subprocess.run([*cli, "--role", "code-reviewer"], capture_output=True, text=True, check=False)
    assert ok.returncode == 0, ok.stderr
    role = json.loads(ok.stdout)["roles"]["code-reviewer"]
    assert role["model"] == "medium" and role["family"] == "gemini-4-hydrogen"
    raw = yaml.safe_load((repo / ".factory/factory.yaml").read_text(encoding="utf-8"))
    raw["model_routing"] = {"code-reviewer": dict(LEGACY_CROSS_MODEL_REVIEWER)}
    (repo / ".factory/factory.yaml").write_text(yaml.safe_dump(raw), encoding="utf-8")
    bad = subprocess.run([*cli, "--role", "code-reviewer"], capture_output=True, text=True, check=False)
    assert bad.returncode == 1 and "ADR-025" in bad.stdout + bad.stderr

    # Shared persistent inference project support: declarative prereqs.yaml rule + INV-18 --principal-filter.
    when = {"not_nonempty_flag": "existing_inference_predict_role_id"}
    assert matches_prereq_when(when, {"existing_inference_predict_role_id": ""}) is True
    assert matches_prereq_when(when, {"existing_inference_predict_role_id": "vertexInferencePredict"}) is False
    assert "existing_inference_predict_role_id" in (REPO_ROOT / "deploy/01-landing-zone/iam_inference.tf").read_text(encoding="utf-8")
    scoped, other = split_scoped_principals(
        [{"principal": "q05-worker@inf.iam.gserviceaccount.com"}, {"principal": "sibling-worker@inf.iam.gserviceaccount.com"}, {"principal": None}],
        ("q05-",),
    )
    assert len(scoped) == 2 and len(other) == 1


@pytest.mark.regression("Q04-B-F3")
def test_renderer_canary_scaffolds_and_shallow_import(tmp_path) -> None:
    """Locks Stage 03 renderer drift check, L1 canary, zero-hardcode scaffolds, and shallow import."""
    aliases = load_model_catalog()["tier_aliases"]
    assert check_alias_table_drift("antigravity", dict(aliases["antigravity"])) is None
    drifted = {**aliases["antigravity"], "large": "gemini-5-other-medium"}
    assert "Refresh compat.yaml" in str(check_alias_table_drift("antigravity", drifted))

    renderer = _load_module("harness_renderer_adr025", "deploy/03-hub-bootstrap/lib/harness_renderer.py")
    base = tmp_path / "base.yaml"
    image = "us-central1-docker.pkg.dev/demo/repo/sw-antigravity@sha256:" + ("b" * 64)
    src = REPO_ROOT / "core-gcp-fde/harness-configs/antigravity-vertex.yaml"
    base.write_text(yaml.safe_dump({"harness": "antigravity", "model_aliases": drifted}), encoding="utf-8")
    with pytest.raises(ValueError, match="ADR-025"):
        renderer.render_harness_config(src, tmp_path / "bad.yaml", "demo-inf", "global", "global", image, base)

    from canaries.scion.check_cli_contract import check_contract_snapshot

    snapshot = REPO_ROOT / "canaries/scion/scion_v0.4.0_cli_contract.json"
    contract = REPO_ROOT / "canaries/scion/cli_contract.json"
    assert check_contract_snapshot(snapshot, contract, compat_path=REPO_ROOT / "compat.yaml") == []

    for pack in PACKS:
        factory = yaml.safe_load((REPO_ROOT / f"packs/{pack}/repo-scaffold/.factory/factory.yaml").read_text(encoding="utf-8"))
        assert validate_factory_routing(factory) == [], pack
        assert describe_spawn_routing(factory, "code-reviewer")["roles"]["code-reviewer"]["model"] == "medium", (
            f"{pack} scaffold must use tier, not hardcoded model ID"
        )
        assert "factory_onboard.py routing" in (REPO_ROOT / f"packs/{pack}/templates/coordinator/delta.md").read_text(encoding="utf-8")

    shallow = tmp_path / "model_family.py"
    shutil.copy2(REPO_ROOT / "scripts/lib/model_family.py", shallow)
    res = subprocess.run([sys.executable, "-c", "import model_family as m; print(m.model_family('gemini-4-neon-high'))"], cwd=tmp_path, capture_output=True, text=True, check=False)
    assert res.returncode == 0 and res.stdout.strip() == "gemini-4-neon"


@pytest.mark.regression("Q05-F1")
def test_post_hub_doctor_handles_shared_inference_predict_role_id() -> None:
    """Locks post-hub doctor custom-role check when landing-zone outputs expose inference_predict_role_id (Q05-F1)."""
    from scripts.lib.doctor_gcp import check_post_hub_readiness

    def _fake_run(cmd: list[str]) -> tuple[int, str, str]:
        if "auth" in cmd and "list" in cmd:
            return 0, "op@example.com\n", ""
        if "print-access-token" in cmd:
            return 0, "tok\n", ""
        if "roles" in cmd and "list" in cmd:
            return 0, "projects/shared-inf/roles/vertexInferencePredict\nprojects/shared-inf/roles/customPredictRole\n", ""
        return 0, "", ""

    base_plan = {
        "identity": {"name_prefix": "q05-fac"},
        "apis_by_project": {},
        "service_accounts": [],
        "custom_roles": [{"project_var": "inference_project_id", "role_id": "vertexInferencePredict"}],
        "finops_and_licensing": {"model_garden_partner_opt_in": True},
    }
    for role_id in ("vertexInferencePredict", "customPredictRole"):
        lz = {
            "hub_project_id": {"value": "ephem-hub"},
            "inference_project_id": {"value": "shared-inf"},
            "name_prefix": {"value": "q05-fac"},
            "inference_predict_role_id": {"value": f"projects/shared-inf/roles/{role_id}"},
        }
        checks = check_post_hub_readiness(
            lz,
            base_plan,
            run_fn=_fake_run,
            http_post_fn=lambda u, h, p: (400, {"type": "error", "error": {"type": "invalid_request_error"}}),
        )
        by_name = {c["name"]: c for c in checks}
        assert by_name["post_hub_roles:shared-inf"]["status"] == "pass"
        assert by_name["post_hub_model_garden"]["status"] == "pass"


@pytest.mark.regression("Q05-F3")
def test_onboard_default_pack_version_matches_compat_yaml(tmp_path: pathlib.Path) -> None:
    """Locks default_pack_version parity against root compat.yaml and fail-closed error when missing (Q05-F3, INV-24)."""
    from scripts.lib.compat_checks import resolve_pack_compat
    from scripts.lib.onboard_questions import build_draft_profile
    from scripts.lib.onboard_roles import default_pack_version

    root_compat = yaml.safe_load((REPO_ROOT / "compat.yaml").read_text(encoding="utf-8"))
    for pack in ("adk", "gecx", "generic"):
        compat = resolve_pack_compat(root_compat, pack)
        expected = str(compat["pack_version"])
        assert default_pack_version(pack) == expected
        draft = build_draft_profile({"repo_path": f"/tmp/{pack}-demo", "stacks": [pack]}, pack=pack)
        assert draft["pack_version"] == expected

    with pytest.raises(FileNotFoundError, match="Cannot resolve pack_version"):
        default_pack_version("generic", repo_root=tmp_path)


@pytest.mark.regression("INV-24")
def test_stage03_and_model_family_resolve_claude_from_compat_without_hardcoding(tmp_path: pathlib.Path) -> None:
    """Locks INV-24 zero-hardcode model IDs across Stage 03 parser, lifecycle shell, and model_family fallback."""
    import ast as py_ast
    import re as py_re

    concrete_model_re = py_re.compile(r"\b(?:claude-(?:opus|sonnet|haiku|fable)-\d|gemini-\d-[a-z]+)")
    # Verify non-docstring Python code and Stage 03 Bash never hardcode concrete model IDs.
    for rel_py in ("scripts/lib/model_family.py", "deploy/03-hub-bootstrap/lib/hub_project_parser.py"):
        tree = py_ast.parse((REPO_ROOT / rel_py).read_text(encoding="utf-8"))
        # Exclude module and function docstrings where illustrative examples may appear.
        doc_ids: set[int] = set()
        for node in py_ast.walk(tree):
            if isinstance(node, (py_ast.Module, py_ast.FunctionDef, py_ast.AsyncFunctionDef, py_ast.ClassDef)):
                if node.body and isinstance(node.body[0], py_ast.Expr) and isinstance(node.body[0].value, py_ast.Constant):
                    doc_ids.add(id(node.body[0].value))
        for node in py_ast.walk(tree):
            if isinstance(node, py_ast.Constant) and isinstance(node.value, str) and id(node) not in doc_ids:
                assert not concrete_model_re.search(node.value), f"{rel_py} hardcodes model literal: {node.value!r}"

    lifecycle_sh = (REPO_ROOT / "deploy/03-hub-bootstrap/lib/hub_lifecycle.sh").read_text(encoding="utf-8")
    assert not concrete_model_re.search(lifecycle_sh), "hub_lifecycle.sh must resolve Claude model from compat.yaml."

    expected_claude = resolve_claude_review_model()
    parser = _load_module("parse_hub_project_inv24_zero_hardcode", "deploy/03-hub-bootstrap/parse_hub_project.py")
    env_out = parser.render_cfg_shell_env(
        {}, keys=["CFG_CLAUDE_REVIEW_MODEL", "CFG_CLAUDE_MODEL_GARDEN_URL"]
    )
    assert f"CFG_CLAUDE_REVIEW_MODEL={expected_claude}" in env_out
    assert f"/model-garden/{expected_claude}" in env_out

    # When compat.yaml lacks claude tier_aliases, resolve_claude_review_model fails closed and guidance stays generic.
    empty_compat = tmp_path / "compat.yaml"
    empty_compat.write_text("models:\n  tier_aliases: {}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="INV-24"):
        resolve_claude_review_model(empty_compat)
    fallback_guide = claude_enablement_guidance("inf-proj", compat_path=empty_compat)
    assert not concrete_model_re.search(fallback_guide["model_id"])
    assert "model-garden?project=inf-proj" in fallback_guide["console_url"]
