"""Eager context budget, skill collision detector, lockfile digest verifier, and TTL gate.

Enforces four invariants:
1. Eager bytes per role (upstream agents.md + system-prompt.md + core/pack deltas + mounted skill
   frontmatter descriptions) stay below pack.yaml context_budget.max_eager_bytes_per_role.
   Always-read attached guardrail bodies and lazy SKILL.md + references/ totals are reported.
2. Authored pack/core skills stay <= max_lines_per_pack_skill, SKILL.md YAML frontmatter parses
   cleanly, vendored upstream skills match skills.lock SHA-256 digests, and directory basenames
   match skill names for scion skills publish.
3. No two skills share a colliding name across pack, vendored, or customer overlay skills.
4. No WORKAROUNDS.yaml entry exceeds max_age_days (90 days) without explicit review.
"""
from __future__ import annotations

import datetime as dt
import pathlib
import re
from typing import Any

import yaml

from scripts.lib.io_utils import load_yaml
from scripts.lib.lock_verifier import verify_vendored_skill_dir
from scripts.lib.upstream_patches import load_patched_upstream_template

NUMBERED_RULE_RE = re.compile(r"^\s*\d+\.\s+")
FRONTMATTER_RE = re.compile(r"^---\r?\n(.*?)\r?\n---", re.DOTALL)


def count_lines(path: pathlib.Path) -> int:
    """Returns the line count of a UTF-8 text file."""
    return len(path.read_text(encoding="utf-8").splitlines())


def count_bytes(path: pathlib.Path) -> int:
    """Returns the UTF-8 byte length of a file."""
    return len(path.read_bytes())


def count_delta_rules(delta_md: pathlib.Path) -> int:
    """Counts numbered normative rules in a specialist delta.md file."""
    return sum(1 for line in delta_md.read_text(encoding="utf-8").splitlines() if NUMBERED_RULE_RE.match(line))


def parse_skill_frontmatter_strict(skill_md: pathlib.Path) -> tuple[dict[str, Any], str | None]:
    """Parses YAML frontmatter from SKILL.md and returns an error string when absent or invalid."""
    text = skill_md.read_text(encoding="utf-8")
    match = FRONTMATTER_RE.match(text)
    if not match:
        return {}, "missing leading YAML frontmatter block"
    try:
        parsed = yaml.safe_load(match.group(1))
    except yaml.YAMLError as exc:
        return {}, f"YAML parse error: {exc}"
    if not isinstance(parsed, dict):
        return {}, "frontmatter must be a YAML mapping"
    return parsed, None


def parse_skill_frontmatter(skill_md: pathlib.Path) -> dict[str, Any]:
    """Parses YAML frontmatter from a SKILL.md file and returns an empty dict if absent or invalid."""
    parsed, _ = parse_skill_frontmatter_strict(skill_md)
    return parsed


def skill_frontmatter_bytes(skill_md: pathlib.Path, fallback_name: str) -> int:
    """Measures eager catalog bytes (name + description) injected into a harness skill listing."""
    fm = parse_skill_frontmatter(skill_md)
    name = str(fm.get("name") or fallback_name).strip()
    desc = str(fm.get("description") or "").strip()
    return len(f"{name}: {desc}".encode("utf-8"))


def _skill_lazy_tree_metrics(skill_dir: pathlib.Path) -> tuple[int, int]:
    """Computes total lines and UTF-8 bytes across SKILL.md and all files under references/."""
    total_lines = 0
    total_bytes = 0
    for fpath in sorted(skill_dir.rglob("*")):
        if not fpath.is_file():
            continue
        if fpath.name == "SKILL.md" or "references" in fpath.relative_to(skill_dir).parts:
            raw = fpath.read_bytes()
            total_bytes += len(raw)
            total_lines += len(raw.decode("utf-8", errors="replace").splitlines())
    return total_lines, total_bytes


def _upstream_template_metrics(
    repo_root: pathlib.Path,
    base_role: str,
    *,
    include_upstream_base: bool = True,
) -> tuple[int, int, bool, str | None]:
    """Returns (lines, bytes, found, patch_error) for patched vendored upstream templates."""
    if not include_upstream_base:
        return 0, 0, True, None
    tpl_dir = repo_root / "vendor" / "agent-team" / "templates" / base_role
    if not tpl_dir.is_dir():
        return 0, 0, False, None
    lines = 0
    nbytes = 0
    found = False
    for fname in ("agents.md", "system-prompt.md"):
        try:
            text, exists = load_patched_upstream_template(repo_root, base_role, fname, include_upstream_base=True)
        except ValueError as exc:
            return 0, 0, True, str(exc)
        if exists:
            found = True
            lines += len(text.splitlines())
            nbytes += len(text.encode("utf-8"))
    return lines, nbytes, found, None


def check_context_budget(
    repo_root: pathlib.Path,
    pack_dir: pathlib.Path,
    overlay_hub_project: pathlib.Path | None = None,
) -> tuple[list[str], dict[str, Any]]:
    """Checks eager context budgets per role, verifies vendored digests, and detects skill collisions."""
    errors: list[str] = []
    pack_cfg = load_yaml(pack_dir / "pack.yaml")
    lock_cfg = load_yaml(repo_root / pack_cfg["upstream"]["skills_lock"])

    budget = pack_cfg["context_budget"]
    if "max_total_lines_per_role" in budget:
        errors.append(
            "Legacy context_budget.max_total_lines_per_role was removed. "
            "Replace it with context_budget.max_eager_bytes_per_role (for example 45000)."
        )
    raw_eager_cap = budget.get("max_eager_bytes_per_role")
    max_eager_bytes: int | None = None
    if isinstance(raw_eager_cap, int) and not isinstance(raw_eager_cap, bool):
        max_eager_bytes = raw_eager_cap
    else:
        errors.append(
            "Missing required integer context_budget.max_eager_bytes_per_role in pack.yaml "
            "(replace legacy max_total_lines_per_role with max_eager_bytes_per_role: 45000)."
        )
    max_skill_lines = int(budget["max_lines_per_pack_skill"])
    max_delta_rules = int(budget["max_delta_rules"])

    lock_entries_by_name: dict[str, tuple[str, str]] = {
        str(entry["name"]): (str(entry.get("sha256") or ""), str(entry.get("tree_sha256") or ""))
        for entry in lock_cfg.get("skills", [])
    }

    # Validate skill basenames, frontmatter syntax, authored line budgets, and vendored SHA-256 integrity.
    seen_skills: set[str] = set()
    attached_skills: list[str] = []
    skill_lines_by_name: dict[str, int] = {}
    skill_bytes_by_name: dict[str, int] = {}
    skill_desc_bytes_by_name: dict[str, int] = {}
    skill_tree_lines_by_name: dict[str, int] = {}
    skill_tree_bytes_by_name: dict[str, int] = {}

    for item in pack_cfg.get("project_skills", []):
        name = str(item["name"])
        local_rel = str(item["local_dir"])
        local_dir = repo_root / local_rel
        skill_md = local_dir / "SKILL.md"
        attach_to_project = bool(item.get("attach_to_project", True))

        if name in seen_skills:
            errors.append(f"Duplicate skill name in pack project_skills: '{name}'.")
        seen_skills.add(name)

        if local_dir.name != name:
            errors.append(
                f"Skill directory basename '{local_dir.name}' must match skill name '{name}' for scion skills publish."
            )
        if not skill_md.exists():
            errors.append(f"Missing SKILL.md for skill '{name}' at {skill_md}.")
            continue

        fm, fm_err = parse_skill_frontmatter_strict(skill_md)
        if fm_err:
            errors.append(f"Skill '{name}' SKILL.md has invalid frontmatter: {fm_err}.")
        desc_raw = fm.get("description")
        fm_name = str(fm.get("name") or name).strip()
        fm_desc = desc_raw.strip() if isinstance(desc_raw, str) else ""
        desc_bytes = len(f"{fm_name}: {fm_desc}".encode("utf-8"))

        lines = count_lines(skill_md)
        md_bytes = count_bytes(skill_md)
        tree_lines, tree_bytes = _skill_lazy_tree_metrics(local_dir)
        skill_lines_by_name[name] = lines
        skill_bytes_by_name[name] = md_bytes
        skill_desc_bytes_by_name[name] = desc_bytes
        skill_tree_lines_by_name[name] = tree_lines
        skill_tree_bytes_by_name[name] = tree_bytes
        if attach_to_project:
            attached_skills.append(name)

        if local_rel.startswith("vendor/"):
            # Delegate vendored SKILL.md + full subtree verification to lock_verifier (single supply-chain owner, T3, G3).
            exp_sha, exp_tree = lock_entries_by_name.get(name, ("", ""))
            errors.extend(verify_vendored_skill_dir(local_dir, name, exp_sha, exp_tree))
        elif lines > max_skill_lines:
            errors.append(f"Skill '{name}' has {lines} lines, exceeding max_lines_per_pack_skill ({max_skill_lines}).")

    # Detect collisions between pack skills and optional customer overlay skills.
    if overlay_hub_project and overlay_hub_project.exists():
        ov_cfg = load_yaml(overlay_hub_project)
        excluded = set(ov_cfg.get("exclude_skills", []))
        active_pack_skills = seen_skills - excluded
        for ov in ov_cfg.get("overlay_skills", []):
            ov_name = pathlib.Path(ov["dir"]).name
            if ov_name in active_pack_skills:
                errors.append(
                    f"Overlay skill '{ov_name}' collides with active pack skill. Add '{ov_name}' to exclude_skills or rename it."
                )

    # Measure eager byte budget (prompt + mounted skill descriptions) and informational body totals per role.
    always_read_guardrail_bytes = sum(skill_bytes_by_name.get(s, 0) for s in attached_skills)
    role_report: dict[str, dict[str, int]] = {}
    for tpl in pack_cfg.get("specialist_templates", []):
        role_name = str(tpl["name"])
        base_role = str(tpl["base_role"])
        include_upstream_base = bool(tpl.get("include_upstream_base", True))
        delta_dir_rel = tpl.get("delta_dir")

        delta_lines = 0
        delta_bytes = 0
        delta_rules = 0
        core_delta_md = repo_root / "core-gcp-fde" / "templates" / role_name / "delta.md"
        if core_delta_md.exists():
            delta_lines += count_lines(core_delta_md)
            delta_bytes += count_bytes(core_delta_md)
            delta_rules += count_delta_rules(core_delta_md)
        if delta_dir_rel:
            delta_md = pack_dir / str(delta_dir_rel) / "delta.md"
            if not delta_md.exists():
                errors.append(f"Missing specialist delta file: {delta_md}.")
                continue
            delta_lines += count_lines(delta_md)
            delta_bytes += count_bytes(delta_md)
            delta_rules += count_delta_rules(delta_md)
        if not include_upstream_base and delta_bytes == 0:
            errors.append(
                f"Standalone specialist '{role_name}' sets include_upstream_base=false without core or pack delta.md."
            )
        if delta_rules > max_delta_rules:
            errors.append(
                f"Specialist '{role_name}' defines {delta_rules} rules, exceeding max_delta_rules ({max_delta_rules})."
            )

        role_skills: list[str] = []
        for rskill in tpl.get("role_skills", []):
            if rskill not in skill_lines_by_name:
                errors.append(f"Specialist '{role_name}' references unknown role_skill '{rskill}'.")
                continue
            role_skills.append(str(rskill))

        mounted_skills = list(dict.fromkeys([*attached_skills, *role_skills]))
        base_lines, base_bytes, base_found, patch_err = _upstream_template_metrics(
            repo_root, base_role, include_upstream_base=include_upstream_base
        )
        if patch_err:
            errors.append(patch_err)
        if not base_found:
            errors.append(
                f"Specialist '{role_name}' references missing upstream base template directory "
                f"'vendor/agent-team/templates/{base_role}'."
            )

        eager_prompt_bytes = base_bytes + delta_bytes
        mounted_desc_bytes = sum(skill_desc_bytes_by_name.get(s, 0) for s in mounted_skills)
        eager_bytes = eager_prompt_bytes + mounted_desc_bytes
        lazy_tree_lines = sum(skill_tree_lines_by_name.get(s, 0) for s in mounted_skills)
        lazy_tree_bytes = sum(skill_tree_bytes_by_name.get(s, 0) for s in mounted_skills)
        role_skills_lines = sum(skill_lines_by_name.get(s, 0) for s in role_skills)
        project_skills_lines = sum(skill_lines_by_name.get(s, 0) for s in attached_skills)

        role_report[role_name] = {
            "upstream_template_lines": base_lines,
            "delta_lines": delta_lines,
            "delta_rules": delta_rules,
            "eager_prompt_bytes": eager_prompt_bytes,
            "mounted_descriptions_bytes": mounted_desc_bytes,
            "eager_bytes": eager_bytes,
            "always_read_guardrail_bytes": always_read_guardrail_bytes,
            "role_skills_lines": role_skills_lines,
            "project_skills_lines": project_skills_lines,
            "lazy_tree_lines": lazy_tree_lines,
            "lazy_tree_bytes": lazy_tree_bytes,
        }
        if max_eager_bytes is not None and eager_bytes > max_eager_bytes:
            errors.append(
                f"Specialist '{role_name}' uses {eager_bytes} eager bytes "
                f"(prompt={eager_prompt_bytes}B + skill descriptions={mounted_desc_bytes}B), "
                f"exceeding max_eager_bytes_per_role ({max_eager_bytes})."
            )

    return errors, {"skills": skill_lines_by_name, "roles": role_report}


def check_workarounds_ttl(
    workarounds_path: pathlib.Path, today: dt.date | None = None
) -> list[str]:
    """Fails if WORKAROUNDS.yaml exceeds the 90-day ceiling, misses required fields, or has expired entries."""
    errors: list[str] = []
    ref_day = today or dt.date.today()
    cfg = load_yaml(workarounds_path)
    max_age = int(cfg.get("max_age_days", 90))
    if max_age <= 0 or max_age > 90:
        errors.append(f"WORKAROUNDS.yaml max_age_days={max_age} violates mandatory 1..90 day ceiling.")
        max_age = 90

    for item in cfg.get("workarounds", []):
        wid = str(item.get("id", "unknown"))
        if not str(item.get("removal_test") or "").strip():
            errors.append(f"Workaround {wid} is missing a non-empty 'removal_test'.")
        added = dt.date.fromisoformat(str(item["added_date"]))
        raw_verified = item.get("last_verified_date")
        if raw_verified is not None:
            # Keep added_date immutable for auditability and anchor renewed 90-day windows to last_verified_date.
            verified = dt.date.fromisoformat(str(raw_verified))
            if verified < added:
                errors.append(f"Workaround {wid} has last_verified_date ({verified}) earlier than added_date ({added}).")
            if verified > ref_day:
                errors.append(f"Workaround {wid} has last_verified_date ({verified}) in the future relative to {ref_day}.")
            baseline = verified
            baseline_label = "last_verified_date"
        else:
            baseline = added
            baseline_label = "added_date"
        expires = dt.date.fromisoformat(str(item["expires_date"]))
        if expires < baseline:
            errors.append(f"Workaround {wid} has expires_date ({expires}) earlier than {baseline_label} ({baseline}).")
        window_days = (expires - baseline).days
        if window_days > max_age:
            # Reject declared expiry past the 90-day ceiling so Kaizen warnings match the hard gate.
            errors.append(
                f"Workaround {wid} has expires_date ({expires}) {window_days}d after {baseline_label} ({baseline}), exceeding max_age_days={max_age}."
            )
        age_days = (ref_day - baseline).days
        if age_days > max_age or ref_day > expires:
            errors.append(
                f"Workaround {wid} ({item.get('component')}) expired (age={age_days}d, expires={expires}). Run removal_test and compact."
            )
    return errors
