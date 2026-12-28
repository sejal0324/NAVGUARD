"""NAVGUARD FastAPI Backend package (Phase 0 foundation)."""

from backend.config import BackendSettings, load_settings_from_env
from backend.main import app, create_app

__all__ = ["BackendSettings", "app", "create_app", "load_settings_from_env"]
