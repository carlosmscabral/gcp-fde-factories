"""Tests for the public clean-room sanitizer gate, secret/PII patterns, and false-positive corpus."""
from __future__ import annotations

import hashlib
import pathlib

import pytest

from scripts.lib.sanitizer import check_skill_sources, scan_repository, scan_text_for_leaks

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_repository_passes_public_sanitization() -> None:
    """Confirms the full repository including tests has zero internal links, secrets, PII, or uncited skills."""
    assert scan_repository(REPO_ROOT, scan_tests=True) == []


def test_sanitizer_blocks_internal_links_and_pii_but_allows_safe_prose(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verifies regexes and runtime denylist catch leaks without false positives on safe prose."""
    denylist = tmp_path / "denylist.txt"
    denylist.write_text("internal-lab-codename\nsynthetic-tenant-hub\n", encoding="utf-8")
    monkeypatch.setenv("SANITIZER_DENYLIST_FILE", str(denylist))

    leaks = scan_text_for_leaks(
        "Check go/internal-doc, b/123456789, cl/6543210, user.c.googlers.com, alice@google.com.\n"  # sanitizer: allow-negative-test
        "Also internal-lab-codename on line 2 and synthetic-tenant-hub with CPF 123.456.789-00.\n",  # sanitizer: allow-negative-test
        "sample.md",
    )
    assert len(leaks) == 8

    # False-positive corpus: adk-go/tree/main, Go/No-Go, django/utils, public URLs, and dates must pass.
    clean = scan_text_for_leaks(
        "See google/adk-go/tree/main, Go/No-Go checklist, django/utils, a/b/c paths, golang 1.23, "
        "https://cloud.google.com/ces, and date 2026-11-24.",
        "clean.md",
    )
    assert clean == []


def test_sanitizer_blocks_extended_internal_and_secret_patterns() -> None:
    """Verifies hardened internal patterns and secret-shape detectors catch leaks in non-test files."""
    # Assemble synthetic secret fixtures via concatenation so git-secrets and GitHub push protection stay green.
    sample = "\n".join([
        "See xid/987654 and alice@demo.altostrat.com and bob@gtempaccount.com",  # sanitizer: allow-negative-test
        "Path /usr/local/google/home/devuser/repo inside Argolis with internal_gemini_ent_plus",  # sanitizer: allow-negative-test
        f"API key {'AIza' + 'SyD1234567890abcdefghijkLMNOPQRS'} and {'ghp' + '_1234567890abcdef123456'}",
        f"Token {'ya29' + '.a0AfH6SMC_fake_oauth_token_string'}",
        f"{'-----BEGIN ' + 'RSA PRIVATE KEY-----'}",
    ])
    leaks = scan_text_for_leaks(sample, "docs/sample.md", extra_denylist=[])
    matched_text = "\n".join(leaks)
    for label in (
        "xid_link",
        "altostrat_email",
        "gtemp_email",
        "workstation_home_path",
        "internal_sandbox_org",
        "internal_ge_license",
        "gcp_api_key",
        "github_pat",
        "oauth_access_token",
        "private_key_block",
    ):
        assert label in matched_text, f"Expected sanitizer to detect '{label}'"


def test_allow_marker_applies_only_inside_tests_directory() -> None:
    """Confirms the inline negative-test escape marker never suppresses leaks in production or doc files."""
    line = "Look at go/internal-secret # sanitizer: allow-negative-test\n"  # sanitizer: allow-negative-test
    assert scan_text_for_leaks(line, "tests/test_example.py", extra_denylist=[]) == []
    assert len(scan_text_for_leaks(line, "docs/guide.md", extra_denylist=[])) == 1


def test_sanitizer_scans_dockerfiles_and_tfvars(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Negative test (IB-26): planted internal leaks inside Dockerfile and .tfvars files are caught."""
    denylist = tmp_path / "denylist.txt"
    denylist.write_text("synthetic-private-hub\n", encoding="utf-8")
    monkeypatch.setenv("SANITIZER_DENYLIST_FILE", str(denylist))

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "Dockerfile").write_text("FROM alpine\n# see go/secret-build-doc\n", encoding="utf-8")  # sanitizer: allow-negative-test
    (repo / "demo.tfvars").write_text('project = "synthetic-private-hub"\n', encoding="utf-8")
    hits = scan_repository(repo, scan_tests=True)
    assert any("Dockerfile" in h for h in hits)
    assert any("demo.tfvars" in h for h in hits)


def test_sanitizer_salted_ngram_detection() -> None:
    """Confirms salted 3-gram hash matching blocks forbidden internal phrases without exposing them."""
    salt = "public-salt-v1"
    target_hash = hashlib.sha256(f"{salt}:secret codename alpha".encode("utf-8")).hexdigest()
    hits = scan_text_for_leaks("Architecture uses secret codename alpha today.", "doc.md", {target_hash}, salt)
    assert len(hits) == 1


def test_sanitizer_salted_codename_token_and_mdx_coverage(tmp_path: pathlib.Path) -> None:
    """Confirms salted single-token codename blocking and Starlight .mdx scanning catch leaks."""
    salt = "test-codename-salt"
    blocked = frozenset({hashlib.sha256(f"{salt}:secretworkbench".encode("utf-8")).hexdigest()})
    hits = scan_text_for_leaks(
        "Run SecretWorkbench on the repo.",
        "docs-site/src/content/docs/index.mdx",
        extra_denylist=[],
        blocked_token_hashes=blocked,
        token_salt=salt,
    )
    assert len(hits) == 1
    assert "internal codename hash" in hits[0]

    # Verify scan_repository picks up .mdx files in docs-site/.
    repo = tmp_path / "repo"
    (repo / "docs-site").mkdir(parents=True)
    (repo / "docs-site" / "page.mdx").write_text("Link: go/private-doc\n", encoding="utf-8")  # sanitizer: allow-negative-test
    repo_hits = scan_repository(repo, scan_tests=True)
    assert any("page.mdx" in h for h in repo_hits)


def test_skill_section_without_source_fails(tmp_path: pathlib.Path) -> None:
    """Confirms normative skill sections lacking a '- source:' citation are rejected."""
    skill = tmp_path / "SKILL.md"
    skill.write_text("# Skill\n\n## Rule Without Source\n- Do something important.\n", encoding="utf-8")
    errs = check_skill_sources(skill, "packs/gecx/skills/x/SKILL.md")
    assert len(errs) == 1
