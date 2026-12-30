"""Unified `fde-factory` CLI entrypoint (F1, Issue #6, Wave 2C M-04).

Groups Customer Day-0/Day-2 commands (`onboard`, `prereqs`, `doctor`, `kaizen`,
`verify-verdict`) separately from Maintainer commands (`check`, `release-kit`,
`test`, `bump`) without duplicating underlying module logic.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import subprocess
import sys
from typing import Any

import yaml

from scripts.lib.doctor import run_doctor
from scripts.lib.io_utils import load_json, load_yaml
from scripts.lib.onboard_tier_a import read_git_origin_url
from scripts.lib.prereqs_generator import generate_prereqs_plan, parse_github_slug
from scripts.lib.prereqs_renderer import render_access_request_markdown, write_prereqs_bundle

_HELP_EPILOG = """Command Groups:
  Customer & Operator:
    onboard         Scan, summarize, validate, and emit .factory/ overlays
    prereqs         Generate GCP access requests and Stage 01/02 suggested tfvars
    doctor          Run pre-hub, post-hub, and shared-hub delta diagnostics
    kaizen          Collect zero-token Kaizen telemetry snapshots
    verify-verdict  Verify live-gcp-verified Verdict artifacts

  Catalog Maintainer:
    check           Validate a Factory Pack contract, budgets, locks, and clean-room rules
    release-kit     Build a self-contained offline Release Kit
    test            Run the catalog pytest suite
    bump            Check or apply pinned upstream dependency bumps
"""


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
    proc = subprocess.run([sys.executable, str(repo_root / script_rel), *extra_args], check=False)
    return int(proc.returncode)


def _render_doctor_text(report: dict[str, Any]) -> None:
    """Prints a concise human-readable diagnostic summary for `fde-factory doctor`."""
    print(f"fde-factory doctor ({report.get('mode', 'local')}): {str(report['status']).upper()}")
    for chk in report["checks"]:
        tag = str(chk["status"]).upper().ljust(4)
        print(f"  [{tag}] {chk['name']}: {chk['detail']}")
    for adj in report.get("tfvars_adjustments") or []:
        print(f"Suggested tfvars adjustment: {adj}")
    delta = report.get("shared_hub_delta")
    if isinstance(delta, dict) and delta.get("incremental_tfvars"):
        print("Shared-Hub incremental tfvars:")
        for line in str(delta["incremental_tfvars"]).splitlines():
            print(f"  {line}")


def _handle_prereqs(repo_root: pathlib.Path, args: argparse.Namespace) -> int:
    """Generates dynamic GCP prerequisites, suggested tfvars, and optional out-dir bundle."""
    try:
        profile = load_yaml(args.profile)
        live_probe: dict[str, Any] | None = None
        if args.live_probe_json is not None:
            if not args.live_probe_json.is_file():
                raise ValueError(f"Live probe JSON not found: {args.live_probe_json}")
            live_probe = load_json(args.live_probe_json)
        landing_zone: dict[str, Any] | None = None
        if args.landing_zone is not None:
            if not args.landing_zone.is_file():
                raise ValueError(f"Landing Zone JSON not found: {args.landing_zone}")
            landing_zone = load_json(args.landing_zone)
        github_repo = args.github_repo
        if not github_repo and args.repo and args.repo.is_dir():
            github_repo = parse_github_slug(read_git_origin_url(args.repo.resolve()))
        plan = generate_prereqs_plan(
            repo_root,
            profile,
            topology=args.topology,
            runtime=args.runtime,
            hub_project_id=args.hub_project,
            inference_project_id=args.inference_project,
            sandbox_project_id=args.sandbox_project,
            region=args.region,
            zone=args.zone,
            name_prefix=args.name_prefix,
            create_custom_vpc=not args.existing_subnet,
            existing_inference_predict_role_id=args.existing_inference_predict_role,
            enable_delta_watcher=args.enable_delta_watcher,
            enable_scheduled_janitor=args.enable_scheduled_janitor,
            enable_github_wif=args.enable_github_wif,
            enable_iap_proxy=args.enable_iap_proxy,
            github_repo=github_repo,
            target_repo=args.repo.resolve() if (args.repo and args.repo.is_dir()) else None,
            live_probe=live_probe,
            landing_zone=landing_zone,
        )
    except (OSError, ValueError, json.JSONDecodeError, yaml.YAMLError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    if args.out_dir is not None:
        plan["written_files"] = write_prereqs_bundle(plan, args.out_dir)
    if args.as_json:
        print(json.dumps(plan, indent=2))
    else:
        print(render_access_request_markdown(plan), end="")
        if args.out_dir is not None:
            print(f"\nWrote bundle to: {', '.join(plan['written_files'])}")
    return 0


def _build_parser() -> argparse.ArgumentParser:
    """Builds the unified `fde-factory` CLI argument parser grouped by Customer vs Maintainer."""
    parser = argparse.ArgumentParser(
        prog="fde-factory",
        description="Unified CLI for gcp-fde-factories onboarding, GCP prerequisites, diagnostics, and catalog validation.",
        epilog=_HELP_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check", help="[Maintainer] Validate a Factory Pack contract, budgets, locks, and clean-room rules.").add_argument("pack")
    p_kit = sub.add_parser("release-kit", help="[Maintainer] Validate and build a self-contained offline Release Kit.")
    p_kit.add_argument("pack")
    p_kit.add_argument("--out", required=True)
    sub.add_parser("test", help="[Maintainer] Run the catalog pytest suite including ADK scaffold tests.").add_argument("pytest_args", nargs=argparse.REMAINDER)

    p_doc = sub.add_parser("doctor", help="[Customer] Run pre-hub, post-hub, or shared-hub delta checks and compose native `scion doctor`.")
    p_doc.add_argument("--mode", choices=("auto", "pre-hub", "post-hub", "delta"), default="auto")
    p_doc.add_argument("--repo", type=pathlib.Path, default=None)
    p_doc.add_argument("--config", default="")
    p_doc.add_argument("--enable-github-wif", action=argparse.BooleanOptionalAction, default=None)
    p_doc.add_argument("--fail-on-delta", action="store_true")
    p_doc.add_argument("--hub", default="")
    p_doc.add_argument(
        "--auth-mode",
        choices=("token", "iap-sa"),
        default="token",
        help="Hub auth mode. For iap-sa on fresh Scion v0.5.0 Hubs, run scion admin promote once on the Hub VM after the first /api/v1/auth/me call.",
    )
    p_doc.add_argument("--hub-admin-sa", default="")
    p_doc.add_argument("--hub-project", default="")
    p_doc.add_argument("--inference-project", default="")
    p_doc.add_argument("--sandbox-project", default="")
    p_doc.add_argument("--profile", type=pathlib.Path, default=None)
    p_doc.add_argument("--landing-zone", type=pathlib.Path, default=None)
    p_doc.add_argument("--stage02-outputs", type=pathlib.Path, default=None, help="Stage 02 terraform output -json (derives IAP proxy enablement, Hub URL, and hub_admin SA).")
    p_doc.add_argument("--existing-hub", action="store_true")
    p_doc.add_argument("--existing-subnet", "--shared-vpc", dest="existing_subnet", action="store_true", help="Reuse an existing Hub project or Shared VPC subnet (skips VPC/firewall creation checks in pre-hub).")
    p_doc.add_argument("--existing-inference-predict-role", default="", help="Reuse an existing custom role ID on inference_project_id (skips iam.roles.create check on dedicated Inference project in pre-hub).")
    p_doc.add_argument("--enable-delta-watcher", action=argparse.BooleanOptionalAction, default=None, help="Include Delta Watcher Secret Manager bootstrap permissions in pre-hub checks.")
    p_doc.add_argument("--enable-scheduled-janitor", action=argparse.BooleanOptionalAction, default=None, help="Override Scheduled Sandbox Janitor expectation in pre-hub and delta checks.")
    p_doc.add_argument("--runtime", choices=("lite-vm", "ha-gke"), default=None, help="Target Hub runtime profile for pre-hub/post-hub checks (default: lite-vm).")
    p_doc.add_argument("--github-repo", default="")
    p_doc.add_argument("--gcloud-config", default="")
    p_doc.add_argument("--json", action="store_true", dest="as_json")

    p_pre = sub.add_parser("prereqs", help="[Customer] Generate tailored GCP access requests and Stage 01/02 suggested tfvars.")
    p_pre.add_argument("--profile", type=pathlib.Path, required=True)
    p_pre.add_argument("--repo", type=pathlib.Path, default=None)
    p_pre.add_argument("--topology", choices=("auto", "3-project", "2-project", "1-project", "no-sandbox"), default="auto")
    p_pre.add_argument("--runtime", choices=("lite-vm", "ha-gke"), default=None, help="Target Hub runtime profile (default: lite-vm).")
    p_pre.add_argument("--hub-project", default="")
    p_pre.add_argument("--inference-project", default="")
    p_pre.add_argument("--sandbox-project", default="")
    p_pre.add_argument("--region", default="")
    p_pre.add_argument("--zone", default="")
    p_pre.add_argument("--name-prefix", default="")
    p_pre.add_argument("--github-repo", default="")
    p_pre.add_argument("--landing-zone", type=pathlib.Path, default=None)
    p_pre.add_argument("--existing-subnet", "--shared-vpc", dest="existing_subnet", action="store_true", help="Reuse an existing Hub project or Shared VPC subnet (sets create_custom_vpc = false).")
    p_pre.add_argument("--existing-inference-predict-role", default="", help="Reuse an existing custom role ID on a shared/persistent inference_project_id (sets existing_inference_predict_role_id and omits vertexInferencePredict creation).")
    p_pre.add_argument("--enable-delta-watcher", action=argparse.BooleanOptionalAction, default=None)
    p_pre.add_argument("--enable-scheduled-janitor", action=argparse.BooleanOptionalAction, default=None)
    p_pre.add_argument("--enable-github-wif", action=argparse.BooleanOptionalAction, default=None)
    p_pre.add_argument("--enable-iap-proxy", action=argparse.BooleanOptionalAction, default=None)
    p_pre.add_argument("--live-probe-json", type=pathlib.Path, default=None)
    p_pre.add_argument("--out-dir", type=pathlib.Path, default=None)
    p_pre.add_argument("--json", action="store_true", dest="as_json")

    for cmd_name, help_txt in (
        ("onboard", "[Customer] Delegate to factory_onboard.py."),
        ("kaizen", "[Customer] Delegate to kaizen_collect.py."),
        ("verify-verdict", "[Customer] Delegate to verify-verdict.py."),
        ("bump", "[Maintainer] Check or apply pinned upstream dependency bumps (--check / --apply)."),
    ):
        sub.add_parser(cmd_name, help=help_txt).add_argument("args", nargs=argparse.REMAINDER)
    return parser


def main(argv: list[str] | None = None) -> int:
    """Parses `fde-factory` subcommands and dispatches to the owning catalog module."""
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    try:
        repo_root = _resolve_repo_root()
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    # Forward delegated subcommands directly so flags like --check or --help reach the target tool.
    delegated_scripts = {
        "onboard": "core-gcp-fde/scripts/factory_onboard.py",
        "kaizen": "core-gcp-fde/scripts/kaizen_collect.py",
        "verify-verdict": "scripts/verify-verdict.py",
    }
    if raw_argv and raw_argv[0] == "bump":
        from scripts.lib.upstream_bump import cli_main as bump_main

        return bump_main([a for a in raw_argv[1:] if a != "--"], default_repo_root=repo_root)
    if raw_argv and raw_argv[0] in delegated_scripts:
        return _run_python_script(repo_root, delegated_scripts[raw_argv[0]], [a for a in raw_argv[1:] if a != "--"])

    args = _build_parser().parse_args(raw_argv)

    if args.cmd == "check":
        return _run_python_script(repo_root, "scripts/build.py", ["check", "--pack", args.pack])
    if args.cmd == "release-kit":
        return _run_python_script(repo_root, "scripts/build.py", ["release-kit", "--pack", args.pack, "--out", args.out])
    if args.cmd == "test":
        extra = [a for a in args.pytest_args if a != "--"]
        has_xdist_flag = any(a == "-n" or a.startswith("-n") or a.startswith("--numprocesses") for a in extra)
        xdist_args: list[str] = []
        if not has_xdist_flag:
            import importlib.util
            import os

            workers = os.environ.get("PYTEST_XDIST_WORKERS", "auto").strip()
            if workers and workers != "0" and importlib.util.find_spec("xdist") is not None:
                xdist_args = ["-n", workers]
        rc1 = subprocess.run([sys.executable, "-m", "pytest", "-q", *xdist_args, str(repo_root / "tests"), *extra], check=False).returncode
        return int(rc1) if rc1 != 0 else int(subprocess.run([sys.executable, "-m", "pytest", "-q", str(repo_root / "packs/adk/repo-scaffold/tests")], check=False).returncode)
    if args.cmd == "doctor":
        report = run_doctor(
            repo_root, mode=args.mode, target_repo=args.repo, config_name=args.config, hub_url=args.hub,
            auth_mode=args.auth_mode, hub_admin_sa=args.hub_admin_sa,
            hub_project=args.hub_project, inference_project=args.inference_project,
            sandbox_project=args.sandbox_project, profile_path=args.profile, landing_zone_path=args.landing_zone,
            stage02_outputs_path=args.stage02_outputs,
            existing_hub=args.existing_hub, runtime=args.runtime, create_custom_vpc=not args.existing_subnet,
            existing_inference_predict_role_id=args.existing_inference_predict_role,
            enable_delta_watcher=args.enable_delta_watcher,
            enable_scheduled_janitor=args.enable_scheduled_janitor,
            enable_github_wif=args.enable_github_wif,
            github_repo=args.github_repo, gcloud_config=args.gcloud_config,
        )
        print(json.dumps(report, indent=2)) if args.as_json else _render_doctor_text(report)
        if not report["ok"]:
            return 1
        if args.fail_on_delta and (report.get("shared_hub_delta") or {}).get("has_delta"):
            return 3
        return 0
    if args.cmd == "prereqs":
        return _handle_prereqs(repo_root, args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
