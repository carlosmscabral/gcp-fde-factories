"""Tests for ADR/invariant governance integrity, acyclic scripts/lib imports, ASD-STE100 prose, and domain suite hygiene."""
from __future__ import annotations

import ast
import re
import subprocess

import pytest

from tests.helpers.paths import REPO_ROOT

ADR_DIR = REPO_ROOT / "docs" / "adr"
ADR_README = ADR_DIR / "README.md"
INVARIANTS_MD = REPO_ROOT / "docs" / "INVARIANTS.md"

LINK_RE = re.compile(r"(?<!!)\[[^\]]+\]\(([^)]+)\)")
INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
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
    """Removes triple-backtick fenced blocks so link and punctuation checks ignore code samples."""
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
    """Confirms curated active platform invariants and active ADRs cross-reference existing files bidirectionally."""
    inv_text = INVARIANTS_MD.read_text(encoding="utf-8")
    active_inv_ids = set(re.findall(r"^### (INV-\d{2}):", inv_text, flags=re.MULTILINE))
    expected_active = {
        "INV-01", "INV-03", "INV-04", "INV-07", "INV-11", "INV-12",
        "INV-15", "INV-16", "INV-18", "INV-19", "INV-24", "INV-25",
    }
    assert expected_active.issubset(active_inv_ids), (
        f"Missing active invariants in docs/INVARIANTS.md: {sorted(expected_active - active_inv_ids)}"
    )

    referenced_adrs = set(ADR_FILE_RE.findall(inv_text))
    missing_adrs = sorted(name for name in referenced_adrs if not (ADR_DIR / name).is_file())
    assert missing_adrs == [], f"docs/INVARIANTS.md links missing ADRs: {missing_adrs}"

    # Confirm every active ADR's Invariants header references active platform invariants only.
    for adr_path in sorted(ADR_DIR.glob("ADR-*.md")):
        adr_head = "\n".join(adr_path.read_text(encoding="utf-8").splitlines()[:8])
        linked_invs = set(re.findall(r"\[(INV-\d{2})\]\(\.\./INVARIANTS\.md#", adr_head))
        assert linked_invs, f"{adr_path.name} must link at least one active invariant in its header."
        unknown = sorted(linked_invs - active_inv_ids)
        assert unknown == [], f"{adr_path.name} links non-active invariant(s): {unknown}"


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
        # Strip fenced blocks and inline code spans so Go generics such as RunNode[Out](ctx) do not match Markdown links.
        text = INLINE_CODE_RE.sub("", _strip_fenced_code_blocks(md_file.read_text(encoding="utf-8", errors="ignore")))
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


def test_scripts_lib_has_zero_import_cycles() -> None:
    """Walks the AST of scripts/lib/*.py and fails if any circular import chain exists."""
    lib_dir = REPO_ROOT / "scripts" / "lib"
    graph: dict[str, set[str]] = {}
    for py_file in sorted(lib_dir.glob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        deps: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("scripts.lib."):
                deps.add(node.module.split(".")[2])
        graph[py_file.stem] = deps

    cycles: list[list[str]] = []

    def dfs(mod: str, path: list[str]) -> None:
        for nxt in sorted(graph.get(mod, ())):
            if nxt in path:
                cycles.append(path[path.index(nxt) :] + [nxt])
            elif nxt in graph:
                dfs(nxt, path + [nxt])

    for mod in sorted(graph):
        dfs(mod, [mod])

    assert cycles == [], f"Circular imports detected in scripts/lib/: {cycles}"


@pytest.mark.regression("HC-02")
@pytest.mark.regression("HC-04")
@pytest.mark.regression("HC-05")
def test_enterprise_prerequisites_documents_drs_shielded_and_partner_models() -> None:
    """Verifies HC02/HC04/HC05: ENTERPRISE_PREREQUISITES documents DRS, Shielded VMs, partner models, and consolidated ADR-003."""
    prereqs = REPO_ROOT / "deploy/ENTERPRISE_PREREQUISITES.md"
    adr03 = REPO_ROOT / "docs/adr/ADR-003-zero-pii-custom-roles-and-split-sa-isolation.md"
    assert prereqs.is_file()
    assert adr03.is_file()
    assert "GOOGLE_CLOUD_QUOTA_PROJECT" in adr03.read_text(encoding="utf-8")

    doc = prereqs.read_text(encoding="utf-8")
    assert "constraints/iam.allowedPolicyMemberDomains" in doc
    assert "compatible by design" in doc.lower()
    assert "limits.token_budgets" in doc
    assert "constraints/vertexai.allowedPartnerModelFeatures" in doc
    assert "ADK_RUNTIME_IMAGE_DIGEST" in doc
    assert "constraints/compute.requireShieldedVm" in doc
    assert "--shielded-secure-boot" in doc


def test_tests_are_organized_by_domain_not_chronological_hc_files() -> None:
    """Prevents return of tracked or chronological flat tests/test_*.py modules (ADR-022 domain compaction)."""
    tracked_root = sorted(f for f in _tracked_files() if re.fullmatch(r"tests/test_[^/]+\.py", f))
    assert tracked_root == [], (
        f"Place tests inside domain packages under tests/<domain>/ rather than tracked flat files: {tracked_root}"
    )
    chrono_re = re.compile(r"^test_(hc\d+|v\d+|wave\d+|costela).*\.py$")
    chronological = sorted(p.name for p in (REPO_ROOT / "tests").glob("test_*.py") if chrono_re.match(p.name))
    assert chronological == [], (
        f"Chronological test modules are forbidden under tests/: {chronological}"
    )


@pytest.mark.regression("Q04-B-F5")
def test_q04_b_f5_hillclimbing_skill_checks_real_kaizen_error_field() -> None:
    """The hillclimbing skill must check the Kaizen error key that the snapshot schema really emits.

    The skill asked qualifiers for `collection_errors: null`. The snapshot never emits that key, so the
    check passed vacuously while the in-container github_ci source failed (Q04-B-F4).
    """
    import json

    schema = json.loads((REPO_ROOT / "schemas/kaizen-snapshot.schema.json").read_text(encoding="utf-8"))
    assert "source_errors" in schema["properties"]
    assert "collection_errors" not in schema["properties"]
    skill = (REPO_ROOT / ".agents/skills/gcp-fde-hillclimbing/SKILL.md").read_text(encoding="utf-8")
    assert "source_errors: []" in skill
    assert "collection_errors" not in skill


@pytest.mark.regression("STE-8.1")
def test_governance_docs_have_zero_prose_semicolons() -> None:
    """Enforces ASD-STE100 Rule 8.1 (zero semicolons in prose) across governance docs, AGENTS.md, and core skills/templates."""
    inline_code_re = re.compile(r"`[^`]*`")
    targets = [
        REPO_ROOT / "AGENTS.md",
        *sorted(ADR_DIR.glob("ADR-*.md")),
        INVARIANTS_MD,
        REPO_ROOT / "docs" / "HILLCLIMBING_CHARTER.md",
        REPO_ROOT / "deploy" / "ENTERPRISE_PREREQUISITES.md",
        *sorted((REPO_ROOT / "core-gcp-fde" / "skills").glob("**/*.md")),
        *sorted((REPO_ROOT / "core-gcp-fde" / "templates").glob("**/*.md")),
    ]
    violations: list[str] = []
    for doc_path in targets:
        prose = _strip_fenced_code_blocks(doc_path.read_text(encoding="utf-8"))
        rel = doc_path.relative_to(REPO_ROOT).as_posix()
        for lineno, line in enumerate(prose.splitlines(), start=1):
            cleaned = inline_code_re.sub("", line)
            if ";" in cleaned:
                violations.append(f"{rel}:{lineno}")
    assert violations == [], f"ASD-STE100 Rule 8.1 prose semicolons found: {violations}"


ROOT_AGENTS_MD_MAX_BYTES = 12 * 1024


def test_root_agents_md_stays_within_size_budget() -> None:
    """Caps root AGENTS.md at 12 KiB so every agent turn stays compact and durable rules move to gates or CONTRIBUTING.md."""
    size = (REPO_ROOT / "AGENTS.md").stat().st_size
    assert size <= ROOT_AGENTS_MD_MAX_BYTES, (
        f"Root AGENTS.md is {size} bytes, exceeding the {ROOT_AGENTS_MD_MAX_BYTES}-byte (12 KiB) budget. "
        "Promote recurring rules to mechanical gates or move subdomain checklists into CONTRIBUTING.md."
    )


@pytest.mark.regression("ISSUE-COMMENTARY")
def test_rule8_issue_commentary_contract_and_pack_budgets(tmp_path) -> None:
    """Locks Rule 8 idempotency/Depth-3 ownership, coordinator delta parity, Release Kit skill attachment, and budgets (M1, M3)."""
    import json
    from scripts.lib.budget_engine import check_context_budget
    from scripts.lib.release_kit import build_release_kit

    guardrails = (REPO_ROOT / "core-gcp-fde" / "skills" / "gcp-fde-guardrails" / "SKILL.md").read_text(encoding="utf-8")
    assert "## Rule 8" in guardrails
    assert "Factory Kickoff — Issue #" in guardrails
    assert "gh issue view <N> --json comments" in guardrails
    assert "only the delegated issue owner posts the Kickoff" in guardrails
    assert "PR Opened" in guardrails
    assert "Review / Security Verdict" in guardrails
    assert "Blocked / Human Decision Needed" in guardrails
    assert "<!-- scion-factory -->" in guardrails
    assert "intake.post_issue_updates" in guardrails
    assert "best_effort" in guardrails

    schema = json.loads((REPO_ROOT / "schemas" / "factory.schema.json").read_text(encoding="utf-8"))
    post_updates_schema = schema["properties"]["intake"]["properties"]["post_issue_updates"]
    assert post_updates_schema["type"] == "boolean"
    assert post_updates_schema["default"] is True

    for pack_name, prefix in (("generic", "sw"), ("adk", "adk"), ("gecx", "gecx"), ("_template-pack", "example")):
        delta = (REPO_ROOT / "packs" / pack_name / "templates" / "coordinator" / "delta.md").read_text(encoding="utf-8")
        assert "Rule 8" in delta, f"packs/{pack_name} coordinator delta must reference Rule 8."
        assert "intake.post_issue_updates" in delta, f"packs/{pack_name} coordinator delta must enforce intake.post_issue_updates."
        assert "gh issue view <N> --json comments" in delta, f"packs/{pack_name} coordinator delta must require Kickoff dedupe."
        assert "only the delegated Depth-3 issue owner" in delta, f"packs/{pack_name} coordinator delta must scope Depth-3 Kickoff."
        assert "<!-- scion-factory -->" in delta, f"packs/{pack_name} coordinator delta must require <!-- scion-factory -->."

        errs, report = check_context_budget(REPO_ROOT, REPO_ROOT / "packs" / pack_name)
        assert errs == [], f"Budget errors in packs/{pack_name}: {errs}"
        for role_name, stats in report["roles"].items():
            assert stats["delta_rules"] <= 15, f"{pack_name}:{role_name} exceeded max_delta_rules=15"
            assert stats["eager_bytes"] <= 45000, f"{pack_name}:{role_name} exceeded max_eager_bytes_per_role=45000"

        # Verify compiled Release Kits actually ship gcp-fde-guardrails alongside the coordinator prompt (M3).
        kit_out = tmp_path / f"kit-{pack_name}"
        manifest = build_release_kit(REPO_ROOT, REPO_ROOT / "packs" / pack_name, kit_out)
        assert any(s["name"] == "gcp-fde-guardrails" for s in manifest["skills"]), f"{pack_name} Release Kit missing gcp-fde-guardrails"
        assert (kit_out / "skills" / "gcp-fde-guardrails" / "SKILL.md").is_file()
        compiled_coord = (kit_out / "templates" / f"{prefix}-coordinator" / "agents.md").read_text(encoding="utf-8")
        assert "Rule 8" in compiled_coord and "gh issue view <N> --json comments" in compiled_coord


@pytest.mark.regression("SDD-EXECUTION-DISCIPLINE")
def test_vendored_workflow_skills_minispec_two_stage_review_and_zero_line_caps(tmp_path) -> None:
    """Locks headless Mini-Spec, two-stage review, security-and-hardening on code-reviewer, and removal of artificial line caps."""
    import yaml
    from scripts.lib.budget_engine import check_context_budget
    from scripts.lib.release_kit import build_release_kit

    forbidden_stale = ("<= 200", "<= 300", "under 250 lines", "over 250 lines", ".factory/knowledge-index.yaml")
    for delta_path in sorted(
        [*((REPO_ROOT / "core-gcp-fde" / "templates").glob("*/delta.md")), *((REPO_ROOT / "packs").glob("*/templates/*/delta.md"))]
    ):
        txt = delta_path.read_text(encoding="utf-8")
        for token in forbidden_stale:
            assert token not in txt, f"Stale line cap or retired v1 path '{token}' found in {delta_path.relative_to(REPO_ROOT)}"

    expected_role_skills = {
        "developer": {"test-driven-development", "debugging-and-error-recovery"},
        "code-reviewer": {"security-and-hardening"},
        "test-engineer": {"test-driven-development", "debugging-and-error-recovery"},
        "investigator": {"debugging-and-error-recovery"},
        "security-auditor": {"security-and-hardening"},
    }

    for pack_name, prefix in (("generic", "sw"), ("adk", "adk"), ("gecx", "gecx")):
        errs, report = check_context_budget(REPO_ROOT, REPO_ROOT / "packs" / pack_name)
        assert errs == [], f"Budget errors in packs/{pack_name}: {errs}"
        for role_name, stats in report["roles"].items():
            assert stats["delta_rules"] <= 15, f"{pack_name}:{role_name} exceeded max_delta_rules=15"
            assert stats["eager_bytes"] <= 45000, f"{pack_name}:{role_name} exceeded max_eager_bytes_per_role=45000"

        kit_out = tmp_path / f"sdd-kit-{pack_name}"
        manifest = build_release_kit(REPO_ROOT, REPO_ROOT / "packs" / pack_name, kit_out)
        assert manifest["external_uris_remaining"] == 0
        assert not any(s["name"] == "spec-driven-development" for s in manifest["skills"])

        for role, req_skills in expected_role_skills.items():
            agent_yaml = yaml.safe_load(
                (kit_out / "templates" / f"{prefix}-{role}" / "scion-agent.yaml").read_text(encoding="utf-8")
            )
            mounted = {ref["uri"].split("/")[-1].split("@", 1)[0] for ref in agent_yaml.get("skills", [])}
            assert req_skills.issubset(mounted), f"{pack_name}:{role} missing vendored skills {req_skills - mounted}"

        # Verify composed Core Override precedence, Two-Stage Review, enforceable Mini-Spec, and Git-versioned ADRs.
        coord_md = (kit_out / "templates" / f"{prefix}-coordinator" / "agents.md").read_text(encoding="utf-8")
        assert "Core and Pack Override Rules override" in coord_md
        assert "LIMITS_EXCEEDED" in coord_md
        assert "## Mini-Spec" in coord_md
        assert coord_md.index("Core FDE Override Rules") < coord_md.index("Upstream Role Instructions")

        em_md = (kit_out / "templates" / f"{prefix}-eng-manager" / "agents.md").read_text(encoding="utf-8")
        assert "## Mini-Spec" in em_md

        rev_md = (kit_out / "templates" / f"{prefix}-code-reviewer" / "agents.md").read_text(encoding="utf-8")
        assert "Stage 1 (Spec Compliance)" in rev_md
        assert "## Mini-Spec" in rev_md
        assert "Stage 2 (Code Quality, Architecture, and Security)" in rev_md
        assert "security-and-hardening" in rev_md

        dev_md = (kit_out / "templates" / f"{prefix}-developer" / "agents.md").read_text(encoding="utf-8")
        assert "## Mini-Spec" in dev_md and "Red-Green-Refactor" in dev_md and "3 fix attempts" in dev_md
        assert "spec-driven-development" not in dev_md

        arch_md = (kit_out / "templates" / f"{prefix}-architect" / "agents.md").read_text(encoding="utf-8")
        assert "knowledge/decisions.md" in arch_md and "docs/adr/" in arch_md

