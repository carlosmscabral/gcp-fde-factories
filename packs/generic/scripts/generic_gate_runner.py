"""Subprocess execution, environment scrubbing, and base-ref profile loading for packs/generic gate.

Extracted from generic_sandbox_gate.py to keep both modules cleanly under 200 lines (ADV-M10).
Enforces lexical PurePosixPath containment in --base-ref mode (ADV-L6), bounded post-SIGKILL
pipe drains (ADV-L5), and explicit deploy_target allowlisting (ADV-M2).
"""
from __future__ import annotations

import os
import pathlib
import signal
import subprocess
import tempfile
from typing import Any

import yaml

PLACEHOLDER_MARKER = "configure lint command"
DEFAULT_STEP_TIMEOUT_SECONDS = 600
MAX_CAPTURE_BYTES = 131072
ALLOWED_DEPLOY_TARGETS = frozenset({"none", "cloud-run", "custom", "gke"})
FORBIDDEN_L1_ENV_PREFIXES = (
    "GOOGLE_",
    "CLOUDSDK_",
    "GCP_",
    "GCLOUD_",
    "AWS_",
    "ANTHROPIC_",
    "OPENAI_",
    "SCION_",
)
FORBIDDEN_L1_ENV_EXACT = frozenset({"GITHUB_TOKEN", "GH_TOKEN"})
L1_ENV_ALLOWLIST = frozenset({
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "SHELL",
    "LANG",
    "LC_ALL",
    "TERM",
    "TMPDIR",
    "VIRTUAL_ENV",
    "PYTHONDONTWRITEBYTECODE",
    "PYTHONUNBUFFERED",
    "GOPATH",
    "GOCACHE",
    "GOPROXY",
    "GOPRIVATE",
    "CARGO_HOME",
    "RUSTUP_HOME",
    "JAVA_HOME",
    "NODE_OPTIONS",
    "HUSKY",
    "PLAYWRIGHT_BROWSERS_PATH",
    "SSL_CERT_FILE",
    "REQUESTS_CA_BUNDLE",
    "NODE_EXTRA_CA_CERTS",
})


def is_forbidden_l1_env(key: str) -> bool:
    """Returns True when an environment variable could leak cloud, LLM, or Git credentials."""
    upper = key.upper()
    return upper in FORBIDDEN_L1_ENV_EXACT or upper.startswith(FORBIDDEN_L1_ENV_PREFIXES)


def build_l1_offline_env(
    base_env: dict[str, str],
    empty_gcloud_dir: pathlib.Path,
    extra_passthrough: list[str] | None = None,
) -> dict[str, str]:
    """Builds a scrubbed Level 1 environment allowlist blocking cloud/LLM/Git secrets."""
    allowed = set(L1_ENV_ALLOWLIST)
    for name in extra_passthrough or []:
        clean = str(name).strip()
        if clean and not is_forbidden_l1_env(clean):
            allowed.add(clean)
    env = {k: v for k, v in base_env.items() if k in allowed and not is_forbidden_l1_env(k)}
    venv_bin = "/opt/gcp-fde/.venv/bin"
    if pathlib.Path(venv_bin).is_dir():
        cur_path = env.get("PATH", "")
        parts = [p for p in cur_path.split(":") if p]
        if venv_bin not in parts:
            env["PATH"] = f"{venv_bin}:{cur_path}" if cur_path else venv_bin
    env["CLOUDSDK_CONFIG"] = str(empty_gcloud_dir)
    env["GCE_METADATA_HOST"] = "127.0.0.1:1"
    env["GOOGLE_APPLICATION_CREDENTIALS"] = ""
    return env


def build_l2_sandbox_env(base_env: dict[str, str]) -> dict[str, str]:
    """Scrubs unrelated Scion Hub and GitHub tokens before executing Level 2 Sandbox commands."""
    blocked_exact = {"GITHUB_TOKEN", "GH_TOKEN", "SCION_AUTH_TOKEN", "SCION_HUB_TOKEN", "SCION_SERVER_SESSION_SECRET"}
    return {k: v for k, v in base_env.items() if k not in blocked_exact and not k.startswith("SCION_")}


def git_head_sha(repo: pathlib.Path) -> str:
    """Resolves HEAD commit SHA when repo is a Git repository, or returns 'uncommitted'."""
    proc = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=str(repo), capture_output=True, text=True, check=False, timeout=30
    )
    return proc.stdout.strip() if proc.returncode == 0 and proc.stdout.strip() else "uncommitted"


def validate_deploy_target(raw_target: Any) -> str:
    """Validates deploy_target strictly against the supported allowlist (ADV-M2)."""
    target = str(raw_target if raw_target is not None else "none").strip()
    if target not in ALLOWED_DEPLOY_TARGETS:
        raise ValueError(
            f"Unsupported deploy_target '{target}'. Allowed values: {sorted(ALLOWED_DEPLOY_TARGETS)}."
        )
    return target


def _validate_base_ref_relpath(config_rel: str) -> str:
    """Validates a relative config path lexically without dereferencing PR working-tree symlinks (ADV-L6)."""
    if "\\" in config_rel or config_rel.startswith("/"):
        raise ValueError(f"--config must be a relative repository path in --base-ref mode: '{config_rel}'")
    pure = pathlib.PurePosixPath(config_rel)
    if pure.is_absolute() or ".." in pure.parts or not pure.parts:
        raise ValueError(f"--config escapes repository root in --base-ref mode: '{config_rel}'")
    return pure.as_posix()


def load_profile(repo: pathlib.Path, base_ref: str, config_rel: str = "") -> dict[str, Any]:
    """Loads .factory/[<prefix>/]factory.yaml (or legacy factory-profile.yaml) strictly inside repo."""
    repo_root = repo.resolve()
    if base_ref:
        norm_rel = _validate_base_ref_relpath(config_rel) if config_rel else ""
        candidates = [norm_rel] if norm_rel else [".factory/factory.yaml", ".factory/factory-profile.yaml"]
        last_err = ""
        for rel in candidates:
            proc = subprocess.run(
                ["git", "show", f"{base_ref}:{rel}"],
                cwd=str(repo_root),
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
            )
            if proc.returncode == 0:
                raw = yaml.safe_load(proc.stdout)
                if not isinstance(raw, dict):
                    raise ValueError(f"Invalid YAML mapping in {base_ref}:{rel}")
                return raw
            last_err = proc.stderr.strip()
        raise ValueError(f"Could not read factory config ({', '.join(candidates)}) from git ref '{base_ref}': {last_err}")

    if config_rel:
        cfg_p = pathlib.Path(config_rel)
        resolved_cfg = cfg_p.resolve() if cfg_p.is_absolute() else (repo_root / cfg_p).resolve()
        try:
            config_rel = resolved_cfg.relative_to(repo_root).as_posix()
        except ValueError as exc:
            raise ValueError(f"--config escapes repository root: '{config_rel}'") from exc
    candidates = [config_rel] if config_rel else [".factory/factory.yaml", ".factory/factory-profile.yaml"]
    for rel in candidates:
        profile_path = (repo_root / rel).resolve()
        try:
            profile_path.relative_to(repo_root)
        except ValueError as exc:
            raise ValueError(f"Config path escapes repository root: '{rel}'") from exc
        if profile_path.is_file():
            raw = yaml.safe_load(profile_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError(f"Invalid YAML mapping in {profile_path}")
            return raw
    raise ValueError(f"Missing factory config in {repo_root} (checked {', '.join(candidates)})")


def _read_tail(path: pathlib.Path, limit: int = 1200) -> str:
    """Reads up to the last MAX_CAPTURE_BYTES of a step log file and returns the trailing snippet."""
    try:
        size = path.stat().st_size
        with path.open("rb") as fh:
            if size > MAX_CAPTURE_BYTES:
                fh.seek(size - MAX_CAPTURE_BYTES)
            return fh.read().decode("utf-8", errors="replace")[-limit:]
    except OSError:
        return ""


def run_step(
    name: str,
    command: str,
    cwd: pathlib.Path,
    env: dict[str, str],
    timeout_seconds: int = DEFAULT_STEP_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Executes one PO-confirmed command in its own process group with bounded file capture and killpg timeout (ADV-L5)."""
    with tempfile.TemporaryDirectory(prefix="generic-step-") as tmp_dir:
        out_path = pathlib.Path(tmp_dir) / "stdout.log"
        err_path = pathlib.Path(tmp_dir) / "stderr.log"
        with out_path.open("wb") as out_fh, err_path.open("wb") as err_fh:
            proc = subprocess.Popen(
                command,
                shell=True,
                cwd=str(cwd),
                env=env,
                stdout=out_fh,
                stderr=err_fh,
                start_new_session=True,
            )
            try:
                proc.wait(timeout=max(1, int(timeout_seconds)))
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                return {
                    "step": name,
                    "command": command,
                    "returncode": 124,
                    "ok": False,
                    "timed_out": True,
                    "timeout_seconds": int(timeout_seconds),
                    "stdout_tail": _read_tail(out_path),
                    "stderr_tail": (_read_tail(err_path) + f"\nStep '{name}' exceeded timeout ({timeout_seconds}s).")[-1200:],
                }
        return {
            "step": name,
            "command": command,
            "returncode": proc.returncode,
            "ok": proc.returncode == 0,
            "timed_out": False,
            "stdout_tail": _read_tail(out_path),
            "stderr_tail": _read_tail(err_path),
        }
