"""Opt-in, brownfield-safe GitHub issue-driven preset planner and label sync helper.

This module implements git_flow.github_preset ('none' or 'issue-driven') on native GitHub repositories.
It preserves pre-existing issue templates, PR templates, linked-issue workflows, human-edited managed
workflows, and repository label definitions without overwriting them.
"""
from __future__ import annotations

import functools
import json
import pathlib
import re
import shutil
import subprocess
from typing import Any

import yaml

from scripts.lib.ci_gate import PR_HYGIENE_CHECK_NAME, inspect_managed_workflow, wrap_managed_workflow
from scripts.lib.io_utils import ISSUE_CLOSING_KEYWORDS_PATTERN, ISSUE_REF_KEYWORDS_PATTERN, assert_no_symlink_escape, find_core_data_file, load_yaml
from scripts.lib.schema_validator import extract_schema_pattern, find_schema_path

VALID_GITHUB_PRESETS: tuple[str, ...] = ("none", "issue-driven")
PR_HYGIENE_WORKFLOW_REL = ".github/workflows/factory-pr-hygiene.yml"
PR_HYGIENE_HEADER_PACK = "core"
PR_TEMPLATE_REL = ".github/PULL_REQUEST_TEMPLATE.md"

_TEMPLATE_SCAN_DIRS: tuple[str, ...] = (".github", "", "docs")
_ISSUE_TEMPLATE_DIR_SUFFIXES: tuple[str, ...] = (".md", ".yml", ".yaml")
_PR_TEMPLATE_DIR_SUFFIXES: tuple[str, ...] = (".md", ".txt")

# Match PR-hygiene workflow filenames without matching generic project-board issue-linker workflows.
_EXISTING_HYGIENE_NAME_RE = re.compile(
    r"(?:pr[-_]?hygiene|linked[-_]?issue|require[-_]?issue)",
    re.IGNORECASE,
)
_EXISTING_HYGIENE_BODY_RE = re.compile(
    r"(?:closingIssuesReferences|require-linked-issue|check-linked-issues|linked[-_ ]issue)",
    re.IGNORECASE,
)
_PRIORITY_WORD_ALIASES = frozenset({
    "priority:critical",
    "priority:high",
    "priority:medium",
    "priority:low",
})
_EPIC_ALIASES = frozenset({"epic", "type/epic", "kind/epic"})
_REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_ALIAS_DRY_RUN_NOTE = (
    "Auto-detection covers only priority:critical/high/medium/low and epic/type/epic/kind/epic aliases. "
    "Review would_create for other repository naming styles before running --apply."
)

_CONFIG_YML = (
    "# Starter issue chooser config emitted by git_flow.github_preset=issue-driven.\n"
    "blank_issues_enabled: false\n"
)

_FEATURE_MD = (
    "---\n"
    "name: Feature\n"
    "about: Propose a new feature or enhancement\n"
    "title: 'feat(area): '\n"
    "labels: ['enhancement']\n"
    "---\n\n"
    "<!-- Keep issues free of credentials, secrets, and sensitive customer data. -->\n\n"
    "<!-- Part of #<epic_number> -->\n"
    "<!-- Add one line per blocker. External Delta Watcher holds dispatch until closed. -->\n"
    "<!-- Depends on #<issue_number> -->\n\n"
    "## Context\n\n"
    "Reference the specification, ADR, or requirement covered by this task.\n\n"
    "## Scope\n\n"
    "- List bounded deliverables for one pull request.\n\n"
    "## Acceptance Criteria\n\n"
    "- [ ] Describe a verifiable behavior or automated test.\n"
)

_BUG_MD = (
    "---\n"
    "name: Bug Report\n"
    "about: Report incorrect behavior, a regression, or a security gap\n"
    "title: 'bug(area): '\n"
    "labels: ['bug']\n"
    "---\n\n"
    "<!-- Keep issues free of credentials, secrets, and sensitive customer data. -->\n\n"
    "<!-- Depends on #<issue_number> -->\n\n"
    "## Summary\n\n"
    "Describe the defect and its impact.\n\n"
    "## Reproduction\n\n"
    "1. Start from the affected commit or command.\n"
    "2. Run the minimal failing synthetic input.\n\n"
    "## Acceptance Criteria\n\n"
    "- [ ] A regression test fails before the fix and passes after the fix.\n"
)

_TASK_MD = (
    "---\n"
    "name: Chore / Ops / Decision\n"
    "about: Track maintenance, CI, docs, operations, or decisions\n"
    "title: 'chore(area): '\n"
    "---\n\n"
    "<!-- Keep issues free of credentials, secrets, and sensitive customer data. -->\n"
    "<!-- Add owner:human for human-only tasks (convention: omit the factory release label). -->\n\n"
    "<!-- Part of #<epic_number> -->\n"
    "<!-- Depends on #<issue_number> -->\n\n"
    "## Context\n\n"
    "State why this task is required and who owns execution.\n\n"
    "## Checklist\n\n"
    "- [ ] Concrete deliverable or decision.\n"
)

MINI_SPEC_FIELDS: tuple[str, ...] = (
    "Goal",
    "Non-goals",
    "Verified contracts",
    "Acceptance criteria",
    "Verification commands",
)

# Canonical 5-line PR-body Mini-Spec grammar shared across PR templates, repo-conventions, and sdd-gate output.
MINI_SPEC_TEMPLATE = (
    "## Mini-Spec\n"
    "- **Goal:** <single-line objective>\n"
    "- **Non-goals:** <single-line exclusions>\n"
    "- **Verified contracts:** <single-line specs or schemas checked>\n"
    "- **Acceptance criteria:** <single-line verifiable outcome>\n"
    "- **Verification commands:** <single-line commands run on pushed HEAD>\n"
)


def render_pr_template(include_issue_link: bool, include_mini_spec: bool) -> str:
    """Renders the canonical starter .github/PULL_REQUEST_TEMPLATE.md for any preset combination."""
    parts: list[str] = []
    if include_issue_link:
        parts.append(
            "Closes #<issue_number>\n\n"
            "> Link an existing GitHub Issue (`Closes #N`, `Fixes #N`, `Resolves #N`, or `Refs #N` for a partial slice).\n"
        )
    if include_mini_spec:
        parts.append(MINI_SPEC_TEMPLATE)
    parts.append(
        "## Summary\n\n"
        "- Summarize what changed and why.\n\n"
        "## Verification\n\n"
        "- [ ] Lint, tests, and build checks pass.\n"
        "- [ ] No secrets or restricted customer data were added.\n"
    )
    return "\n".join(parts)


@functools.lru_cache(maxsize=1)
def known_starter_pr_templates() -> frozenset[str]:
    """Returns all four LF-normalized starter PR template variants emitted by factory presets."""
    return frozenset(
        render_pr_template(include_issue, include_sdd)
        for include_issue in (False, True)
        for include_sdd in (False, True)
    )


_PR_TEMPLATE_MD = render_pr_template(True, False)

_PR_HYGIENE_BODY = """# Verify that every pull request links an existing GitHub Issue (not another PR).
# Emitted when git_flow.github_preset is set to issue-driven. Edit freely to opt out
# of managed updates, or delete via git rm after flipping github_preset back to none.
name: PR Hygiene (Linked Issue)

'on':
  pull_request:
    types:
    - opened
    - edited
    - synchronize
    - reopened

permissions:
  issues: read

jobs:
  require-linked-issue:
    runs-on: ubuntu-latest
    timeout-minutes: 5
    # Key the bot skip on the PR author, not github.actor (avoids confused-deputy skips and human edits on bot PRs).
    # Note: commits pushed by a human onto a bot-authored PR also skip this check because user.login stays the bot.
    # Never skip on user.type == 'Bot' because that would exempt the factory GitHub App identity.
    if: github.event.pull_request.user.login != 'dependabot[bot]' && github.event.pull_request.user.login != 'renovate[bot]'
    permissions:
      issues: read
    steps:
    - name: Verify PR body references an existing GitHub Issue
      env:
        PR_BODY: ${{ github.event.pull_request.body }}
        REPO: ${{ github.repository }}
        GH_TOKEN: ${{ secrets.GITHUB_TOKEN }}
      run: |
        python3 - <<'PYEOF'
        import json
        import os
        import re
        import subprocess
        import sys

        MAX_REFS = 10
        body = os.environ.get("PR_BODY") or ""
        repo = os.environ["REPO"]

        # Strip fenced code blocks and HTML comments before scanning for issue links.
        visible_lines = []
        fence = ""
        for line in body.splitlines():
            stripped_line = line.lstrip()
            if not fence:
                fence_match = re.match(r"^(`{3,}|~{3,})", stripped_line)
                if fence_match:
                    tok = fence_match.group(1)
                    # Follow CommonMark: a backtick info string cannot contain backticks (prevents hiding text after inline code).
                    if tok[0] == "~" or "`" not in stripped_line[len(tok) :]:
                        fence = tok
                        continue
                visible_lines.append(line)
            elif stripped_line.startswith(fence[0] * len(fence)) and not stripped_line.lstrip(fence[0]).strip():
                fence = ""
        stripped = re.sub(r"<!--.*?(?:-->|\\Z)", "", "\\n".join(visible_lines), flags=re.DOTALL)

        pattern = re.compile(
            r"\\b(?:__ISSUE_LINK_KEYWORDS__)\\s*(?::\\s*|\\s+)#(\\d{1,10})\\b",
            re.IGNORECASE,
        )
        all_refs = list(dict.fromkeys(int(m.group(1)) for m in pattern.finditer(stripped)))
        if not all_refs:
            print("ERROR: Link an existing issue with 'Closes #N', 'Fixes #N', 'Resolves #N', or 'Refs #N'.")
            sys.exit(1)
        if len(all_refs) > MAX_REFS:
            print(f"WARN: Found {len(all_refs)} issue references. Inspecting only the first {MAX_REFS}.")
        refs = all_refs[:MAX_REFS]

        verified = ""
        for num in refs:
            try:
                proc = subprocess.run(
                    ["gh", "api", f"repos/{repo}/issues/{num}"],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=25,
                )
            except subprocess.TimeoutExpired:
                print(f"WARN: #{num} lookup timed out.")
                continue
            if proc.returncode != 0:
                detail = " ".join((proc.stderr or proc.stdout or "").split())[:200]
                print(f"WARN: #{num} lookup failed (exit {proc.returncode}): {detail or 'no details'}")
                continue
            try:
                payload = json.loads(proc.stdout)
            except json.JSONDecodeError as exc:
                print(f"WARN: #{num} returned invalid JSON: {exc}")
                continue
            if not isinstance(payload, dict):
                print(f"WARN: #{num} returned unexpected payload type.")
                continue
            if "pull_request" in payload:
                print(f"WARN: #{num} is a pull request, not an issue.")
                continue
            verified = f"#{num} ({payload.get('state')})"
            break

        if not verified:
            print(f"ERROR: None of the inspected references {refs} verified as an issue.")
            sys.exit(1)

        print(f"OK: Linked issue verified: {verified}")
        PYEOF
""".replace("__ISSUE_LINK_KEYWORDS__", f"{ISSUE_CLOSING_KEYWORDS_PATTERN}|{ISSUE_REF_KEYWORDS_PATTERN}")

_ISSUE_TEMPLATE_BUNDLE: tuple[tuple[str, str], ...] = (
    (".github/ISSUE_TEMPLATE/config.yml", _CONFIG_YML),
    (".github/ISSUE_TEMPLATE/feature.md", _FEATURE_MD),
    (".github/ISSUE_TEMPLATE/bug.md", _BUG_MD),
    (".github/ISSUE_TEMPLATE/task.md", _TASK_MD),
)


@functools.lru_cache(maxsize=1)
def _pr_template_pattern() -> re.Pattern[str]:
    """Loads the git_flow.pr_template regex lazily from factory.schema.json."""
    schema_path = find_schema_path("factory.schema.json")
    if schema_path is None:
        raise FileNotFoundError("Required schema 'factory.schema.json' not found.")
    return re.compile(extract_schema_pattern(schema_path, "git_flow.pr_template"))


def is_safe_pr_template_path(rel_path: str) -> bool:
    """Returns True when rel_path satisfies the git_flow.pr_template schema pattern without line breaks."""
    if not rel_path or "\n" in rel_path or "\r" in rel_path:
        return False
    return bool(_pr_template_pattern().fullmatch(rel_path))


def select_safe_pr_template(paths: list[str]) -> str | None:
    """Returns the first template path that satisfies the git_flow.pr_template schema pattern."""
    return next((path for path in paths if is_safe_pr_template_path(path)), None)


def _format_rel_for_note(rel_path: str) -> str:
    """Escapes unsafe characters in a repo-relative path before inserting it into warning text."""
    return rel_path if is_safe_pr_template_path(rel_path) else repr(rel_path)


def _find_templates(repo: pathlib.Path, target_stem: str, dir_suffixes: tuple[str, ...]) -> list[str]:
    """Scans .github/, repo root, and docs/ case-insensitively for files, symlinks, or template dirs.

    The scan skips symlinked subdirectories (.github and docs) so discovery never reads outside repo.
    It records extensionless files and mixed-case variants to prevent Phase 2 collisions on write.
    """
    found: list[str] = []
    for base_rel in _TEMPLATE_SCAN_DIRS:
        base = (repo / base_rel) if base_rel else repo
        if base_rel and base.is_symlink():
            continue
        if not base.is_dir():
            continue
        try:
            entries = sorted(base.iterdir(), key=lambda p: p.name)
        except OSError:
            continue
        for entry in entries:
            stem = entry.stem.lower() if "." in entry.name else entry.name.lower()
            if stem != target_stem:
                continue
            rel = f"{base_rel}/{entry.name}" if base_rel else entry.name
            if entry.is_symlink() or not entry.is_dir():
                if entry.suffix.lower() not in ("", ".md", ".txt", *dir_suffixes):
                    continue
                found.append(rel)
                continue
            try:
                children = sorted(entry.iterdir(), key=lambda p: p.name)
            except OSError:
                continue
            child_matches = [f"{rel}/{child.name}" for child in children if child.suffix.lower() in dir_suffixes]
            if child_matches:
                found.extend(child_matches)
            elif base_rel == ".github" and (
                (target_stem == "issue_template" and entry.name != "ISSUE_TEMPLATE")
                or (target_stem == "pull_request_template" and entry.name.lower() == "pull_request_template.md")
            ):
                # Record empty mixed-case or colliding directories under .github/ so emit does not collide.
                found.append(rel)
    return found


def find_existing_issue_templates(repo: pathlib.Path) -> list[str]:
    """Detects pre-existing GitHub issue templates so brownfield repositories stay untouched."""
    return _find_templates(repo, "issue_template", _ISSUE_TEMPLATE_DIR_SUFFIXES)


def find_existing_pr_templates(repo: pathlib.Path) -> list[str]:
    """Detects pre-existing GitHub pull request templates so brownfield repositories stay untouched."""
    return _find_templates(repo, "pull_request_template", _PR_TEMPLATE_DIR_SUFFIXES)


def find_existing_pr_hygiene_workflows(repo: pathlib.Path) -> list[str]:
    """Finds unmanaged GitHub Actions workflows that already enforce linked-issue PR checks."""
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
        if info["is_managed"] and info["gate_kind"] == "pr-hygiene":
            continue
        if _EXISTING_HYGIENE_NAME_RE.search(path.name):
            matches.append(rel)
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        non_comment = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
        if _EXISTING_HYGIENE_BODY_RE.search(non_comment):
            matches.append(rel)
    return matches


def _is_unchanged_starter_issue_bundle(repo: pathlib.Path, existing_issue: list[str]) -> bool:
    """Returns True when existing issue templates match the unchanged preset starter bundle."""
    expected = dict(_ISSUE_TEMPLATE_BUNDLE)
    if set(existing_issue) != set(expected):
        return False
    for rel, text in expected.items():
        cand = repo / rel
        if not cand.is_file() or cand.is_symlink():
            return False
        try:
            if cand.read_text(encoding="utf-8").replace("\r\n", "\n") != text:
                return False
        except (OSError, UnicodeDecodeError):
            return False
    return True


def is_unchanged_starter_pr_template(repo: pathlib.Path, existing_pr: list[str]) -> bool:
    """Returns True when the existing PR template matches any unchanged factory starter variant (CRLF-normalized)."""
    if existing_pr != [PR_TEMPLATE_REL]:
        return False
    cand = repo / PR_TEMPLATE_REL
    if not cand.is_file() or cand.is_symlink():
        return False
    try:
        norm = cand.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\r", "\n")
    except (OSError, UnicodeDecodeError):
        return False
    return norm in known_starter_pr_templates()


_is_unchanged_starter_pr_template = is_unchanged_starter_pr_template


def iter_factory_configs(repo: pathlib.Path) -> list[tuple[str, dict[str, Any]]]:
    """Loads readable, non-symlink root and monorepo sibling .factory/[<prefix>/]factory.yaml files."""
    factory_root = repo / ".factory"
    if not factory_root.is_dir() or factory_root.is_symlink():
        return []
    repo_root = repo.resolve()
    candidates: list[pathlib.Path] = []
    root_cfg = factory_root / "factory.yaml"
    if root_cfg.is_file() and not root_cfg.is_symlink():
        candidates.append(root_cfg)
    candidates.extend(
        sorted(
            p
            for p in factory_root.glob("*/factory.yaml")
            if p.is_file() and not p.is_symlink() and not p.parent.is_symlink()
        )
    )
    loaded: list[tuple[str, dict[str, Any]]] = []
    for cand in candidates:
        try:
            rel = cand.resolve().relative_to(repo_root).as_posix()
        except (OSError, ValueError):
            continue
        try:
            data = load_yaml(cand)
        except (OSError, ValueError, yaml.YAMLError):
            continue
        if isinstance(data, dict):
            loaded.append((rel, data))
    return loaded


def _cfg_uses_issue_driven(data: dict[str, Any]) -> bool:
    """Returns True when data enables git_flow.github_preset='issue-driven' on native_github."""
    gf = data.get("git_flow") if isinstance(data.get("git_flow"), dict) else {}
    preset = str(gf.get("github_preset") or "none").strip().lower()
    tier = str(data.get("git_support_tier") or "native_github").strip().lower()
    return preset == "issue-driven" and tier == "native_github"


def _cfg_uses_sdd(data: dict[str, Any]) -> bool:
    """Returns True when data enables an active sdd.mode on native_github for PR template coordination."""
    sdd = data.get("sdd") if isinstance(data.get("sdd"), dict) else {}
    mode = str(sdd.get("mode") or "none").strip().lower()
    tier = str(data.get("git_support_tier") or "native_github").strip().lower()
    return mode not in ("", "none") and tier == "native_github"


def _has_other_issue_driven_sibling(repo: pathlib.Path, current_config_rel: str) -> bool:
    """Returns True when another in-repo factory config still activates github_preset=issue-driven."""
    cur_norm = pathlib.PurePosixPath((current_config_rel or ".factory/factory.yaml").strip()).as_posix()
    return any(_cfg_uses_issue_driven(data) for rel, data in iter_factory_configs(repo) if rel != cur_norm)


def plan_shared_pr_template(
    repo: pathlib.Path | None,
    cfg: dict[str, Any],
    *,
    current_config_rel: str = ".factory/factory.yaml",
    existing_github_preset: str = "",
    existing_sdd_mode: str = "",
    existing_git_support_tier: str = "native_github",
) -> dict[str, Any]:
    """Plans the single repo-wide .github/PULL_REQUEST_TEMPLATE.md from the sibling-wide preset union.

    Rewrites an unchanged starter only when it matches the prior on-disk native_github preset union.
    When transitioning to the empty union, leaves the file untouched and returns a git rm hint so
    the factory never writes an unowned (False, False) starter.
    """
    has_repo = bool(repo and repo.is_dir())
    cur_norm = pathlib.PurePosixPath((current_config_rel or ".factory/factory.yaml").strip()).as_posix()
    siblings = [
        (rel, data)
        for rel, data in (iter_factory_configs(repo) if (has_repo and repo is not None) else [])
        if rel != cur_norm
    ]
    current_issue = _cfg_uses_issue_driven(cfg)
    current_sdd = _cfg_uses_sdd(cfg)
    prev_is_native = str(existing_git_support_tier or "native_github").strip().lower() == "native_github"
    current_prev_issue = prev_is_native and str(existing_github_preset or "").strip().lower() == "issue-driven"
    current_prev_sdd = prev_is_native and str(existing_sdd_mode or "").strip().lower() not in ("", "none")
    current_was_active = current_prev_issue or current_prev_sdd
    sib_issue = any(_cfg_uses_issue_driven(data) for _, data in siblings)
    sib_sdd = any(_cfg_uses_sdd(data) for _, data in siblings)
    prev_union_issue = current_prev_issue or sib_issue
    prev_union_sdd = current_prev_sdd or sib_sdd
    any_previously_active = prev_union_issue or prev_union_sdd
    union_issue = current_issue or sib_issue
    union_sdd = current_sdd or sib_sdd

    existing_pr = find_existing_pr_templates(repo) if (has_repo and repo is not None) else []
    safe_pr = select_safe_pr_template(existing_pr)
    gf = cfg.get("git_flow") if isinstance(cfg.get("git_flow"), dict) else {}
    effective_pr_template = safe_pr if safe_pr is not None else (gf.get("pr_template") or None)
    git_tier = str(cfg.get("git_support_tier") or "native_github").strip().lower()

    if not existing_pr:
        if git_tier != "native_github" or not (current_issue or current_sdd):
            return {
                "emit_file": None,
                "action": "none",
                "preserved_files": [],
                "superseded_files": [],
                "effective_pr_template": effective_pr_template,
                "union_issue": union_issue,
                "union_sdd": union_sdd,
            }
        content = render_pr_template(union_issue, union_sdd).encode("utf-8")
        if has_repo and repo is not None:
            try:
                pr_target: pathlib.Path | None = assert_no_symlink_escape(repo, repo / PR_TEMPLATE_REL)
            except ValueError:
                return {
                    "emit_file": None,
                    "action": "preserved",
                    "preserved_files": [f"{PR_TEMPLATE_REL} (preserved existing symlink)"],
                    "superseded_files": [],
                    "effective_pr_template": effective_pr_template,
                    "union_issue": union_issue,
                    "union_sdd": union_sdd,
                }
        else:
            pr_target = None
        return {
            "emit_file": (pr_target, content, PR_TEMPLATE_REL),
            "action": "emitted",
            "preserved_files": [],
            "superseded_files": [],
            "effective_pr_template": PR_TEMPLATE_REL,
            "union_issue": union_issue,
            "union_sdd": union_sdd,
        }

    current_participates = current_was_active or (git_tier == "native_github" and (current_issue or current_sdd))
    own_pr_starter = bool(
        current_participates
        and any_previously_active
        and has_repo
        and repo is not None
        and is_unchanged_starter_pr_template(repo, existing_pr)
    )
    if own_pr_starter and repo is not None:
        try:
            pr_path = assert_no_symlink_escape(repo, repo / PR_TEMPLATE_REL)
            # Read raw bytes so Python universal-newline translation does not erase CRLF detection.
            existing_raw = pr_path.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError, ValueError):
            existing_raw = ""
            pr_path = None
        if pr_path is not None:
            existing_norm = existing_raw.replace("\r\n", "\n").replace("\r", "\n")
            expected_prev = render_pr_template(prev_union_issue, prev_union_sdd)
            # Treat the template as factory-owned only when it matches the prior on-disk preset union.
            if existing_norm == expected_prev:
                if not union_issue and not union_sdd:
                    return {
                        "emit_file": None,
                        "action": "superseded",
                        "preserved_files": [],
                        "superseded_files": [
                            {
                                "path": PR_TEMPLATE_REL,
                                "gate_kind": "pr-template",
                                "command": f"git rm {PR_TEMPLATE_REL}",
                            }
                        ],
                        "effective_pr_template": PR_TEMPLATE_REL,
                        "union_issue": union_issue,
                        "union_sdd": union_sdd,
                    }
                desired = render_pr_template(union_issue, union_sdd)
                if existing_norm != desired:
                    eol = "\r\n" if "\r\n" in existing_raw else "\n"
                    return {
                        "emit_file": (pr_path, desired.replace("\n", eol).encode("utf-8"), PR_TEMPLATE_REL),
                        "action": "updated",
                        "preserved_files": [],
                        "superseded_files": [],
                        "effective_pr_template": PR_TEMPLATE_REL,
                        "union_issue": union_issue,
                        "union_sdd": union_sdd,
                    }
                return {
                    "emit_file": None,
                    "action": "unchanged",
                    "preserved_files": [],
                    "superseded_files": [],
                    "effective_pr_template": PR_TEMPLATE_REL,
                    "union_issue": union_issue,
                    "union_sdd": union_sdd,
                }

    preserved: list[str] = []
    if current_issue or current_sdd:
        shown = ", ".join(_format_rel_for_note(p) for p in existing_pr)
        preserved.append(f"{PR_TEMPLATE_REL} (preserved existing: {shown})")
    return {
        "emit_file": None,
        "action": "preserved" if preserved else "none",
        "preserved_files": preserved,
        "superseded_files": [],
        "effective_pr_template": effective_pr_template,
        "union_issue": union_issue,
        "union_sdd": union_sdd,
    }


def _inspect_hygiene_target(repo: pathlib.Path) -> tuple[pathlib.Path | None, dict[str, Any], bool]:
    """Inspects PR_HYGIENE_WORKFLOW_REL safely without traversing symlinks."""
    empty_info: dict[str, Any] = {"exists": False, "is_managed": False, "gate_kind": "", "has_marker": False, "unmodified": False}
    try:
        hygiene_path = assert_no_symlink_escape(repo, repo / PR_HYGIENE_WORKFLOW_REL)
    except ValueError:
        return None, empty_info, True
    info = inspect_managed_workflow(hygiene_path, rel_path=PR_HYGIENE_WORKFLOW_REL)
    return hygiene_path, info, False


def validate_github_preset(profile: dict[str, Any]) -> list[str]:
    """Validates git_flow.github_preset and requires native_github when set to issue-driven."""
    gf = profile.get("git_flow") if isinstance(profile.get("git_flow"), dict) else {}
    raw = str(gf.get("github_preset") or "none").strip().lower()
    if raw not in VALID_GITHUB_PRESETS:
        return [
            f"git_flow.github_preset '{raw}' is invalid. Expected one of: {', '.join(VALID_GITHUB_PRESETS)}."
        ]
    git_tier = str(profile.get("git_support_tier") or "native_github").strip().lower()
    if raw == "issue-driven" and git_tier != "native_github":
        return [
            f"git_flow.github_preset='issue-driven' requires git_support_tier='native_github' (got '{git_tier}')."
        ]
    return []


def render_pr_hygiene_workflow() -> bytes:
    """Renders the managed PR-hygiene workflow with a pack-independent SHA-256 header (INV-12).

    A constant 'core' header token stops mixed-pack monorepo siblings from rewriting the shared file.
    """
    return wrap_managed_workflow(PR_HYGIENE_HEADER_PACK, "pr-hygiene", _PR_HYGIENE_BODY)


def plan_github_preset(
    repo: pathlib.Path | None,
    cfg: dict[str, Any],
    *,
    existing_github_preset: str = "",
    current_config_rel: str = ".factory/factory.yaml",
    manage_pr_template: bool = True,
) -> dict[str, Any]:
    """Computes the brownfield-safe file and workflow plan for git_flow.github_preset.

    The planner preserves every pre-existing issue template, PR template, and linked-issue workflow.
    When inactive, it reports a manual git rm command whenever an unmodified managed pr-hygiene
    workflow remains on disk and no other sibling factory in the repository still requires it.
    """
    gf = cfg.get("git_flow") if isinstance(cfg.get("git_flow"), dict) else {}
    requested = str(gf.get("github_preset") or "none").strip().lower()
    git_tier = str(cfg.get("git_support_tier") or "native_github").strip().lower()
    active = requested == "issue-driven" and git_tier == "native_github"
    was_active = str(existing_github_preset or "").strip().lower() == "issue-driven"
    has_repo = bool(repo and repo.is_dir())

    existing_issue = find_existing_issue_templates(repo) if (has_repo and repo is not None) else []
    existing_pr = find_existing_pr_templates(repo) if (has_repo and repo is not None) else []
    existing_hygiene = find_existing_pr_hygiene_workflows(repo) if (has_repo and repo is not None) else []

    own_issue_starter = bool(was_active and repo is not None and _is_unchanged_starter_issue_bundle(repo, existing_issue))
    own_pr_starter = bool(was_active and repo is not None and _is_unchanged_starter_pr_template(repo, existing_pr))
    has_brownfield_conventions = bool(
        (existing_issue and not own_issue_starter)
        or (existing_pr and not own_pr_starter)
        or existing_hygiene
    )
    if git_tier != "native_github":
        recommended = "none"
    elif was_active:
        recommended = "issue-driven"
    else:
        recommended = "none" if has_brownfield_conventions else "issue-driven"

    emit_files: list[tuple[pathlib.Path | None, bytes, str]] = []
    preserved_files: list[str] = []
    preserved_workflows: list[str] = []
    superseded_managed: list[dict[str, str]] = []
    emit_workflow: tuple[pathlib.Path | None, bytes, str] | None = None
    safe_pr = select_safe_pr_template(existing_pr)
    effective_pr_template = safe_pr if safe_pr is not None else (gf.get("pr_template") or None)

    if not active:
        # Repeat the manual git rm hint while an unmodified managed workflow remains (ISSUE-109).
        # _inspect_hygiene_target catches symlink escapes without raising on default 'none' repos.
        if has_repo and repo is not None and not _has_other_issue_driven_sibling(repo, current_config_rel):
            _, hygiene_info, hygiene_symlink = _inspect_hygiene_target(repo)
            if not hygiene_symlink:
                if hygiene_info["is_managed"] and hygiene_info["gate_kind"] == "pr-hygiene":
                    superseded_managed.append({
                        "path": PR_HYGIENE_WORKFLOW_REL,
                        "gate_kind": "pr-hygiene",
                        "command": f"git rm {PR_HYGIENE_WORKFLOW_REL}",
                    })
                elif hygiene_info["exists"] and hygiene_info.get("has_marker") and not hygiene_info["unmodified"]:
                    preserved_workflows.append(PR_HYGIENE_WORKFLOW_REL)
        return {
            "requested": requested,
            "active": False,
            "recommended_preset": recommended,
            "emit_files": [],
            "emit_workflow": None,
            "preserved_files": [],
            "preserved_workflows": preserved_workflows,
            "superseded_managed_workflows": superseded_managed,
            "effective_pr_template": effective_pr_template,
            "check_name": "",
        }

    # Preserve existing issue templates so starter files never mix with brownfield forms.
    if existing_issue:
        if not own_issue_starter:
            shown = ", ".join(_format_rel_for_note(p) for p in existing_issue)
            preserved_files.append(f".github/ISSUE_TEMPLATE/ (preserved existing: {shown})")
    else:
        for rel, text in _ISSUE_TEMPLATE_BUNDLE:
            target = assert_no_symlink_escape(repo, repo / rel) if (has_repo and repo is not None) else None
            emit_files.append((target, text.encode("utf-8"), rel))

    if manage_pr_template:
        if existing_pr:
            if not own_pr_starter:
                shown = ", ".join(_format_rel_for_note(p) for p in existing_pr)
                preserved_files.append(f"{PR_TEMPLATE_REL} (preserved existing: {shown})")
        else:
            pr_target = assert_no_symlink_escape(repo, repo / PR_TEMPLATE_REL) if (has_repo and repo is not None) else None
            emit_files.append((pr_target, _PR_TEMPLATE_MD.encode("utf-8"), PR_TEMPLATE_REL))
            effective_pr_template = PR_TEMPLATE_REL

    other_hygiene = [w for w in existing_hygiene if w != PR_HYGIENE_WORKFLOW_REL]
    if other_hygiene:
        preserved_workflows.extend(_format_rel_for_note(w) for w in other_hygiene)
    elif has_repo and repo is not None:
        hygiene_path, hygiene_info, hygiene_symlink = _inspect_hygiene_target(repo)
        if hygiene_symlink:
            preserved_workflows.append(PR_HYGIENE_WORKFLOW_REL)
        elif hygiene_info["exists"] and not (hygiene_info["is_managed"] and hygiene_info["gate_kind"] == "pr-hygiene"):
            preserved_workflows.append(PR_HYGIENE_WORKFLOW_REL)
        else:
            emit_workflow = (hygiene_path, render_pr_hygiene_workflow(), PR_HYGIENE_WORKFLOW_REL)
    else:
        emit_workflow = (None, render_pr_hygiene_workflow(), PR_HYGIENE_WORKFLOW_REL)

    return {
        "requested": requested,
        "active": True,
        "recommended_preset": recommended,
        "emit_files": emit_files,
        "emit_workflow": emit_workflow,
        "preserved_files": preserved_files,
        "preserved_workflows": preserved_workflows,
        "superseded_managed_workflows": superseded_managed,
        "effective_pr_template": effective_pr_template,
        "check_name": PR_HYGIENE_CHECK_NAME if emit_workflow is not None else "",
    }


def load_label_catalog(catalog_root: pathlib.Path | None = None) -> list[dict[str, str]]:
    """Loads the universal GitHub label catalog across checkout, Release Kit, and runtime image layouts."""
    catalog_path = find_core_data_file("github-labels.yaml", catalog_root=catalog_root)
    data = load_yaml(catalog_path)
    if str(data.get("schema_version") or "") != "1":
        raise ValueError(f"Unsupported github-labels.yaml schema_version in {catalog_path}.")
    items = data.get("labels") if isinstance(data.get("labels"), list) else []
    out: list[dict[str, str]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        color = str(item.get("color") or "").strip().lstrip("#")
        desc = str(item.get("description") or "").strip()
        if name and color:
            out.append({"name": name, "color": color, "description": desc})
    return out


def _desired_labels_for_config(
    cfg: dict[str, Any],
    catalog_root: pathlib.Path | None = None,
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Combines the universal label catalog with configured intake release, hold, and scope labels."""
    labels = load_label_catalog(catalog_root)
    seen = {item["name"].lower() for item in labels}
    disabled_skipped: list[dict[str, str]] = []
    intake = cfg.get("intake") if isinstance(cfg.get("intake"), dict) else {}
    rel_lbl = str(intake.get("release_label") or "factory:ready").strip()
    hold_lbl = str(intake.get("hold_label") or "factory:hold").strip()
    scope_lbl = str(intake.get("scope_label") or "").strip()
    if intake.get("enabled"):
        for lbl, color, desc in (
            (rel_lbl, "0e8a16", "Approved for autonomous factory pickup"),
            (hold_lbl, "d93f0b", "Pause autonomous factory dispatch"),
            (scope_lbl, "1d76db", "Scope filter for autonomous factory pickup"),
        ):
            if lbl and lbl.lower() not in seen:
                labels.append({"name": lbl, "color": color, "description": desc})
                seen.add(lbl.lower())
    else:
        for lbl in (rel_lbl, hold_lbl, scope_lbl):
            if lbl and lbl.lower() not in seen:
                disabled_skipped.append({"name": lbl, "reason": "intake_disabled"})
                seen.add(lbl.lower())
    return labels, disabled_skipped


def plan_label_sync(
    cfg: dict[str, Any],
    existing_label_names: list[str],
    *,
    catalog_root: pathlib.Path | None = None,
) -> dict[str, Any]:
    """Plans non-destructive label creation while preserving existing names, colors, and alias families."""
    existing_lower = {name.strip().lower(): name.strip() for name in existing_label_names if name.strip()}
    has_word_priority = bool(_PRIORITY_WORD_ALIASES & set(existing_lower))
    epic_alias = next((existing_lower[cand] for cand in sorted(_EPIC_ALIASES) if cand in existing_lower), None)

    desired, disabled_skipped = _desired_labels_for_config(cfg, catalog_root)
    to_create: list[dict[str, str]] = []
    skipped: list[dict[str, str]] = []
    for item in desired:
        name = item["name"]
        low = name.lower()
        if low in existing_lower:
            skipped.append({"name": name, "reason": "exists", "existing": existing_lower[low]})
            continue
        if low.startswith("priority:p") and has_word_priority:
            skipped.append({"name": name, "reason": "existing_priority_family"})
            continue
        if low == "type:epic" and epic_alias:
            skipped.append({"name": name, "reason": "existing_epic_alias", "existing": epic_alias})
            continue
        to_create.append(item)
    skipped.extend(disabled_skipped)
    return {"create": to_create, "skipped": skipped}


def _validate_repo_slug(repo_slug: str) -> str:
    """Strips and validates an owner/repo slug against traversal segments and leading hyphens."""
    slug = (repo_slug or "").strip()
    if not _REPO_SLUG_RE.fullmatch(slug):
        raise ValueError(f"Invalid GitHub repository slug '{repo_slug}'. Expected 'owner/repo'.")
    owner, name = slug.split("/", 1)
    if owner in (".", "..") or name in (".", "..") or owner.startswith("-") or name.startswith("-"):
        raise ValueError(f"Invalid GitHub repository slug '{repo_slug}'. Expected 'owner/repo'.")
    return slug


def _fetch_existing_labels(slug: str) -> list[str]:
    """Lists every label name in slug using paginated GitHub REST calls via gh api."""
    try:
        listed = subprocess.run(
            ["gh", "api", "--paginate", "--slurp", f"repos/{slug}/labels?per_page=100"],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f"gh api timed out while listing labels for '{slug}'.") from exc
    if listed.returncode != 0:
        detail = listed.stderr.strip() or listed.stdout.strip() or f"exit {listed.returncode}"
        raise ValueError(f"gh api label list failed: {detail}")
    raw_pages = json.loads(listed.stdout or "[]")
    if not isinstance(raw_pages, list):
        raise ValueError("gh api label list returned a non-list JSON payload.")
    names: list[str] = []
    for page in raw_pages:
        if not isinstance(page, list):
            raise ValueError("gh api label list returned a non-list page payload.")
        for row in page:
            if not isinstance(row, dict):
                raise ValueError("gh api label list returned a non-object label entry.")
            names.append(str(row.get("name") or ""))
    return names


def sync_github_labels(
    repo_slug: str,
    cfg: dict[str, Any],
    *,
    apply: bool = False,
    catalog_root: pathlib.Path | None = None,
    existing_label_names: list[str] | None = None,
) -> dict[str, Any]:
    """Lists existing GitHub labels and creates only missing preset labels without --force.

    The function runs in dry-run mode by default (apply=False). It preserves existing colors,
    descriptions, and matching brownfield alias families (priority:high, epic, type/epic, kind/epic).
    """
    gf = cfg.get("git_flow") if isinstance(cfg.get("git_flow"), dict) else {}
    preset = str(gf.get("github_preset") or "none").strip().lower()
    if preset != "issue-driven":
        raise ValueError(
            f"git_flow.github_preset is '{preset}'. Set git_flow.github_preset: issue-driven before running sync-github."
        )
    git_tier = str(cfg.get("git_support_tier") or "native_github").strip().lower()
    if git_tier != "native_github":
        raise ValueError(f"sync-github requires git_support_tier='native_github' (got '{git_tier}').")
    slug = _validate_repo_slug(repo_slug)

    if (existing_label_names is None or apply) and not shutil.which("gh"):
        raise ValueError("GitHub CLI ('gh') is required for sync-github.")
    if existing_label_names is None:
        existing_label_names = _fetch_existing_labels(slug)

    plan = plan_label_sync(cfg, existing_label_names, catalog_root=catalog_root)
    created: list[str] = []
    errors: list[dict[str, str]] = []
    if apply:
        for item in plan["create"]:
            # Pass label name after '--' and omit '--force' so leading hyphens never act as flags and labels stay intact.
            try:
                proc = subprocess.run(
                    [
                        "gh", "label", "create",
                        "-R", slug,
                        "--color", item["color"],
                        "--description", item["description"],
                        "--", item["name"],
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=30,
                )
            except subprocess.TimeoutExpired:
                errors.append({"name": item["name"], "error": "gh label create timed out"})
                continue
            if proc.returncode == 0:
                created.append(item["name"])
            elif "already exists" in proc.stderr.lower():
                plan["skipped"].append({"name": item["name"], "reason": "exists_race"})
            else:
                errors.append({"name": item["name"], "error": proc.stderr.strip()})

    report: dict[str, Any] = {
        "ok": not errors,
        "repo": slug,
        "dry_run": not apply,
        "would_create" if not apply else "created": [i["name"] for i in plan["create"]] if not apply else created,
        "skipped": plan["skipped"],
        "errors": errors,
    }
    if not apply and plan["create"]:
        report["note"] = _ALIAS_DRY_RUN_NOTE
    return report
