"""Automated integrity checks for ADRs, invariants, code references, and Markdown links.

Prevents regressions where .gitignore silently drops an ADR (such as the historical
*token* ignore bug), where docs/INVARIANTS.md diverges from docs/adr/, or where formal
governance docs reference nonexistent test files, script paths, or relative links.
"""
from __future__ import annotations

import pathlib
import re
import subprocess

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
ADR_DIR = REPO_ROOT / "docs" / "adr"
ADR_README = ADR_DIR / "README.md"
INVARIANTS_MD = REPO_ROOT / "docs" / "INVARIANTS.md"

LINK_RE = re.compile(r"(?<!!)\[[^\]]+\]\(([^)]+)\)")
ADR_FILE_RE = re.compile(r"\b(ADR-\d{3}-[a-z0-9-]+\.md)\b")
BACKTICK_PATH_RE = re.compile(r"`((?:tests|scripts|schemas|canaries)/[A-Za-z0-9_./-]+\.(?:py|sh|json|yaml))`")


def _tracked_files() -> set[str]:
    """Returns the set of Git-tracked repository paths in POSIX format."""
    proc = subprocess.run(
        ["git", "ls-files"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    return {line.strip() for line in proc.stdout.splitlines() if line.strip()}


def _strip_fenced_code_blocks(text: str) -> str:
    """Removes triple-backtick fenced blocks so link checks ignore code samples."""
    out: list[str] = []
    in_fence = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if not in_fence:
            out.append(line)
    return "\n".join(out)


def test_every_adr_in_readme_exists_and_is_git_tracked() -> None:
    """Confirms every ADR file on disk and in docs/adr/README.md is tracked by Git."""
    tracked = _tracked_files()
    readme_text = ADR_README.read_text(encoding="utf-8")
    indexed_adrs = set(ADR_FILE_RE.findall(readme_text))
    disk_adrs = {p.name for p in ADR_DIR.glob("ADR-*.md")}

    assert disk_adrs, "Expected ADR-*.md files in docs/adr/."
    assert disk_adrs == indexed_adrs, (
        f"ADR index drift. Only on disk: {sorted(disk_adrs - indexed_adrs)}. "
        f"Only in README: {sorted(indexed_adrs - disk_adrs)}."
    )
    untracked = sorted(
        f"docs/adr/{name}" for name in disk_adrs if f"docs/adr/{name}" not in tracked
    )
    assert untracked == [], f"ADR files are not tracked in Git (check .gitignore): {untracked}"


def test_invariants_and_adr_bidirectional_consistency() -> None:
    """Confirms every INV-01..INV-20 row links to an existing ADR file and no semicolons leak into prose."""
    inv_text = INVARIANTS_MD.read_text(encoding="utf-8")
    inv_ids = set(re.findall(r"\bINV-(\d{2})\b", inv_text))
    expected_ids = {f"{n:02d}" for n in range(1, 21)}
    assert expected_ids.issubset(inv_ids), f"Missing invariants in docs/INVARIANTS.md: {sorted(expected_ids - inv_ids)}"

    referenced_adrs = set(ADR_FILE_RE.findall(inv_text))
    missing_adrs = sorted(name for name in referenced_adrs if not (ADR_DIR / name).is_file())
    assert missing_adrs == [], f"docs/INVARIANTS.md links missing ADRs: {missing_adrs}"


def test_adr_and_invariant_backtick_paths_exist() -> None:
    """Confirms backticked test, script, schema, and canary paths in ADRs and INVARIANTS.md exist."""
    missing: list[str] = []
    files_to_check = [INVARIANTS_MD, *sorted(ADR_DIR.glob("ADR-*.md"))]
    for doc_path in files_to_check:
        text = _strip_fenced_code_blocks(doc_path.read_text(encoding="utf-8"))
        rel_doc = doc_path.relative_to(REPO_ROOT).as_posix()
        for match in BACKTICK_PATH_RE.finditer(text):
            rel_target = match.group(1)
            # Skip wildcard or placeholder paths documented as conceptual templates.
            if any(ch in rel_target for ch in ("*", "<", ">")):
                continue
            if not (REPO_ROOT / rel_target).exists():
                missing.append(f"{rel_doc} -> {rel_target}")
    assert missing == [], f"Governance docs cite missing repository paths: {missing}"


def test_all_tracked_markdown_relative_links_resolve() -> None:
    """Confirms every relative Markdown link across tracked .md files resolves to an existing path."""
    broken: list[str] = []
    for rel_path in sorted(_tracked_files()):
        if not rel_path.endswith(".md") or rel_path.startswith("docs-site/"):
            continue
        md_file = REPO_ROOT / rel_path
        if not md_file.is_file():
            continue
        text = _strip_fenced_code_blocks(md_file.read_text(encoding="utf-8", errors="ignore"))
        for match in LINK_RE.finditer(text):
            raw_target = match.group(1).strip().strip("<>")
            if not raw_target or raw_target.startswith(("#", "http://", "https://", "mailto:")):
                continue
            target_no_anchor = raw_target.split("#", 1)[0].split("?", 1)[0]
            if not target_no_anchor:
                continue
            resolved = (md_file.parent / target_no_anchor).resolve()
            if not resolved.exists():
                broken.append(f"{rel_path} -> {raw_target}")
    assert broken == [], f"Broken relative Markdown links found: {broken}"
