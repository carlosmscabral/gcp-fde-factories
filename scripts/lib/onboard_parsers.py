"""Structured manifest and repository metadata parsers for brownfield onboarding (v0.4.0).

Uses Python tomllib, json, and line-anchored Makefile target regexes to detect runtimes,
tools, Git branches, CI workflows, knowledge docs, and brownfield gaps without LLM calls.
"""
from __future__ import annotations

import fnmatch
import json
import pathlib
import re
import tomllib
from typing import Any

import yaml

from scripts.lib.github_preset import find_existing_pr_templates, select_safe_pr_template

MAKE_TARGET_RE = re.compile(r"^([A-Za-z0-9_.-]+)\s*:(?!=)", re.MULTILINE)


def read_text_safe(path: pathlib.Path) -> str:
    """Reads UTF-8 text safely, returning an empty string on I/O errors."""
    try:
        return path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def parse_pyproject_deps(pyproject: pathlib.Path) -> tuple[set[str], dict[str, Any]]:
    """Extracts declared tool sections and lowercased dependency names from pyproject.toml."""
    if not pyproject.is_file():
        return set(), {}
    try:
        data = tomllib.loads(read_text_safe(pyproject))
    except tomllib.TOMLDecodeError:
        return set(), {}

    deps: set[str] = set()
    proj = data.get("project") if isinstance(data.get("project"), dict) else {}
    for item in proj.get("dependencies") or []:
        if isinstance(item, str):
            deps.add(re.split(r"[<>=!~;\[\s]", item, maxsplit=1)[0].strip().lower())
    opt = proj.get("optional-dependencies") if isinstance(proj.get("optional-dependencies"), dict) else {}
    for group in opt.values():
        if isinstance(group, list):
            for item in group:
                if isinstance(item, str):
                    deps.add(re.split(r"[<>=!~;\[\s]", item, maxsplit=1)[0].strip().lower())

    tool = data.get("tool") if isinstance(data.get("tool"), dict) else {}
    poetry_deps = tool.get("poetry", {}).get("dependencies", {}) if isinstance(tool.get("poetry"), dict) else {}
    if isinstance(poetry_deps, dict):
        deps.update(str(k).lower() for k in poetry_deps.keys())
    return deps, tool


def detect_binaries_and_commands(repo: pathlib.Path) -> tuple[list[str], dict[str, str], list[str], dict[str, str]]:
    """Detects runtimes, tools, commands, stacks, and pinned version files from repo manifests."""
    binaries: set[str] = set()
    stacks: set[str] = set()
    versions: dict[str, str] = {}
    lint_cmd = ""
    test_cmd = ""
    build_cmd = ""
    e2e_cmd = ""

    for vfile, key in ((".python-version", "python"), (".nvmrc", "node")):
        if (repo / vfile).is_file():
            raw = read_text_safe(repo / vfile).strip()
            if raw:
                versions[key] = raw.splitlines()[0].strip()

    pyproject = repo / "pyproject.toml"
    req_files = list(repo.glob("requirements*.txt"))
    if pyproject.is_file() or req_files:
        stacks.add("python")
        binaries.add("python")
        deps, tool = parse_pyproject_deps(pyproject)
        for rf in req_files:
            for line in read_text_safe(rf).splitlines():
                stripped = line.strip()
                if stripped and not stripped.startswith("#"):
                    deps.add(re.split(r"[<>=!~;\[\s]", stripped, maxsplit=1)[0].lower())
        if "poetry" in tool or (repo / "poetry.lock").is_file():
            binaries.add("poetry")
        if "uv" in tool or (repo / "uv.lock").is_file():
            binaries.add("uv")
        if "ruff" in tool or "ruff" in deps or (repo / "ruff.toml").is_file() or (repo / ".ruff.toml").is_file():
            binaries.add("ruff")
            lint_cmd = lint_cmd or "ruff check ."
        if "mypy" in tool or "mypy" in deps:
            binaries.add("mypy")
        if "pytest" in tool or "pytest" in deps or (repo / "pytest.ini").is_file() or (repo / "tests").is_dir():
            binaries.add("pytest")
            test_cmd = test_cmd or "pytest -q"
        if "google-adk" in deps or "google_adk" in deps:
            binaries.add("adk")
            stacks.add("adk")
        if "cxas-scrapi" in deps or "cxas" in deps:
            binaries.add("cxas")
            stacks.add("gecx")
        if "playwright" in deps:
            binaries.add("playwright")

    if (repo / "cxas_app").is_dir() or (repo / "gecx-config.json").is_file():
        stacks.add("gecx")
        binaries.add("cxas")
    if (repo / "ge_manifest.json").is_file() or (repo / "agents-cli-manifest.yaml").is_file():
        stacks.add("adk")
        binaries.add("adk")
    if (repo / "agents-cli-manifest.yaml").is_file():
        binaries.add("agents-cli")

    pkg_json = repo / "package.json"
    if pkg_json.is_file():
        stacks.add("node")
        binaries.update({"node", "npm"})
        try:
            pkg = json.loads(read_text_safe(pkg_json))
        except json.JSONDecodeError:
            pkg = {}
        if isinstance(pkg, dict):
            all_node_deps: set[str] = set()
            for key in ("dependencies", "devDependencies"):
                sec = pkg.get(key)
                if isinstance(sec, dict):
                    all_node_deps.update(str(k).lower() for k in sec.keys())
            if (repo / "pnpm-lock.yaml").is_file() or (repo / "pnpm-workspace.yaml").is_file():
                binaries.add("pnpm")
            if "pnpm" in binaries:
                pm_run, pm_test = "pnpm run", "pnpm test"
            elif (repo / "yarn.lock").is_file():
                pm_run, pm_test = "yarn run", "yarn test"
            elif (repo / "bun.lockb").is_file() or (repo / "bun.lock").is_file():
                pm_run, pm_test = "bun run", "bun run test"
            else:
                pm_run, pm_test = "npm run", "npm test"
            if any("playwright" in d for d in all_node_deps) or any(repo.glob("playwright.config.*")):
                binaries.add("playwright-node")
            if "eslint" in all_node_deps or any(repo.glob(".eslintrc*")):
                binaries.add("eslint")
                lint_cmd = lint_cmd or f"{pm_run} lint"
            # Map declared package.json build, lint, test, and e2e scripts to the detected package manager (P2-9, L8).
            scripts = pkg.get("scripts") if isinstance(pkg.get("scripts"), dict) else {}
            if "lint" in scripts and not lint_cmd:
                lint_cmd = f"{pm_run} lint"
            if "test" in scripts and not test_cmd:
                test_cmd = pm_test
            if "build" in scripts and not build_cmd:
                build_cmd = f"{pm_run} build"
            if "e2e" in scripts and not e2e_cmd:
                e2e_cmd = f"{pm_run} e2e"
            elif "test:e2e" in scripts and not e2e_cmd:
                e2e_cmd = f"{pm_run} test:e2e"

    if (repo / "go.mod").is_file():
        stacks.add("go")
        binaries.add("go")
        test_cmd = test_cmd or "go test ./..."
    if (repo / "pom.xml").is_file():
        stacks.add("java")
        binaries.update({"jdk", "mvn"})
        mvn_bin = "./mvnw" if (repo / "mvnw").is_file() else "mvn"
        test_cmd = test_cmd or f"{mvn_bin} test"
        build_cmd = build_cmd or f"{mvn_bin} -DskipTests compile"
    if any(repo.glob("*.tf")) or any(repo.glob("deploy/*/*.tf")) or any(repo.glob("infra/*.tf")):
        stacks.add("terraform")

    if (repo / "Makefile").is_file():
        targets = set(MAKE_TARGET_RE.findall(read_text_safe(repo / "Makefile")))
        if "build" in targets and not build_cmd:
            build_cmd = "make build"
        if "lint" in targets and not lint_cmd:
            lint_cmd = "make lint"
        if "test" in targets and not test_cmd:
            test_cmd = "make test"

    commands = {
        "build": build_cmd,
        "lint": lint_cmd or "echo 'configure lint command'",
        "test": test_cmd,
        "e2e": e2e_cmd,
    }
    return sorted(binaries), commands, sorted(stacks), versions


def _is_trusted_external_gitdir(gdir: pathlib.Path, cdir: pathlib.Path) -> bool:
    """Validates real Git metadata structure (HEAD, config, objects/, refs/) for worktrees and separate git dirs (R2)."""
    cfg = cdir / "config"
    objs = cdir / "objects"
    refs = cdir / "refs"
    return (
        cfg.is_file()
        and not cfg.is_symlink()
        and objs.is_dir()
        and not objs.is_symlink()
        and refs.is_dir()
        and not refs.is_symlink()
    )


def _resolve_git_meta_dirs(repo: pathlib.Path) -> tuple[pathlib.Path | None, pathlib.Path | None]:
    """Resolves (git_dir, common_dir) safely for standard repos, worktrees, and submodules (P1-1, L2)."""
    resolved_repo = repo.resolve()
    dot_git = resolved_repo / ".git"
    if dot_git.is_symlink():
        return None, None
    if dot_git.is_dir():
        return dot_git, dot_git
    if dot_git.is_file():
        line = read_text_safe(dot_git).strip()
        if line.startswith("gitdir:"):
            raw = line.split(":", 1)[1].strip()
            if not raw:
                return None, None
            raw_p = pathlib.Path(raw)
            joined = raw_p if raw_p.is_absolute() else (resolved_repo / raw_p)
            if joined.is_symlink():
                return None, None
            gdir = joined.resolve()
            if not gdir.is_dir() or (gdir / "HEAD").is_symlink() or not (gdir / "HEAD").is_file():
                return None, None
            cdir = gdir
            cfile = gdir / "commondir"
            if cfile.is_file() and not cfile.is_symlink():
                rel_c = read_text_safe(cfile).strip()
                if rel_c:
                    c_p = pathlib.Path(rel_c)
                    c_joined = c_p if c_p.is_absolute() else (gdir / c_p)
                    if not c_joined.is_symlink() and c_joined.resolve().is_dir():
                        cdir = c_joined.resolve()
            inside_repo = False
            try:
                gdir.relative_to(resolved_repo)
                cdir.relative_to(resolved_repo)
                inside_repo = True
            except ValueError:
                inside_repo = False
            if not inside_repo and not _is_trusted_external_gitdir(gdir, cdir):
                return None, None
            return gdir, cdir
    return None, None


def detect_base_branch(repo: pathlib.Path) -> str:
    """Resolves the repository base branch from origin/HEAD before falling back to local HEAD (worktree-aware)."""
    git_dir, common_dir = _resolve_git_meta_dirs(repo)
    if common_dir is not None:
        origin_head = common_dir / "refs" / "remotes" / "origin" / "HEAD"
        if origin_head.is_file() and not origin_head.is_symlink():
            m = re.match(r"ref:\s*refs/remotes/origin/(.+)", read_text_safe(origin_head).strip())
            if m:
                return m.group(1)
    if git_dir is not None:
        head_file = git_dir / "HEAD"
        if head_file.is_file() and not head_file.is_symlink():
            m = re.match(r"ref:\s*refs/heads/(.+)", read_text_safe(head_file).strip())
            if m and m.group(1) in ("main", "master", "develop", "trunk"):
                return m.group(1)
    return "main"


def _pattern_matches_subdir(pattern: str, subdir_norm: str) -> bool:
    """Returns True when a GitHub Actions path glob can match at least one file under subdir_norm (M3)."""
    pat = pattern.strip().lstrip("./").rstrip("/")
    if not pat:
        return False
    if pat in ("**", "*") or pat.startswith("**"):
        return True
    pat_segs = [seg for seg in pat.split("/") if seg]
    sub_segs = [seg for seg in subdir_norm.split("/") if seg]
    for idx, p_seg in enumerate(pat_segs):
        if "**" in p_seg:
            # Wildcard double-star matches zero or more path segments including everything under subdir_norm.
            return True
        if idx >= len(sub_segs):
            # All subdir segments already matched the pattern prefix so remaining segments live inside subdir_norm.
            return True
        if not fnmatch.fnmatchcase(sub_segs[idx], p_seg):
            return False
    # Pattern has <= subdir segments and matched every segment up to its end.
    # A plain directory prefix (no wildcards in last segment) covers subdir_norm, whereas a file glob at parent level does not.
    if len(pat_segs) < len(sub_segs):
        last_seg = pat_segs[-1]
        if any(ch in last_seg for ch in "*?["):
            return False
    return True


def _pattern_covers_entire_subdir(pattern: str, subdir_norm: str) -> bool:
    """Returns True when a GitHub Actions path pattern covers every file under subdir_norm (for negations and paths-ignore, M3)."""
    pat = pattern.strip().lstrip("./").rstrip("/")
    if not pat:
        return False
    if pat in ("**", "**/*"):
        return True
    pat_segs = [seg for seg in pat.split("/") if seg]
    sub_segs = [seg for seg in subdir_norm.split("/") if seg]
    for idx, p_seg in enumerate(pat_segs):
        if p_seg == "**":
            # Trailing ** (or **/*) covers everything beneath the matched prefix.
            rest = pat_segs[idx + 1 :]
            return not rest or rest == ["*"]
        if idx >= len(sub_segs):
            return False
        if not fnmatch.fnmatchcase(sub_segs[idx], p_seg):
            return False
    return True


def _trigger_matches_subdir(trig: Any, subdir_norm: str) -> bool:
    """Evaluates GitHub Actions paths and paths-ignore rules (last-match-wins with ! negations) for one trigger (M3)."""
    if not isinstance(trig, dict):
        return True
    raw_paths = trig.get("paths")
    raw_ignore = trig.get("paths-ignore")
    if raw_paths:
        pats = [raw_paths] if isinstance(raw_paths, str) else [str(x) for x in raw_paths if isinstance(x, str)]
        matched = False
        for raw_pat in pats:
            p = raw_pat.strip()
            if not p:
                continue
            if p.startswith("!"):
                if _pattern_covers_entire_subdir(p[1:], subdir_norm):
                    matched = False
            else:
                if _pattern_matches_subdir(p, subdir_norm):
                    matched = True
        return matched
    if raw_ignore:
        pats = [raw_ignore] if isinstance(raw_ignore, str) else [str(x) for x in raw_ignore if isinstance(x, str)]
        ignored = False
        for raw_pat in pats:
            p = raw_pat.strip()
            if not p:
                continue
            if p.startswith("!"):
                if _pattern_matches_subdir(p[1:], subdir_norm):
                    ignored = False
            else:
                if _pattern_covers_entire_subdir(p, subdir_norm):
                    ignored = True
        return not ignored
    return True


def _workflow_matches_subdir(wf_path: pathlib.Path, subdir_norm: str) -> bool:
    """Returns True if wf_path runs repo-wide or declares a paths/paths-ignore filter matching subdir_norm (P1-10, M3)."""
    raw = read_text_safe(wf_path)
    if not raw.strip():
        return True
    try:
        doc = yaml.safe_load(raw)
    except yaml.YAMLError:
        return True
    if not isinstance(doc, dict):
        return True
    # PyYAML 1.1 parses bare 'on:' keys as boolean True.
    triggers = doc.get("on") if "on" in doc else doc.get(True)
    if not isinstance(triggers, dict):
        return True

    path_triggers = [
        triggers[key]
        for key in ("push", "pull_request", "pull_request_target")
        if key in triggers
    ]
    if not path_triggers:
        return True
    return any(_trigger_matches_subdir(trig, subdir_norm) for trig in path_triggers)


def detect_git_and_ci(repo: pathlib.Path, *, subdir: str = "") -> dict[str, Any]:
    """Inspects Git base branch, CI workflow files (optionally filtered by monorepo subdir), CODEOWNERS, and PR templates."""
    ci_platform = "none"
    workflows: list[str] = []
    subdir_norm = pathlib.PurePosixPath(subdir.strip().strip("/")).as_posix() if subdir and subdir.strip() else ""
    gh_wf_dir = repo / ".github" / "workflows"
    if gh_wf_dir.is_dir():
        all_gh_wfs = sorted(gh_wf_dir.glob("*.y*ml"))
        if all_gh_wfs:
            ci_platform = "github-actions"
        for wf in all_gh_wfs:
            if subdir_norm and not _workflow_matches_subdir(wf, subdir_norm):
                continue
            workflows.append(wf.relative_to(repo).as_posix())
    for ado in ("azure-pipelines.yml", "azure-pipelines.yaml"):
        if (repo / ado).is_file():
            workflows.append(ado)
            ci_platform = "azure-devops" if ci_platform == "none" else ci_platform
    if (repo / ".gitlab-ci.yml").is_file():
        workflows.append(".gitlab-ci.yml")
        ci_platform = "gitlab-ci" if ci_platform == "none" else ci_platform

    pr_tpl = select_safe_pr_template(find_existing_pr_templates(repo))
    has_codeowners = any((repo / p).is_file() for p in ("CODEOWNERS", ".github/CODEOWNERS", "docs/CODEOWNERS"))
    return {
        "base_branch": detect_base_branch(repo),
        "branch_pattern": "feat/<issue>-<slug>",
        "commit_convention": "conventional-commits",
        "ci_platform": ci_platform,
        "workflows": sorted(set(workflows)),
        "pr_template": pr_tpl,
        "has_codeowners": has_codeowners,
    }


def _knowledge_scan_roots(repo: pathlib.Path, subdir: str = "") -> list[pathlib.Path]:
    """Returns resolved repo root plus optional validated monorepo subdir inside repo."""
    repo_res = repo.resolve()
    roots = [repo_res]
    if subdir and subdir.strip():
        sub_path = (repo_res / subdir.strip().strip("/")).resolve()
        try:
            sub_path.relative_to(repo_res)
            if sub_path.is_dir() and sub_path != repo_res:
                roots.append(sub_path)
        except ValueError:
            pass
    return roots


def detect_spec_knowledge_sources(repo: pathlib.Path, *, subdir: str = "") -> list[str]:
    """Finds only dedicated spec files (SPEC.md, specs/, openspec/specs/, .specify/memory/constitution.md).

    Skips symlinked directories and files, and excludes transient openspec/changes/ trees so
    archived or in-flight deltas never break onboard_validator.py.
    """
    repo_res = repo.resolve()
    roots = _knowledge_scan_roots(repo_res, subdir=subdir)
    found: list[str] = []
    for base in roots:
        spec_md = base / "SPEC.md"
        if spec_md.is_file() and not spec_md.is_symlink():
            found.append(spec_md.relative_to(repo_res).as_posix())
        specs_dir = base / "specs"
        if specs_dir.is_dir() and not specs_dir.is_symlink():
            found.extend(
                md.relative_to(repo_res).as_posix()
                for md in sorted(specs_dir.rglob("*.md"))[:25]
                if not md.is_symlink()
            )
        openspec_dir = base / "openspec"
        openspec_specs = openspec_dir / "specs"
        if openspec_dir.is_dir() and not openspec_dir.is_symlink() and openspec_specs.is_dir() and not openspec_specs.is_symlink():
            found.extend(
                md.relative_to(repo_res).as_posix()
                for md in sorted(openspec_specs.rglob("*.md"))[:25]
                if not md.is_symlink()
            )
        specify_dir = base / ".specify"
        specify_mem = specify_dir / "memory"
        specify_const = specify_mem / "constitution.md"
        if (
            specify_dir.is_dir()
            and not specify_dir.is_symlink()
            and specify_mem.is_dir()
            and not specify_mem.is_symlink()
            and specify_const.is_file()
            and not specify_const.is_symlink()
        ):
            found.append(specify_const.relative_to(repo_res).as_posix())
    return sorted(set(found))


def detect_knowledge_sources(repo: pathlib.Path, *, subdir: str = "") -> list[str]:
    """Finds existing specs, ADRs, design docs, and READMEs at repo root and optional monorepo subdir.

    Skips symlinked directories and files, and excludes transient openspec/changes/ trees so
    archived or in-flight deltas never break onboard_validator.py.
    """
    repo_res = repo.resolve()
    roots = _knowledge_scan_roots(repo_res, subdir=subdir)
    found: list[str] = list(detect_spec_knowledge_sources(repo_res, subdir=subdir))
    for base in roots:
        for n in ("README.md", "ARCHITECTURE.md", "DESIGN.md"):
            cand = base / n
            if cand.is_file() and not cand.is_symlink():
                found.append(cand.relative_to(repo_res).as_posix())
        for folder in ("docs", "adr", "adrs", "rfcs", "knowledge-plane"):
            d = base / folder
            if d.is_dir() and not d.is_symlink():
                found.extend(
                    md.relative_to(repo_res).as_posix()
                    for md in sorted(d.rglob("*.md"))[:25]
                    if not md.is_symlink()
                )
    return sorted(set(found))


def detect_sdd_framework(repo: pathlib.Path, *, subdir: str = "") -> str | None:
    """Detects an existing brownfield SDD layout ('openspec' or 'spec-kit') without mutating files."""
    for base in _knowledge_scan_roots(repo, subdir=subdir):
        os_dir = base / "openspec"
        if os_dir.is_dir() and not os_dir.is_symlink():
            if ((os_dir / "specs").is_dir() and not (os_dir / "specs").is_symlink()) or (
                (os_dir / "config.yaml").is_file() and not (os_dir / "config.yaml").is_symlink()
            ):
                return "openspec"
        sp_dir = base / ".specify"
        if sp_dir.is_dir() and not sp_dir.is_symlink():
            sp_mem = sp_dir / "memory"
            sp_const = sp_mem / "constitution.md"
            if sp_mem.is_dir() and not sp_mem.is_symlink() and sp_const.is_file() and not sp_const.is_symlink():
                return "spec-kit"
    return None


def detect_modernization_gaps(
    repo: pathlib.Path,
    git_ci: dict[str, Any],
    untrusted_hooks: list[str] | None = None,
    ai_divergence: list[str] | None = None,
    *,
    is_greenfield: bool = False,
) -> list[dict[str, str]]:
    """Identifies non-blocking modernization gaps (brownfield) or Wave-0 bootstrap tasks (greenfield)."""
    gaps: list[dict[str, str]] = []
    if is_greenfield:
        gaps.append({
            "id": "GAP-W0-SCAFFOLD",
            "title": "Bootstrap target stack manifest, lint/test/build scripts, and smoke test",
            "severity": "high",
            "effort": "S",
            "status": "open",
            "benefit": "Gives agents deterministic lint, test, and build gates from the first Wave-1 PR.",
        })
    elif not (repo / "evals").is_dir():
        gaps.append({
            "id": "GAP-EVALS",
            "title": "Add synthetic evaluation suite under evals/",
            "severity": "high",
            "effort": "M",
            "status": "open",
            "benefit": "Enables deterministic offline and Sandbox regression checks.",
        })
    if not any("verdict" in w for w in git_ci.get("workflows", [])):
        gaps.append({
            "id": "GAP-VERDICT-CI",
            "title": "Add fail-closed verdict verification CI workflow",
            "severity": "medium",
            "effort": "S",
            "status": "open",
            "benefit": "Prevents forged verdicts and unapproved eval modifications.",
        })
    if not is_greenfield and not git_ci.get("has_codeowners"):
        gaps.append({
            "id": "GAP-CODEOWNERS",
            "title": "Add CODEOWNERS for protected paths and evals/",
            "severity": "low",
            "effort": "S",
            "status": "open",
            "benefit": "Enforces explicit human reviewers on sensitive directories.",
        })
    if untrusted_hooks:
        gaps.append({
            "id": "GAP-UNTRUSTED-HOOKS",
            "title": f"Review workspace hooks ({', '.join(untrusted_hooks[:3])})",
            "severity": "medium",
            "effort": "S",
            "status": "open",
            "benefit": "Prevents unexpected shell execution from legacy workspace hooks inside agent containers.",
        })
    if ai_divergence:
        gaps.append({
            "id": "GAP-AI-DIVERGENCE",
            "title": f"Consolidate diverging AI files ({', '.join(ai_divergence)})",
            "severity": "low",
            "effort": "S",
            "status": "open",
            "benefit": "Keeps agent instructions consistent across Antigravity and Claude harnesses.",
        })
    return gaps
