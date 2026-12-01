"""Lazy asset loader for Hillclimbing dashboard CSS and client JS bundles.

Reads static stylesheet and client-side hydration scripts from scripts/lib/assets/
on demand so Python modules stay concise and free of embedded asset walls.
"""
from __future__ import annotations

import pathlib

_ASSETS_DIR = pathlib.Path(__file__).resolve().parent / "assets"


def load_dashboard_css() -> str:
    """Reads the self-contained dashboard CSS stylesheet from disk."""
    return (_ASSETS_DIR / "hillclimbing.css").read_text(encoding="utf-8")


def load_dashboard_js() -> str:
    """Reads the zero-dependency client hydration script from disk."""
    return (_ASSETS_DIR / "hillclimbing.js").read_text(encoding="utf-8")
