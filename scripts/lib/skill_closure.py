"""Deterministic skill-name closure (G1), reference-path closure (G2), and trigger-phrase gate (F-08).

Verifies self-consistency across every role in a pack without heuristic text regexes:
1. G1 (Name closure): every skill token from the closed universe U cited in a role's eager
   prompts, mounted SKILL.md files, or mounted references/*.md files must be mounted on that role,
   be an embedded Scion platform skill, or match an explicit waiver in pack.yaml. Unused waivers
   and skill-level wildcard waivers fail closed.
2. G2 (Reference closure): every `references/<path>.md` token inside a mounted skill must
   resolve inside that skill or a co-mounted sibling skill on the same role, or match an
   explicit waiver. Unused waivers fail closed.
3. Authored trigger phrases (F-08): every non-vendored skill must declare a string frontmatter
   description containing an affirmative "Use when" trigger clause.
"""
from __future__ import annotations

import json
import pathlib
import re
from typing import Any

from scripts.lib.budget_engine import parse_skill_frontmatter_strict
from scripts.lib.io_utils import load_yaml
from scripts.lib.upstream_patches import load_patched_upstream_template

# Fallback platform skill set if canaries/scion/cli_contract.json is absent in a miniature fixture.
_DEFAULT_SCION_PLATFORM_SKILLS: frozenset[str] = frozenset(
    {
        "agent-design",
        "git-operations",
        "git-sandbox",
        "jira",
        "scion-access-token-link",
        "scion-agent-manage",
        "scion-artifacts",
        "scion-cli-operations",
        "scion-conversation",
        "scion-messaging",
        "scion-scheduler",
        "scion-system-one",
        "scion-triggers",
        "scion-web-serving",
        "team-creation",
    }
)

# External non-repo skills cited by upstream scion-frontiers/agent-team templates outside skills/.
UPSTREAM_UNVENDORED_EXTERNAL_SKILLS: frozenset[str] = frozenset(
    {
        "gcs-auth-proxy",
        "gcs-static-site",
    }
)

REFERENCE_MD_RE = re.compile(r"(?<![A-Za-z0-9_./-])references/[A-Za-z0-9_./-]+\.md\b")
URL_RE = re.compile(r"https?://[^\s<>()\[\]\"'`|,]+")
AFFIRMATIVE_USE_WHEN_RE = re.compile(r"(?<!not\s)(?<!n't\s)(?<!never\s)\buse when\b")


def _strip_urls(text: str) -> str:
    """Removes HTTP(S) citation URLs without swallowing adjacent punctuation or tokens."""
    return URL_RE.sub(" ", text)


def load_scion_platform_skills(repo_root: pathlib.Path) -> frozenset[str]:
    """Loads embedded Scion runtime platform skills from canaries/scion/cli_contract.json."""
    contract_path = repo_root / "canaries" / "scion" / "cli_contract.json"
    if contract_path.is_file():
        try:
            data = json.loads(contract_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = {}
        raw = data.get("embedded_platform_skills") if isinstance(data, dict) else None
        if isinstance(raw, list) and raw:
            return frozenset(str(item).strip() for item in raw if str(item).strip())
    return _DEFAULT_SCION_PLATFORM_SKILLS


def build_skill_name_universe(repo_root: pathlib.Path, pack_cfg: dict[str, Any]) -> set[str]:
    """Builds the closed universe U of known skill names independently of skills.lock."""
    universe: set[str] = set(load_scion_platform_skills(repo_root)) | set(UPSTREAM_UNVENDORED_EXTERNAL_SKILLS)

    for item in pack_cfg.get("project_skills", []):
        if isinstance(item, dict):
            name = str(item.get("name") or "").strip()
            if name:
                universe.add(name)

    # Read complete upstream skill inventories recorded in vendor/*/UPSTREAM_PIN.yaml.
    vendor_root = repo_root / "vendor"
    if vendor_root.is_dir():
        for pin_yaml in sorted(vendor_root.glob("*/UPSTREAM_PIN.yaml")):
            pin_data = load_yaml(pin_yaml)
            if isinstance(pin_data, dict):
                for sname in pin_data.get("upstream_skills") or []:
                    clean = str(sname or "").strip()
                    if clean:
                        universe.add(clean)

    for base in (vendor_root, repo_root / "core-gcp-fde" / "skills", repo_root / "packs"):
        if not base.is_dir():
            continue
        for skill_md in base.rglob("SKILL.md"):
            if "_template-pack" in skill_md.parts:
                continue
            universe.add(skill_md.parent.name)

    return universe


def _find_skill_tokens(text: str, universe: set[str], exclude: set[str]) -> set[str]:
    """Returns every skill name in universe that appears as an exact hyphen-safe token in text."""
    cleaned = _strip_urls(text)
    found: set[str] = set()
    for token in universe:
        if token in exclude or token not in cleaned:
            continue
        if re.search(rf"(?<![A-Za-z0-9_-]){re.escape(token)}(?![A-Za-z0-9_-])", cleaned):
            found.add(token)
    return found


def _match_waiver(
    waivers: list[tuple[int, dict[str, Any]]],
    used_indices: set[int],
    role_name: str,
    target: str,
    kind: str,
) -> bool:
    """Checks whether a valid waiver covers (role_name, target, kind) and marks it used."""
    for idx, waiver in waivers:
        if waiver.get("kind") != kind or waiver.get("target") != target:
            continue
        w_role = str(waiver.get("role") or "")
        if kind == "skill" and w_role == "*":
            continue
        if w_role == role_name or (kind == "reference" and w_role == "*"):
            used_indices.add(idx)
            return True
    return False


def _role_eager_texts(
    repo_root: pathlib.Path,
    pack_dir: pathlib.Path,
    tpl_spec: dict[str, Any],
) -> tuple[list[tuple[str, str]], list[str]]:
    """Collects the exact post-patch eager prompt fragments composed for one specialist role."""
    role_name = str(tpl_spec["name"])
    base_role = str(tpl_spec["base_role"])
    include_upstream_base = bool(tpl_spec.get("include_upstream_base", True))
    delta_dir_rel = tpl_spec.get("delta_dir")

    fragments: list[tuple[str, str]] = []
    patch_errors: list[str] = []
    core_delta = repo_root / "core-gcp-fde" / "templates" / role_name / "delta.md"
    if core_delta.is_file():
        fragments.append((f"core-delta:{role_name}", core_delta.read_text(encoding="utf-8")))
    if delta_dir_rel:
        pack_delta = pack_dir / str(delta_dir_rel) / "delta.md"
        if pack_delta.is_file():
            fragments.append((f"pack-delta:{role_name}", pack_delta.read_text(encoding="utf-8")))
    if include_upstream_base:
        for fname in ("agents.md", "system-prompt.md"):
            try:
                patched_text, exists = load_patched_upstream_template(
                    repo_root, base_role, fname, include_upstream_base=True
                )
            except ValueError as exc:
                patch_errors.append(str(exc))
                continue
            if exists:
                fragments.append((f"upstream:{base_role}/{fname}", patched_text))
    return fragments, patch_errors


def _validate_authored_trigger(skill_md: pathlib.Path, skill_name: str, label: str) -> str | None:
    """Verifies an authored SKILL.md declares a string description with an affirmative 'Use when' clause."""
    fm, fm_err = parse_skill_frontmatter_strict(skill_md)
    if fm_err:
        return f"Trigger-phrase check (F-08): {label} '{skill_name}' has invalid frontmatter ({fm_err})."
    raw_desc = fm.get("description")
    if not isinstance(raw_desc, str) or not raw_desc.strip():
        return f"Trigger-phrase check (F-08): {label} '{skill_name}' must declare a non-empty string description."
    if not AFFIRMATIVE_USE_WHEN_RE.search(raw_desc.lower()):
        return (
            f"Trigger-phrase check (F-08): {label} '{skill_name}' description must include "
            "an affirmative 'Use when' clause."
        )
    return None


def check_pack_skill_closure(repo_root: pathlib.Path, pack_dir: pathlib.Path) -> list[str]:
    """Runs G1 skill-name closure, G2 reference-path closure, and F-08 trigger-phrase validation."""
    errors: list[str] = []
    pack_cfg = load_yaml(pack_dir / "pack.yaml")
    platform_skills = load_scion_platform_skills(repo_root)
    universe = build_skill_name_universe(repo_root, pack_cfg)

    raw_waivers = pack_cfg.get("skill_reference_waivers")
    valid_waivers: list[tuple[int, dict[str, Any]]] = []
    if raw_waivers is not None and not isinstance(raw_waivers, list):
        errors.append(f"Invalid skill_reference_waivers in {pack_dir.name}/pack.yaml: expected a list.")
        raw_waivers = []
    for idx, entry in enumerate(raw_waivers or []):
        if not isinstance(entry, dict):
            errors.append(
                f"Malformed skill_reference_waivers[{idx}] in {pack_dir.name}/pack.yaml: expected mapping."
            )
            continue
        if entry.get("kind") == "skill" and str(entry.get("role") or "") == "*":
            errors.append(
                f"Wildcard role '*' is forbidden for kind='skill' waiver target='{entry.get('target')}' "
                f"in {pack_dir.name}/pack.yaml. Scope skill waivers to explicit role names."
            )
            continue
        valid_waivers.append((idx, entry))
    used_waivers: set[int] = set()

    skill_dirs: dict[str, pathlib.Path] = {}
    project_attached: set[str] = set()
    for item in pack_cfg.get("project_skills", []):
        if not isinstance(item, dict):
            continue
        name = str(item["name"])
        local_rel = str(item["local_dir"])
        sdir = repo_root / local_rel
        skill_dirs[name] = sdir
        if bool(item.get("attach_to_project", True)):
            project_attached.add(name)

        skill_md = sdir / "SKILL.md"
        if not local_rel.startswith("vendor/") and skill_md.is_file():
            trig_err = _validate_authored_trigger(skill_md, name, "authored skill")
            if trig_err:
                errors.append(trig_err)

    # Also enforce F-08 on FDE host skills (such as factory-onboard) shipped outside project_skills.
    core_skills_root = repo_root / "core-gcp-fde" / "skills"
    if core_skills_root.is_dir():
        for core_md in sorted(core_skills_root.glob("*/SKILL.md")):
            cname = core_md.parent.name
            if cname in skill_dirs:
                continue
            trig_err = _validate_authored_trigger(core_md, cname, "authored core skill")
            if trig_err:
                errors.append(trig_err)

    for tpl in pack_cfg.get("specialist_templates", []):
        if not isinstance(tpl, dict):
            continue
        role_name = str(tpl["name"])
        role_skills = {str(s) for s in tpl.get("role_skills", [])}
        mounted_local = project_attached | role_skills
        mounted_all = mounted_local | platform_skills
        mounted_dirs = [skill_dirs[s] for s in sorted(mounted_local) if s in skill_dirs and skill_dirs[s].is_dir()]

        # G1 on eager prompt fragments (using the exact post-patch text compiled into Release Kits).
        eager_frags, patch_errs = _role_eager_texts(repo_root, pack_dir, tpl)
        errors.extend(patch_errs)
        for source_label, text in eager_frags:
            for token in sorted(_find_skill_tokens(text, universe, mounted_all)):
                if not _match_waiver(valid_waivers, used_waivers, role_name, token, "skill"):
                    errors.append(
                        f"G1 skill-name closure: role '{role_name}' cites unmounted skill '{token}' "
                        f"in {source_label}. Mount it, patch out the reference, or add a pack.yaml waiver."
                    )

        # G1 and G2 across mounted SKILL.md and references/*.md files.
        for sname in sorted(mounted_local):
            sdir = skill_dirs.get(sname)
            if not sdir or not sdir.is_dir():
                continue
            skill_md = sdir / "SKILL.md"
            md_files = [skill_md] if skill_md.is_file() else []
            refs_dir = sdir / "references"
            if refs_dir.is_dir():
                md_files.extend(sorted(refs_dir.rglob("*.md")))

            for md_file in md_files:
                raw_text = md_file.read_text(encoding="utf-8", errors="replace")
                rel_src = md_file.relative_to(sdir)
                for token in sorted(_find_skill_tokens(raw_text, universe, mounted_all | {sname})):
                    if not _match_waiver(valid_waivers, used_waivers, role_name, token, "skill"):
                        errors.append(
                            f"G1 skill-name closure: role '{role_name}' mounts '{sname}/{rel_src}' which cites "
                            f"unmounted skill '{token}'. Co-mount it or add a pack.yaml waiver."
                        )

                md_text = _strip_urls(raw_text)
                for ref_target in sorted(set(REFERENCE_MD_RE.findall(md_text))):
                    resolved_ok = False
                    for mdir in mounted_dirs:
                        mdir_root = mdir.resolve()
                        cand = (mdir_root / ref_target).resolve()
                        if cand.is_relative_to(mdir_root) and cand.is_file():
                            resolved_ok = True
                            break
                    if resolved_ok:
                        continue
                    if not _match_waiver(valid_waivers, used_waivers, role_name, ref_target, "reference"):
                        errors.append(
                            f"G2 reference closure: role '{role_name}' skill '{sname}/{rel_src}' cites "
                            f"'{ref_target}', which resolves in no mounted skill on this role."
                        )

    # Unused waivers fail closed so retired overrides never linger in pack.yaml.
    for idx, waiver in valid_waivers:
        if idx not in used_waivers:
            errors.append(
                f"Unused skill_reference_waiver in {pack_dir.name}/pack.yaml: "
                f"role='{waiver.get('role')}', kind='{waiver.get('kind')}', target='{waiver.get('target')}'."
            )

    return errors
