"""Opt-in, brownfield-safe Spec-Driven Development (SDD) preset planner (PR 1: none | lite).

This module implements top-level sdd ('none' default, omitted from factory.yaml, or 'lite')
orthogonally to roster.preset ('lean' or 'full') across generic, adk, and gecx packs (ADR-019).
It mirrors scripts/lib/github_preset.py by reusing wrap_managed_workflow with constant header
pack 'core' ('core/sdd-gate'), preserving unmanaged or human-edited workflows, and keeping
Day-2 opt-out safe across monorepo siblings.
"""
from __future__ import annotations

import functools
import pathlib
import re
from typing import Any

from scripts.lib.ci_gate import SDD_GATE_CHECK_NAME, inspect_managed_workflow, wrap_managed_workflow
from scripts.lib.github_preset import (
    MINI_SPEC_FIELDS,
    MINI_SPEC_TEMPLATE,
    _format_rel_for_note,
    iter_factory_configs,
)
from scripts.lib.io_utils import (
    assert_no_symlink_escape,
    normalize_relative_subdir,
    validate_safe_relative_path,
)
from scripts.lib.onboard_roles import resolve_effective_roster
from scripts.lib.schema_validator import extract_schema_pattern, find_schema_path

VALID_SDD_MODES: tuple[str, ...] = ("none", "lite")
SDD_GATE_WORKFLOW_REL = ".github/workflows/factory-sdd-gate.yml"
SDD_GATE_HEADER_PACK = "core"

_EXISTING_SDD_NAME_RE = re.compile(r"(?:sdd[-_]?gate|mini[-_]?spec)", re.IGNORECASE)
# Match only a YAML job key or name/id declaration for require-mini-spec, never filename mentions or shell echo text.
_EXISTING_SDD_BODY_RE = re.compile(
    r"(?m)^[ \t]*(?:require-mini-spec[ \t]*:|(?:name|id)[ \t]*:[ \t]*['\"]?require-mini-spec['\"]?[ \t]*(?:#.*)?$)",
    re.IGNORECASE,
)

_SDD_GATE_BODY = r"""# Verify that every pull request body includes a non-placeholder 5-line ## Mini-Spec block.
# Emitted when sdd.mode is set to lite on native_github. Edit freely to opt out of managed
# updates, or delete via git rm after flipping sdd.mode back to none.
# This check verifies structural presence only. code-reviewer Stage 1 verifies semantic quality.
name: SDD Gate (Mini-Spec)

'on':
  pull_request:
    types:
    - opened
    - edited
    - synchronize
    - reopened

permissions: {}

jobs:
  require-mini-spec:
    runs-on: ubuntu-latest
    timeout-minutes: 5
    # Key the bot skip on the PR author, not github.actor (avoids confused-deputy skips and human edits on bot PRs).
    # Note: commits pushed by a human onto a bot-authored PR also skip this check because user.login stays the bot.
    # Never skip on user.type == 'Bot' because that would exempt the factory GitHub App identity.
    if: github.event.pull_request.user.login != 'dependabot[bot]' && github.event.pull_request.user.login != 'renovate[bot]'
    permissions: {}
    steps:
    - name: Verify PR body contains a completed 5-line Mini-Spec
      # Read pull_request fields from GITHUB_EVENT_PATH so bodies over 128 KiB UTF-8 never hit execve env limits.
      run: |
        python3 -I - <<'PYEOF'
        import json
        import os
        import re
        import sys
        import unicodedata

        EXEMPT_AUTHORS = frozenset({"dependabot[bot]", "renovate[bot]"})
        FIELDS = (
            "Goal",
            "Non-goals",
            "Verified contracts",
            "Acceptance criteria",
            "Verification commands",
        )
        FILLERS = frozenset({
            "tbd",
            "todo",
            "todo later",
            "n/a",
            "na",
            "none",
            "tba",
            "fixme",
            "placeholder",
            "x",
        })
        GRAMMAR = (
            "## Mini-Spec\n"
            "- **Goal:** <single-line objective>\n"
            "- **Non-goals:** <single-line exclusions>\n"
            "- **Verified contracts:** <single-line specs or schemas checked>\n"
            "- **Acceptance criteria:** <single-line verifiable outcome>\n"
            "- **Verification commands:** <single-line commands run on pushed HEAD>"
        )

        def fail(reason: str) -> None:
            print(f"ERROR: {reason}")
            print("Expected 5-line Mini-Spec block (replace every placeholder with one concrete line):")
            print(GRAMMAR)
            sys.exit(1)

        def strip_fenced_blocks(text: str) -> str:
            visible = []
            fence_char = ""
            fence_len = 0
            fence_indent = 0
            for line in text.split("\n"):
                if not fence_char:
                    fm = re.match(r"( {0,3})(`{3,}|~{3,})(.*)$", line)
                    if fm:
                        tok = fm.group(2)
                        info = fm.group(3)
                        # Follow CommonMark: backtick fence info strings cannot contain backticks.
                        if tok[0] == "~" or "`" not in info:
                            fence_indent = len(fm.group(1))
                            fence_char = tok[0]
                            fence_len = len(tok)
                            continue
                    visible.append(line)
                elif re.match(
                    r" {0," + str(fence_indent + 3) + r"}" + re.escape(fence_char) + r"{" + str(fence_len) + r",}[ \t]*$",
                    line,
                ):
                    fence_char = ""
                    fence_len = 0
                    fence_indent = 0
            return "\n".join(visible)

        HTML_BLOCK_START_RE = re.compile(r"\n {0,3}<!--")

        def strip_html_comments_outside_inline_code(text: str) -> str:
            out = []
            unmatched_lengths = set()
            para_end = -1
            i = 0
            n = len(text)
            while i < n:
                if i > para_end:
                    # CommonMark inline code spans cannot cross a blank line or an HTML comment block start.
                    next_blank = text.find("\n\n", i)
                    para_end = next_blank if next_blank != -1 else n
                    # Bound regex search to para_end so bodies without '<!--' stay strictly O(n).
                    html_hit = HTML_BLOCK_START_RE.search(text, i, para_end)
                    if html_hit is not None:
                        para_end = html_hit.start()
                    unmatched_lengths.clear()
                if text[i] == "`":
                    j = i
                    while j < n and text[j] == "`":
                        j += 1
                    ticks = j - i
                    close_end = -1
                    if ticks not in unmatched_lengths:
                        k = j
                        while k < para_end:
                            if text[k] == "`":
                                m = k
                                while m < para_end and text[m] == "`":
                                    m += 1
                                if m - k == ticks:
                                    close_end = m
                                    break
                                k = m
                            else:
                                k += 1
                        if close_end == -1:
                            unmatched_lengths.add(ticks)
                    if close_end != -1:
                        out.append(text[i:close_end])
                        i = close_end
                    else:
                        out.append(text[i:j])
                        i = j
                elif text.startswith("<!--", i):
                    end = text.find("-->", i + 4)
                    if end == -1:
                        # Under CommonMark, only a line-start '<!--' (0-3 spaces) runs to EOF when unclosed.
                        line_start = text.rfind("\n", 0, i) + 1
                        if (i - line_start) <= 3 and text[line_start:i].strip(" ") == "":
                            break
                        out.append("<!--")
                        i += 4
                        continue
                    i = end + 3
                else:
                    out.append(text[i])
                    i += 1
            return "".join(out)

        INVISIBLE_FILLERS = frozenset({"\u115f", "\u1160", "\u3164", "\uffa0"})

        def normalize_value(raw_val: str) -> str:
            val = unicodedata.normalize("NFKC", raw_val)
            val = "".join(
                ch for ch in val if unicodedata.category(ch) != "Cf" and ch not in INVISIBLE_FILLERS
            )
            val = val.replace("\\<", "<").replace("\\>", ">")
            while True:
                updated = val.strip(" \t*_`\\[]()").rstrip(".!,: \t*_`\\[]()").strip(" \t*_`\\[]()")
                if updated == val:
                    return updated
                val = updated

        event_path = (os.environ.get("GITHUB_EVENT_PATH") or "").strip()
        if event_path:
            with open(event_path, "r", encoding="utf-8") as fh:
                event_data = json.load(fh)
            pr_obj = (
                event_data.get("pull_request")
                if isinstance(event_data, dict) and isinstance(event_data.get("pull_request"), dict)
                else {}
            )
            user_obj = pr_obj.get("user") if isinstance(pr_obj.get("user"), dict) else {}
            raw_author = user_obj.get("login") or ""
            raw_body = pr_obj.get("body") or ""
            raw_title = pr_obj.get("title") or ""
        else:
            raw_author = os.environ.get("PR_AUTHOR") or ""
            raw_body = os.environ.get("PR_BODY") or ""
            raw_title = os.environ.get("PR_TITLE") or ""

        author = str(raw_author).strip()
        if author in EXEMPT_AUTHORS:
            print(f"OK: Exempt bot PR author '{author}' skipped.")
            sys.exit(0)

        # Step 1: Normalize CRLF and CR line endings to LF.
        body = str(raw_body).replace("\r\n", "\n").replace("\r", "\n")
        title = str(raw_title)

        # Allow standard GitHub revert PRs without a manual Mini-Spec edit.
        first_non_empty = next((ln.strip() for ln in body.split("\n") if ln.strip()), "")
        if title.startswith('Revert "') and re.fullmatch(
            r"Reverts [A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+#\d+", first_non_empty
        ):
            print("OK: GitHub revert pull request skipped by Mini-Spec gate.")
            sys.exit(0)

        # Steps 2 and 3: Strip CommonMark fenced blocks and HTML comments outside inline backticks.
        stripped = strip_html_comments_outside_inline_code(strip_fenced_blocks(body))

        # Step 4: Match raw '## Mini-Spec' (allowing optional CommonMark closing hashes) without NFKC.
        heading = re.search(r"(?im)^##[ \t]+Mini-Spec(?:[ \t]+#+)?[ \t]*$", stripped)
        if not heading:
            fail("Missing required '## Mini-Spec' heading in pull request body.")
        rest = stripped[heading.end() :]
        next_heading = re.search(r"(?m)^#{1,2}[ \t]+\S", rest)
        section = rest[: next_heading.start()] if next_heading else rest

        # Steps 5 and 6: Require all 5 single-line fields with non-placeholder content.
        missing = []
        invalid = []
        for field in FIELDS:
            match = re.search(
                rf"(?im)^[ \t]*[-*][ \t]+(?:\*\*)?{re.escape(field)}(?:\*\*)?:(?:\*\*)?[ \t]*(.*)$",
                section,
            )
            if not match:
                missing.append(field)
                continue
            cleaned = normalize_value(match.group(1))
            if re.fullmatch(r"<single-line [^>]+>", cleaned, re.IGNORECASE):
                invalid.append(field)
                continue
            if not any(ch.isalnum() for ch in cleaned):
                invalid.append(field)
                continue
            if " ".join(cleaned.lower().split()) in FILLERS:
                invalid.append(field)

        if missing or invalid:
            parts = []
            if missing:
                parts.append("missing field(s): " + ", ".join(missing))
            if invalid:
                parts.append("empty or placeholder field(s): " + ", ".join(invalid))
            fail("Invalid '## Mini-Spec' block (" + ". ".join(parts) + ").")

        print("OK: Mini-Spec block verified (5/5 fields present and non-placeholder).")
        PYEOF
"""


@functools.lru_cache(maxsize=1)
def _specs_root_pattern() -> re.Pattern[str]:
    """Loads the sdd.specs_root regex lazily from schemas/factory.schema.json."""
    schema_path = find_schema_path("factory.schema.json")
    if schema_path is None:
        raise FileNotFoundError("Required schema 'factory.schema.json' not found.")
    return re.compile(extract_schema_pattern(schema_path, "sdd.specs_root"))


def resolve_sdd_mode(cfg: dict[str, Any]) -> str:
    """Returns the normalized sdd.mode ('none' or 'lite') for cfg, defaulting to 'none'."""
    sdd = cfg.get("sdd") if isinstance(cfg.get("sdd"), dict) else {}
    return str(sdd.get("mode") or "none").strip().lower() or "none"


def resolve_sdd_specs_root(cfg: dict[str, Any]) -> str | None:
    """Returns the declared sdd.specs_root string when non-empty, else None."""
    sdd = cfg.get("sdd") if isinstance(cfg.get("sdd"), dict) else {}
    raw = sdd.get("specs_root")
    if isinstance(raw, str) and raw:
        return raw
    return None


def validate_sdd_preset(profile: dict[str, Any], *, repo: pathlib.Path | None = None) -> list[str]:
    """Validates optional sdd config, specs_root safety, monorepo containment, and symlink escape."""
    if "sdd" not in profile:
        return []
    raw_sdd = profile.get("sdd")
    if not isinstance(raw_sdd, dict):
        return ["sdd must be a YAML mapping."]

    errors: list[str] = []
    if "mode" in raw_sdd:
        raw_mode = raw_sdd["mode"]
        if not isinstance(raw_mode, str) or raw_mode not in VALID_SDD_MODES:
            errors.append(
                f"sdd.mode '{raw_mode}' is invalid. Expected one of: {', '.join(VALID_SDD_MODES)}."
            )

    unknown = sorted(set(raw_sdd.keys()) - {"mode", "specs_root"})
    if unknown:
        errors.append(f"sdd contains unsupported key(s): {', '.join(unknown)}.")

    specs_root = raw_sdd.get("specs_root")
    if specs_root is not None:
        if not isinstance(specs_root, str) or not specs_root:
            errors.append("sdd.specs_root must be a non-empty relative path string or null.")
            return errors
        rel_err = validate_safe_relative_path(specs_root, "sdd.specs_root", max_length=160)
        if rel_err:
            errors.append(rel_err)
            return errors
        if not _specs_root_pattern().fullmatch(specs_root):
            errors.append(
                f"sdd.specs_root '{specs_root}' must match the strict relative path pattern "
                "[A-Za-z0-9._-] segments separated by '/' without leading './', trailing '/', '.', '..', or leading '-'."
            )
            return errors

        mono = profile.get("monorepo") if isinstance(profile.get("monorepo"), dict) else {}
        if mono.get("enabled"):
            raw_sub = mono.get("subdir")
            if isinstance(raw_sub, str) and raw_sub and not validate_safe_relative_path(raw_sub, "monorepo.subdir"):
                sub_norm = normalize_relative_subdir(raw_sub)
                if sub_norm and not pathlib.PurePosixPath(specs_root).is_relative_to(pathlib.PurePosixPath(sub_norm)):
                    errors.append(
                        f"sdd.specs_root '{specs_root}' must resolve inside monorepo.subdir '{sub_norm}'."
                    )

        if repo is not None and repo.is_dir():
            try:
                assert_no_symlink_escape(repo, repo / specs_root)
            except ValueError as exc:
                errors.append(str(exc))
    return errors


def find_existing_sdd_workflows(repo: pathlib.Path) -> list[str]:
    """Finds unmanaged GitHub Actions workflows that already enforce a Mini-Spec or SDD gate."""
    gh_dir = repo / ".github"
    wf_dir = gh_dir / "workflows"
    if gh_dir.is_symlink() or wf_dir.is_symlink() or not wf_dir.is_dir():
        return []
    matches: list[str] = []
    for path in sorted(wf_dir.glob("*.y*ml")):
        if path.suffix not in (".yml", ".yaml") or path.is_symlink():
            continue
        rel = path.relative_to(repo).as_posix()
        info = inspect_managed_workflow(path, rel_path=rel)
        if info["is_managed"]:
            continue
        other_factory_gate = bool(info.get("has_marker") and info.get("gate_kind") in ("l1-only", "verdict-gate", "pr-hygiene"))
        if not other_factory_gate and _EXISTING_SDD_NAME_RE.search(path.name):
            matches.append(rel)
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        non_comment = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
        if _EXISTING_SDD_BODY_RE.search(non_comment):
            matches.append(rel)
    return matches


def _has_other_sdd_sibling(repo: pathlib.Path, current_config_rel: str) -> bool:
    """Returns True when another native_github sibling factory still emits sdd.mode on GitHub Actions."""
    cur_norm = pathlib.PurePosixPath((current_config_rel or ".factory/factory.yaml").strip()).as_posix()
    for rel, data in iter_factory_configs(repo):
        if rel == cur_norm:
            continue
        tier = str(data.get("git_support_tier") or "native_github").strip().lower()
        gf = data.get("git_flow") if isinstance(data.get("git_flow"), dict) else {}
        ci_plat = str(gf.get("ci_platform") or "none").strip().lower()
        if resolve_sdd_mode(data) != "none" and tier == "native_github" and ci_plat in ("", "none", "github-actions"):
            return True
    return False


def _inspect_sdd_gate_target(repo: pathlib.Path) -> tuple[pathlib.Path | None, dict[str, Any], bool]:
    """Inspects SDD_GATE_WORKFLOW_REL safely without traversing symlinks."""
    empty_info: dict[str, Any] = {
        "exists": False,
        "is_managed": False,
        "gate_kind": "",
        "has_marker": False,
        "unmodified": False,
    }
    try:
        gate_path = assert_no_symlink_escape(repo, repo / SDD_GATE_WORKFLOW_REL)
    except ValueError:
        return None, empty_info, True
    info = inspect_managed_workflow(gate_path, rel_path=SDD_GATE_WORKFLOW_REL)
    return gate_path, info, False


def render_sdd_gate_workflow() -> bytes:
    """Renders the managed SDD gate workflow with a pack-independent SHA-256 header (INV-12).

    A constant 'core' header token stops mixed-pack monorepo siblings from rewriting the shared file.
    """
    return wrap_managed_workflow(SDD_GATE_HEADER_PACK, "sdd-gate", _SDD_GATE_BODY)


def _is_role_active(role: str, enabled_roles: list[str], disabled_roles: list[str]) -> bool:
    """Returns True when role is enabled in the effective roster and not listed in disabled_roles."""
    disabled_set = set(disabled_roles)
    if role in disabled_set:
        return False
    if enabled_roles:
        return role in set(enabled_roles)
    return True


def render_sdd_conventions_section(
    profile: dict[str, Any],
    *,
    section_number: int = 3,
    preserved_workflows: list[str] | None = None,
) -> str:
    """Renders the Layer 3 Spec-Driven Development section for repo-conventions SKILL.md."""
    mode = resolve_sdd_mode(profile)
    if mode != "lite":
        return ""
    specs_root = resolve_sdd_specs_root(profile)
    specs_ptr = f"`{specs_root}` and `knowledge_sources`" if specs_root else "`SPEC.md` and `knowledge_sources`"
    pack = str(profile.get("pack") or "generic")
    enabled_roles, disabled_roles, _ = resolve_effective_roster(profile, pack=pack, strict_kaizen=False)
    spec_owner = "`architect`" if _is_role_active("architect", enabled_roles, disabled_roles) else "`developer`"
    wave_owner = "`eng-manager`" if _is_role_active("eng-manager", enabled_roles, disabled_roles) else "`coordinator`"
    doc_owner = "`doc-writer`" if _is_role_active("doc-writer", enabled_roles, disabled_roles) else "`developer`"
    qa_note = (
        " `qa-tester` maps Level 2 evidence to `REQ-NNN`."
        if _is_role_active("qa-tester", enabled_roles, disabled_roles)
        else ""
    )

    intake = profile.get("intake") if isinstance(profile.get("intake"), dict) else {}
    rel_lbl = str(intake.get("release_label") or "factory:ready").strip()
    readiness_line = (
        f"- **Issue readiness:** Confirm acceptance criteria and contract references before applying `{rel_lbl}`.\n"
        if intake.get("enabled")
        else "- **Issue readiness:** Confirm acceptance criteria and contract references before dispatching implementation.\n"
    )

    git_tier = str(profile.get("git_support_tier") or "native_github").strip().lower()
    gf = profile.get("git_flow") if isinstance(profile.get("git_flow"), dict) else {}
    ci_plat = str(gf.get("ci_platform") or "none").strip().lower()
    if git_tier != "native_github" or ci_plat not in ("", "none", "github-actions"):
        gate_line = (
            f"- **Enforcement (`{git_tier}` / `{ci_plat}`):** `{SDD_GATE_WORKFLOW_REL}` is not emitted on this host. "
            "`code-reviewer` Stage 1 verifies the 5-line `## Mini-Spec` block manually.\n"
        )
    elif preserved_workflows:
        shown_wfs = ", ".join(f"`{w}`" for w in preserved_workflows)
        verb = "is not rewritten" if preserved_workflows == [SDD_GATE_WORKFLOW_REL] else "is not emitted"
        gate_line = (
            f"- **Enforcement:** Preserved existing workflow(s) ({shown_wfs}) stay in place (`{SDD_GATE_WORKFLOW_REL}` {verb}). "
            "`code-reviewer` Stage 1 verifies semantic quality of the 5-line `## Mini-Spec` block against the diff.\n"
        )
    else:
        gate_line = (
            f"- **Enforcement:** `{SDD_GATE_WORKFLOW_REL}` (`{SDD_GATE_CHECK_NAME}`) verifies structural presence of the 5-line block. "
            "`code-reviewer` Stage 1 verifies semantic quality against the diff.\n"
        )

    return (
        f"\n## {section_number}. Spec-Driven Development (`lite`)\n"
        "- **Core and Pack vs Layer 3 precedence:** Core and Pack rules govern safety, PR-only workflow, routing, and delegation. "
        "This skill may tighten (never weaken) contract checks, such as requiring `## Mini-Spec` on every non-exempt PR.\n"
        f"- **Contract precedence:** Read {specs_ptr} first. "
        "Specs own behavior. "
        "`.factory/[<prefix>/]knowledge/*.md` and `docs/adr/ADR-*.md` own full `ADR-NNN`, `REQ-NNN`, and glossary text, while `.factory/[<prefix>/]factory.yaml` stores compact mirrors (up to 300 chars). "
        "GitHub Issues (`Depends on #N`) own the live execution backlog. "
        "External PRDs stay read-only context until ratified decisions land in Git. "
        "`/scion-volumes/scratchpad/` holds untrusted working drafts only.\n"
        f"- **Role ownership (effective roster):** {spec_owner} updates contracts alongside code changes. "
        f"{wave_owner} links dispatch briefs to `REQ-NNN`. "
        f"{doc_owner} maintains repository docs.{qa_note} "
        "Never spawn a disabled role.\n"
        f"{readiness_line}"
        f"{gate_line}"
        "- **Canonical PR-body grammar:** Include all 5 single-line fields without placeholders:\n\n"
        "```markdown\n"
        f"{MINI_SPEC_TEMPLATE}"
        "```\n"
        "- source: https://github.com/scion-frontiers/agent-team\n"
    )


def plan_sdd_preset(
    repo: pathlib.Path | None,
    cfg: dict[str, Any],
    *,
    existing_sdd_mode: str = "",
    current_config_rel: str = ".factory/factory.yaml",
    detected_specs: list[str] | None = None,
    detected_sdd_framework: str | None = None,
) -> dict[str, Any]:
    """Computes the brownfield-safe workflow plan for optional sdd.mode ('none' or 'lite').

    Emits .github/workflows/factory-sdd-gate.yml only when mode is 'lite', git_support_tier is
    'native_github', ci_platform is 'github-actions' (or unset/'none'), and no unmanaged SDD
    workflow exists. Reports a manual git rm command on Day-2 opt-out only when this factory
    previously enabled sdd and no other native_github sibling still activates it.
    """
    requested = resolve_sdd_mode(cfg)
    active = requested == "lite"
    specs_root = resolve_sdd_specs_root(cfg)
    was_active = str(existing_sdd_mode or "").strip().lower() not in ("", "none")
    git_tier = str(cfg.get("git_support_tier") or "native_github").strip().lower()
    gf = cfg.get("git_flow") if isinstance(cfg.get("git_flow"), dict) else {}
    ci_plat = str(gf.get("ci_platform") or "none").strip().lower()
    can_emit_gate = git_tier == "native_github" and ci_plat in ("", "none", "github-actions")
    has_repo = bool(repo and repo.is_dir())

    preserved_workflows: list[str] = []
    superseded_managed: list[dict[str, str]] = []
    emit_workflow: tuple[pathlib.Path | None, bytes, str] | None = None

    if not active or not can_emit_gate:
        if was_active and has_repo and repo is not None and not _has_other_sdd_sibling(repo, current_config_rel):
            _, gate_info, gate_symlink = _inspect_sdd_gate_target(repo)
            if not gate_symlink:
                if gate_info["is_managed"] and gate_info["gate_kind"] == "sdd-gate":
                    superseded_managed.append({
                        "path": SDD_GATE_WORKFLOW_REL,
                        "gate_kind": "sdd-gate",
                        "command": f"git rm {SDD_GATE_WORKFLOW_REL}",
                    })
                elif gate_info["exists"] and gate_info.get("has_marker") and not gate_info["unmodified"]:
                    preserved_workflows.append(SDD_GATE_WORKFLOW_REL)
        return {
            "requested": requested,
            "active": active,
            "specs_root": specs_root,
            "can_emit_gate": can_emit_gate,
            "emit_workflow": None,
            "preserved_workflows": preserved_workflows,
            "superseded_managed_workflows": superseded_managed,
            "check_name": "",
            "detected_specs": list(detected_specs or []),
            "detected_sdd_framework": detected_sdd_framework,
        }

    if can_emit_gate:
        existing_sdd = find_existing_sdd_workflows(repo) if (has_repo and repo is not None) else []
        other_sdd = [w for w in existing_sdd if w != SDD_GATE_WORKFLOW_REL]
        if other_sdd:
            preserved_workflows.extend(_format_rel_for_note(w) for w in other_sdd)
        elif has_repo and repo is not None:
            gate_path, gate_info, gate_symlink = _inspect_sdd_gate_target(repo)
            if gate_symlink:
                preserved_workflows.append(SDD_GATE_WORKFLOW_REL)
            elif gate_info["exists"] and not (gate_info["is_managed"] and gate_info["gate_kind"] == "sdd-gate"):
                preserved_workflows.append(SDD_GATE_WORKFLOW_REL)
            else:
                emit_workflow = (gate_path, render_sdd_gate_workflow(), SDD_GATE_WORKFLOW_REL)
        else:
            emit_workflow = (None, render_sdd_gate_workflow(), SDD_GATE_WORKFLOW_REL)

    return {
        "requested": requested,
        "active": True,
        "specs_root": specs_root,
        "can_emit_gate": can_emit_gate,
        "emit_workflow": emit_workflow,
        "preserved_workflows": preserved_workflows,
        "superseded_managed_workflows": superseded_managed,
        "check_name": SDD_GATE_CHECK_NAME if emit_workflow is not None else "",
        "detected_specs": list(detected_specs or []),
        "detected_sdd_framework": detected_sdd_framework,
    }


__all__ = [
    "MINI_SPEC_FIELDS",
    "MINI_SPEC_TEMPLATE",
    "SDD_GATE_CHECK_NAME",
    "SDD_GATE_HEADER_PACK",
    "SDD_GATE_WORKFLOW_REL",
    "VALID_SDD_MODES",
    "_has_other_sdd_sibling",
    "find_existing_sdd_workflows",
    "plan_sdd_preset",
    "render_sdd_conventions_section",
    "render_sdd_gate_workflow",
    "resolve_sdd_mode",
    "resolve_sdd_specs_root",
    "validate_sdd_preset",
]
