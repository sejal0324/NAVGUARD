"""FastAPI router package for NAVGUARD backend endpoints."""

from backend.routers import analysis, datasets, evaluation, flight, health, jobs, live

__all__ = ["analysis", "datasets", "evaluation", "flight", "health", "jobs", "live"]
