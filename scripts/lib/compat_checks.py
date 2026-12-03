"""Cross-pack compatibility parity, schema meta-validation, and upstream pin consistency checks.

Enforces that all pack compat.yaml files stay synchronized on Scion, agent-team, and model pins,
every JSON Schema is valid Draft 2020-12, and shipped Dockerfiles, Terraform defaults, NOTICE,
and pack manifests never diverge from declared upstream pins (C1).
"""
from __future__ import annotations

import pathlib
import re

from scripts.lib.io_utils import load_json, load_yaml

CORE_VERSION = "0.8.0"
_SCION_URL_TAG_RE = re.compile(r"/releases/download/([^/]+)/")
_TF_VAR_DEFAULT_RE = r'variable\s+"{name}"\s*\{{[^}}]*?default\s*=\s*"([^"]+)"'


def check_all_schemas_valid(schemas_dir: pathlib.Path, required_names: tuple[str, ...]) -> list[str]:
    """Verifies every required schema exists and passes Draft202012Validator.check_schema."""
    import jsonschema

    errors: list[str] = []
    for name in required_names:
        schema_path = schemas_dir / name
        if not schema_path.exists():
            errors.append(f"Missing required schema: {schema_path}")
            continue
        try:
            schema = load_json(schema_path)
            jsonschema.Draft202012Validator.check_schema(schema)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"Invalid Draft 2020-12 schema '{name}': {exc}")
    return errors


def check_cross_pack_compat_parity(repo_root: pathlib.Path) -> list[str]:
    """Confirms root compat.yaml and every packs/*/compat.yaml share identical scion, agent_team, and models."""
    errors: list[str] = []
    root_compat_path = repo_root / "compat.yaml"
    if not root_compat_path.exists():
        return ["Missing root compat.yaml."]
    root_cfg = load_yaml(root_compat_path)
    expected_scion = root_cfg.get("scion")
    expected_team = root_cfg.get("agent_team")
    expected_models = root_cfg.get("models")

    packs_dir = repo_root / "packs"
    if not packs_dir.is_dir():
        return errors
    for pack_compat in sorted(packs_dir.glob("*/compat.yaml")):
        cfg = load_yaml(pack_compat)
        rel = pack_compat.relative_to(repo_root).as_posix()
        if cfg.get("scion") != expected_scion:
            errors.append(f"Cross-pack drift: {rel} scion block differs from root compat.yaml.")
        if cfg.get("agent_team") != expected_team:
            errors.append(f"Cross-pack drift: {rel} agent_team block differs from root compat.yaml.")
        if cfg.get("models") != expected_models:
            errors.append(f"Cross-pack drift: {rel} models block differs from root compat.yaml.")
    return errors


def _extract_regex(path: pathlib.Path, pattern: str) -> str:
    """Extracts capture group 1 from path using a multiline/dotall regex or returns empty string."""
    if not path.is_file():
        return ""
    m = re.search(pattern, path.read_text(encoding="utf-8"), re.DOTALL | re.MULTILINE)
    return m.group(1) if m else ""


def check_upstream_pin_consistency(repo_root: pathlib.Path) -> list[str]:
    """Verifies declared upstream pins match Terraform defaults, Dockerfiles, pack manifests, canary, and NOTICE (C1)."""
    errors: list[str] = []
    root_compat = load_yaml(repo_root / "compat.yaml")
    scion_cfg = root_compat.get("scion") or {}
    m_tag = _SCION_URL_TAG_RE.search(str(scion_cfg.get("binary_url") or ""))
    scion_tag = m_tag.group(1) if m_tag else str((scion_cfg.get("tested") or [""])[0])
    scion_sha = str(scion_cfg.get("binary_sha256") or "")
    team_commit = str((root_compat.get("agent_team") or {}).get("commit") or "")

    # Verify Stage 02 Terraform defaults and Scion CLI contract match compat.yaml.
    lite_tf = repo_root / "deploy/02-factory-runtime/lite-vm/variables.tf"
    gke_tf = repo_root / "deploy/02-factory-runtime/ha-gke/variables.tf"
    if lite_tf.is_file():
        if _extract_regex(lite_tf, _TF_VAR_DEFAULT_RE.format(name="scion_version")) != scion_tag:
            errors.append(f"Pin drift: lite-vm/variables.tf scion_version != compat.yaml '{scion_tag}'.")
        if _extract_regex(lite_tf, _TF_VAR_DEFAULT_RE.format(name="scion_binary_sha256")) != scion_sha:
            errors.append("Pin drift: lite-vm/variables.tf scion_binary_sha256 != compat.yaml.")
    if gke_tf.is_file() and _extract_regex(gke_tf, _TF_VAR_DEFAULT_RE.format(name="scion_version")) != scion_tag:
        errors.append(f"Pin drift: ha-gke/variables.tf scion_version != compat.yaml '{scion_tag}'.")

    scion_contract = repo_root / "canaries/scion/cli_contract.json"
    if scion_contract.is_file() and load_json(scion_contract).get("scion_version") != scion_tag:
        errors.append(f"Pin drift: canaries/scion/cli_contract.json scion_version != compat.yaml '{scion_tag}'.")

    # Verify agent-team pin consistency across vendor/ and all pack.yaml manifests.
    team_pin = repo_root / "vendor/agent-team/UPSTREAM_PIN.yaml"
    if team_pin.is_file() and str(load_yaml(team_pin).get("commit") or "") != team_commit:
        errors.append("Pin drift: vendor/agent-team/UPSTREAM_PIN.yaml commit != compat.yaml.")
    for pack_yaml in sorted((repo_root / "packs").glob("*/pack.yaml")):
        pcfg = load_yaml(pack_yaml)
        p_commit = str((pcfg.get("upstream") or {}).get("agent_team_commit") or "")
        if p_commit and p_commit != team_commit:
            errors.append(f"Pin drift: {pack_yaml.relative_to(repo_root)} agent_team_commit != compat.yaml.")

    # Verify ADK agents-cli pin across compat, vendor pin, Dockerfile, and pack.yaml.
    adk_compat = repo_root / "packs/adk/compat.yaml"
    if adk_compat.is_file():
        cli_cfg = ((load_yaml(adk_compat).get("toolchain") or {}).get("google_agents_cli") or {})
        cli_ver, cli_sha = str(cli_cfg.get("pip_version") or ""), str(cli_cfg.get("skill_commit") or "")
        cli_pin = repo_root / "vendor/agents-cli/UPSTREAM_PIN.yaml"
        if cli_pin.is_file():
            pin_data = load_yaml(cli_pin)
            if str(pin_data.get("commit") or "") != cli_sha or str(pin_data.get("tag") or "").lstrip("v") != cli_ver:
                errors.append("Pin drift: vendor/agents-cli/UPSTREAM_PIN.yaml != packs/adk/compat.yaml.")
        adk_df = repo_root / "packs/adk/Dockerfile"
        if adk_df.is_file() and _extract_regex(adk_df, r"^ARG\s+AGENTS_CLI_VERSION=([^\s]+)") != cli_ver:
            errors.append(f"Pin drift: packs/adk/Dockerfile AGENTS_CLI_VERSION != '{cli_ver}'.")
        adk_pack = repo_root / "packs/adk/pack.yaml"
        if adk_pack.is_file():
            ap = load_yaml(adk_pack)
            for asset in ap.get("vendored_image_assets", []):
                if asset.get("upstream_repo") == "google/agents-cli" and str(asset.get("commit") or "") != cli_sha:
                    errors.append("Pin drift: packs/adk/pack.yaml vendored_image_assets google/agents-cli commit != compat.")
            for sk in ap.get("project_skills", []):
                if str(sk.get("name", "")).startswith("google-agents-cli-") and str(sk.get("version") or "") != cli_ver:
                    errors.append(f"Pin drift: packs/adk/pack.yaml skill '{sk['name']}' version != '{cli_ver}'.")

    # Verify GECX cxas-scrapi pin across compat, Dockerfile, and pack.yaml.
    gecx_compat = repo_root / "packs/gecx/compat.yaml"
    if gecx_compat.is_file():
        cx_cfg = ((load_yaml(gecx_compat).get("toolchain") or {}).get("cxas_scrapi") or {})
        cx_ver, cx_sha = str(cx_cfg.get("pip_version") or ""), str(cx_cfg.get("skill_commit") or "")
        gecx_df = repo_root / "packs/gecx/Dockerfile"
        if gecx_df.is_file():
            if _extract_regex(gecx_df, r"^ARG\s+CXAS_VERSION=([^\s]+)") != cx_ver:
                errors.append(f"Pin drift: packs/gecx/Dockerfile CXAS_VERSION != '{cx_ver}'.")
            if _extract_regex(gecx_df, r"^ARG\s+FOUNDRY_COMMIT=([0-9a-f]{40})") != cx_sha:
                errors.append("Pin drift: packs/gecx/Dockerfile FOUNDRY_COMMIT != packs/gecx/compat.yaml.")
        gecx_pack = repo_root / "packs/gecx/pack.yaml"
        if gecx_pack.is_file():
            for asset in load_yaml(gecx_pack).get("vendored_image_assets", []):
                if asset.get("upstream_repo") == "GoogleCloudPlatform/cxas-scrapi" and str(asset.get("commit") or "") != cx_sha:
                    errors.append("Pin drift: packs/gecx/pack.yaml cxas-agent-foundry commit != compat.")

    # Verify NOTICE mentions the active pinned commits and Scion version.
    notice_path = repo_root / "NOTICE"
    if notice_path.is_file():
        notice_txt = notice_path.read_text(encoding="utf-8")
        if scion_tag and scion_tag not in notice_txt:
            errors.append(f"Pin drift: NOTICE missing pinned Scion version '{scion_tag}'.")
        if team_commit and team_commit not in notice_txt:
            errors.append("Pin drift: NOTICE missing pinned agent-team commit.")
    return errors
