"""Unified compatibility resolution, schema meta-validation, and upstream pin consistency checks.

Maintains a single root compat.yaml with per-pack overrides under `packs:`, enforces that
no duplicate packs/*/compat.yaml files drift, validates Draft 2020-12 JSON Schemas, and
checks Dockerfiles, Terraform defaults, NOTICE, and pack manifests against declared pins.
"""
from __future__ import annotations

import copy
import pathlib
import re
from typing import Any

from scripts.lib.io_utils import load_json, load_yaml

def resolve_core_version(repo_root: pathlib.Path | None = None) -> str:
    """Reads the canonical catalog core version from root compat.yaml without hardcoded literals (INV-24)."""
    here = pathlib.Path(__file__).resolve()
    root = repo_root or (here.parents[2] if len(here.parents) > 2 else here.parents[-1])
    for cand in (root / "compat.yaml", pathlib.Path("/opt/gcp-fde/compat.yaml")):
        if cand.is_file():
            ver = str(load_yaml(cand).get("pack_version") or "").strip()
            if ver:
                return ver
    raise FileNotFoundError(f"Cannot resolve core version: compat.yaml missing under '{root}'.")


CORE_VERSION = resolve_core_version()
_SCION_URL_TAG_RE = re.compile(r"/releases/download/([^/]+)/")


def resolve_pack_compat(
    root_compat: dict[str, Any],
    pack_name: str,
    *,
    fallback_version: str = "",
) -> dict[str, Any]:
    """Materializes a flat pack-specific compat dictionary from the unified root compat.yaml."""
    packs_map = root_compat.get("packs") if isinstance(root_compat.get("packs"), dict) else {}
    override = packs_map.get(pack_name) if isinstance(packs_map.get(pack_name), dict) else None
    if override is None:
        if str(root_compat.get("pack") or "") == pack_name:
            flat = copy.deepcopy(root_compat)
            flat.pop("packs", None)
            return flat
        if fallback_version:
            template_override = packs_map.get("example-pack") if isinstance(packs_map.get("example-pack"), dict) else {}
            override = {
                "pack_version": fallback_version,
                "toolchain": {},
                "images": {
                    f"{pack_name}-runtime": f"us-central1-docker.pkg.dev/REPLACE_HUB_PROJECT/factory-images/{pack_name}-runtime@sha256:{'0' * 64}"
                },
                "canary": copy.deepcopy(template_override.get("canary") or root_compat["canary"]),
            }
        else:
            raise ValueError(f"Pack '{pack_name}' is not registered under root compat.yaml packs.")

    base_images = root_compat.get("images") if isinstance(root_compat.get("images"), dict) else {}
    merged_images: dict[str, str] = {}
    if "core-gcp-fde-base" in base_images:
        merged_images["core-gcp-fde-base"] = str(base_images["core-gcp-fde-base"])
    merged_images.update(copy.deepcopy(override.get("images") or {}))
    return {
        "schema_version": str(root_compat.get("schema_version") or "1"),
        "pack": pack_name,
        "pack_version": str(override["pack_version"]),
        "scion": copy.deepcopy(root_compat["scion"]),
        "agent_team": copy.deepcopy(root_compat["agent_team"]),
        "toolchain": copy.deepcopy(override.get("toolchain") or {}),
        "images": merged_images,
        "models": copy.deepcopy(root_compat["models"]),
        "canary": copy.deepcopy(override["canary"]),
    }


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
    """Verifies root compat.yaml is the single source of truth with zero duplicate pack compat files."""
    errors: list[str] = []
    root_compat_path = repo_root / "compat.yaml"
    if not root_compat_path.exists():
        return ["Missing root compat.yaml."]
    root_cfg = load_yaml(root_compat_path)
    packs_dir = repo_root / "packs"
    if not packs_dir.is_dir():
        return errors

    for stray in sorted(packs_dir.glob("*/compat.yaml")):
        rel = stray.relative_to(repo_root).as_posix()
        errors.append(f"Duplicate compat file '{rel}' is forbidden: register pack overrides in root compat.yaml.")

    packs_map = root_cfg.get("packs") if isinstance(root_cfg.get("packs"), dict) else {}
    for pack_yaml in sorted(packs_dir.glob("*/pack.yaml")):
        pcfg = load_yaml(pack_yaml)
        pname = str((pcfg.get("pack") or {}).get("name") or "")
        pver = str((pcfg.get("pack") or {}).get("version") or "")
        if pname not in packs_map:
            errors.append(f"Root compat.yaml packs block lacks entry for pack '{pname}'.")
        elif str(packs_map[pname].get("pack_version") or "") != pver:
            errors.append(f"compat.yaml packs.{pname}.pack_version != {pack_yaml.relative_to(repo_root)} '{pver}'.")
        tc_manifest = pack_yaml.parent / "toolchain-manifest.json"
        if tc_manifest.is_file():
            tc_ver = str(load_json(tc_manifest).get("pack_version") or "")
            if tc_ver and tc_ver != pver:
                errors.append(
                    f"{tc_manifest.relative_to(repo_root)} pack_version '{tc_ver}' != pack.yaml '{pver}'."
                )
    return errors


def _extract_regex(path: pathlib.Path, pattern: str) -> str:
    """Extracts capture group 1 from path using a multiline/dotall regex or returns empty string."""
    if not path.is_file():
        return ""
    m = re.search(pattern, path.read_text(encoding="utf-8"), re.DOTALL | re.MULTILINE)
    return m.group(1) if m else ""


def check_upstream_pin_consistency(repo_root: pathlib.Path) -> list[str]:
    """Verifies declared upstream pins match Terraform defaults, Dockerfiles, pack manifests, canary, and NOTICE."""
    errors: list[str] = []
    root_compat = load_yaml(repo_root / "compat.yaml")
    scion_cfg = root_compat.get("scion") or {}
    m_tag = _SCION_URL_TAG_RE.search(str(scion_cfg.get("binary_url") or ""))
    scion_tag = m_tag.group(1) if m_tag else str((scion_cfg.get("tested") or [""])[0])
    team_commit = str((root_compat.get("agent_team") or {}).get("commit") or "")
    packs_map = root_compat.get("packs") if isinstance(root_compat.get("packs"), dict) else {}

    # Verify Stage 02 Terraform variables keep scion_version/sha256 unhardcoded (driven from compat.yaml, 2D-2).
    lite_tf = repo_root / "deploy/02-factory-runtime/lite-vm/variables.tf"
    if lite_tf.is_file():
        lite_txt = lite_tf.read_text(encoding="utf-8")
        for var_name in ("scion_version", "scion_binary_sha256"):
            m_var = re.search(rf'variable\s+"{var_name}"\s*\{{([^}}]*)\}}', lite_txt, re.DOTALL)
            if not m_var:
                errors.append(f"Pin drift: lite-vm/variables.tf missing variable '{var_name}'.")
            elif re.search(r"^\s*default\s*=", m_var.group(1), re.MULTILINE):
                errors.append(
                    f"Pin drift: lite-vm/variables.tf variable '{var_name}' must not hardcode a default (driven from compat.yaml, 2D-2)."
                )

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

    # Verify ADK agents-cli pin across root compat.yaml, vendor pin, Dockerfile, and pack.yaml.
    adk_tc = (packs_map.get("adk") or {}).get("toolchain") or {}
    cli_cfg = adk_tc.get("google_agents_cli") or {}
    if cli_cfg:
        cli_ver, cli_sha = str(cli_cfg.get("pip_version") or ""), str(cli_cfg.get("skill_commit") or "")
        cli_pin = repo_root / "vendor/agents-cli/UPSTREAM_PIN.yaml"
        if cli_pin.is_file():
            pin_data = load_yaml(cli_pin)
            if str(pin_data.get("commit") or "") != cli_sha or str(pin_data.get("tag") or "").lstrip("v") != cli_ver:
                errors.append("Pin drift: vendor/agents-cli/UPSTREAM_PIN.yaml != compat.yaml packs.adk.")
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

    # Verify GECX cxas-scrapi pin across root compat.yaml, Dockerfile, and pack.yaml.
    gecx_tc = (packs_map.get("gecx") or {}).get("toolchain") or root_compat.get("toolchain") or {}
    cx_cfg = gecx_tc.get("cxas_scrapi") or {}
    if cx_cfg:
        cx_ver, cx_sha = str(cx_cfg.get("pip_version") or ""), str(cx_cfg.get("skill_commit") or "")
        gecx_df = repo_root / "packs/gecx/Dockerfile"
        if gecx_df.is_file():
            if _extract_regex(gecx_df, r"^ARG\s+CXAS_VERSION=([^\s]+)") != cx_ver:
                errors.append(f"Pin drift: packs/gecx/Dockerfile CXAS_VERSION != '{cx_ver}'.")
            if _extract_regex(gecx_df, r"^ARG\s+FOUNDRY_COMMIT=([0-9a-f]{40})") != cx_sha:
                errors.append("Pin drift: packs/gecx/Dockerfile FOUNDRY_COMMIT != compat.yaml packs.gecx.")
        gecx_pack = repo_root / "packs/gecx/pack.yaml"
        if gecx_pack.is_file():
            for asset in load_yaml(gecx_pack).get("vendored_image_assets", []):
                if asset.get("upstream_repo") == "GoogleCloudPlatform/cxas-scrapi" and str(asset.get("commit") or "") != cx_sha:
                    errors.append("Pin drift: packs/gecx/pack.yaml cxas-agent-foundry commit != compat.")

    # Verify vendored addyosmani/agent-skills pin consistency across vendor/, skills.lock, and NOTICE.
    addy_pin = repo_root / "vendor/addyosmani-agent-skills/UPSTREAM_PIN.yaml"
    addy_commit = ""
    if addy_pin.is_file():
        addy_commit = str(load_yaml(addy_pin).get("commit") or "")
        lock_path = repo_root / "skills.lock"
        if lock_path.is_file():
            lock_cfg = load_yaml(lock_path) or {}
            addy_lock_commits = {
                str(e.get("commit") or "")
                for e in (lock_cfg.get("skills") or [])
                if isinstance(e, dict) and e.get("repository") == "addyosmani/agent-skills"
            }
            if addy_lock_commits and addy_lock_commits != {addy_commit}:
                errors.append("Pin drift: vendor/addyosmani-agent-skills/UPSTREAM_PIN.yaml commit != skills.lock.")

    # Verify every vendored OSS root ships its verbatim LICENSE file (F-15).
    vendor_dir = repo_root / "vendor"
    if vendor_dir.is_dir():
        for pin_yaml in sorted(vendor_dir.glob("*/UPSTREAM_PIN.yaml")):
            lic_file = pin_yaml.parent / "LICENSE"
            if not lic_file.is_file():
                errors.append(f"License compliance (F-15): missing verbatim LICENSE file at {lic_file.relative_to(repo_root)}.")

    # Verify NOTICE mentions the active pinned commits and Scion version.
    notice_path = repo_root / "NOTICE"
    if notice_path.is_file():
        notice_txt = notice_path.read_text(encoding="utf-8")
        if scion_tag and scion_tag not in notice_txt:
            errors.append(f"Pin drift: NOTICE missing pinned Scion version '{scion_tag}'.")
        if team_commit and team_commit not in notice_txt:
            errors.append("Pin drift: NOTICE missing pinned agent-team commit.")
        if addy_commit and addy_commit not in notice_txt:
            errors.append("Pin drift: NOTICE missing pinned addyosmani/agent-skills commit.")

    downgrade_floor = str(scion_cfg.get("downgrade_floor") or "").strip()
    upgrade_doc = repo_root / "docs/UPGRADE_AND_MAINTENANCE.md"
    if downgrade_floor and (repo_root / "docs").is_dir():
        if not upgrade_doc.is_file():
            errors.append(
                f"Pin drift: docs/UPGRADE_AND_MAINTENANCE.md is missing (expected 'downgrade_floor: {downgrade_floor}')."
            )
        else:
            floor_re = re.compile(rf"downgrade_floor:\s*{re.escape(downgrade_floor)}(?![A-Za-z0-9_-])")
            if not floor_re.search(upgrade_doc.read_text(encoding="utf-8")):
                errors.append(
                    f"Pin drift: docs/UPGRADE_AND_MAINTENANCE.md missing 'downgrade_floor: {downgrade_floor}' from compat.yaml."
                )
    binary_sha = str(scion_cfg.get("binary_sha256") or "").strip()
    walkthrough_doc = repo_root / "docs/HANDS_ON_WALKTHROUGH.md"
    if binary_sha and walkthrough_doc.is_file():
        if f'SCION_SHA="{binary_sha}"' not in walkthrough_doc.read_text(encoding="utf-8"):
            errors.append(
                f"Pin drift: docs/HANDS_ON_WALKTHROUGH.md missing SCION_SHA=\"{binary_sha}\" from compat.yaml."
            )
    errors.extend(check_cloud_init_no_legacy_settings_keys(repo_root))
    return errors


_LEGACY_SETTINGS_KEY_RE = re.compile(r"""^["']?(active_profile|profiles|runtimes)["']?\s*:""", re.MULTILINE)
_TF_DIRECTIVE_LINE_RE = re.compile(r"^\s*%\{.*\}\s*$")


def check_cloud_init_no_legacy_settings_keys(repo_root: pathlib.Path) -> list[str]:
    """Rejects legacy active_profile, profiles, and runtimes keys in lite-vm cloud-init settings.yaml.

    Scion v0.5.0 `preflight --settings-only --hosted` does not reject these legacy keys, so this
    static check acts as the fail-closed guard.
    """
    import textwrap

    tpl_path = repo_root / "deploy/02-factory-runtime/lite-vm/cloud-init.tftpl"
    if not tpl_path.is_file():
        return []
    raw = tpl_path.read_text(encoding="utf-8")
    m = re.search(r"cat > /home/scion/\.scion/settings\.yaml <<'EOF'\n(.*?)\n    EOF", raw, re.DOTALL)
    if not m:
        return ["Pin drift: deploy/02-factory-runtime/lite-vm/cloud-init.tftpl is missing settings.yaml heredoc."]
    # Strip column-0 Terraform template directives before dedent so the 4-space YAML base indent collapses cleanly.
    yaml_lines = [line for line in m.group(1).splitlines() if not _TF_DIRECTIVE_LINE_RE.match(line)]
    body = textwrap.dedent("\n".join(yaml_lines))
    found = sorted(set(_LEGACY_SETTINGS_KEY_RE.findall(body)))
    if found:
        return [
            f"Legacy Scion settings.yaml keys forbidden in cloud-init.tftpl: {', '.join(found)} "
            "(preflight --settings-only does not reject them)."
        ]
    return []
