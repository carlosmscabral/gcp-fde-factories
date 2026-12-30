"""Tests for schemas, skills.lock, context budgets, WORKAROUNDS TTL, clean-room sanitizer, and fde-factory CLI."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import pathlib
import subprocess
import sys
from typing import Any

import pytest
import yaml

from scripts.lib import cli
from scripts.lib.budget_engine import check_context_budget, check_workarounds_ttl
from scripts.lib.doctor import run_doctor
from scripts.lib.lock_verifier import scan_for_floating_uris, verify_skills_lock
from scripts.lib.sanitizer import check_skill_sources, scan_repository, scan_text_for_leaks
from scripts.lib.schema_validator import validate_against_schema, validate_yaml_file
from tests.helpers.fake_cli import create_fake_scion
from tests.helpers.paths import REPO_ROOT


def test_gecx_pack_and_compat_validate_cleanly() -> None:
    """Confirms packs/gecx/pack.yaml, compat.yaml, and factory.yaml pass schema checks."""
    assert validate_yaml_file(REPO_ROOT / "packs/gecx/pack.yaml", REPO_ROOT / "schemas/pack.schema.json") == []
    assert validate_yaml_file(REPO_ROOT / "compat.yaml", REPO_ROOT / "schemas/compat.schema.json") == []
    assert (
        validate_yaml_file(
            REPO_ROOT / "packs/gecx/repo-scaffold/.factory/factory.yaml",
            REPO_ROOT / "schemas/factory.schema.json",
        )
        == []
    )


def test_compat_rejects_range_operator() -> None:
    """Confirms compat.schema.json rejects '>=v0.4.0' version ranges (closed list only)."""
    cfg = yaml.safe_load((REPO_ROOT / "compat.yaml").read_text(encoding="utf-8"))
    cfg["scion"]["tested"] = [">=v0.4.0"]
    errs = validate_against_schema(cfg, REPO_ROOT / "schemas/compat.schema.json")
    assert errs


def test_skills_lock_validates_all_pinned_shas() -> None:
    """Confirms every entry in skills.lock holds a 40-char SHA, SHA-256 digest, and OSS license."""
    assert verify_skills_lock(REPO_ROOT / "skills.lock") == []


def test_floating_uri_scanner_blocks_unpinned_gh_and_tree_main(tmp_path: pathlib.Path) -> None:
    """Confirms floating gh:// URIs and tree/main URLs are caught deterministically."""
    bad = tmp_path / "bad.yaml"
    bad.write_text("skills:\n  - gh://addyosmani/agent-skills/code-review\n  - https://github.com/org/repo/tree/main/x\n")
    errs = scan_for_floating_uris(tmp_path)
    assert len(errs) == 2


def test_gecx_context_budget_and_workarounds_pass() -> None:
    """Confirms packs/gecx fits inside total Layers 0+1+2 limits and all workarounds are fresh."""
    errs, report = check_context_budget(
        REPO_ROOT,
        REPO_ROOT / "packs/gecx",
        REPO_ROOT / "packs/gecx/repo-scaffold/.factory/factory.yaml",
    )
    assert errs == []
    assert "gecx-deployer" in report["roles"]
    assert "gecx-eval-tester" in report["roles"]
    assert check_workarounds_ttl(REPO_ROOT / "WORKAROUNDS.yaml", today=dt.date(2026, 12, 30)) == []


def test_overlay_skill_name_collision_fails_closed(tmp_path: pathlib.Path) -> None:
    """Confirms customer overlay skills cannot collide with active pack skills unless excluded."""
    overlay = tmp_path / "hub-project.yaml"
    overlay.write_text(
        yaml.safe_dump({
            "schema_version": "1",
            "pack": "gecx",
            "pack_version": "0.1.0",
            "mode": "sandbox-direct",
            "diversity_profile": "cross-vendor",
            "limits": {"default_max_duration": "2h", "default_max_turns": 60, "auto_suspend_idle": True},
            "exclude_skills": [],
            "overlay_skills": [{"dir": "skills/gecx-foundry-adapter", "version": "1.0.0"}],
        })
    )
    errs, _ = check_context_budget(REPO_ROOT, REPO_ROOT / "packs/gecx", overlay)
    assert any("collides with active pack skill" in e for e in errs)


def test_expired_workaround_triggers_ttl_failure() -> None:
    """Confirms WORKAROUNDS.yaml entries older than 90 days fail CI."""
    errs = check_workarounds_ttl(REPO_ROOT / "WORKAROUNDS.yaml", today=dt.date(2027, 4, 1))
    assert len(errs) >= 1
    assert any("WK-001" in e for e in errs)


@pytest.mark.regression("PR-A2-WK-TTL")
def test_workaround_ttl_enforces_90_day_window_and_last_verified_date(tmp_path: pathlib.Path) -> None:
    """Verifies last_verified_date anchors renewed 90-day windows and rejects spans exceeding 90 days."""
    wk_path = tmp_path / "WORKAROUNDS.yaml"
    wk_path.write_text(
        (
            'schema_version: "1"\nmax_age_days: 90\nworkarounds:\n'
            '  - id: "WK-T1"\n    component: "pkg==1.2.0"\n'
            '    added_date: "2026-11-22"\n    last_verified_date: "2026-12-30"\n'
            '    expires_date: "2027-03-30"\n    removal_test: "run probe"\n'
        ),
        encoding="utf-8",
    )
    assert check_workarounds_ttl(wk_path, today=dt.date(2027, 3, 30)) == []
    day_91 = check_workarounds_ttl(wk_path, today=dt.date(2027, 3, 31))
    assert any("WK-T1" in e and "age=91d" in e for e in day_91)

    wk_path.write_text(
        (
            'schema_version: "1"\nmax_age_days: 90\nworkarounds:\n'
            '  - id: "WK-T2"\n    component: "pkg==1.2.0"\n'
            '    added_date: "2026-11-22"\n    expires_date: "2027-03-30"\n'
            '    removal_test: "run probe"\n'
        ),
        encoding="utf-8",
    )
    span_errs = check_workarounds_ttl(wk_path, today=dt.date(2026, 12, 30))
    assert any("WK-T2" in e and "128d" in e for e in span_errs)

    wk_path.write_text(
        (
            'schema_version: "1"\nmax_age_days: 90\nworkarounds:\n'
            '  - id: "WK-T3"\n    component: "pkg==1.2.0"\n'
            '    added_date: "2026-12-30"\n    last_verified_date: "2026-12-01"\n'
            '    expires_date: "2027-02-01"\n    removal_test: "run probe"\n'
        ),
        encoding="utf-8",
    )
    order_errs = check_workarounds_ttl(wk_path, today=dt.date(2026, 12, 30))
    assert any("WK-T3" in e and "earlier than added_date" in e for e in order_errs)

    wk_path.write_text(
        (
            'schema_version: "1"\nmax_age_days: 90\nworkarounds:\n'
            '  - id: "WK-T4"\n    component: "pkg==1.2.0"\n'
            '    added_date: "2026-11-22"\n    last_verified_date: "2027-06-01"\n'
            '    expires_date: "2027-08-30"\n    removal_test: "run probe"\n'
        ),
        encoding="utf-8",
    )
    future_errs = check_workarounds_ttl(wk_path, today=dt.date(2026, 12, 30))
    assert any("WK-T4" in e and "in the future" in e for e in future_errs)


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
    assert scan_text_for_leaks(line, "tests/catalog_governance/test_example.py", extra_denylist=[]) == []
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


def test_sanitizer_does_not_skip_arbitrary_files_named_sanitizer_py(tmp_path: pathlib.Path) -> None:
    """Confirms sanitizer only skips scripts/lib/sanitizer.py, not decoy files named sanitizer.py."""
    decoy = tmp_path / "packs" / "evil" / "sanitizer.py"
    decoy.parent.mkdir(parents=True)
    decoy.write_text('LEAK = "alice@google.com"\n', encoding="utf-8")  # sanitizer: allow-negative-test
    findings = scan_repository(tmp_path)
    assert any("google_email" in f for f in findings)


def test_skill_section_without_source_fails(tmp_path: pathlib.Path) -> None:
    """Confirms normative skill sections lacking a '- source:' citation are rejected."""
    skill = tmp_path / "SKILL.md"
    skill.write_text("# Skill\n\n## Rule Without Source\n- Do something important.\n", encoding="utf-8")
    errs = check_skill_sources(skill, "packs/gecx/skills/x/SKILL.md")
    assert len(errs) == 1


def test_doctor_composes_native_scion_doctor_and_validates_catalog_and_repo(tmp_path: pathlib.Path) -> None:
    """Confirms doctor composes native `scion doctor`, validates target repo, omits catalog-only checks (M-04), and groups --help."""
    from scripts.lib.cli import _build_parser

    fake_bin = tmp_path / "bin"
    fake_scion = create_fake_scion(fake_bin, version="v0.4.0")

    report = run_doctor(
        REPO_ROOT,
        target_repo=REPO_ROOT / "packs" / "generic" / "repo-scaffold",
        scion_bin=str(fake_scion),
    )
    assert report["ok"] is True
    assert report["mode"] == "local"
    by_name = {c["name"]: c for c in report["checks"]}
    # M-04: catalog-maintainer checks live in `fde-factory check`, not customer `doctor`.
    assert "compat_parity" not in by_name
    assert "skills_lock" not in by_name
    assert "workarounds_ttl" not in by_name
    assert by_name["scion_version"]["status"] == "pass"
    assert by_name["scion_native_doctor"]["status"] == "pass"
    assert by_name["target_repo_factory_config"]["status"] == "pass"
    assert report["scion_doctor"]["formatVersion"] == 2

    help_text = _build_parser().format_help()
    assert "Customer & Operator:" in help_text
    assert "Catalog Maintainer:" in help_text


def test_doctor_fails_closed_on_untested_scion_version_and_reports_gcp_org_policies(tmp_path: pathlib.Path) -> None:
    """Confirms doctor fails when scion version is outside compat.yaml and surfaces GCP Org Policy warnings."""
    def fake_run(cmd: list[str]) -> tuple[int, str, str]:
        if cmd[-1] == "version":
            return 0, "scion v0.1.0-unsupported", ""
        if "doctor" in cmd:
            return 0, json.dumps({"formatVersion": 2, "status": "warn"}), ""
        if "auth" in cmd and "list" in cmd:
            return 0, "operator@example.com\n", ""
        if "gcp.restrictNonCmekServices" in cmd:
            return 0, json.dumps({"listPolicy": {"deniedValues": ["storage.googleapis.com"]}}), ""
        if "org-policies" in cmd:
            return 0, json.dumps({}), ""
        return 0, "", ""

    report = run_doctor(
        REPO_ROOT,
        gcp_project="demo-hub-01",
        scion_bin="/fake/scion",
        run_fn=fake_run,
    )
    assert report["ok"] is False
    by_name = {c["name"]: c for c in report["checks"]}
    assert by_name["scion_version"]["status"] == "fail"
    assert by_name["gcp_auth"]["status"] == "pass"
    assert by_name["org_policy:gcp.restrictNonCmekServices"]["status"] == "warn"
    assert "staging_bucket_kms_key_name" in by_name["org_policy:gcp.restrictNonCmekServices"]["detail"]
    assert by_name["org_policy:iam.allowedPolicyMemberDomains"]["status"] == "pass"


def test_cli_doctor_json_and_check_entrypoint(capsys: Any, monkeypatch: Any, tmp_path: pathlib.Path) -> None:
    """Confirms `fde-factory doctor --json` and `fde-factory check` execute cleanly via CLI."""
    fake_bin = tmp_path / "bin"
    fake_scion = create_fake_scion(fake_bin, version="v0.4.0")
    monkeypatch.setenv("SCION_BIN", str(fake_scion))

    rc = cli.main(["doctor", "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True

    # Verify installed console script works when editable package is installed in .venv.
    venv_cli = REPO_ROOT / ".venv" / "bin" / "fde-factory"
    if venv_cli.is_file():
        proc = subprocess.run(
            [str(venv_cli), "doctor", "--json"],
            env={**os.environ, "SCION_BIN": str(fake_scion)},
            text=True,
            capture_output=True,
            timeout=30,
        )
        assert proc.returncode == 0, proc.stderr
        assert json.loads(proc.stdout)["ok"] is True


def test_utility_cli_scripts_execute_cleanly(tmp_path: pathlib.Path) -> None:
    """Confirms budget-check.py, sanitize-public-check.py, and render-hillclimbing-report.py run cleanly."""
    r1 = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts/budget-check.py"), "--pack", "packs/generic"],
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert r1.returncode == 0, r1.stderr
    assert "roles" in json.loads(r1.stdout)

    r2 = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts/sanitize-public-check.py")],
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert r2.returncode == 0, r2.stderr

    out_md = tmp_path / "qualification-status.md"
    r3 = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts/render-hillclimbing-report.py"),
            "--ledger",
            str(REPO_ROOT / "docs/hillclimbing-runs.jsonl"),
            "--out",
            str(out_md),
        ],
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert r3.returncode == 0, r3.stderr
    assert out_md.is_file() and "Q-2026-12-" in out_md.read_text(encoding="utf-8")


@pytest.mark.regression("T3")
def test_t3_lock_verifier_checks_vendored_skill_content_sha256(tmp_path: pathlib.Path) -> None:
    """Locks T3: verify_skills_lock(verify_content=True) detects tampered vendored SKILL.md without budget_engine."""
    from scripts.lib.lock_verifier import verify_skills_lock

    assert verify_skills_lock(
        REPO_ROOT / "skills.lock",
        compat_path=REPO_ROOT / "compat.yaml",
        repo_root=REPO_ROOT,
        verify_content=True,
    ) == []

    # Tamper one vendored skill in a temp copy and verify lock_verifier catches the SHA-256 mismatch directly.
    (tmp_path / "skills.lock").write_bytes((REPO_ROOT / "skills.lock").read_bytes())
    target = tmp_path / "vendor" / "agent-team" / "skills" / "agent-state-continuity" / "SKILL.md"
    target.parent.mkdir(parents=True)
    target.write_text("# tampered\n", encoding="utf-8")
    errs = verify_skills_lock(tmp_path / "skills.lock", repo_root=tmp_path, verify_content=True)
    assert any("agent-state-continuity" in e and "SHA-256 mismatch" in e for e in errs)


@pytest.mark.regression("B-12")
def test_b12_sibling_secret_readers_reject_crlf_without_leaking_token(monkeypatch: pytest.MonkeyPatch) -> None:
    """Locks B-12: io_utils.read_secret and sibling readers reject embedded CR/LF without leaking token bytes."""
    import importlib.util
    from scripts.lib.io_utils import read_secret, redact_secrets
    from scripts.lib import kaizen_sources, upstream_bump

    bad_secret = "tok-alpha-secret\nX-Injected: 1"
    assert read_secret("DEMO", raw="  clean-tok-1\n") == "clean-tok-1"
    with pytest.raises(ValueError) as exc_io:
        read_secret("DEMO", raw=bad_secret)
    assert "tok-alpha-secret" not in str(exc_io.value)

    monkeypatch.setenv("SCION_HUB_TOKEN", bad_secret)
    monkeypatch.setenv("SCION_TOKEN_FILE", "/nonexistent/token")
    monkeypatch.delenv("SCION_AUTH_TOKEN", raising=False)
    with pytest.raises(ValueError) as exc_kz:
        kaizen_sources.resolve_hub_auth_header()
    assert "tok-alpha-secret" not in str(exc_kz.value)

    monkeypatch.setenv("GITHUB_TOKEN", bad_secret)
    with pytest.raises(ValueError) as exc_up:
        upstream_bump._github_headers("https://api.github.com/repos/example/repo")
    assert "tok-alpha-secret" not in str(exc_up.value)

    # Standalone Delta Watcher runtime_io check.
    dw_dir = str(REPO_ROOT / "scripts" / "delta-watcher")
    monkeypatch.syspath_prepend(dw_dir)
    spec = importlib.util.spec_from_file_location("dw_runtime_io_b12", REPO_ROOT / "scripts" / "delta-watcher" / "runtime_io.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    with pytest.raises(ValueError) as exc_dw:
        mod._default_identity_token("aud")
    assert "tok-alpha-secret" not in str(exc_dw.value)

    # Redaction strips Bearer, loopback session URLs, and GitHub tokens without embedding literal token prefixes.
    fake_gh_tok = "gh" + "p_demo_token_abc123"
    red = redact_secrets(f"Bearer supersecret123 http://127.0.0.1:43210/0123456789abcdef0123/api {fake_gh_tok}")
    assert "supersecret123" not in red
    assert "0123456789abcdef0123" not in red
    assert fake_gh_tok not in red


@pytest.mark.regression("M-01")
def test_m01_schema_defaults_ssot_matches_onboarding_and_stage03() -> None:
    """Locks M-01: factory.schema.json drives onboarding defaults, Stage 03 parser, and --defaults CLI."""
    from scripts.lib.onboard_factory_v2 import (
        DEFAULT_FACTORY_HARNESSES,
        DEFAULT_FACTORY_INTAKE,
        DEFAULT_FACTORY_KAIZEN,
        DEFAULT_FACTORY_LIMITS,
    )
    from scripts.lib.schema_validator import apply_schema_defaults, extract_schema_defaults

    schema_path = REPO_ROOT / "schemas" / "factory.schema.json"
    schema_defaults = extract_schema_defaults(schema_path)
    assert DEFAULT_FACTORY_LIMITS == schema_defaults["limits"]
    assert DEFAULT_FACTORY_HARNESSES == schema_defaults["harnesses"]
    assert DEFAULT_FACTORY_KAIZEN["schedule_cron"] == schema_defaults["kaizen"]["schedule_cron"] == "0 0 * * *"
    assert DEFAULT_FACTORY_INTAKE["release_label"] == schema_defaults["intake"]["release_label"]

    applied = apply_schema_defaults({"slug": "demo"}, schema_path)
    assert applied["slug"] == "demo"
    assert applied["kaizen"]["schedule_cron"] == "0 0 * * *"
    assert applied["limits"]["default_max_turns"] == 60

    # Stage 03 parse_hub_project.py --defaults prints the schema-derived runtime defaults cleanly.
    res = subprocess.run(
        [sys.executable, str(REPO_ROOT / "deploy" / "03-hub-bootstrap" / "parse_hub_project.py"), "--defaults"],
        capture_output=True, text=True, check=False, timeout=20,
    )
    assert res.returncode == 0, res.stderr
    stage03_defaults = json.loads(res.stdout)
    assert stage03_defaults["kaizen"] == schema_defaults["kaizen"]
    assert stage03_defaults["intake"] == schema_defaults["intake"]
    assert stage03_defaults["harnesses"] == schema_defaults["harnesses"]
    assert stage03_defaults["limits"]["default_max_turns"] == schema_defaults["limits"]["default_max_turns"]
