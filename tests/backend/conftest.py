"""Pytest configuration ensuring the repository root is importable for backend tests."""

from __future__ import annotations

from pathlib import Path
import sys

REPO_ROOT = str(Path(__file__).resolve().parents[2])
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)
