"""Unified `fde-factory` CLI entrypoint (F1).

Provides a single discoverable command surface wrapping check, release-kit, test, onboard,
kaizen, verify-verdict, and doctor without duplicating underlying module logic.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import subprocess
import sys

from scripts.lib.doctor import run_doctor

def _resolve_repo_root() -> pathlib.Path:
    """Resolves the catalog repository root and fails fast on non-editable installs outside the repo (ADV-M9)."""
    for cand in (pathlib.Path(__file__).resolve().parent.parent.parent, pathlib.Path.cwd()):
        if (cand / "compat.yaml").is_file() and (cand / "scripts" / "build.py").is_file():
            return cand
    raise RuntimeError(
        "fde-factory must be installed in editable mode (`uv pip install -e .`) or run from the gcp-fde-factories repository root."
    )


REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent.parent


def _run_python_script(repo_root: pathlib.Path, script_rel: str, extra_args: list[str]) -> int:
    """Delegates a subcommand to an existing repository Python script using the active interpreter."""
    script_path = repo_root / script_rel
    proc = subprocess.run([sys.executable, str(script_path), *extra_args], check=False)
    return int(proc.returncode)


def _render_doctor_text(report: dict[str, object]) -> None:
    """Prints a concise human-readable diagnostic summary for `fde-factory doctor`."""
    print(f"fde-factory doctor: {str(report['status']).upper()}")
    for chk in report["checks"]:  # type: ignore[index]
        tag = str(chk["status"]).upper().ljust(4)
        print(f"  [{tag}] {chk['name']}: {chk['detail']}")


def main(argv: list[str] | None = None) -> int:
    """Parses `fde-factory` subcommands and dispatches to the owning catalog module."""
    parser = argparse.ArgumentParser(
        prog="fde-factory",
        description="Unified CLI for gcp-fde-factories validation, Release Kits, onboarding, Kaizen, and doctor diagnostics.",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_check = sub.add_parser("check", help="Validate a Factory Pack contract, budgets, locks, and clean-room rules.")
    p_check.add_argument("pack", help="Pack directory path (e.g. packs/generic, packs/adk, packs/gecx).")

    p_kit = sub.add_parser("release-kit", help="Validate and build a self-contained offline Release Kit.")
    p_kit.add_argument("pack", help="Pack directory path.")
    p_kit.add_argument("--out", required=True, help="Output directory for the offline Release Kit.")

    p_test = sub.add_parser("test", help="Run the catalog pytest suite including ADK scaffold tests.")
    p_test.add_argument("pytest_args", nargs=argparse.REMAINDER, help="Optional extra pytest flags.")

    p_doc = sub.add_parser("doctor", help="Run factory preflight checks and compose native `scion doctor`.")
    p_doc.add_argument("--repo", type=pathlib.Path, default=None, help="Optional customer repository to validate.")
    p_doc.add_argument("--hub", default="", help="Optional Scion Hub URL passed to native `scion doctor`.")
    p_doc.add_argument("--gcp-project", default="", help="Optional GCP project ID for Org Policy preflight checks.")
    p_doc.add_argument("--gcloud-config", default="", help="Optional gcloud configuration profile name.")
    p_doc.add_argument("--scion-bin", default="", help="Optional explicit path to the scion binary.")
    p_doc.add_argument("--sanitize", action="store_true", help="Also run the full repository clean-room sanitizer.")
    p_doc.add_argument("--json", action="store_true", dest="as_json", help="Emit structured JSON report.")

    for passthrough_cmd, help_txt in (
        ("onboard", "Delegate to core-gcp-fde/scripts/factory_onboard.py."),
        ("kaizen", "Delegate to core-gcp-fde/scripts/kaizen_collect.py."),
        ("verify-verdict", "Delegate to scripts/verify-verdict.py."),
    ):
        p_pt = sub.add_parser(passthrough_cmd, help=help_txt)
        p_pt.add_argument("args", nargs=argparse.REMAINDER)

    args = parser.parse_args(argv)
    try:
        repo_root = _resolve_repo_root()
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    if args.cmd == "check":
        return _run_python_script(repo_root, "scripts/build.py", ["check", "--pack", args.pack])
    if args.cmd == "release-kit":
        return _run_python_script(repo_root, "scripts/build.py", ["release-kit", "--pack", args.pack, "--out", args.out])
    if args.cmd == "test":
        extra = [a for a in args.pytest_args if a != "--"]
        rc1 = subprocess.run([sys.executable, "-m", "pytest", "-q", str(repo_root / "tests"), *extra], check=False).returncode
        if rc1 != 0:
            return int(rc1)
        return int(
            subprocess.run(
                [sys.executable, "-m", "pytest", "-q", str(repo_root / "packs/adk/repo-scaffold/tests")],
                check=False,
            ).returncode
        )
    if args.cmd == "doctor":
        report = run_doctor(
            repo_root,
            target_repo=args.repo,
            hub_url=args.hub,
            gcp_project=args.gcp_project,
            gcloud_config=args.gcloud_config,
            scion_bin=args.scion_bin,
            run_sanitize=args.sanitize,
        )
        if args.as_json:
            print(json.dumps(report, indent=2))
        else:
            _render_doctor_text(report)
        return 0 if report["ok"] else 1
    if args.cmd == "onboard":
        return _run_python_script(repo_root, "core-gcp-fde/scripts/factory_onboard.py", [a for a in args.args if a != "--"])
    if args.cmd == "kaizen":
        return _run_python_script(repo_root, "core-gcp-fde/scripts/kaizen_collect.py", [a for a in args.args if a != "--"])
    if args.cmd == "verify-verdict":
        return _run_python_script(repo_root, "scripts/verify-verdict.py", [a for a in args.args if a != "--"])
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
