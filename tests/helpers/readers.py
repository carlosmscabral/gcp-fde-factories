"""Shared source readers for multi-file Terraform Stage 01 IAM and Stage 03 Bootstrap modules."""
from __future__ import annotations

import pathlib

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent.parent


def read_stage01_iam() -> str:
    """Concatenates all Stage 01 IAM Terraform files (iam*.tf) in deterministic order."""
    return "\n".join(
        p.read_text(encoding="utf-8")
        for p in sorted((REPO_ROOT / "deploy" / "01-landing-zone").glob("iam*.tf"))
    )


def read_stage03_bootstrap() -> str:
    """Concatenates bootstrap-hub-project.sh and all sourced lib/*.sh modules."""
    bs_dir = REPO_ROOT / "deploy" / "03-hub-bootstrap"
    files = [bs_dir / "bootstrap-hub-project.sh", *sorted((bs_dir / "lib").glob("*.sh"))]
    return "\n".join(p.read_text(encoding="utf-8") for p in files)
