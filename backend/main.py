"""FastAPI application factory for the NAVGUARD backend."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from backend.config import BackendSettings, load_settings_from_env
from backend.errors import register_exception_handlers
from backend.jobs import JobManager
from backend.live import LiveTelemetryService
from backend.routers import analysis, datasets, evaluation, flight, health, jobs, live
from backend.serialization import SafeJSONResponse
from backend.storage import DatasetStorage


def create_app(settings: BackendSettings | None = None) -> FastAPI:
    """Create and configure the NAVGUARD FastAPI application instance."""
    resolved = settings if settings is not None else load_settings_from_env()
    storage = DatasetStorage(resolved)
    job_manager = JobManager(resolved, storage)
    live_service = LiveTelemetryService(resolved.to_live_config())

    @asynccontextmanager
    async def _lifespan(application: FastAPI) -> AsyncIterator[None]:
        application.state.live_service.startup()
        try:
            yield
        finally:
            application.state.live_service.shutdown(wait=True, timeout=5.0)
            application.state.job_manager.shutdown(wait=True, timeout=5.0)

    application = FastAPI(
        title=resolved.app_name,
        version=resolved.app_version,
        debug=resolved.debug,
        default_response_class=SafeJSONResponse,
        lifespan=_lifespan,
    )
    application.state.settings = resolved
    application.state.dataset_storage = storage
    application.state.job_manager = job_manager
    application.state.live_service = live_service

    application.add_middleware(
        CORSMiddleware,
        allow_origins=list(resolved.cors_origins),
        allow_credentials=resolved.cors_allow_credentials,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["*"],
    )

    register_exception_handlers(application)

    application.include_router(health.router, prefix=resolved.api_prefix)
    application.include_router(datasets.router, prefix=resolved.api_prefix)
    application.include_router(flight.router, prefix=resolved.api_prefix)
    application.include_router(analysis.router, prefix=resolved.api_prefix)
    application.include_router(jobs.router, prefix=resolved.api_prefix)
    application.include_router(evaluation.router, prefix=resolved.api_prefix)
    application.include_router(live.router, prefix=resolved.api_prefix)

    return application


app = create_app()
