"""Parity, prerequisite generator, and multi-mode doctor regression tests for Issue #6."""
from __future__ import annotations

import http.client
import json
import os
import pathlib
import re
import subprocess
import sys
import urllib.error
from typing import Any

import pytest

from scripts.lib.doctor import run_doctor
from scripts.lib.doctor_probes import default_http_post
from scripts.lib.gcp_org_policies import ENTERPRISE_ORG_POLICIES
from scripts.lib.onboard_summary import build_blueprint_summary, render_blueprint_markdown
from scripts.lib.prereqs_generator import (
    generate_prereqs_plan,
    load_prereqs_catalog,
    matches_prereq_when,
    parse_github_slug,
)
from scripts.lib.prereqs_renderer import build_summary_gcp_prerequisites, render_access_request_markdown, write_prereqs_bundle
from scripts.lib.prereqs_tfvars import default_prefix
from scripts.lib.sanitizer import scan_text_for_leaks
from tests.helpers.fake_cli import create_fake_scion
from tests.helpers.paths import REPO_ROOT


def _assert_readonly_gcloud_commands(commands: list[list[str]]) -> None:
    """Asserts every invoked external CLI command is strictly read-only."""
    allowed_gcloud = (
        ("auth", "list"),
        ("auth", "print-access-token"),
        ("services", "list"),
        ("resource-manager", "org-policies", "describe"),
        ("org-policies", "describe"),
        ("iam", "service-accounts", "list"),
        ("iam", "roles", "list"),
    )
    for cmd in commands:
        exe = pathlib.Path(cmd[0]).name
        if "scion" in exe:
            assert cmd[1] in ("version", "doctor")
            continue
        assert exe == "gcloud"
        sub = [arg for arg in cmd[1:] if not arg.startswith("-")]
        assert any(tuple(sub[: len(pfx)]) == pfx for pfx in allowed_gcloud), f"Non-read-only gcloud cmd: {cmd}"


@pytest.mark.regression("ISSUE-6")
def test_terraform_catalog_prereqs_and_docs_parity() -> None:
    """Verifies every Stage 01 API, SA, Custom Role table count, and Stage 02 var parity against docs."""
    cat = load_prereqs_catalog(REPO_ROOT)
    assert len(cat["service_accounts"]) == 12
    assert len(cat["custom_roles"]) == 8

    req_doc = (REPO_ROOT / "docs" / "CUSTOMER_LANDING_ZONE_REQUIREMENTS.md").read_text(encoding="utf-8")
    sec3 = req_doc.split("\n## 3.")[1].split("\n## 4.")[0]
    documented_apis = set(re.findall(r"`([a-z0-9-]+)`", sec3))
    all_tf_apis: set[str] = set()
    for sec in cat["apis"].values():
        all_tf_apis.update(sec.get("base") or [])
        for br in sec.get("conditional") or []:
            all_tf_apis.update(br.get("apis") or [])
    all_tf_short = {api.removesuffix(".googleapis.com") for api in all_tf_apis}
    assert all_tf_short.issubset(documented_apis), f"Missing APIs in Section 3: {sorted(all_tf_short - documented_apis)}"

    emitted_apis: set[str] = set()
    for pack, deploy_target in (("gecx", "ces"), ("adk", "agent-engine"), ("generic", "cloud-run")):
        plan = generate_prereqs_plan(
            REPO_ROOT,
            {"pack": pack, "mode": "sandbox-direct", "deploy_target": deploy_target, "intake": {"enabled": True, "provider": "github"}},
            runtime="lite-vm",
            enable_scheduled_janitor=True,
        )
        for lst in plan["apis_by_project"].values():
            emitted_apis.update(lst)
        assert set(cat["stage01_variables"]).issubset(set(plan["all_stage01_variables"]))
    assert all_tf_apis.issubset(emitted_apis)

    for sa in cat["service_accounts"]:
        acc_token = sa["account_id"].replace("${var.name_prefix}", "<prefix>")
        assert f"`{acc_token}@`" in req_doc or f"`{acc_token}`" in req_doc, f"SA {acc_token} missing"

    sec4 = req_doc.split("\n## 4.")[1].split("\n## 5.")[0]
    role_row_counts = {
        m.group(1): int(m.group(2))
        for m in re.finditer(r"^\|\s*\*\*`([a-zA-Z0-9_]+)`\*\*\s*\|[^|]*\|[^|]*\*\*(\d+)\*\*", sec4, re.M)
    }
    for role in cat["custom_roles"]:
        assert role["role_id"] in role_row_counts, f"Role {role['role_id']} missing in Section 4.1 table"
        assert role_row_counts[role["role_id"]] == role["permission_count"], f"Count mismatch for {role['role_id']}"

    assert f"até {len(ENTERPRISE_ORG_POLICIES)}" in req_doc
    for pol in ENTERPRISE_ORG_POLICIES:
        if not pol.compatible_by_design:
            assert pol.constraint in req_doc

    for md_path in [*sorted((REPO_ROOT / "docs").glob("*.md")), *sorted((REPO_ROOT / "deploy").glob("*.md"))]:
        assert not re.search(r"iam\.tf:\d+", md_path.read_text(encoding="utf-8"))
    for doc_rel in ("docs/HANDS_ON_WALKTHROUGH.md", "docs/PLATFORM_HUB_SETUP.md", "deploy/README.md", "docs/gcp-factory-architectures.html"):
        assert "v0.4.0-preview.4" not in (REPO_ROOT / doc_rel).read_text(encoding="utf-8")


@pytest.mark.regression("ISSUE-6")
def test_contrasting_prereqs_and_existing_hub_protection(tmp_path: pathlib.Path) -> None:
    """Tests greenfield vs lean generic vs shared-hub non-destructive bundles and Stage 02 completeness."""
    lean_plan = generate_prereqs_plan(REPO_ROOT, {"slug": "lean-cli", "pack": "generic", "mode": "ci-only", "deploy_target": "none", "git_support_tier": "best_effort"})
    assert lean_plan["stage01_toggles"]["enable_sandbox_project"] is False
    assert lean_plan["github_ci"] is None
    lean_md = render_access_request_markdown(lean_plan)
    assert ";" not in lean_md
    assert "Model Garden Partner Opt-In" not in lean_md

    full_profile = {
        "schema_version": "2", "slug": "adk-ent", "pack": "adk", "mode": "sandbox-direct",
        "deploy_target": "agent-engine", "diversity_profile": "cross-vendor", "existing_hub": False,
        "harnesses": {"claude_model_garden_enabled": True}, "intake": {"enabled": True, "provider": "github"},
    }
    full_plan = generate_prereqs_plan(REPO_ROOT, full_profile, enable_scheduled_janitor=True, github_repo="acme/agent-repo")
    ff = full_plan["stage01_toggles"]
    assert ff["enable_gecx_sandbox_roles"] is False
    assert ff["enable_adk_sandbox_roles"] is True
    assert "enable_budget_pubsub_topic" not in ff
    assert full_plan["finops_and_licensing"]["native_token_budgets_guidance"] is True
    assert {p["constraint"] for p in full_plan["org_policies"]} >= {"vertexai.allowedModels", "vertexai.allowedPartnerModelFeatures"}

    written = write_prereqs_bundle(full_plan, tmp_path / "fresh")
    assert len(written) == 3
    s01 = (tmp_path / "fresh" / "stage01.suggested.tfvars").read_text(encoding="utf-8")
    assert 'packs                        = ["adk"]' in s01
    s02_lite = (tmp_path / "fresh" / "stage02.suggested.tfvars").read_text(encoding="utf-8")
    for key in (*full_plan["stage02_required_variables"], "name_prefix", "region", "zone", "delta_watcher_image", "scheduled_janitor_image"):
        assert f"{key} " in s02_lite or f"{key}=" in s02_lite

    full_md = render_access_request_markdown(full_plan)
    assert ";" not in full_md
    assert "vertexai.allowedModels" in full_md
    assert scan_text_for_leaks(full_md, "gcp-access-request.md") == []

    # H2: existing_hub must never emit name_prefix, github_repository =, = false toggles, or stage02.suggested.tfvars.
    shared_profile = {**full_profile, "existing_hub": True, "slug": "svc-b"}
    shared_plan = generate_prereqs_plan(REPO_ROOT, shared_profile, github_repo="acme/svc-b")
    shared_dir = tmp_path / "shared"
    write_prereqs_bundle(shared_plan, shared_dir)
    assert (shared_dir / "stage01.delta.tfvars").is_file()
    assert not (shared_dir / "stage02.suggested.tfvars").exists()
    for tf_file in shared_dir.glob("*.tfvars"):
        txt = tf_file.read_text(encoding="utf-8")
        assert "= false" not in txt
        assert "name_prefix =" not in txt
        assert "github_repository =" not in txt
        assert 'Ensure "adk" is included in Stage 01 packs' in txt

    summary = build_blueprint_summary(full_profile)
    assert "(defaults: runtime=lite-vm, janitor=on-with-sandbox)" in "\n".join(summary["gcp_prerequisites"]["compact_lines"])
    assert "GCP Landing Zone & Access Delta" in render_blueprint_markdown(summary)


@pytest.mark.regression("ISSUE-6")
def test_doctor_modes_a_b_c_read_only_h3_h6_m5_m9(tmp_path: pathlib.Path) -> None:
    """Verifies Mode A/B/C read-only command safety, REST IAM, value-aware Org Policies, H3, and H6."""
    fake_scion = create_fake_scion(tmp_path / "bin", version="v0.4.0")
    recorded_cmds: list[list[str]] = []

    def fake_mode_a(cmd: list[str]) -> tuple[int, str, str]:
        recorded_cmds.append(cmd)
        if cmd[-1] == "version":
            return 0, "scion v0.4.0", ""
        if "doctor" in cmd:
            return 0, json.dumps({"formatVersion": 2, "status": "pass"}), ""
        if "auth" in cmd and "list" in cmd:
            return 0, "secops@example.com\n", ""
        if "auth" in cmd and "print-access-token" in cmd:
            return 0, "dummy-access-token\n", ""
        if "services" in cmd and "list" in cmd:
            return 0, "serviceusage.googleapis.com\ncloudresourcemanager.googleapis.com\niam.googleapis.com\n", ""
        if "iam.allowedPolicyMemberDomains" in cmd:
            return 0, json.dumps({"listPolicy": {"allowedValues": ["C0123"]}}), ""
        if "gcp.resourceLocations" in cmd:
            return 0, json.dumps({"listPolicy": {"allowedValues": ["in:us-locations"]}}), ""
        if "compute.trustedImageProjects" in cmd:
            return 0, json.dumps({"listPolicy": {"allowedValues": ["projects/ubuntu-os-cloud"]}}), ""
        if "vertexai.allowedModels" in cmd:
            return 1, "", "PERMISSION_DENIED"
        if "org-policies" in cmd:
            return 0, json.dumps({}), ""
        return 0, "", ""

    def fake_http_post(url: str, headers: dict[str, str], payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        assert headers["Authorization"] == "Bearer dummy-access-token"
        if "/projects/hub-proj-01:testIamPermissions" in url:
            assert "compute.networks.create" in payload["permissions"]
            return 200, {"permissions": ["resourcemanager.projects.setIamPolicy"]}
        if "/projects/inf-proj-01:testIamPermissions" in url:
            return 200, {"permissions": list(payload["permissions"])}
        return 403, {"status": "PERMISSION_DENIED", "error": "denied"}

    prof_a = tmp_path / "prof-a.yaml"
    prof_a.write_text("schema_version: '2'\nslug: demo-a\npack: adk\nmode: sandbox-direct\ndeploy_target: agent-engine\ndiversity_profile: cross-vendor\n", encoding="utf-8")
    rep_a = run_doctor(REPO_ROOT, mode="pre-hub", hub_project="hub-proj-01", inference_project="inf-proj-01", sandbox_project="sbx-proj-01", profile_path=prof_a, scion_bin=str(fake_scion), run_fn=fake_mode_a, http_post_fn=fake_http_post)
    _assert_readonly_gcloud_commands(recorded_cmds)
    by_a = {c["name"]: c for c in rep_a["checks"]}
    assert by_a["caller_bootstrap_iam:hub-proj-01"]["status"] == "warn"
    assert by_a["caller_bootstrap_iam:inf-proj-01"]["status"] == "pass"
    assert "PERMISSION_DENIED" in by_a["caller_bootstrap_iam:sbx-proj-01"]["detail"]
    assert "caller_billing_budget_iam" not in by_a
    # M9: allowlists already permitting US/ubuntu must pass and NOT appear in tfvars_adjustments.
    assert by_a["org_policy:hub-proj-01:gcp.resourceLocations"]["status"] == "pass"
    assert by_a["org_policy:hub-proj-01:compute.trustedImageProjects"]["status"] == "pass"
    assert by_a["org_policy:inf-proj-01:vertexai.allowedModels"]["status"] == "warn"
    assert "enable_budget_pubsub_topic = false" not in rep_a.get("tfvars_adjustments", [])

    # L5 & M3: 1-project via --gcp-project without profile omits cross_project and skips profile-dependent policies.
    rep_1p = run_doctor(REPO_ROOT, mode="pre-hub", gcp_project="solo-proj-01", scion_bin=str(fake_scion), run_fn=fake_mode_a, http_post_fn=lambda *_: (200, {"permissions": list(["resourcemanager.projects.setIamPolicy", "iam.serviceAccounts.create", "iam.roles.create", "serviceusage.services.enable", "compute.networks.create", "compute.firewalls.create", "artifactregistry.repositories.create", "storage.buckets.create", "pubsub.topics.create", "secretmanager.secrets.setIamPolicy"])}))
    by_1p = {c["name"]: c for c in rep_1p["checks"]}
    assert by_1p["org_policy_profile_dependent"]["status"] == "skip"
    assert not any("disableCrossProjectServiceAccountUsage" in k for k in by_1p)

    # Mode B (M2 null JSON + H6 explicit --no-github-wif skipping post_hub_wif).
    lz_path = tmp_path / "lz.json"
    lz_path.write_text(json.dumps({
        "hub_project_id": {"value": "hub-proj-01"}, "inference_project_id": {"value": "inf-proj-01"},
        "sandbox_project_id": {"value": "sbx-proj-01"}, "name_prefix": {"value": "fac-01"},
        "github_wif_provider_name": {"value": None},
    }), encoding="utf-8")
    prof_b = tmp_path / "b.yaml"
    prof_b.write_text("schema_version: '2'\nslug: b-lite\npack: generic\nmode: sandbox-direct\ndeploy_target: cloud-run\n", encoding="utf-8")

    def fake_mode_b(cmd: list[str]) -> tuple[int, str, str]:
        recorded_cmds.append(cmd)
        if cmd[-1] == "version":
            return 0, "scion v0.4.0", ""
        if "doctor" in cmd:
            return 0, json.dumps({"formatVersion": 2, "status": "pass"}), ""
        if "auth" in cmd and "list" in cmd:
            return 0, "ops@example.com\n", ""
        if "services" in cmd:
            return 0, "\n".join([
                "compute.googleapis.com", "oslogin.googleapis.com", "run.googleapis.com", "iap.googleapis.com",
                "artifactregistry.googleapis.com", "secretmanager.googleapis.com", "cloudbuild.googleapis.com",
                "storage.googleapis.com", "pubsub.googleapis.com", "billingbudgets.googleapis.com", "iam.googleapis.com",
                "policytroubleshooter.googleapis.com", "cloudresourcemanager.googleapis.com", "iamcredentials.googleapis.com",
                "logging.googleapis.com", "monitoring.googleapis.com", "cloudtrace.googleapis.com", "telemetry.googleapis.com",
                "apphub.googleapis.com", "aiplatform.googleapis.com", "serviceusage.googleapis.com", "agentregistry.googleapis.com",
            ]), ""
        if "service-accounts" in cmd:
            return 0, "\n".join([
                "fac-01-hub@hub-proj-01.iam.gserviceaccount.com", "fac-01-iap@hub-proj-01.iam.gserviceaccount.com",
                "fac-01-hub-admin@hub-proj-01.iam.gserviceaccount.com",
                "fac-01-builder@hub-proj-01.iam.gserviceaccount.com",
                "fac-01-coordinator@inf-proj-01.iam.gserviceaccount.com", "fac-01-worker@inf-proj-01.iam.gserviceaccount.com",
                "fac-01-deployer@sbx-proj-01.iam.gserviceaccount.com", "fac-01-eval@sbx-proj-01.iam.gserviceaccount.com",
                "fac-01-janitor@sbx-proj-01.iam.gserviceaccount.com", "fac-01-sbx-builder@sbx-proj-01.iam.gserviceaccount.com",
            ]), ""
        if "roles" in cmd:
            return 0, "\n".join([
                "projects/inf-proj-01/roles/vertexInferencePredict",
                "projects/sbx-proj-01/roles/sandboxEvaluatorPredict",
                "projects/sbx-proj-01/roles/sandboxJanitor",
            ]), ""
        return 0, "", ""

    recorded_cmds.clear()
    rep_b = run_doctor(REPO_ROOT, mode="post-hub", landing_zone_path=lz_path, profile_path=prof_b, enable_github_wif=False, scion_bin=str(fake_scion), run_fn=fake_mode_b)
    _assert_readonly_gcloud_commands(recorded_cmds)
    by_b = {c["name"]: c for c in rep_b["checks"]}
    assert by_b["post_hub_apis:hub"]["status"] == "pass"
    assert by_b["post_hub_apis:sandbox"]["status"] == "pass"
    assert by_b["post_hub_sas:hub-proj-01"]["status"] == "pass"
    assert by_b["post_hub_sas:sbx-proj-01"]["status"] == "pass"
    assert "post_hub_wif" not in by_b  # H6: explicit enable_github_wif=False skips post_hub_wif!

    # Mode C: H3 GECX on explicit generic-only Hub + M7 duplicate slug & harness collision + broken sibling warn.
    lz_path.write_text(json.dumps({"hub_project_id": {"value": "hub-proj-01"}, "inference_project_id": {"value": "inf-proj-01"}, "sandbox_project_id": {"value": "sbx-proj-01"}, "gecx_sandbox_roles_enabled": {"value": False}, "sandbox_artifact_registry_url": {"value": "us-central1-docker.pkg.dev/sbx-proj-01/sbx"}}), encoding="utf-8")
    mono = tmp_path / "mono"
    (mono / ".factory" / "svc-a").mkdir(parents=True)
    (mono / ".factory" / "svc-a" / "factory.yaml").write_text("schema_version: '2'\nslug: dup-slug\npack: generic\nmissing_binaries: [rg]\nmonorepo:\n  enabled: true\n  subdir: svc-a\n  agent_prefix: a\n", encoding="utf-8")
    (mono / ".factory" / "broken").mkdir(parents=True)
    (mono / ".factory" / "broken" / "factory.yaml").write_text("", encoding="utf-8")
    gecx_prof = mono / ".factory" / "svc-b" / "factory.yaml"
    gecx_prof.parent.mkdir(parents=True)
    gecx_prof.write_text("schema_version: '2'\nslug: dup-slug\npack: gecx\nmode: sandbox-direct\ndeploy_target: ces\nexisting_hub: true\nmissing_binaries: [jq]\n", encoding="utf-8")

    rep_c = run_doctor(REPO_ROOT, mode="delta", target_repo=mono, landing_zone_path=lz_path, profile_path=gecx_prof, enable_github_wif=False, scion_bin=str(fake_scion), run_fn=fake_mode_b)
    delta = rep_c["shared_hub_delta"]
    assert "gecx_sandbox_roles" in delta["missing_capabilities"]
    assert "github_wif" not in delta["missing_capabilities"]
    assert any("duplicates sibling" in col for col in delta["collisions"])
    by_c = {c["name"]: c for c in rep_c["checks"]}
    assert by_c["delta_sibling_config"]["status"] == "warn"
    assert "delta_shared_hub_limits_policy" not in by_c


@pytest.mark.regression("ISSUE-6")
def test_error_paths_cli_h1_m1_m8_m10_m11_m12_l2_l4_l6(tmp_path: pathlib.Path) -> None:
    """Locks H1, M1, M8, M10, M11, M12, and L1-L7 adversarial edge cases including CLI subprocess checks."""
    fake_scion = create_fake_scion(tmp_path / "bin", version="v0.4.0")

    # H1 & M1: missing inputs in explicit modes must fail, never pass silently.
    assert run_doctor(REPO_ROOT, mode="post-hub", landing_zone_path=tmp_path / "missing.json", scion_bin=str(fake_scion))["ok"] is False
    assert run_doctor(REPO_ROOT, mode="delta", landing_zone_path=tmp_path / "missing.json", scion_bin=str(fake_scion))["ok"] is False
    assert run_doctor(REPO_ROOT, mode="pre-hub", scion_bin=str(fake_scion))["ok"] is False
    assert run_doctor(REPO_ROOT, mode="catalog", profile_path=tmp_path / "typo.yaml", scion_bin=str(fake_scion))["ok"] is False

    # M12: monorepo ambiguity fail without --config and disambiguated selection with --config.
    mono = tmp_path / "mono2"
    for name, pack in (("alpha", "generic"), ("beta", "adk")):
        (mono / ".factory" / name).mkdir(parents=True)
        (mono / ".factory" / name / "factory.yaml").write_text(f"schema_version: '2'\nslug: {name}\npack: {pack}\n", encoding="utf-8")
    ambig_rep = run_doctor(REPO_ROOT, mode="catalog", target_repo=mono, scion_bin=str(fake_scion))
    assert ambig_rep["ok"] is False
    assert "target_repo_ambiguous_config" in {c["name"] for c in ambig_rep["checks"]}
    disambig_rep = run_doctor(REPO_ROOT, mode="catalog", target_repo=mono, config_name="beta", scion_bin=str(fake_scion))
    disambig_by = {c["name"]: c for c in disambig_rep["checks"]}
    assert "target_repo_ambiguous_config" not in disambig_by and "target_repo_config" not in disambig_by

    # M1 & M10 CLI subprocess checks (exit code 2 on malformed/missing inputs or injection).
    bad_prof = tmp_path / "inject.yaml"
    bad_prof.write_text('schema_version: "2"\nslug: "evil\\nbilling_account_id = 666"\npack: generic\n', encoding="utf-8")
    p_inj = subprocess.run([sys.executable, "-m", "scripts.lib.cli", "prereqs", "--profile", str(bad_prof)], capture_output=True, text=True, cwd=str(REPO_ROOT), check=False)
    assert p_inj.returncode == 2
    p_miss = subprocess.run([sys.executable, "-m", "scripts.lib.cli", "prereqs", "--profile", str(tmp_path / "none.yaml")], capture_output=True, text=True, cwd=str(REPO_ROOT), check=False)
    assert p_miss.returncode == 2
    good_prof = tmp_path / "ok.yaml"
    good_prof.write_text("schema_version: '2'\nslug: good-svc\npack: generic\nmode: sandbox-direct\ndeploy_target: cloud-run\n", encoding="utf-8")
    p_miss_probe = subprocess.run([sys.executable, "-m", "scripts.lib.cli", "prereqs", "--profile", str(good_prof), "--live-probe-json", str(tmp_path / "no-probe.json")], capture_output=True, text=True, cwd=str(REPO_ROOT), check=False)
    assert p_miss_probe.returncode == 2

    # L4: --fail-on-delta returns exit code 3.
    lz_delta = tmp_path / "lz-delta.json"
    lz_delta.write_text(json.dumps({"hub_project_id": {"value": "hub-proj-01"}, "inference_project_id": {"value": "inf-proj-01"}, "sandbox_project_id": {"value": ""}}), encoding="utf-8")
    p_delta = subprocess.run(
        [sys.executable, "-m", "scripts.lib.cli", "doctor", "--mode", "delta", "--landing-zone", str(lz_delta), "--profile", str(good_prof), "--fail-on-delta"],
        env={**os.environ, "SCION_BIN": str(fake_scion)},
        capture_output=True, text=True, cwd=str(REPO_ROOT), check=False,
    )
    assert p_delta.returncode == 3

    # W2-1 / W2-3 / D-1 / D-2: declarative prereqs.yaml rules, --landing-zone Stage 01->02 auto-fill, and doctor IAP default.
    assert matches_prereq_when({"all_flags": ["a"], "any_flags": ["b", "c"]}, {"a": True, "b": False, "c": True}) is True
    assert matches_prereq_when({"all_flags": ["a"], "any_flags": ["b", "c"]}, {"a": True, "b": False, "c": False}) is False
    summary_bad, warn_bad = build_summary_gcp_prerequisites(REPO_ROOT, {"slug": "bad\nslug", "pack": "generic"}, False)
    assert summary_bad is None and warn_bad is not None

    lz_full = tmp_path / "lz-full.json"
    lz_full.write_text(json.dumps({
        "hub_project_id": {"value": "hub-proj-01"},
        "inference_project_id": {"value": "inf-proj-01"},
        "sandbox_project_id": {"value": "sbx-proj-01"},
        "region": {"value": "us-central1"},
        "zone": {"value": "us-central1-a"},
        "name_prefix": {"value": "acme-fac"},
        "subnet_self_link": {"value": "https://www.googleapis.com/compute/v1/projects/hub-proj-01/regions/us-central1/subnetworks/scion"},
        "hub_sa_email": {"value": "acme-fac-hub@hub-proj-01.iam.gserviceaccount.com"},
        "artifact_registry_url": {"value": "us-central1-docker.pkg.dev/hub-proj-01/acme-fac-images"},
        "sandbox_janitor_sa_email": {"value": "acme-fac-janitor@sbx-proj-01.iam.gserviceaccount.com"},
        "iap_proxy_sa_email": {"value": "acme-fac-iap@hub-proj-01.iam.gserviceaccount.com"},
        "hub_admin_sa_email": {"value": "acme-fac-hub-admin@hub-proj-01.iam.gserviceaccount.com"},
    }), encoding="utf-8")
    out_lz = tmp_path / "prereqs-lz"
    p_lz = subprocess.run(
        [sys.executable, "-m", "scripts.lib.cli", "prereqs", "--profile", str(good_prof), "--landing-zone", str(lz_full), "--out-dir", str(out_lz)],
        capture_output=True, text=True, cwd=str(REPO_ROOT), check=False,
    )
    assert p_lz.returncode == 0, p_lz.stderr
    s2_txt = (out_lz / "stage02.suggested.tfvars").read_text(encoding="utf-8")
    assert "<FROM_STAGE01:" not in s2_txt
    assert 'hub_sa_email          = "acme-fac-hub@hub-proj-01.iam.gserviceaccount.com"' in s2_txt
    assert 'scion_version         = "v0.4.0"' in s2_txt
    assert 'scion_binary_sha256   = "' in s2_txt

    # M11, L1, L2, L3, L7, M3: zone mapping, short prefix padding, spoofed GitHub URL rejection, ignored_flags, GENERIC_SANDBOX_REGION.
    assert default_prefix("a", "adk") == "adk-fac"
    assert parse_github_slug("ssh://git@github.com:22/acme/repo.GIT") == "acme/repo"
    assert parse_github_slug("https://notgithub.com/a/b") == ""
    assert parse_github_slug("https://github.com.evil.com/a/b") == ""
    p_east = generate_prereqs_plan(
        REPO_ROOT,
        {"slug": "svc-east", "pack": "generic", "mode": "sandbox-direct", "deploy_target": "cloud-run", "git_flow": {"ci_gate": "verdict-gate"}},
        region="us-east1",
    )
    assert p_east["identity"]["zone"] == "us-east1-b"
    assert "GENERIC_SANDBOX_REGION" in p_east["github_ci"]["required_variables"]
    p_nosbx = generate_prereqs_plan(REPO_ROOT, {"slug": "nosbx", "pack": "generic"}, topology="no-sandbox", enable_github_wif=True, enable_scheduled_janitor=True)
    assert len(p_nosbx["ignored_flags"]) == 2
    with pytest.raises(ValueError):
        generate_prereqs_plan(REPO_ROOT, {"slug": "bad1p", "pack": "adk"}, topology="1-project", hub_project_id="hub-proj-01", inference_project_id="inf-proj-02")

    # L6: default_http_post retries on 429 and catches HTTPException cleanly.
    attempts = {"n": 0}
    orig_urlopen = urllib.request.urlopen

    def fake_urlopen(req: Any, timeout: int = 15) -> Any:
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {}, None)  # type: ignore[arg-type]
        raise http.client.IncompleteRead(b"partial")

    urllib.request.urlopen = fake_urlopen  # type: ignore[assignment]
    try:
        status, body = default_http_post("https://example.invalid", {}, {}, sleep_fn=lambda _: None)
        assert status == 0 and attempts["n"] == 2 and "error" in body
    finally:
        urllib.request.urlopen = orig_urlopen  # type: ignore[assignment]


@pytest.mark.regression("Q01-F1")
@pytest.mark.regression("Q01-F2")
def test_doctor_cloud_mode_skips_localhost_and_downgrades_remote_docker_only_fail(tmp_path: pathlib.Path) -> None:
    """Locks Q01-F1 (skip localhost scion doctor in cloud modes without --hub) and Q01-F2 (thin workstation without local docker)."""
    fake_scion = create_fake_scion(tmp_path / "bin", version="v0.4.0")
    called_doctor: list[list[str]] = []

    def run_no_hub(cmd: list[str]) -> tuple[int, str, str]:
        if cmd[-1] == "version":
            return 0, "scion v0.4.0", ""
        if "doctor" in cmd:
            called_doctor.append(cmd)
            return 1, json.dumps({"status": "fail"}), ""
        if "auth" in cmd and "list" in cmd:
            return 0, "ops@example.com\n", ""
        if "auth" in cmd and "print-access-token" in cmd:
            return 0, "tok\n", ""
        if "services" in cmd and "list" in cmd:
            return 0, "serviceusage.googleapis.com\ncloudresourcemanager.googleapis.com\niam.googleapis.com\n", ""
        return 0, json.dumps({}), ""

    rep_pre = run_doctor(
        REPO_ROOT,
        mode="pre-hub",
        hub_project="hub-proj-01",
        scion_bin=str(fake_scion),
        run_fn=run_no_hub,
        http_post_fn=lambda *_: (200, {"permissions": []}),
    )
    by_pre = {c["name"]: c for c in rep_pre["checks"]}
    assert by_pre["scion_native_doctor"]["status"] == "skip"
    assert called_doctor == []

    # Q01-F2: Healthy remote Hub with local docker absent on workstation downgrades to warn.
    remote_docker_only = {
        "formatVersion": 2,
        "status": "fail",
        "platformHealth": {"state": "ok", "status": "pass", "checks": [{"name": "health-summary", "status": "pass"}]},
        "general": {"checks": [{"name": "git", "status": "pass"}]},
        "hubHealth": {"checks": [{"name": "hub-connectivity", "status": "pass"}, {"name": "hub-auth", "status": "pass"}]},
        "runtime": {"name": "docker", "checks": [{"name": "runtime", "status": "pass"}, {"name": "docker", "status": "fail", "message": "docker not found in PATH"}]},
    }

    def run_remote_hub(cmd: list[str]) -> tuple[int, str, str]:
        if cmd[-1] == "version":
            return 0, "scion v0.4.0", ""
        if "doctor" in cmd:
            return 1, json.dumps(remote_docker_only), ""
        return 0, "", ""

    rep_hub = run_doctor(REPO_ROOT, mode="catalog", hub_url="http://127.0.0.1:18080", scion_bin=str(fake_scion), run_fn=run_remote_hub)
    by_hub = {c["name"]: c for c in rep_hub["checks"]}
    assert by_hub["scion_native_doctor"]["status"] == "warn"
    assert rep_hub["ok"] is True

    # Real remote Hub failure MUST still fail closed (never downgraded by Q01-F2).
    broken_hub = {**remote_docker_only, "hubHealth": {"checks": [{"name": "hub-auth", "status": "fail"}]}}
    rep_broken = run_doctor(
        REPO_ROOT,
        mode="catalog",
        hub_url="http://127.0.0.1:18080",
        scion_bin=str(fake_scion),
        run_fn=lambda cmd: (0, "scion v0.4.0", "") if cmd[-1] == "version" else (1, json.dumps(broken_hub), ""),
    )
    by_broken = {c["name"]: c for c in rep_broken["checks"]}
    assert by_broken["scion_native_doctor"]["status"] == "fail"
    assert rep_broken["ok"] is False


@pytest.mark.regression("Q10-F11")
def test_q10_f11_doctor_surfaces_platform_health_warnings_on_docker_downgrade(tmp_path: pathlib.Path) -> None:
    """Locks Q10-F11: downgraded local-Docker doctor check keeps native platformHealth warnings visible."""
    from scripts.lib.doctor import run_doctor

    fake_scion = tmp_path / "scion"
    fake_scion.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_scion.chmod(0o755)
    payload = {
        "status": "fail",
        "platformHealth": {
            "status": "pass",
            "checks": [
                {"name": "health-summary", "status": "pass", "message": "Platform is healthy (1 item(s) need attention)"},
                {"name": "attention", "status": "warn", "message": "Scheduled event demo / daily-kaizen was paused"},
            ],
        },
        "runtime": {"checks": [{"name": "docker", "status": "fail", "message": "docker not found in PATH"}]},
    }
    rep = run_doctor(
        REPO_ROOT,
        mode="catalog",
        hub_url="http://127.0.0.1:18080",
        scion_bin=str(fake_scion),
        run_fn=lambda cmd: (0, "scion v0.4.0", "") if cmd[-1] == "version" else (1, json.dumps(payload), ""),
    )
    by_name = {c["name"]: c for c in rep["checks"]}
    assert by_name["scion_native_doctor"]["status"] == "warn"
    assert "daily-kaizen was paused" in by_name["scion_native_doctor"]["detail"]


@pytest.mark.regression("LEARN-Q05")
def test_post_hub_doctor_producer_consumer_contract_with_all_optional_stage01_outputs() -> None:
    """Passes a full Stage 01 output bundle (all toggles enabled) through real check_post_hub_readiness."""
    from scripts.lib.doctor_gcp import check_post_hub_readiness

    full_profile = {
        "schema_version": "2",
        "slug": "full-adk-cv",
        "pack": "adk",
        "mode": "sandbox-direct",
        "deploy_target": "agent-engine",
        "diversity_profile": "cross-vendor",
        "harnesses": {"claude_model_garden_enabled": True},
        "intake": {"enabled": True},
    }
    plan = generate_prereqs_plan(
        REPO_ROOT,
        full_profile,
        runtime="lite-vm",
        github_repo="acme/full-adk-cv",
        enable_github_wif=True,
        enable_scheduled_janitor=True,
    )
    prefix = plan["identity"]["name_prefix"]
    lz_outputs = {
        "hub_project_id": {"value": "ephem-hub-01"},
        "inference_project_id": {"value": "shared-inf-01"},
        "sandbox_project_id": {"value": "ephem-sbx-01"},
        "name_prefix": {"value": prefix},
        "inference_predict_role_id": {"value": "projects/shared-inf-01/roles/vertexInferencePredict"},
        "github_wif_provider_name": {"value": f"projects/111/locations/global/workloadIdentityPools/{prefix}-gh-pool/providers/github-oidc"},
        "scheduled_janitor_enabled": {"value": True},
        "delta_watcher_sa_email": {"value": f"{prefix}-delta-watcher@ephem-hub-01.iam.gserviceaccount.com"},
    }
    assert all(sa["resource_name"] not in ("delta_watcher_invoker", "sandbox_janitor_invoker") for sa in plan["service_accounts"])
    assert len(plan["custom_roles"]) <= 5  # ADK uses hubAdminJwtSigner + vertexInferencePredict + sandboxEvaluatorPredict + adkSandboxDeployer + delete-only sandboxJanitor (Issue #41, ADV-M3, Wave 2A)

    expected_apis = set()
    for apis in (plan.get("apis_by_project") or {}).values():
        expected_apis.update(apis)
    expected_sas = {
        "ephem-hub-01": [
            f"{sa['account_id'].replace('${var.name_prefix}', prefix)}@ephem-hub-01.iam.gserviceaccount.com"
            for sa in plan["service_accounts"]
            if sa["project_var"] == "hub_project_id"
        ],
        "shared-inf-01": [
            f"{sa['account_id'].replace('${var.name_prefix}', prefix)}@shared-inf-01.iam.gserviceaccount.com"
            for sa in plan["service_accounts"]
            if sa["project_var"] == "inference_project_id"
        ],
        "ephem-sbx-01": [
            f"{sa['account_id'].replace('${var.name_prefix}', prefix)}@ephem-sbx-01.iam.gserviceaccount.com"
            for sa in plan["service_accounts"]
            if sa["project_var"] == "sandbox_project_id"
        ],
    }
    expected_roles = {
        "ephem-hub-01": [f"projects/ephem-hub-01/roles/{r['role_id']}" for r in plan["custom_roles"] if r["project_var"] == "hub_project_id"],
        "shared-inf-01": ["projects/shared-inf-01/roles/vertexInferencePredict"],
        "ephem-sbx-01": [f"projects/ephem-sbx-01/roles/{r['role_id']}" for r in plan["custom_roles"] if r["project_var"] == "sandbox_project_id"],
    }

    def fake_run(cmd: list[str]) -> tuple[int, str, str]:
        if "auth" in cmd and "list" in cmd:
            return 0, "ops@example.com\n", ""
        if "print-access-token" in cmd:
            return 0, "synthetic-token\n", ""
        proj = next((a.split("=", 1)[1] for a in cmd if a.startswith("--project=")), "")
        if "services" in cmd and "list" in cmd:
            return 0, "\n".join(sorted(expected_apis)) + "\n", ""
        if "service-accounts" in cmd and "list" in cmd:
            return 0, "\n".join(expected_sas.get(proj, [])) + "\n", ""
        if "roles" in cmd and "list" in cmd:
            return 0, "\n".join(expected_roles.get(proj, [])) + "\n", ""
        return 0, "", ""

    def fake_get(url: str, headers: dict[str, str]) -> tuple[int, dict[str, Any]]:
        if "factory_analytics_staging" in url:
            return 200, {"defaultTableExpirationMs": "3600000", "access": [{"role": "WRITER", "userByEmail": f"{prefix}-bq-writer@ephem-hub-01.iam.gserviceaccount.com"}]}
        if "/datasets/factory_analytics" in url:
            return 200, {"access": [{"role": "WRITER", "userByEmail": f"{prefix}-bq-writer@ephem-hub-01.iam.gserviceaccount.com"}]}
        return 200, {}

    def fake_post(url: str, headers: dict[str, str], payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if ":rawPredict" in url:
            return 400, {"type": "error", "error": {"type": "invalid_request_error"}, "request_id": "req_vrtx_test"}
        if "getIamPolicy" in url:
            return 200, {"bindings": []}
        return 200, {}

    checks = check_post_hub_readiness(
        lz_outputs,
        plan,
        run_fn=fake_run,
        http_get_fn=fake_get,
        http_post_fn=fake_post,
    )
    by_name = {c["name"]: c for c in checks}
    for req_key in (
        "post_hub_apis:hub",
        "post_hub_apis:inference",
        "post_hub_apis:sandbox",
        "post_hub_sas:ephem-hub-01",
        "post_hub_sas:shared-inf-01",
        "post_hub_sas:ephem-sbx-01",
        "post_hub_roles:shared-inf-01",
        "post_hub_roles:ephem-sbx-01",
        "post_hub_wif",
        "post_hub_model_garden",
    ):
        assert req_key in by_name, f"Missing expected post-hub check: {req_key}"
        assert by_name[req_key]["status"] == "pass", f"{req_key} failed: {by_name[req_key]}"


@pytest.mark.regression("DOGFOOD-01")
def test_dogfood_prereqs_prefix_delta_watcher_iap_proxy_and_l0_doctor_parity(tmp_path: pathlib.Path) -> None:
    """Locks DOGFOOD-01: hyphen-boundary prefix, Delta Watcher coordinator/cap tfvars, IAP proxy toggle, and L0 doctor parity (Q05-F1)."""
    from scripts.lib.prereqs_tfvars import render_stage02_tfvars

    assert default_prefix("jogo-de-navinha-2-0", "generic") == "jogo-de"
    assert default_prefix("payments-api-gateway", "generic") == "payments-api"
    assert default_prefix("a", "adk") == "adk-fac"

    profile = {
        "schema_version": "2",
        "slug": "navinha-app",
        "pack": "generic",
        "mode": "sandbox-direct",
        "deploy_target": "cloud-run",
        "diversity_profile": "cross-model",
        "existing_hub": False,
        "kaizen": {"enabled": True, "coordinator_agent": "sw-coordinator"},
        "intake": {"enabled": True, "provider": "github", "max_concurrent_issues": 3, "scope_label": "team:arcade"},
    }
    plan_on = generate_prereqs_plan(
        REPO_ROOT,
        profile,
        topology="1-project",
        hub_project_id="ephem-hub-01",
        github_repo="acme/navinha",
        enable_iap_proxy=True,
    )
    s02_on = render_stage02_tfvars(plan_on)
    assert 'delta_watcher_coordinator_agent = "sw-coordinator"' in s02_on
    assert "delta_watcher_max_concurrent_issues = 3" in s02_on
    assert 'delta_watcher_scope_label      = "team:arcade"' in s02_on
    assert "enable_iap_proxy         = true" in s02_on
    assert 'iap_proxy_sa_email       = "<FROM_STAGE01:iap_proxy_sa_email>"' in s02_on
    assert 'hub_admin_sa_email       = "<FROM_STAGE01:hub_admin_sa_email>"' in s02_on

    plan_off = generate_prereqs_plan(
        REPO_ROOT,
        profile,
        topology="1-project",
        hub_project_id="ephem-hub-01",
        github_repo="acme/navinha",
        enable_iap_proxy=False,
    )
    s02_off = render_stage02_tfvars(plan_off)
    assert "enable_iap_proxy         = false" in s02_off
    assert "iap_proxy_sa_email" not in s02_off

    # L0 producer-to-consumer parity: realistic Stage 01 landing-zone-outputs.json through run_doctor without mocking check_iam_inventory.
    prefix = plan_on["identity"]["name_prefix"]
    lz_path = tmp_path / "landing-zone-outputs.json"
    prof_path = tmp_path / "factory.yaml"
    prof_path.write_text(json.dumps(profile), encoding="utf-8")
    lz_payload = {
        "hub_project_id": {"value": "ephem-hub-01"},
        "inference_project_id": {"value": "ephem-hub-01"},
        "sandbox_project_id": {"value": "ephem-hub-01"},
        "name_prefix": {"value": prefix},
        "iap_proxy_sa_email": {"value": f"{prefix}-iap@ephem-hub-01.iam.gserviceaccount.com"},
        "hub_admin_sa_email": {"value": f"{prefix}-hub-admin@ephem-hub-01.iam.gserviceaccount.com"},
        "github_wif_provider_name": {"value": "projects/123/locations/global/workloadIdentityPools/p/providers/g"},
    }
    lz_path.write_text(json.dumps(lz_payload), encoding="utf-8")

    expected_apis = sorted({a for lst in plan_on["apis_by_project"].values() for a in lst})
    expected_sas = [
        f"{sa['account_id'].replace('${var.name_prefix}', prefix)}@ephem-hub-01.iam.gserviceaccount.com"
        for sa in plan_on["service_accounts"]
    ]
    expected_roles = [f"projects/ephem-hub-01/roles/{r['role_id']}" for r in plan_on["custom_roles"]]
    fake_scion = create_fake_scion(tmp_path / "bin")

    def fake_run(cmd: list[str]) -> tuple[int, str, str]:
        if pathlib.Path(cmd[0]).name == "scion":
            return 0, "scion v0.4.0\n", ""
        if "auth" in cmd and "list" in cmd:
            return 0, "ops@example.com\n", ""
        if "services" in cmd and "list" in cmd:
            return 0, "\n".join(expected_apis) + "\n", ""
        if "service-accounts" in cmd and "list" in cmd:
            return 0, "\n".join(expected_sas) + "\n", ""
        if "roles" in cmd and "list" in cmd:
            return 0, "\n".join(expected_roles) + "\n", ""
        return 0, "", ""

    report_ok = run_doctor(
        REPO_ROOT,
        mode="post-hub",
        landing_zone_path=lz_path,
        profile_path=prof_path,
        enable_iap_proxy=True,
        scion_bin=str(fake_scion),
        run_fn=fake_run,
    )
    by_name = {c["name"]: c for c in report_ok["checks"]}
    assert by_name["post_hub_iap_proxy_sa"]["status"] == "pass"
    assert by_name["post_hub_iap_hub_admin_sa"]["status"] == "pass"
    assert by_name["post_hub_sas:ephem-hub-01"]["status"] == "pass"

    # D-2: unconditional Stage 01 iap_proxy_sa_email output must NOT auto-infer enable_iap_proxy=True in post-hub doctor.
    report_iap_off = run_doctor(
        REPO_ROOT,
        mode="post-hub",
        landing_zone_path=lz_path,
        profile_path=prof_path,
        enable_iap_proxy=None,
        scion_bin=str(fake_scion),
        run_fn=fake_run,
    )
    off_by_name = {c["name"]: c for c in report_iap_off["checks"]}
    assert "post_hub_iap_proxy_sa" not in off_by_name
    assert "post_hub_iap_hub_admin_sa" not in off_by_name

    # W2-3 + 2D-2: prereqs with landing_zone fills <FROM_STAGE01:*> placeholders and emits compat.yaml Scion pins.
    plan_hydrated = generate_prereqs_plan(
        REPO_ROOT,
        profile,
        topology="1-project",
        hub_project_id="ephem-hub-01",
        github_repo="acme/navinha",
        enable_iap_proxy=True,
        landing_zone=lz_payload,
    )
    s02_hydrated = render_stage02_tfvars(plan_hydrated)
    assert f'iap_proxy_sa_email       = "{prefix}-iap@ephem-hub-01.iam.gserviceaccount.com"' in s02_hydrated
    assert f'hub_admin_sa_email       = "{prefix}-hub-admin@ephem-hub-01.iam.gserviceaccount.com"' in s02_hydrated
    assert 'scion_version         = "v0.4.0"' in s02_hydrated
    assert 'scion_binary_sha256   = "' in s02_hydrated

    lz_missing = dict(lz_payload)
    lz_missing.pop("iap_proxy_sa_email")
    lz_path.write_text(json.dumps(lz_missing), encoding="utf-8")
    report_miss = run_doctor(
        REPO_ROOT,
        mode="post-hub",
        landing_zone_path=lz_path,
        profile_path=prof_path,
        enable_iap_proxy=True,
        scion_bin=str(fake_scion),
        run_fn=fake_run,
    )
    miss_by_name = {c["name"]: c for c in report_miss["checks"]}
    assert miss_by_name["post_hub_iap_proxy_sa"]["status"] == "fail"


@pytest.mark.regression("DOGFOOD-P2-4")
@pytest.mark.regression("DOGFOOD-P2-12")
@pytest.mark.regression("DOGFOOD-F4")
@pytest.mark.regression("DOGFOOD-F7")
def test_p2_prereqs_estimate_stale_cleanup_stage02_oidc_and_audit_json(tmp_path: pathlib.Path) -> None:
    """Locks P2-4 estimate labeling & dead-key removal, P2-12 stale tfvars cleanup, F4 OIDC placeholders, and F7 --json."""
    import importlib.util

    # F4: stage02.suggested.tfvars includes admin_emails and oidc_allowed_domains placeholders.
    base_profile = {
        "schema_version": "2",
        "slug": "oidc-demo",
        "pack": "adk",
        "mode": "sandbox-direct",
        "deploy_target": "agent-engine",
        "existing_hub": False,
        "git_flow": {"base_branch": "main", "ci_platform": "github-actions", "ci_gate": "verdict-gate"},
        # Non-schema keys ignored cleanly (P2-4).
        "hub": {"runtime": "gke", "enable_iap_proxy": True},
        "finops": {"scheduled_janitor": False},
        "ci": {"provider": "self-hosted", "enable_github_wif": False},
    }
    plan = generate_prereqs_plan(REPO_ROOT, base_profile, github_repo="acme/oidc-demo")
    assert plan["identity"]["runtime"] == "lite-vm"
    # Scheduled janitor defaults to ON with sandbox; non-schema finops.scheduled_janitor is ignored.
    assert plan["stage01_toggles"]["enable_scheduled_janitor"] is True
    assert generate_prereqs_plan(REPO_ROOT, base_profile, enable_scheduled_janitor=False, github_repo="acme/oidc-demo")["stage01_toggles"]["enable_scheduled_janitor"] is False
    assert plan["iap_proxy"]["enabled"] is False
    assert plan["stage01_toggles"]["enable_github_wif"] is True

    out_dir = tmp_path / "prereqs-out"
    write_prereqs_bundle(plan, out_dir)
    s02 = (out_dir / "stage02.suggested.tfvars").read_text(encoding="utf-8")
    # M3: optional OIDC allowlists are emitted commented out and guarded by Terraform validation blocks.
    assert '# admin_emails          = ["<OPERATOR_EMAIL>@<CUSTOMER_DOMAIN>"]' in s02
    assert '# oidc_allowed_domains  = ["<CUSTOMER_DOMAIN>"]' in s02
    s02_vars = (REPO_ROOT / "deploy" / "02-factory-runtime" / "lite-vm" / "variables.tf").read_text(encoding="utf-8")
    assert "admin_emails entries must be real email addresses" in s02_vars
    assert "oidc_allowed_domains entries must be real domain names" in s02_vars

    # P2-12 + L5: re-running write_prereqs_bundle with existing_hub=True deletes stale stage02.suggested.tfvars and refuses symlink writes.
    shared_plan = generate_prereqs_plan(REPO_ROOT, {**base_profile, "existing_hub": True}, github_repo="acme/oidc-demo")
    write_prereqs_bundle(shared_plan, out_dir)
    assert (out_dir / "stage01.delta.tfvars").is_file()
    assert not (out_dir / "stage02.suggested.tfvars").exists()

    # Switching back to dedicated Hub cleans up stale stage01.delta.tfvars.
    write_prereqs_bundle(plan, out_dir)
    assert (out_dir / "stage02.suggested.tfvars").is_file()
    assert not (out_dir / "stage01.delta.tfvars").exists()

    # P2-4: summary prerequisites label topology/counts as an estimate with --topology hint.
    summary_prereqs, warn = build_summary_gcp_prerequisites(REPO_ROOT, base_profile, False)
    assert warn is None and summary_prereqs is not None
    assert summary_prereqs["topology_is_estimate"] is True
    compact_txt = "\n".join(summary_prereqs["compact_lines"])
    assert "estimate" in compact_txt and "--topology" in compact_txt

    # F7 + L8: scripts/audit-silent-403.py --json executes main() and emits valid JSON output.
    import contextlib
    import io

    spec = importlib.util.spec_from_file_location("audit_silent_403_p2", REPO_ROOT / "scripts" / "audit-silent-403.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod._resolve_token = lambda _cfg: "dummy-token"
    mod.fetch_project_denial_entries = lambda _p, _s, _t: []
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = mod.main(["--projects", "demo-hub", "--json"])
    assert rc == 0
    audit_out = json.loads(buf.getvalue())
    assert audit_out["total_unexpected_denials"] == 0 and "demo-hub" in audit_out["projects"]


@pytest.mark.regression("Q08-F1")
@pytest.mark.regression("Q08-F3")
def test_q08_doctor_pre_hub_uses_landing_zone_and_post_hub_wif_opt_out_warns(tmp_path: pathlib.Path) -> None:
    """Locks Q08-F1 (pre-hub derives projects from --landing-zone) and Q08-F3 (post-hub warns when WIF opted out)."""
    import yaml

    lz_path = tmp_path / "lz.json"
    lz_path.write_text(
        json.dumps(
            {
                "hub_project_id": {"value": "q08-ephem-hub"},
                "inference_project_id": {"value": "q08-ephem-inf"},
                "sandbox_project_id": {"value": "q08-ephem-sbx"},
                "name_prefix": {"value": "q08-fac"},
                "github_wif_provider_name": {"value": None},
                "adk_sandbox_roles_enabled": {"value": True},
                "adk_runtime_sa_email": {"value": "q08-fac-adk-runtime@q08-ephem-sbx.iam.gserviceaccount.com"},
                "sandbox_artifact_registry_url": {"value": "us-central1-docker.pkg.dev/q08-ephem-sbx/q08-fac-sandbox-images"},
            }
        ),
        encoding="utf-8",
    )
    prof_path = tmp_path / "factory.yaml"
    prof_path.write_text(
        yaml.safe_dump(
            {
                "schema_version": "2",
                "slug": "q08-demo",
                "pack": "adk",
                "mode": "sandbox-direct",
                "deploy_target": "agent-engine",
                "git_flow": {"ci_platform": "github-actions", "ci_gate": "verdict-gate"},
            }
        ),
        encoding="utf-8",
    )

    def fake_run(cmd: list[str], **_kw: Any) -> tuple[int, str, str]:
        if cmd and cmd[0].endswith("scion") and "version" in cmd:
            return 0, "scion v0.4.0\n", ""
        if "auth" in cmd and "list" in cmd:
            return 0, "op@example.com\n", ""
        if "print-access-token" in cmd:
            return 0, "dummy-token\n", ""
        if "services" in cmd and "list" in cmd:
            return 0, "iam.googleapis.com\ncompute.googleapis.com\naiplatform.googleapis.com\n", ""
        if "service-accounts" in cmd:
            return 0, "", ""
        if "roles" in cmd:
            return 0, "", ""
        if "org-policies" in cmd:
            return 0, json.dumps({"spec": {"rules": [{"enforce": False}]}}), ""
        return 0, "", ""

    def fake_post(_url: str, _headers: dict[str, str], _payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        return 200, {"permissions": ["serviceusage.services.use", "resourcemanager.projects.get"]}

    # Q08-F1: pre-hub mode must derive hub/inf/sbx project IDs from --landing-zone without failing mode_input.
    pre_rep = run_doctor(
        REPO_ROOT,
        mode="pre-hub",
        landing_zone_path=lz_path,
        profile_path=prof_path,
        run_fn=fake_run,
        http_post_fn=fake_post,
    )
    pre_by_name = {c["name"]: c for c in pre_rep["checks"]}
    assert "mode_input" not in pre_by_name, f"Q08-F1 regression: pre-hub failed despite --landing-zone: {pre_by_name}"

    # Q08-F3: post-hub without explicit --enable-github-wif warns (never hard-fails) when Stage 01 opted out of WIF.
    post_default = run_doctor(
        REPO_ROOT,
        mode="post-hub",
        landing_zone_path=lz_path,
        profile_path=prof_path,
        run_fn=fake_run,
        http_post_fn=fake_post,
    )
    post_by_name = {c["name"]: c for c in post_default["checks"]}
    assert post_by_name["post_hub_wif"]["status"] == "warn", post_by_name["post_hub_wif"]

    # Explicit --enable-github-wif stays fail-closed when github_wif_provider_name is absent.
    post_strict = run_doctor(
        REPO_ROOT,
        mode="post-hub",
        landing_zone_path=lz_path,
        profile_path=prof_path,
        enable_github_wif=True,
        run_fn=fake_run,
        http_post_fn=fake_post,
    )
    strict_by_name = {c["name"]: c for c in post_strict["checks"]}
    assert strict_by_name["post_hub_wif"]["status"] == "fail", strict_by_name["post_hub_wif"]


@pytest.mark.regression("NET-EXISTING-GKE")
def test_existing_subnet_and_ha_gke_network_prereqs_doctor_and_skill_parity(tmp_path: pathlib.Path) -> None:
    """Verifies optional existing-subnet clarity, HA GKE network checklists, doctor pre-hub IAM skip, and skill parity."""
    profile = {
        "schema_version": "2",
        "slug": "net-demo",
        "pack": "generic",
        "mode": "sandbox-direct",
        "deploy_target": "cloud-run",
        "existing_hub": False,
        "intake": {"enabled": True, "provider": "github"},
    }
    prof_path = tmp_path / "net-demo.yaml"
    prof_path.write_text(json.dumps(profile), encoding="utf-8")

    # 1. Default lite-vm (create_custom_vpc=True) still documents the existing-subnet alternative clearly.
    default_plan = generate_prereqs_plan(REPO_ROOT, profile, github_repo="acme/net-demo")
    default_md = render_access_request_markdown(default_plan)
    assert ";" not in default_md
    assert "Creating a new VPC is optional" in default_md
    assert "--existing-subnet" in default_md
    assert "not required if the customer supplies an existing subnet" in default_md
    out_def = tmp_path / "out-default"
    write_prereqs_bundle(default_plan, out_def)
    s01_def = (out_def / "stage01.suggested.tfvars").read_text(encoding="utf-8")
    assert "existing_subnet_self_link" in s01_def and "create_custom_vpc      = true" in s01_def

    # 2. --existing-subnet (and legacy --shared-vpc alias) skips Compute Network Admin and renders subnet checklist.
    for flag in ("--existing-subnet", "--shared-vpc"):
        out_ex = tmp_path / f"out-{flag.lstrip('-')}"
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "scripts.lib.cli",
                "prereqs",
                "--profile",
                str(prof_path),
                "--enable-iap-proxy",
                flag,
                "--out-dir",
                str(out_ex),
            ],
            capture_output=True,
            text=True,
            cwd=str(REPO_ROOT),
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        ex_md = (out_ex / "gcp-access-request.md").read_text(encoding="utf-8")
        assert ";" not in ex_md
        assert "`Compute Network Admin` and `Compute Security Admin` are not required" in ex_md
        assert "`Secret Manager Admin`" in ex_md
        # Light-first l1-only omits GitHub WIF, so Workload Identity Pool Admin is not required.
        assert "`Workload Identity Pool Admin`" not in ex_md
        assert "Customer-Supplied Subnet & Shared VPC Checklist" in ex_md
        assert "shared-vpc associated-projects add" in ex_md
        assert "Stage 02 Terraform executor" in ex_md
        assert "Host Project" in ex_md
        assert "roles/compute.networkUser" in ex_md
        assert "35.235.240.0/20" in ex_md and "TCP `8080`" in ex_md
        s01_ex = (out_ex / "stage01.suggested.tfvars").read_text(encoding="utf-8")
        assert "create_custom_vpc         = false" in s01_ex
        assert 'existing_subnet_self_link = "<EXISTING_OR_SHARED_VPC_SUBNET_SELF_LINK>"' in s01_ex

    # 3. --runtime ha-gke renders HA GKE network requirements, includes trustedImageProjects + vmExternalIpAccess, and omits lite-vm-only stage02.suggested.tfvars.
    out_gke = tmp_path / "out-gke"
    write_prereqs_bundle(default_plan, out_gke)
    assert (out_gke / "stage02.suggested.tfvars").is_file()
    p_gke = subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.lib.cli",
            "prereqs",
            "--profile",
            str(prof_path),
            "--runtime",
            "ha-gke",
            "--existing-subnet",
            "--out-dir",
            str(out_gke),
        ],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
        check=False,
    )
    assert p_gke.returncode == 0, p_gke.stderr
    assert not (out_gke / "stage02.suggested.tfvars").exists()
    gke_md = (out_gke / "gcp-access-request.md").read_text(encoding="utf-8")
    assert ";" not in gke_md
    for expected in (
        "HA GKE Network Requirements",
        "two secondary IP ranges (Pods and Services)",
        "parameters.network",
        "servicenetworking.googleapis.com",
        "roles/container.hostServiceAgentUser",
        "container.googleapis.com",
        "file.googleapis.com",
        "compute.trustedImageProjects",
        "compute.vmExternalIpAccess",
        "shared-vpc associated-projects add",
    ):
        assert expected in gke_md, f"Missing HA GKE requirement '{expected}'"

    # 4. doctor --mode pre-hub with create_custom_vpc=False omits compute.networks.create and compute.firewalls.create,
    # emits Shared VPC warn checklist, and probes trustedImageProjects against GKE node image projects on ha-gke.
    fake_scion = create_fake_scion(tmp_path / "bin", version="v0.4.0")
    probed_perms: list[list[str]] = []
    recorded_cmds: list[list[str]] = []

    def fake_run(cmd: list[str]) -> tuple[int, str, str]:
        recorded_cmds.append(cmd)
        if cmd[-1] == "version":
            return 0, "scion v0.4.0", ""
        if "auth" in cmd and "list" in cmd:
            return 0, "ops@example.com\n", ""
        if "print-access-token" in cmd:
            return 0, "tok\n", ""
        if "services" in cmd and "list" in cmd:
            return 0, "serviceusage.googleapis.com\ncloudresourcemanager.googleapis.com\niam.googleapis.com\n", ""
        if "org-policies" in cmd and "iam.managed.allowedPolicyMembers" in cmd:
            assert "resource-manager" not in cmd, f"Managed constraint must use v2 gcloud org-policies: {cmd}"
            return 0, json.dumps({"spec": {"rules": [{"enforce": True}]}}), ""
        if "org-policies" in cmd and "compute.trustedImageProjects" in cmd:
            return 0, json.dumps({"spec": {"rules": [{"values": {"allowedValues": ["projects/gke-node-images"]}}]}}), ""
        if "org-policies" in cmd:
            return 0, json.dumps({}), ""
        return 0, "", ""

    def fake_post(url: str, _headers: dict[str, str], payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if ":testIamPermissions" in url:
            probed_perms.append(list(payload.get("permissions") or []))
            return 200, {"permissions": list(payload.get("permissions") or [])}
        return 200, {}

    rep_ex = run_doctor(
        REPO_ROOT,
        mode="pre-hub",
        hub_project="hub-proj-01",
        profile_path=prof_path,
        create_custom_vpc=False,
        runtime="ha-gke",
        scion_bin=str(fake_scion),
        run_fn=fake_run,
        http_post_fn=fake_post,
    )
    _assert_readonly_gcloud_commands(recorded_cmds)
    assert rep_ex["ok"] is True
    assert probed_perms, "Expected testIamPermissions call on Hub project"
    assert "compute.networks.create" not in probed_perms[0]
    assert "compute.firewalls.create" not in probed_perms[0]
    assert "artifactregistry.repositories.create" in probed_perms[0]
    by_ex = {c["name"]: c for c in rep_ex["checks"]}
    assert by_ex["pre_hub_existing_subnet_shared_vpc_checklist"]["status"] == "warn"
    assert by_ex["org_policy:compute.trustedImageProjects"]["status"] == "pass"
    assert "GKE node image projects" in by_ex["org_policy:compute.trustedImageProjects"]["detail"]
    assert by_ex["org_policy:iam.managed.allowedPolicyMembers"]["status"] == "pass"
    assert "compatible by design" in by_ex["org_policy:iam.managed.allowedPolicyMembers"]["detail"]

    # 5. Agentic onboarding skill and compact Blueprint Summary surface existing-subnet, ha-gke, and shared inference role options.
    skill_txt = (REPO_ROOT / "core-gcp-fde" / "skills" / "factory-onboard" / "SKILL.md").read_text(encoding="utf-8")
    assert "--existing-subnet" in skill_txt and "ha-gke" in skill_txt and "--existing-inference-predict-role" in skill_txt
    summary_prereqs, warn = build_summary_gcp_prerequisites(REPO_ROOT, profile, False)
    assert warn is None and summary_prereqs is not None
    compact_txt = "\n".join(summary_prereqs["compact_lines"])
    assert "--existing-subnet" in compact_txt and "ha-gke" in compact_txt and "--existing-inference-predict-role" in compact_txt
    assert "--existing-subnet" in summary_prereqs["prereqs_cli_hint"]


@pytest.mark.regression("Q09-H1")
@pytest.mark.regression("Q09-H2")
@pytest.mark.regression("Q09-M3")
@pytest.mark.regression("Q09-M4")
@pytest.mark.regression("Q09-M5")
@pytest.mark.regression("Q09-M6")
def test_q09_adversarial_brownfield_least_privilege_and_adk_mcp_parity(tmp_path: pathlib.Path) -> None:
    """Locks Q09 adversarial findings H1/H2/M3/M4/M5/M6/L1 across prereqs, doctor, Org Policies, and Dockerfiles."""
    from scripts.lib.doctor_probes import bootstrap_perms_for_roles
    from scripts.lib.gcp_org_policies import evaluate_effective_org_policy

    # H1 + M5: Every permission probed by doctor_probes maps to a role emitted by prereqs_renderer,
    # and skipped resources (DW=off, VPC=off, existing inference role) are omitted from both.
    perm_to_role_label = {
        "resourcemanager.projects.setIamPolicy": "`Project IAM Admin`",
        "iam.serviceAccounts.create": "`Service Account Admin`",
        "iam.roles.create": "`Role Administrator`",
        "serviceusage.services.enable": "`Service Usage Admin`",
        "serviceusage.services.use": "`Service Usage Admin`",
        "artifactregistry.repositories.create": "`Artifact Registry Admin`",
        "storage.buckets.create": "`Storage Admin`",
        "compute.networks.create": "`Compute Network Admin`",
        "compute.firewalls.create": "`Compute Security Admin`",
        "secretmanager.secrets.create": "`Secret Manager Admin`",
        "secretmanager.secrets.setIamPolicy": "`Secret Manager Admin`",
        "iam.workloadIdentityPools.create": "`Workload Identity Pool Admin`",
    }
    base_profile = {
        "schema_version": "2",
        "slug": "adv-parity",
        "pack": "adk",
        "mode": "sandbox-direct",
        "deploy_target": "cloud-run",
    }
    for custom_vpc in (True, False):
        for dw_on in (True, False):
            for wif_on in (True, False):
                plan = generate_prereqs_plan(
                    REPO_ROOT,
                    base_profile,
                    create_custom_vpc=custom_vpc,
                    enable_delta_watcher=dw_on,
                    enable_github_wif=wif_on,
                )
                md = render_access_request_markdown(plan)
                assert ";" not in md
                hub_perms = bootstrap_perms_for_roles(
                    ["hub"], wif_on, create_custom_vpc=custom_vpc, enable_delta_watcher=dw_on
                )
                sbx_perms = bootstrap_perms_for_roles(
                    ["sandbox"], wif_on, create_custom_vpc=custom_vpc, enable_delta_watcher=dw_on
                )
                for perm in (*hub_perms, *sbx_perms):
                    expected_role = perm_to_role_label[perm]
                    assert expected_role in md, f"Parity gap: {perm} requires {expected_role} in prereqs markdown"
                # Negative least-privilege checks (M5, H1).
                if not dw_on:
                    assert "secretmanager.secrets.create" not in hub_perms
                    assert "secretmanager.secrets.setIamPolicy" not in hub_perms
                    assert "`Secret Manager Admin`" not in md
                if not wif_on:
                    assert "iam.workloadIdentityPools.create" not in sbx_perms
                    assert "`Workload Identity Pool Admin`" not in md

    # M3: --existing-inference-predict-role omits vertexInferencePredict creation in prereqs and iam.roles.create on dedicated Inference in doctor.
    prof_path = tmp_path / "adv.yaml"
    prof_path.write_text(json.dumps(base_profile), encoding="utf-8")
    out_inf = tmp_path / "prereqs-shared-inf"
    p_inf = subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.lib.cli",
            "prereqs",
            "--profile",
            str(prof_path),
            "--hub-project",
            "hub-proj-01",
            "--inference-project",
            "shared-inf-01",
            "--sandbox-project",
            "sbx-proj-01",
            "--existing-inference-predict-role",
            "vertexInferencePredict",
            "--out-dir",
            str(out_inf),
        ],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
        check=False,
    )
    assert p_inf.returncode == 0, p_inf.stderr
    inf_md = (out_inf / "gcp-access-request.md").read_text(encoding="utf-8")
    inf_tf = (out_inf / "stage01.suggested.tfvars").read_text(encoding="utf-8")
    assert 'existing_inference_predict_role_id = "vertexInferencePredict"' in inf_tf
    assert "`vertexInferencePredict`" not in inf_md.split("### Bootstrap Executor Roles")[0]
    assert "`Role Administrator` is not required on `inference_project_id`" in inf_md

    inf_perms = bootstrap_perms_for_roles(["inference"], False, existing_inference_predict_role=True)
    assert "iam.roles.create" not in inf_perms
    combined_perms = bootstrap_perms_for_roles(["hub", "inference"], False, existing_inference_predict_role=True)
    assert "iam.roles.create" in combined_perms

    # M4: ha-gke with create_custom_vpc=True clarifies Stage 01 base /20 has zero secondary ranges.
    gke_new_plan = generate_prereqs_plan(REPO_ROOT, base_profile, runtime="ha-gke", create_custom_vpc=True)
    gke_new_md = render_access_request_markdown(gke_new_plan)
    assert "zero GKE secondary ranges" in gke_new_md

    # Managed DRS v2 (iam.managed.allowedPolicyMembers) evaluates v2 spec.rules[].enforce cleanly.
    enforced, _ = evaluate_effective_org_policy(
        "iam.managed.allowedPolicyMembers",
        json.dumps({"spec": {"rules": [{"enforce": True}]}}),
    )
    assert enforced is True
    # R2-L2: ha-gke trustedImageProjects requires projects/gke-node-images (cos-cloud alone is insufficient).
    cos_only_restricted, _ = evaluate_effective_org_policy(
        "compute.trustedImageProjects",
        json.dumps({"spec": {"rules": [{"values": {"allowedValues": ["projects/cos-cloud"]}}]}}),
        runtime="ha-gke",
    )
    assert cos_only_restricted is True
    gke_nodes_restricted, _ = evaluate_effective_org_policy(
        "compute.trustedImageProjects",
        json.dumps({"spec": {"rules": [{"values": {"allowedValues": ["projects/gke-node-images"]}}]}}),
        runtime="ha-gke",
    )
    assert gke_nodes_restricted is False

    # M6 + L1: ADK Dockerfile installs mcp extra + smoke-imports McpToolset, base pins PyYAML==6.0.4.
    adk_df = (REPO_ROOT / "packs" / "adk" / "Dockerfile").read_text(encoding="utf-8")
    base_df = (REPO_ROOT / "core-gcp-fde" / "images" / "base.Dockerfile").read_text(encoding="utf-8")
    assert "google-adk[eval,a2a,mcp]==" in adk_df
    assert "from google.adk.tools.mcp_tool import McpToolset" in adk_df
    assert "PyYAML==6.0.4" in base_df


@pytest.mark.regression("Q10-GA11")
def test_gate_a_prereqs_doctor_janitor_opt_out_hagke_and_wif_preservation() -> None:
    """Locks ha-gke Janitor default-off, doctor --no-enable-scheduled-janitor parity, actAs note, and live WIF preservation."""
    import yaml

    from scripts.lib.doctor import compute_shared_hub_delta
    from scripts.lib.doctor_github import check_day2_ci_gate_deltas
    from scripts.lib.prereqs_generator import generate_prereqs_plan
    from scripts.lib.prereqs_renderer import render_access_request_markdown

    adk_prof = yaml.safe_load((REPO_ROOT / "packs" / "adk" / "repo-scaffold" / ".factory" / "factory.yaml").read_text(encoding="utf-8"))
    assert adk_prof["git_flow"]["ci_gate"] == "verdict-gate"

    # F11: ha-gke defaults enable_scheduled_janitor to False with explicit warning.
    hagke = generate_prereqs_plan(REPO_ROOT, adk_prof, topology="3-project", runtime="ha-gke", strict_project_ids=False)
    assert hagke["stage01_toggles"]["enable_scheduled_janitor"] is False
    assert any("ha-gke" in w and "enable_scheduled_janitor" in w for w in hagke["warnings"])

    # GPT #12: Stage 02 bootstrap roles include iam.serviceAccounts.actAs only for enabled component SAs.
    lite_on = generate_prereqs_plan(REPO_ROOT, adk_prof, topology="3-project", runtime="lite-vm", enable_scheduled_janitor=True, strict_project_ids=False)
    md_on = render_access_request_markdown(lite_on)
    assert "iam.serviceAccounts.actAs" in md_on and "`sandbox-janitor` SA" in md_on and "`delta-watcher` SA" not in md_on
    lite_off = generate_prereqs_plan(REPO_ROOT, adk_prof, topology="3-project", runtime="lite-vm", enable_scheduled_janitor=False, enable_delta_watcher=False, strict_project_ids=False)
    md_off = render_access_request_markdown(lite_off)
    assert "iam.serviceAccounts.actAs" not in md_off

    # GPT #11: doctor delta honors explicit enable_scheduled_janitor=False when LZ lacks janitor.
    lz_no_jan = {
        "hub_project_id": {"value": "h-p"},
        "inference_project_id": {"value": "i-p"},
        "sandbox_project_id": {"value": "s-p"},
        "scheduled_janitor_enabled": {"value": False},
        "adk_sandbox_roles_enabled": {"value": True},
        "adk_runtime_sa_email": {"value": "x-adk@s-p.iam.gserviceaccount.com"},
        "sandbox_artifact_registry_url": {"value": "us-central1-docker.pkg.dev/s-p/sbx"},
        "github_wif_provider_name": {"value": "projects/1/locations/global/workloadIdentityPools/p/providers/g"},
    }
    delta_opt_out = compute_shared_hub_delta(REPO_ROOT, lz_no_jan, adk_prof, enable_scheduled_janitor=False)
    assert "scheduled_janitor" not in delta_opt_out["missing_capabilities"]
    delta_hagke = compute_shared_hub_delta(REPO_ROOT, lz_no_jan, adk_prof, runtime="ha-gke")
    assert "scheduled_janitor" not in delta_hagke["missing_capabilities"]
    delta_default = compute_shared_hub_delta(REPO_ROOT, lz_no_jan, adk_prof)
    assert "scheduled_janitor" in delta_default["missing_capabilities"]
    lz_legacy_missing = {k: v for k, v in lz_no_jan.items() if k != "scheduled_janitor_enabled"}
    delta_legacy = compute_shared_hub_delta(REPO_ROOT, lz_legacy_missing, adk_prof)
    assert "scheduled_janitor" in delta_legacy["missing_capabilities"]
    assert "scheduled_janitor" not in compute_shared_hub_delta(REPO_ROOT, lz_legacy_missing, adk_prof, enable_scheduled_janitor=False)["missing_capabilities"]

    # F02: prereqs preserves active WIF provider when landing_zone shows one and enable_github_wif is omitted.
    gen_prof = dict(adk_prof, pack="generic", git_flow={**adk_prof["git_flow"], "ci_gate": "l1-only"})
    keep_wif = generate_prereqs_plan(REPO_ROOT, gen_prof, topology="3-project", landing_zone=lz_no_jan, strict_project_ids=False)
    assert keep_wif["stage01_toggles"]["enable_github_wif"] is True
    assert any("30 days" in w for w in keep_wif["warnings"])

    drop_wif = generate_prereqs_plan(REPO_ROOT, gen_prof, topology="3-project", landing_zone=lz_no_jan, enable_github_wif=False, strict_project_ids=False)
    assert drop_wif["stage01_toggles"]["enable_github_wif"] is False

    # F02: doctor_github clearly warns that moving from verdict-gate to l1-only downgrades INV-07.
    checks = check_day2_ci_gate_deltas({
        "resolved_gate": "l1-only",
        "required_check_delta": {"remove": ["verify-pr-verdict"], "add": ["l1-ci"]},
        "superseded_managed_workflows": [{"command": "git rm .github/workflows/gecx-verdict-gate.yml"}],
    })
    assert any("downgrades INV-07" in c["detail"] for c in checks)

    # GPT R2.1: preserve-only WIF retention keeps the pool alive without enrolling l1-only/none repos or requiring L2 vars.
    from scripts.lib.prereqs_tfvars import render_stage01_delta_tfvars, render_stage01_tfvars

    gecx_prof = yaml.safe_load((REPO_ROOT / "packs" / "gecx" / "repo-scaffold" / ".factory" / "factory.yaml").read_text(encoding="utf-8"))
    for base_prof in (adk_prof, gecx_prof):
        for gate in ("l1-only", "none"):
            sh_prof = dict(base_prof, existing_hub=True, git_flow={**base_prof["git_flow"], "ci_gate": gate})
            pl = generate_prereqs_plan(
                REPO_ROOT, sh_prof, topology="3-project", landing_zone=lz_no_jan,
                github_repo="sample/newrepo", strict_project_ids=False,
            )
            assert pl["stage01_toggles"]["enable_github_wif"] is True
            assert pl["identity"]["wif_pool_preserved_only"] is True
            assert pl["github_ci"] is None
            dtf = render_stage01_delta_tfvars(pl)
            assert 'Append "sample/newrepo"' not in dtf
            assert "Preserve the existing Stage 01 WIF pool" in dtf
            md = render_access_request_markdown(pl)
            assert "Required Repository Variables" not in md and "sample/newrepo" not in md
            assert "Existing WIF Pool Preserved" in md
            doc_d = compute_shared_hub_delta(REPO_ROOT, lz_no_jan, sh_prof, github_repo="sample/newrepo")
            assert all(c["name"] != "delta_github_wif_repo" for c in doc_d["checks"])
            assert "sample/newrepo" not in doc_d["incremental_tfvars"]

    ded_prof = dict(adk_prof, existing_hub=False, git_flow={**adk_prof["git_flow"], "ci_gate": "l1-only"})
    ded_pl = generate_prereqs_plan(
        REPO_ROOT, ded_prof, topology="3-project", landing_zone=lz_no_jan,
        github_repo="sample/newrepo", strict_project_ids=False,
    )
    assert 'github_repository            = "sample/newrepo"' not in render_stage01_tfvars(ded_pl)
    assert "Preserve your existing github_repository" in render_stage01_tfvars(ded_pl)

    # Opt-in and opt-out controls remain unaffected.
    opt_in = generate_prereqs_plan(
        REPO_ROOT, dict(adk_prof, existing_hub=True), topology="3-project", landing_zone=lz_no_jan,
        github_repo="sample/optin", strict_project_ids=False,
    )
    assert opt_in["identity"]["wif_pool_preserved_only"] is False
    assert opt_in["github_ci"] is not None
    assert 'Append "sample/optin"' in render_stage01_delta_tfvars(opt_in)

