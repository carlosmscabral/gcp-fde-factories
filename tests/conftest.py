"""Shared pytest fixtures for fast, isolated Release Kit tests and zero-sleep retry loops."""
from __future__ import annotations

import pathlib
import shutil
from typing import Callable

import pytest

from scripts.lib.release_kit import build_release_kit

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _zero_bootstrap_retry_sleeps(monkeypatch: pytest.MonkeyPatch) -> None:
    """Eliminates real wall-clock sleep delays inside bootstrap-hub-project.sh retry loops during tests."""
    monkeypatch.setenv("SCION_RETRY_SLEEP_SECONDS", "0")
    monkeypatch.setenv("SCION_START_RETRY_SLEEP_SECONDS", "0")


@pytest.fixture(scope="session")
def built_release_kits(tmp_path_factory: pytest.TempPathFactory) -> dict[str, pathlib.Path]:
    """Builds each production pack Release Kit once per pytest session for reuse via copy."""
    base = tmp_path_factory.mktemp("release-kits")
    kits: dict[str, pathlib.Path] = {}
    for pack_name in ("gecx", "adk", "generic"):
        out_dir = base / f"{pack_name}-kit"
        build_release_kit(REPO_ROOT, REPO_ROOT / "packs" / pack_name, out_dir)
        kits[pack_name] = out_dir
    return kits


@pytest.fixture
def clone_release_kit(
    built_release_kits: dict[str, pathlib.Path],
    tmp_path: pathlib.Path,
) -> Callable[[str, str], pathlib.Path]:
    """Returns a helper that clones a pre-built Release Kit into tmp_path for isolated mutation."""

    def _clone(pack_name: str, dest_name: str = "") -> pathlib.Path:
        dst = tmp_path / (dest_name or f"{pack_name}-kit")
        shutil.copytree(built_release_kits[pack_name], dst)
        return dst

    return _clone
