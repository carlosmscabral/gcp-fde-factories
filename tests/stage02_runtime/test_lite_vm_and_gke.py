"""Stage 02 Lite Single-VM, HA GKE, Scion pin, workflow SHA, and OSS disclaimer contract tests."""
from __future__ import annotations

import re

import pytest
import yaml

from tests.helpers.hcl import strip_hcl_comments
from tests.helpers.paths import REPO_ROOT


def test_stage02_cloud_init_pins_scion_sha256_strictly() -> None:
    """Confirms lite-vm cloud-init pins exact scion_binary_sha256 instead of trusting downloaded SHA256SUMS."""
    cloud_init = (REPO_ROOT / "deploy/02-factory-runtime/lite-vm/cloud-init.tftpl").read_text(encoding="utf-8")
    assert "${scion_binary_sha256}  scion-linux-amd64.tar.gz" in cloud_init
    assert "SHA256SUMS" not in cloud_init


@pytest.mark.regression("HC-01")
def test_stage02_vm_and_gke_runtime_contracts_hc01() -> None:
    """Locks in F1, F6, F17b, F18, F19, F20, F22, and F25 in Stage 02 templates."""
    cloud_init = (REPO_ROOT / "deploy/02-factory-runtime/lite-vm/cloud-init.tftpl").read_text(encoding="utf-8")
    vm_vars = strip_hcl_comments(
        (REPO_ROOT / "deploy/02-factory-runtime/lite-vm/variables.tf").read_text(encoding="utf-8")
    )
    assert "--host 0.0.0.0" in cloud_init
    assert "http://scion-hub.internal:8080" in cloud_init
    assert "https://${name_prefix}-hub-vm.internal:8080" in cloud_init
    assert "docker-credential-gcloud" in cloud_init
    assert "${gcp_iam_deny_unknown_policy}" in cloud_init
    assert 'default     = "fail-open"' in vm_vars

    lite_outputs = strip_hcl_comments(
        (REPO_ROOT / "deploy/02-factory-runtime/lite-vm/outputs.tf").read_text(encoding="utf-8")
    )
    assert 'output "gcp_iam_deny_unknown_policy"' in lite_outputs

    # HA GKE points directly to official upstream Scion Helm/Terraform stacks in deploy/README.md (W0-1).
    assert not (REPO_ROOT / "deploy/02-factory-runtime/ha-gke").exists()
    deploy_readme = (REPO_ROOT / "deploy/README.md").read_text(encoding="utf-8")
    assert "deploy/helm/scion-hub" in deploy_readme
    assert "deploy/terraform/configurations/hub-gke" in deploy_readme
    assert "scion-filestore-rwx" in deploy_readme
    assert "sandbox-janitor" in deploy_readme


@pytest.mark.regression("HC-02")
def test_hc02_lite_vm_apt_timeouts_oidc_projects_and_wk006() -> None:
    """Locks in HC02-F3 (apt timeouts) and HC02-F6 (oidc_allowed_gcp_projects + WK-006)."""
    cloud_init = (REPO_ROOT / "deploy/02-factory-runtime/lite-vm/cloud-init.tftpl").read_text(encoding="utf-8")
    vm_vars = (REPO_ROOT / "deploy/02-factory-runtime/lite-vm/variables.tf").read_text(encoding="utf-8")
    vm_tf = (REPO_ROOT / "deploy/02-factory-runtime/lite-vm/vm.tf").read_text(encoding="utf-8")

    assert "99-scion-timeouts" in cloud_init
    assert 'Acquire::http::Timeout "30"' in cloud_init
    assert "allowed_gcp_projects" in cloud_init
    assert 'variable "oidc_allowed_gcp_projects"' in vm_vars
    assert "oidc_allowed_gcp_projects" in vm_tf

    wk = yaml.safe_load((REPO_ROOT / "WORKAROUNDS.yaml").read_text(encoding="utf-8"))
    ids = {entry["id"] for entry in wk["workarounds"]}
    assert "WK-006" in ids


@pytest.mark.regression("HC11-F1")
def test_hc11_f1_ha_gke_declares_coordinator_and_kaizen_ksas_without_janitor() -> None:
    """Confirms upstream HA GKE guidance in deploy/README.md binds coordinator/worker/deployer/evaluator and excludes retired kaizen-viewer and sandbox-janitor."""
    deploy_readme = (REPO_ROOT / "deploy/README.md").read_text(encoding="utf-8")
    for ksa in ("factory-coordinator", "factory-worker", "pack-deployer", "pack-evaluator"):
        assert ksa in deploy_readme
    assert "kaizen-viewer" not in deploy_readme
    assert "sandbox-janitor" in deploy_readme


@pytest.mark.regression("HC13-F3")
def test_hc13_f3_cloud_run_v2_strips_compute_v1_prefix_from_subnet_self_link() -> None:
    """Confirms Stage 02 Lite VM Cloud Run v2 Direct VPC Egress passes a relative subnetwork path."""
    dw_run_tf = strip_hcl_comments(
        (REPO_ROOT / "deploy/02-factory-runtime/lite-vm/delta_watcher.tf").read_text(encoding="utf-8")
    )
    assert 'replace(var.subnet_self_link, "https://www.googleapis.com/compute/v1/", "")' in dw_run_tf
    assert "subnetwork = var.subnet_self_link" not in dw_run_tf


@pytest.mark.regression("Q04-B-F1")
def test_q04_b_f1_delta_watcher_ignores_api_filled_service_scaling() -> None:
    """Stage 02 Delta Watcher must ignore the API-filled service-level scaling block to keep zero drift.

    The Cloud Run v2 API returns service-level scaling zeros after an update. If Terraform tracks the
    block, the second plan shows a perpetual diff. Revision scaling stays declared in template.scaling.
    """
    dw_run_tf = strip_hcl_comments(
        (REPO_ROOT / "deploy/02-factory-runtime/lite-vm/delta_watcher.tf").read_text(encoding="utf-8")
    )
    service = dw_run_tf.split('resource "google_cloud_run_v2_service" "delta_watcher"', 1)[1]
    service = service.split('resource "google_cloud_run_v2_service_iam_member"', 1)[0]
    assert re.search(r"lifecycle\s*\{\s*ignore_changes\s*=\s*\[scaling\]", service)
    template_scaling = re.search(r"template\s*\{.*?scaling\s*\{(?P<body>[^}]*)\}", service, re.DOTALL)
    assert template_scaling is not None
    assert "min_instance_count = 0" in template_scaling.group("body")
    assert "max_instance_count = 1" in template_scaling.group("body")


@pytest.mark.regression("HC16-F2")
def test_hc16_f2_cloud_init_uses_https_base_url() -> None:
    """Lite-VM cloud-init must default SCION_SERVER_BASE_URL to https:// for Scion v0.4.0-preview.5+."""
    tpl = (REPO_ROOT / "deploy/02-factory-runtime/lite-vm/cloud-init.tftpl").read_text(encoding="utf-8")
    assert "https://${name_prefix}-hub-vm.internal:8080" in tpl
    assert "http://${name_prefix}-hub-vm.internal:8080" not in tpl


def test_workflows_dockerfiles_cloud_init_and_oss_disclaimer_hardening() -> None:
    """Locks pinned Actions SHAs, root-owned container paths, cloud-init set -eu, and Google disclaimer."""
    workflow_paths = [
        REPO_ROOT / ".github/workflows/ci.yml",
        REPO_ROOT / ".github/workflows/docs.yml",
        REPO_ROOT / "packs/gecx/repo-scaffold/.github/workflows/gecx-verdict-gate.yml",
        REPO_ROOT / "packs/adk/repo-scaffold/.github/workflows/adk-verdict-gate.yml",
        REPO_ROOT / "packs/generic/repo-scaffold/.github/workflows/generic-verdict-gate.yml",
    ]
    uses_re = re.compile(r"uses:\s*([A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+)@([A-Za-z0-9_.-]+)")
    sha40_re = re.compile(r"^[0-9a-f]{40}$")
    for wf_path in workflow_paths:
        text = wf_path.read_text(encoding="utf-8")
        for action, ref in uses_re.findall(text):
            assert sha40_re.match(ref), f"{wf_path.name} uses unpinned action {action}@{ref}"

    for pack_wf in workflow_paths[2:]:
        text = pack_wf.read_text(encoding="utf-8")
        assert "curl -fsS -X DELETE" not in text
        assert "create_credentials_file: false" in text
        assert ":/workspace:ro" in text

    gen_wf = workflow_paths[4].read_text(encoding="utf-8")
    assert "DEPLOY_TARGET=" in gen_wf
    assert '"custom"' in gen_wf
    assert "--teardown" in gen_wf

    for df_rel in ("packs/adk/Dockerfile", "packs/gecx/Dockerfile", "scripts/delta-watcher/Dockerfile"):
        df = (REPO_ROOT / df_rel).read_text(encoding="utf-8")
        assert "chown -R scion" not in df
        assert "chown -R root:root" in df or "--chown=root:root" in df
        assert "go-w" in df

    for df_rel in ("core-gcp-fde/images/base.Dockerfile", "scripts/delta-watcher/Dockerfile"):
        df = (REPO_ROOT / df_rel).read_text(encoding="utf-8")
        assert "python:3.12-slim-bookworm@sha256:" in df

    ci_tpl = (REPO_ROOT / "deploy/02-factory-runtime/lite-vm/cloud-init.tftpl").read_text(encoding="utf-8")
    assert "set -eu" in ci_tpl
    assert "mktemp -d" in ci_tpl

    dw_tf = (REPO_ROOT / "deploy/02-factory-runtime/lite-vm/delta_watcher.tf").read_text(encoding="utf-8")
    assert "max_instance_request_concurrency = 1" in dw_tf

    assert (REPO_ROOT / "LICENSE").is_file()
    assert "Apache License" in (REPO_ROOT / "LICENSE").read_text(encoding="utf-8")
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "not an officially supported Google product" in readme
    assert "Vulnerability Rewards Program" in readme


def test_compat_scion_preview5_pins_and_stage02_defaults() -> None:
    """Confirms single root compat.yaml pins Scion v0.4.0-preview.5 with matching Stage 02 defaults."""
    expected_tag = "v0.4.0-preview.5"
    expected_sha = "156b3fe2c4c60f7d8d9e0489c80e6ada441029d31e6566157611f7c04e0984a6"
    root_compat = REPO_ROOT / "compat.yaml"
    data = yaml.safe_load(root_compat.read_text(encoding="utf-8"))
    scion_cfg = data["scion"]
    assert expected_tag in scion_cfg["tested"], f"{root_compat} missing {expected_tag}"
    assert "v0.4.0-preview.4" in scion_cfg["tested"], f"{root_compat} dropped backward compat for v0.4.0-preview.4"
    assert scion_cfg["binary_sha256"] == expected_sha, f"{root_compat} sha mismatch"
    assert expected_tag in scion_cfg["binary_url"], f"{root_compat} binary_url mismatch"
    for pack_name in ("adk", "gecx", "generic", "_template-pack"):
        assert not (REPO_ROOT / f"packs/{pack_name}/compat.yaml").exists()

    lite_vars = (REPO_ROOT / "deploy/02-factory-runtime/lite-vm/variables.tf").read_text(encoding="utf-8")
    assert f'default     = "{expected_tag}"' in lite_vars
    assert f'default     = "{expected_sha}"' in lite_vars


@pytest.mark.regression("DEPS-HYGIENE")
def test_docs_workflow_concurrency_and_dependabot_guardrails() -> None:
    """Checks that docs.yml isolates PR concurrency and dependabot.yml limits proactive updates to monthly Actions."""
    docs_wf = yaml.safe_load((REPO_ROOT / ".github/workflows/docs.yml").read_text(encoding="utf-8"))
    concurrency = docs_wf.get("concurrency") or {}
    group_expr = str(concurrency.get("group", ""))
    assert group_expr != "pages", "docs.yml must isolate PR concurrency so concurrent PR builds never cancel"
    assert "pull_request.number" in group_expr

    dep_cfg = yaml.safe_load((REPO_ROOT / ".github/dependabot.yml").read_text(encoding="utf-8"))
    updates = dep_cfg.get("updates") or []
    assert len(updates) == 1, "dependabot.yml must keep only the monthly grouped github-actions entry"
    actions_entry = updates[0]
    assert actions_entry.get("package-ecosystem") == "github-actions"
    assert (actions_entry.get("schedule") or {}).get("interval") == "monthly"
    assert actions_entry.get("open-pull-requests-limit") == 1
    assert (actions_entry.get("cooldown") or {}).get("default-days", 0) >= 14
    assert "*" in ((actions_entry.get("groups") or {}).get("github-actions") or {}).get("patterns", [])
    assert set(actions_entry.get("directories") or []) >= {
        "/",
        "/packs/gecx/repo-scaffold",
        "/packs/adk/repo-scaffold",
        "/packs/generic/repo-scaffold",
    }


@pytest.mark.regression("Q04-A-F2")
def test_q04_a_f2_iam_propagation_budgets_cover_live_latency() -> None:
    """Locks Q04-A-F2: documented IAM propagation waits cover the live TokenCreator (150 s) and WI (3 min) delays."""
    skill = (REPO_ROOT / ".agents/skills/gcp-fde-hillclimbing/SKILL.md").read_text(encoding="utf-8")
    assert "up to `30 x 10s`" in skill
    assert "up to `10 x 6s` before" not in skill
    deploy_readme = (REPO_ROOT / "deploy/README.md").read_text(encoding="utf-8")
    assert "Workload Identity bindings propagate in 1-5 min" in deploy_readme
    assert "retry for up to 5 min" in deploy_readme


@pytest.mark.regression("DOGFOOD-01")
def test_dogfood_stage02_iap_proxy_and_delta_watcher_cloudbuild() -> None:
    """Locks DOGFOOD-01: additive Stage 02 Cloud Run IAP Proxy (zero allUsers) and Delta Watcher cloudbuild.yaml."""
    lite_dir = REPO_ROOT / "deploy" / "02-factory-runtime" / "lite-vm"
    iap_tf = (lite_dir / "iap_proxy.tf").read_text(encoding="utf-8")
    assert 'provider            = google-beta' in iap_tf
    assert 'launch_stage        = "BETA"' in iap_tf
    assert "iap_enabled         = true" in iap_tf
    assert 'service  = "iap.googleapis.com"' in iap_tf
    assert 'role     = "roles/run.invoker"' in iap_tf
    assert "google_project_service_identity.iap_sa[0].email" in iap_tf
    assert 'role                   = "roles/iap.httpsResourceAccessor"' in iap_tf
    hcl_non_comment = "\n".join(ln for ln in iap_tf.splitlines() if not ln.lstrip().startswith("#"))
    assert "allUsers" not in hcl_non_comment and "allAuthenticatedUsers" not in hcl_non_comment
    assert 'path = "/proxy-healthz"' in iap_tf
    assert 'timeout = "3600s"' in iap_tf
    assert "ignore_changes = [scaling, launch_stage]" in iap_tf

    vars_tf = (lite_dir / "variables.tf").read_text(encoding="utf-8")
    assert 'variable "enable_iap_proxy"' in vars_tf
    assert 'm != "allUsers" && m != "allAuthenticatedUsers"' in vars_tf
    assert 'variable "iap_proxy_image"' in vars_tf and "@sha256:[0-9a-f]{64}" in vars_tf

    cloud_init = (lite_dir / "cloud-init.tftpl").read_text(encoding="utf-8")
    assert 'mode: "proxy"' in cloud_init
    assert 'provider: "iap"' in cloud_init
    assert 'audience: "${iap_proxy_audience}"' in cloud_init

    outputs_tf = (lite_dir / "outputs.tf").read_text(encoding="utf-8")
    assert 'output "iap_proxy_service_uri"' in outputs_tf
    assert 'output "iap_proxy_audience"' in outputs_tf

    dw_cb = yaml.safe_load((REPO_ROOT / "scripts" / "delta-watcher" / "cloudbuild.yaml").read_text(encoding="utf-8"))
    assert dw_cb["options"]["logging"] == "CLOUD_LOGGING_ONLY"
