"""Cross-model review premise: model-family gate, reviewer pin, and spawn resolver (ADR-025, INV-24).

These tests lock Q04-B-F3. In Q-04 the `cross-model` preset routed the developer to
`extra-large` and the reviewers to `large`. Scion resolves both tiers to one model family,
so the author and the reviewer shared a family while the profile claimed diversity.
"""
from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
from typing import Any

import pytest
import yaml

from scripts.lib.model_family import (
    check_alias_table_drift,
    check_review_diversity,
    default_reviewer_model,
    load_model_catalog,
    model_family,
    resolve_model,
)
from scripts.lib.model_routing import (
    LEGACY_CROSS_MODEL_REVIEWER,
    build_default_harnesses_and_routing,
    describe_spawn_routing,
    upgrade_legacy_reviewer_specs,
    validate_factory_routing,
)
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


@pytest.mark.regression("Q04-B-F3")
def test_family_normalization_and_pinned_alias_resolution() -> None:
    """Locks the family rule and tier resolution through compat.yaml models.tier_aliases."""
    assert model_family("gemini-4-neon-high") == model_family("gemini-4-neon-medium") == "gemini-4-neon"
    assert model_family("gemini-4-carbon-high") == "gemini-4-carbon"
    assert model_family("claude-opus-5-5") == "claude-opus"
    assert model_family("publishers/google/models/gemini-2.5-pro@001") == "gemini-2.5-pro"
    assert model_family("gemini-2.5-flash-preview-05-20") == "gemini-2.5-flash"

    aliases = load_model_catalog()["tier_aliases"]
    for harness in ("antigravity", "claude"):
        assert sorted(aliases[harness]) == sorted(TIERS)
    xl = resolve_model({"harness": "antigravity-vertex", "model": "xl"}, "antigravity-vertex", aliases)
    large = resolve_model({"harness": "antigravity-vertex", "model": "large"}, "antigravity-vertex", aliases)
    assert xl["family"] == large["family"], "Q04-B-F3: upstream maps both large tiers to one family"

    with pytest.raises(ValueError, match="no mapping"):
        resolve_model({"harness": "antigravity-vertex", "model": "large"}, "antigravity-vertex", {})
    with pytest.raises(ValueError, match="does not match harness"):
        resolve_model({"harness": "antigravity-vertex", "model": "claude-opus-5-5"}, "antigravity-vertex", aliases)
    with pytest.raises(ValueError, match="unknown harness"):
        resolve_model({"harness": "codex", "model": "large"}, "antigravity-vertex", aliases)


@pytest.mark.regression("Q04-B-F3")
def test_cross_model_preset_pins_reviewer_and_gate_rejects_same_family() -> None:
    """Locks the Day-1 preset (reviewer pin from compat.yaml) and the fail-closed collision gate."""
    _, routing = build_default_harnesses_and_routing("cross-model")
    reviewer = default_reviewer_model()
    assert routing["code-reviewer"]["model"] == routing["security-auditor"]["model"] == reviewer
    assert routing["developer"]["model"] == "extra-large", "authors keep auto-evolving tiers"
    assert model_family(reviewer) != "gemini-4-neon"

    with pytest.raises(ValueError, match="ADR-025") as exc:
        build_default_harnesses_and_routing("cross-model", raw_routing={"code-reviewer": dict(LEGACY_CROSS_MODEL_REVIEWER)})
    assert "gemini-4-neon-medium" in str(exc.value) and "model_routing.developer" in str(exc.value)

    same_family_id = {"harness": "antigravity-vertex", "model": "gemini-4-neon-low", "thinking_level": 25}
    with pytest.raises(ValueError, match="same family"):
        build_default_harnesses_and_routing("cross-model", raw_routing={"security-auditor": same_family_id})

    # An explicit override from another family passes, and so does a tier of another family.
    other = {"harness": "antigravity-vertex", "model": "medium", "thinking_level": 50}
    _, ok = build_default_harnesses_and_routing("cross-model", raw_routing={"code-reviewer": other})
    assert ok["code-reviewer"] == other

    # A developer override into the reviewer family is a collision too.
    dev_carbon = {"harness": "antigravity-vertex", "model": reviewer, "thinking_level": 100}
    with pytest.raises(ValueError, match="model_routing.developer"):
        build_default_harnesses_and_routing("cross-model", raw_routing={"developer": dev_carbon})


@pytest.mark.regression("Q04-B-F3")
def test_cross_vendor_gate_and_single_family_opt_out() -> None:
    """Locks the vendor rule for cross-vendor and the explicit single-family opt-out."""
    _, routing = build_default_harnesses_and_routing("cross-vendor", raw_harnesses={"claude_model_garden_enabled": True})
    assert routing["code-reviewer"]["harness"] == "claude-vertex"

    gemini_reviewer = {"harness": "antigravity-vertex", "model": default_reviewer_model(), "thinking_level": 100}
    with pytest.raises(ValueError, match="vendor google"):
        build_default_harnesses_and_routing(
            "cross-vendor",
            raw_harnesses={"claude_model_garden_enabled": True},
            raw_routing={"code-reviewer": gemini_reviewer},
        )

    same = {"harness": "antigravity-vertex", "model": "extra-large"}
    single = {"default": same, "developer": same, "code-reviewer": same, "security-auditor": same}
    assert check_review_diversity("single-family", {"default": "antigravity-vertex"}, single) == []
    assert check_review_diversity("cross-model", {"default": "antigravity-vertex"}, {"default": same})


@pytest.mark.regression("Q04-B-F3")
def test_legacy_upgrade_validator_and_stage03_parser_fail_closed(tmp_path) -> None:
    """Locks re-emit upgrades of untouched legacy presets and the shared Stage 03 / validate gate."""
    legacy = {"code-reviewer": dict(LEGACY_CROSS_MODEL_REVIEWER), "security-auditor": dict(LEGACY_CROSS_MODEL_REVIEWER)}
    upgraded, notes = upgrade_legacy_reviewer_specs("cross-model", legacy)
    assert {spec["model"] for spec in upgraded.values()} == {default_reviewer_model()}
    assert len(notes) == 2 and all("ADR-025" in n for n in notes)
    custom = {"code-reviewer": {"harness": "antigravity-vertex", "model": "large", "thinking_level": 50}}
    assert upgrade_legacy_reviewer_specs("cross-model", custom) == (custom, [])
    assert upgrade_legacy_reviewer_specs("cross-vendor", legacy) == (legacy, [])

    assert validate_factory_routing({"diversity_profile": "cross-model"}) == []
    errors = validate_factory_routing({"diversity_profile": "cross-model", "model_routing": legacy})
    assert len(errors) == 2 and all("ADR-025" in e for e in errors)

    parser = _load_module("parse_hub_project_adr025", "deploy/03-hub-bootstrap/parse_hub_project.py")
    repo = tmp_path / "repo"
    (repo / ".factory").mkdir(parents=True)
    cfg = {
        "schema_version": "1", "pack": "adk", "pack_version": "0.8.0", "mode": "sandbox-direct",
        "diversity_profile": "cross-model", "overlay_skills": [],
        "limits": {"default_max_duration": "2h", "default_max_turns": 60, "auto_suspend_idle": True},
    }
    (repo / ".factory/hub-project.yaml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
    assert parser.parse_hub_project(repo, expected_pack="adk")["diversity_profile"] == "cross-model"
    (repo / ".factory/hub-project.yaml").write_text(yaml.safe_dump({**cfg, "model_routing": legacy}), encoding="utf-8")
    with pytest.raises(ValueError, match="ADR-025"):
        parser.parse_hub_project(repo, expected_pack="adk")


@pytest.mark.regression("Q04-B-F3")
def test_spawn_resolver_cli_gives_exact_models_and_blocks_collisions(tmp_path) -> None:
    """Locks `factory_onboard.py routing`, which coordinators call before every spawn."""
    repo = tmp_path / "repo"
    (repo / ".factory").mkdir(parents=True)
    shutil.copy2(REPO_ROOT / "packs/generic/repo-scaffold/.factory/factory.yaml", repo / ".factory/factory.yaml")
    raw = yaml.safe_load((repo / ".factory/factory.yaml").read_text(encoding="utf-8"))
    table = describe_spawn_routing(raw)["roles"]
    assert table["code-reviewer"]["family"] != table["developer"]["family"]
    assert describe_spawn_routing(raw, "test-engineer")["roles"]["test-engineer"]["source"] == "default"

    cli = [sys.executable, str(REPO_ROOT / "core-gcp-fde/scripts/factory_onboard.py"), "routing", "--repo", str(repo)]
    ok = subprocess.run([*cli, "--role", "code-reviewer"], capture_output=True, text=True, check=False)
    assert ok.returncode == 0, ok.stderr
    role = json.loads(ok.stdout)["roles"]["code-reviewer"]
    assert role["model"] == default_reviewer_model() and role["harness"] == "antigravity-vertex"

    raw["model_routing"] = {"code-reviewer": dict(LEGACY_CROSS_MODEL_REVIEWER)}
    (repo / ".factory/factory.yaml").write_text(yaml.safe_dump(raw), encoding="utf-8")
    bad = subprocess.run([*cli, "--role", "code-reviewer"], capture_output=True, text=True, check=False)
    assert bad.returncode == 1 and "ADR-025" in bad.stdout + bad.stderr


@pytest.mark.regression("Q04-B-F3")
def test_renderer_and_canary_reject_alias_drift(tmp_path) -> None:
    """Locks the Stage 03 renderer drift check and the offline snapshot canary."""
    aliases = load_model_catalog()["tier_aliases"]
    assert check_alias_table_drift("antigravity", dict(aliases["antigravity"])) is None
    drifted = {**aliases["antigravity"], "large": "gemini-5-other-medium"}
    assert "Refresh compat.yaml" in str(check_alias_table_drift("antigravity", drifted))

    renderer = _load_module("harness_renderer_adr025", "deploy/03-hub-bootstrap/lib/harness_renderer.py")
    base = tmp_path / "base.yaml"
    image = "us-central1-docker.pkg.dev/demo/repo/sw-antigravity@sha256:" + ("b" * 64)
    src = REPO_ROOT / "core-gcp-fde/harness-configs/antigravity-vertex.yaml"
    base.write_text(yaml.safe_dump({"harness": "antigravity", "model_aliases": dict(aliases["antigravity"])}), encoding="utf-8")
    renderer.render_harness_config(src, tmp_path / "ok.yaml", "demo-inf", "global", "global", image, base)
    assert yaml.safe_load((tmp_path / "ok.yaml").read_text(encoding="utf-8"))["model_aliases"] == aliases["antigravity"]
    base.write_text(yaml.safe_dump({"harness": "antigravity", "model_aliases": drifted}), encoding="utf-8")
    with pytest.raises(ValueError, match="ADR-025"):
        renderer.render_harness_config(src, tmp_path / "bad.yaml", "demo-inf", "global", "global", image, base)

    from canaries.scion.check_cli_contract import check_contract_snapshot

    snapshot = REPO_ROOT / "canaries/scion/scion_v0.4.0-preview.5_cli_contract.json"
    contract = REPO_ROOT / "canaries/scion/cli_contract.json"
    assert check_contract_snapshot(snapshot, contract, compat_path=REPO_ROOT / "compat.yaml") == []
    stale = tmp_path / "compat.yaml"
    compat = yaml.safe_load((REPO_ROOT / "compat.yaml").read_text(encoding="utf-8"))
    compat["models"]["tier_aliases"]["antigravity"]["large"] = "gemini-4-carbon-medium"
    stale.write_text(yaml.safe_dump(compat), encoding="utf-8")
    assert any("Refresh compat.yaml" in e for e in check_contract_snapshot(snapshot, contract, compat_path=stale))


@pytest.mark.regression("Q04-B-F3")
def test_scaffolds_image_and_spawn_rules_carry_the_premise(tmp_path) -> None:
    """Locks scaffold reviewer pins, the in-image compat.yaml, spawn rules, and shallow imports."""
    reviewer = default_reviewer_model()
    for pack in PACKS:
        hub = yaml.safe_load((REPO_ROOT / f"packs/{pack}/repo-scaffold/.factory/hub-project.yaml").read_text(encoding="utf-8"))
        assert validate_factory_routing(hub) == [], pack
        assert hub["model_routing"]["code-reviewer"]["model"] == reviewer, pack
        factory = yaml.safe_load((REPO_ROOT / f"packs/{pack}/repo-scaffold/.factory/factory.yaml").read_text(encoding="utf-8"))
        assert validate_factory_routing(factory) == [], pack

    base_df = (REPO_ROOT / "core-gcp-fde/images/base.Dockerfile").read_text(encoding="utf-8")
    assert 'COPY compat.yaml "${GCP_FDE_DIR}/compat.yaml"' in base_df

    deltas = [REPO_ROOT / f"packs/{p}/templates/coordinator/delta.md" for p in PACKS]
    deltas += [REPO_ROOT / f"packs/{p}/templates/eng-manager/delta.md" for p in PACKS]
    for delta in deltas:
        assert "factory_onboard.py routing" in delta.read_text(encoding="utf-8"), delta
    guardrails = (REPO_ROOT / "core-gcp-fde/skills/gcp-fde-guardrails/SKILL.md").read_text(encoding="utf-8")
    assert "model family" in guardrails and "factory_onboard.py routing" in guardrails

    # AGENTS.md rule 4: a shallow copy of the module must import without IndexError.
    shallow = tmp_path / "model_family.py"
    shutil.copy2(REPO_ROOT / "scripts/lib/model_family.py", shallow)
    probe = "import model_family as m; print(m.find_compat_path()); print(m.model_family('gemini-4-neon-high'))"
    res = subprocess.run([sys.executable, "-c", probe], cwd=tmp_path, capture_output=True, text=True, check=False)
    assert res.returncode == 0, res.stderr
    assert res.stdout.splitlines()[-1] == "gemini-4-neon"
