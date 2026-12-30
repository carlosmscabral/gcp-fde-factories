"""Stage 02 container CVE lockdown, login-shell PATH, shallow script paths, and L1 smoke script tests."""
from __future__ import annotations

import importlib.util
import os
import pathlib
import subprocess
import sys

import pytest
import yaml

from tests.helpers.fake_cli import write_executable
from tests.helpers.paths import REPO_ROOT


def _load_mod(name: str, path: pathlib.Path):
    """Loads a standalone script module by file path for direct unit testing."""
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_container_and_harness_cve_lockdown_and_preview4_compat(tmp_path: pathlib.Path) -> None:
    """Confirms base.Dockerfile installs gh/git-lfs with hook lockdown, claude-vertex locks MCP/settings, and compat floors match."""
    base_df = (REPO_ROOT / "core-gcp-fde/images/base.Dockerfile").read_text(encoding="utf-8")
    for token in ("gh", "git-lfs", "git config --system core.hooksPath /dev/null", "HUSKY=0"):
        assert token in base_df
    assert "npm_config_ignore_scripts=true" not in base_df

    guardrails = (REPO_ROOT / "core-gcp-fde/skills/gcp-fde-guardrails/SKILL.md").read_text(encoding="utf-8")
    assert "Read root `AGENTS.md`" in guardrails
    assert "git lfs push" in guardrails

    parse_mod = _load_mod("parse_hub_wave1_c", REPO_ROOT / "deploy/03-hub-bootstrap/parse_hub_project.py")
    base_claude = tmp_path / "base-claude.yaml"
    base_claude.write_text(
        yaml.safe_dump({"harness": "claude", "command": {"base": ["claude", "--no-chrome", "--dangerously-skip-permissions"]}}),
        encoding="utf-8",
    )
    dst = tmp_path / "rendered-claude.yaml"
    parse_mod.render_harness_config(
        REPO_ROOT / "core-gcp-fde/harness-configs/claude-vertex.yaml",
        dst,
        inference_project="demo-inf",
        gemini_location="global",
        claude_region="global",
        image_override="us-central1-docker.pkg.dev/demo/repo/sw-claude@sha256:" + ("a" * 64),
        base_yaml=base_claude,
    )
    rendered = yaml.safe_load(dst.read_text(encoding="utf-8"))
    assert rendered["args"] == ["--setting-sources", "user", "--strict-mcp-config"]
    assert rendered["env"]["ANTHROPIC_VERTEX_PROJECT_ID"] == "demo-inf"

    cfg = yaml.safe_load((REPO_ROOT / "compat.yaml").read_text(encoding="utf-8"))
    assert cfg["scion"]["downgrade_floor"] == "nightly-20261222"
    for pack_rel in ("packs/adk", "packs/gecx", "packs/generic", "packs/_template-pack"):
        assert not (REPO_ROOT / pack_rel / "compat.yaml").exists(), f"Duplicate {pack_rel}/compat.yaml must not exist"

    for pack in ("adk", "gecx", "generic"):
        delta = (REPO_ROOT / f"packs/{pack}/templates/coordinator/delta.md").read_text(encoding="utf-8")
        assert "scion resume" in delta


@pytest.mark.regression("HC14-F2")
def test_hc14_f2_base_dockerfile_persists_venv_path_across_login_shells() -> None:
    """Locks HC14-F2: base.Dockerfile installs python3-yaml, /etc/profile.d/gcp-fde.sh, and runs su -l smoke test."""
    text = (REPO_ROOT / "core-gcp-fde" / "images" / "base.Dockerfile").read_text(encoding="utf-8")
    assert "python3-yaml" in text
    assert "/etc/profile.d/gcp-fde.sh" in text
    assert "/etc/bash.bashrc" in text
    assert "su -l scion -c" in text
    assert '/usr/bin/python3 -c "import yaml"' in text


@pytest.mark.regression("HC15-F1")
def test_hc15_f1_base_dockerfile_persists_venv_for_zsh_and_bash_login_shells() -> None:
    """Locks HC15-F1: base.Dockerfile configures /etc/zsh/zshenv + /etc/zsh/zprofile and tests zsh + bash."""
    text = (REPO_ROOT / "core-gcp-fde" / "images" / "base.Dockerfile").read_text(encoding="utf-8")
    assert "/etc/zsh/zshenv" in text
    assert "/etc/zsh/zprofile" in text
    assert "su -l scion -c" in text
    assert "su -s /bin/bash -l scion -c" in text


@pytest.mark.regression("HC16-F1")
def test_hc16_f1_sandbox_janitors_guard_shallow_container_parents_and_run_at_depth_2(tmp_path: pathlib.Path) -> None:
    """All three pack sandbox_janitor.py scripts must guard parents[3] and execute --help at /opt/<pack>/ depth."""
    janitors = [
        REPO_ROOT / "packs" / "generic" / "scripts" / "sandbox_janitor.py",
        REPO_ROOT / "packs" / "adk" / "scripts" / "sandbox_janitor.py",
        REPO_ROOT / "packs" / "gecx" / "scripts" / "sandbox_janitor.py",
    ]
    for script_path in janitors:
        src = script_path.read_text(encoding="utf-8")
        assert "parents[3]" not in src.replace("_PARENTS[3]", ""), f"{script_path} must guard parents[3]"
        assert "len(_PARENTS) > 3" in src, f"{script_path} must check len(_PARENTS) > 3"

    for pack in ("generic", "adk", "gecx"):
        df = (REPO_ROOT / "packs" / pack / "Dockerfile").read_text(encoding="utf-8")
        assert "sandbox_janitor.py --help" in df, f"packs/{pack}/Dockerfile must smoke-test sandbox_janitor.py"

    import tempfile

    common_src = REPO_ROOT / "core-gcp-fde" / "scripts" / "janitor_common.py"
    with tempfile.TemporaryDirectory(prefix="hc16j_", dir="/tmp") as shallow_tmp:
        shallow_dir = pathlib.Path(shallow_tmp)
        (shallow_dir / "janitor_common.py").write_text(common_src.read_text(encoding="utf-8"), encoding="utf-8")
        for pack in ("generic", "adk", "gecx"):
            src = REPO_ROOT / "packs" / pack / "scripts" / "sandbox_janitor.py"
            dst = shallow_dir / f"{pack}_janitor.py"
            dst.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
            assert len(dst.resolve().parents) <= 3, f"Test fixture not shallow enough: {dst}"
            res = subprocess.run(
                [sys.executable, str(dst), "--help"],
                capture_output=True,
                text=True,
                check=False,
                timeout=15,
                env={**os.environ, "PYTHONPATH": str(shallow_dir)},
            )
            assert res.returncode == 0, f"{pack} janitor failed at shallow depth: {res.stderr}"


def test_ci_l1_smoke_script_live_scion_and_containers_contract(tmp_path: pathlib.Path) -> None:
    """Verifies scripts/ci-l1-smoke.sh usage guards, fail-closed server flag checks, and stubbed docker builds."""
    smoke_sh = REPO_ROOT / "scripts" / "ci-l1-smoke.sh"
    assert smoke_sh.is_file()
    syntax = subprocess.run(["bash", "-n", str(smoke_sh)], capture_output=True, text=True, check=False)
    assert syntax.returncode == 0, syntax.stderr

    # Missing arguments exits 2 cleanly.
    no_args = subprocess.run([str(smoke_sh)], capture_output=True, text=True, check=False)
    assert no_args.returncode == 2

    # Stubbed scion passing cli_contract.json checks yet missing --enable-web on `server start --help` must fail closed.
    from canaries.scion.check_cli_contract import REQUIRED_FLAGS

    bin_dir = tmp_path / "bin"
    cases = ['case "$*" in']
    for cmd_key, req_flags in REQUIRED_FLAGS.items():
        arg_str = "--help" if cmd_key == "root" else f"{cmd_key} --help"
        flag_str = " ".join(req_flags)
        cases.append(f'  "{arg_str}") echo "  {flag_str}" ;;')
    cases.append('  "server start --help") echo "  --hub string --format string --host string" ;;')
    # ADR-025: the live canary seeds embedded harness-configs and compares model_aliases with compat.yaml.
    tier_aliases = yaml.safe_load((REPO_ROOT / "compat.yaml").read_text(encoding="utf-8"))["models"]["tier_aliases"]
    seed_cmds = []
    for harness, table in tier_aliases.items():
        cfg_dir = f'"$HOME/.scion/harness-configs/{harness}"'
        body = yaml.safe_dump({"model_aliases": table}, sort_keys=False).replace("'", "")
        seed_cmds.append(f"mkdir -p {cfg_dir} && printf '%s' '{body}' > {cfg_dir}/config.yaml")
    cases.append('  "init --machine") ' + " && ".join(seed_cmds) + " ;;")
    cases.append(
        '  "--format json schedule list --show recurring"*) '
        'printf \'%s\\n\' \'{"schedules":{"schedules":[{"id":"sch-1","payload":"{\\"agentName\\":\\"sw-coordinator\\",\\"message\\":\\"kaizen-contract-probe\\"}"}]}}\' ;;'
    )
    cases.append(
        '  "--format json list"*) '
        'printf \'%s\\n\' \'[{"id":"ag-1","slug":"sw-coordinator","name":"sw-coordinator"}]\' ;;'
    )
    cases.append(
        '  "--format json project skills list"*) '
        'printf \'%s\\n\' \'{"entries":[{"skillUri":"skill://scion/project/a1b2c3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d/gcp-kaizen-light@1.0.0"}]}\' ;;'
    )
    cases.append(
        '  "--format json service-accounts list"*) '
        'printf \'%s\\n\' \'[{"id":"sa-1","email":"worker@demo-inf.iam.gserviceaccount.com","verified":true}]\' ;;'
    )
    cases.append(
        '  "hub experiments list --format json"*) '
        'printf \'%s\\n\' \'{"revision":1,"experiments":[{"name":"lifecycle.never_suspend","enabled":true}]}\' ;;'
    )
    cases.append(
        '  "conversation list"*) '
        'printf \'%s\\n\' \'{"conversations":[{"id":"c1a2b3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d"}],"total":1,"truncated":false}\' ;;'
    )
    cases.append(
        '  "conversation messages"*) '
        'printf \'%s\\n\' \'{"items":[{"id":"msg-probe-2","sender":"agent:sw-developer","msg":"ok"}],"totalCount":2,"nextCursor":"cur-2","truncated":true}\' ;;'
    )
    cases.append(
        '  "decisions list --decided"*) '
        'printf \'%s\\n\' \'{"items":[{"key":"rollout-order","version":1,"status":"decided","answer":{"label":"Other"}}]}\' ;;'
    )
    cases.append('  *) ;;')
    cases.append("esac")
    bad_scion = bin_dir / "scion-bad"
    write_executable(
        bad_scion,
        "#!/usr/bin/env bash\n" + "\n".join(cases) + "\nexit 0\n",
    )
    res_bad = subprocess.run(
        [str(smoke_sh), "--live-scion", "--scion-bin", str(bad_scion)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_bad.returncode != 0
    assert "--enable-web" in res_bad.stderr

    # Stubbed docker exercises --containers builds and runs across base, generic, adk, gecx, root, and delta-watcher.
    docker_log = tmp_path / "docker.log"
    write_executable(
        bin_dir / "docker",
        f"""#!/usr/bin/env bash
printf '%s\\n' "$*" >> "{docker_log}"
exit 0
""",
    )
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}"}
    res_cnt = subprocess.run([str(smoke_sh), "--containers"], env=env, capture_output=True, text=True, check=False)
    assert res_cnt.returncode == 0, res_cnt.stderr
    logged = docker_log.read_text(encoding="utf-8")
    for expected in (
        "build -t core-gcp-fde-base:ci-smoke",
        "build -t gcp-fde-generic:ci-smoke",
        "build -t gcp-fde-adk:ci-smoke",
        "build -t gcp-fde-gecx:ci-smoke",
        "FINAL_USER=root",
        "build -t delta-watcher:ci-smoke",
        "run --rm --entrypoint /bin/sh gcp-fde-generic:ci-smoke",
        "run --rm --entrypoint /bin/sh gcp-fde-adk:ci-smoke",
        "run --rm --entrypoint /bin/sh gcp-fde-gecx:ci-smoke",
        "run --rm --entrypoint /bin/sh delta-watcher:ci-smoke",
    ):
        assert expected in logged

    # Verify sh -ec tamper probe in ci-l1-smoke.sh fails non-zero on a writable directory (not bypassed by !).
    writable_dir = tmp_path / "writable_opt"
    writable_dir.mkdir()
    probe_res = subprocess.run(
        ["/bin/sh", "-ec", f'for d in "{writable_dir}"; do if touch "$d/.tamper" 2>/dev/null; then exit 1; fi; done'],
        capture_output=True,
        text=True,
        check=False,
    )
    assert probe_res.returncode == 1
    smoke_text = smoke_sh.read_text(encoding="utf-8")
    assert "if touch" in smoke_text and "Writable protected directory" in smoke_text


@pytest.mark.regression("Q04-B-F2")
def test_q04_b_f2_base_dockerfile_preserves_scion_git_and_retires_wk007() -> None:
    """Locks Q04-B-F2 root fix: base.Dockerfile preserves Scion's Chainguard git >= 2.48.0 and retires WK-007.

    Installing Debian git-lfs via apt pulled distro git 2.47.3 and overwrote Scion's vendored
    /usr/bin/git >= 2.55. Installing git-lfs from a SHA-256-verified tarball preserves upstream git.
    """
    base_df = (REPO_ROOT / "core-gcp-fde/images/base.Dockerfile").read_text(encoding="utf-8")
    assert "GIT_LFS_SHA256_AMD64=" in base_df
    assert "GIT_LFS_SHA256_ARM64=" in base_df
    assert "sha256sum -c -" in base_df
    assert "/usr/local/bin/git-lfs" in base_df
    assert "PRE_GIT_VER" in base_df
    assert 'dpkg --compare-versions "${GIT_VER}" ge 2.48.0' in base_df
    assert "command -v gh >/dev/null 2>&1 || EXTRA_PKGS=" in base_df
    assert "command -v git >/dev/null 2>&1 || EXTRA_PKGS=" in base_df
    # Ensure git-lfs is never passed to apt-get (which pulls Debian git 2.47.3 as a dependency).
    apt_block = base_df.split("apt-get install", 1)[1].split("&& ARCH=", 1)[0]
    assert "git-lfs" not in apt_block

    for pack in ("generic", "adk", "gecx", "_template-pack"):
        delta = (REPO_ROOT / f"packs/{pack}/templates/coordinator/delta.md").read_text(encoding="utf-8")
        assert "(cd /tmp && scion start ...)" not in delta, pack
        assert "WK-007" not in delta, pack
    wk = yaml.safe_load((REPO_ROOT / "WORKAROUNDS.yaml").read_text(encoding="utf-8"))
    assert all(item["id"] != "WK-007" for item in wk["workarounds"])


@pytest.mark.regression("PR-B1A-V050")
def test_scion_v050_downgrade_floor_legacy_keys_helium_and_experiments(tmp_path: pathlib.Path) -> None:
    """Locks downgrade_floor doc parity, legacy settings.yaml guard, gemini-helium family/pricing, and v0.5.0 experiments."""
    from scripts.lib.compat_checks import check_cloud_init_no_legacy_settings_keys, check_upstream_pin_consistency
    from scripts.lib.model_family import model_family
    from scripts.lib.pr_cost_estimate import estimate_row_cost_usd, load_pricing_card

    assert check_cloud_init_no_legacy_settings_keys(REPO_ROOT) == []
    assert check_upstream_pin_consistency(REPO_ROOT) == []

    # Confirm static guard catches active_profile, profiles, and runtimes injected into the REAL template (with %{...} directives),
    # while ignoring nested keys indented deeper than the 4-space YAML root.
    real_tpl = (REPO_ROOT / "deploy/02-factory-runtime/lite-vm/cloud-init.tftpl").read_text(encoding="utf-8")
    fake_repo = tmp_path / "repo"
    tpl = fake_repo / "deploy/02-factory-runtime/lite-vm/cloud-init.tftpl"
    tpl.parent.mkdir(parents=True)
    for bad_key in ("active_profile", "profiles", "runtimes"):
        mutated = real_tpl.replace('    schema_version: "1"\n', f'    schema_version: "1"\n    {bad_key}: {{}}\n', 1)
        assert mutated != real_tpl
        tpl.write_text(mutated, encoding="utf-8")
        errs = check_cloud_init_no_legacy_settings_keys(fake_repo)
        assert any(bad_key in e for e in errs), bad_key
    nested_ok = real_tpl.replace('    schema_version: "1"\n', '    schema_version: "1"\n    server:\n      profiles: {}\n', 1)
    tpl.write_text(nested_ok, encoding="utf-8")
    assert check_cloud_init_no_legacy_settings_keys(fake_repo) == []

    # Confirm downgrade_floor mismatch (including prefix-extended nightly-209901010) and walkthrough SHA drift are flagged.
    (fake_repo / "compat.yaml").write_text(
        "scion:\n  downgrade_floor: nightly-20990101\n  binary_sha256: " + ("a" * 64) + "\n",
        encoding="utf-8",
    )
    doc = fake_repo / "docs/UPGRADE_AND_MAINTENANCE.md"
    doc.parent.mkdir(parents=True)
    tpl.write_text(real_tpl, encoding="utf-8")
    assert any("missing" in e for e in check_upstream_pin_consistency(fake_repo))
    doc.write_text("downgrade_floor: nightly-209901010\n", encoding="utf-8")
    assert any("downgrade_floor: nightly-20990101" in e for e in check_upstream_pin_consistency(fake_repo))
    doc.write_text("downgrade_floor: nightly-20990101\n", encoding="utf-8")
    wt_doc = fake_repo / "docs/HANDS_ON_WALKTHROUGH.md"
    wt_doc.write_text('SCION_SHA="deadbeef"\n', encoding="utf-8")
    assert any("HANDS_ON_WALKTHROUGH.md" in e for e in check_upstream_pin_consistency(fake_repo))

    # Confirm check_live_preflight_settings fails when preflight exits 0 with config_not_loaded or invalid JSON.
    import importlib.util
    import stat

    canary_spec = importlib.util.spec_from_file_location("check_cli_contract_b1a", REPO_ROOT / "canaries/scion/check_cli_contract.py")
    assert canary_spec and canary_spec.loader
    canary_mod = importlib.util.module_from_spec(canary_spec)
    canary_spec.loader.exec_module(canary_mod)
    stub = tmp_path / "fake-scion"
    stub.write_text(
        '#!/usr/bin/env bash\n'
        'printf \'{"version":1,"checks":["settings.transport_proxy"],"findings":[{"code":"settings.transport_proxy.config_not_loaded","severity":"warn","message":"bad"}],"blocking":0,"warnings":1}\\n\'\n',
        encoding="utf-8",
    )
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    pf_errs = canary_mod.check_live_preflight_settings(str(stub), fake_repo)
    assert any("config_not_loaded" in e for e in pf_errs), pf_errs

    # Confirm gemini-helium stays a distinct family from gemini-4-neon and resolves public Vertex AI list pricing.
    assert model_family("gemini-helium-medium") == "gemini-helium"
    assert model_family("gemini-helium") != model_family("gemini-4-neon")
    card = load_pricing_card(REPO_ROOT / "core-gcp-fde/data/model-pricing.yaml")
    cost, priced, partial, _ = estimate_row_cost_usd(
        "gemini-helium-medium",
        {"input": 1_000_000, "output": 1_000_000, "cache_read": 1_000_000},
        card,
    )
    assert priced is True and partial is False and cost == pytest.approx(9.075, abs=1e-6)

    # Confirm graduated experiments are removed while alpha default-true enables stay present.
    reconcile = (REPO_ROOT / "deploy/03-hub-bootstrap/lib/hub_reconcile.sh").read_text(encoding="utf-8")
    assert "hub.artifacts" not in reconcile or "graduated" in reconcile
    assert "enable web.decisions" in reconcile
    assert "enable hub.artifact_archive" in reconcile
    assert "enable lifecycle.never_suspend" in reconcile
    assert "enable lifecycle.idle_suspend" in reconcile
    assert "enable hub.artifacts" not in reconcile
    assert "enable web.artifact_review_editor" not in reconcile
