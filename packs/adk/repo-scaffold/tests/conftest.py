"""Pytest path bootstrap so ADK scaffold tests run cleanly from both repo root and scaffold root."""
from __future__ import annotations

import pathlib
import sys

SCAFFOLD_ROOT = str(pathlib.Path(__file__).resolve().parent.parent)
if SCAFFOLD_ROOT not in sys.path:
    sys.path.insert(0, SCAFFOLD_ROOT)
