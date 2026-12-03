#!/usr/bin/env python3
"""Canary CLI contract verifier for GoogleCloudPlatform/scion releases.

Validates that both the versioned Scion snapshot and optional live `scion` binary preserve every
required subcommand and flag used by Stage 03 bootstrap, Kaizen collection, and FDE doctor checks.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import subprocess
import sys

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
FLAG_RE = re.compile(r"(?:^|\s)(--[a-z][a-z0-9-]*|-[a-zA-Z])\b")

REQUIRED_FLAGS: dict[str, tuple[str, ...]] = {
    "root": ("--format", "--hub", "--project", "--non-interactive", "--yes"),
    "start": ("-t", "--never-suspend", "--service-account", "--harness-config", "--image", "--model", "--role", "--label"),
    "list": ("--all", "--running", "--template", "--phase", "--deleted", "--label", "--count", "--sort", "--reverse"),
    "artifact list": ("--all", "--format"),
    "decisions list": ("--all", "--json"),
    "schedule list": ("--show",),
    "schedule create-recurring": ("--name", "--cron", "--time-zone", "--type", "--agent", "--wake", "--message"),
    "harness-config sync": ("--scope", "--global"),
    "hub env set": ("--project", "--always"),
    "hub experiments enable": ("--revision",),
    "message": ("--wake", "--artifact", "--decisions"),
    "usage": ("--since", "--by", "--limit", "--json", "--project"),
    "doctor": ("--verbose",),
}

FORBIDDEN_FLAGS: dict[str, tuple[str, ...]] = {
    "list": ("--json",),
    "artifact list": ("--json",),
    "schedule create-recurring": ("--template",),
}


def check_contract_snapshot(
    snapshot_path: pathlib.Path,
    contract_path: pathlib.Path,
    compat_path: pathlib.Path | None = None,
) -> list[str]:
    """Verifies required and forbidden flags against the committed Scion snapshot, contract, and compat.yaml."""
    snap = json.loads(snapshot_path.read_text(encoding="utf-8"))
    contract = json.loads(contract_path.read_text(encoding="utf-8"))
    errors: list[str] = []

    if snap.get("version") != contract.get("scion_version"):
        errors.append(
            f"Snapshot version '{snap.get('version')}' != cli_contract.json scion_version '{contract.get('scion_version')}'."
        )
    if compat_path and compat_path.is_file():
        m_pin = re.search(r"/releases/download/([^/]+)/", compat_path.read_text(encoding="utf-8"))
        if m_pin and m_pin.group(1) != contract.get("scion_version"):
            errors.append(
                f"cli_contract.json scion_version '{contract.get('scion_version')}' != compat.yaml pin '{m_pin.group(1)}'."
            )

    subcommands = snap.get("subcommands") or {}
    for cmd_key, req_flags in REQUIRED_FLAGS.items():
        present = set(subcommands.get(cmd_key) or [])
        for flag in req_flags:
            if flag not in present:
                errors.append(f"Snapshot missing required flag '{flag}' on 'scion {cmd_key}'.")

    for cmd_key, bad_flags in FORBIDDEN_FLAGS.items():
        present = set(subcommands.get(cmd_key) or [])
        for flag in bad_flags:
            if flag in present:
                errors.append(f"Snapshot unexpectedly exposes forbidden flag '{flag}' on 'scion {cmd_key}'.")

    return errors


def check_live_cli(scion_bin: str) -> list[str]:
    """Invokes `<scion_bin> <subcommand> --help` live and verifies every required and forbidden flag."""
    errors: list[str] = []
    for cmd_key, req_flags in REQUIRED_FLAGS.items():
        args = [] if cmd_key == "root" else cmd_key.split()
        proc = subprocess.run(
            [scion_bin, *args, "--help"],
            text=True,
            capture_output=True,
            timeout=20,
            check=False,
        )
        out = ANSI_RE.sub("", proc.stdout + proc.stderr)
        if proc.returncode != 0:
            errors.append(f"'{scion_bin} {cmd_key} --help' exited {proc.returncode}.")
            continue
        present = set(FLAG_RE.findall(out))
        for flag in req_flags:
            if flag not in present:
                errors.append(f"Live scion binary missing required flag '{flag}' on 'scion {cmd_key}'.")
        for bad in FORBIDDEN_FLAGS.get(cmd_key, ()):
            if bad in present:
                errors.append(f"Live scion binary unexpectedly exposes forbidden flag '{bad}' on 'scion {cmd_key}'.")
    return errors


def main(argv: list[str] | None = None) -> int:
    """Runs snapshot validation and optional live scion binary contract validation."""
    base_dir = pathlib.Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description="Validate Scion CLI contract flags.")
    parser.add_argument(
        "--snapshot",
        type=pathlib.Path,
        default=base_dir / "scion_v0.4.0-preview.5_cli_contract.json",
    )
    parser.add_argument(
        "--contract",
        type=pathlib.Path,
        default=base_dir / "cli_contract.json",
    )
    parser.add_argument("--live-scion", default="", help="Optional path to live scion binary.")
    args = parser.parse_args(argv)

    compat_path = base_dir.parent.parent / "compat.yaml"
    errors = check_contract_snapshot(args.snapshot, args.contract, compat_path=compat_path)
    if args.live_scion:
        errors.extend(check_live_cli(args.live_scion))
    if errors:
        for err in errors:
            print(f"SCION CLI CONTRACT FAIL: {err}", file=sys.stderr)
        return 1
    print("SCION CLI CONTRACT PASS.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
