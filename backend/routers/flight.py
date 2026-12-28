"""REST endpoints for historical flight replay summary, session discovery, and telemetry."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request

from backend.schemas.flight import (
    FlightSessionsResponse,
    FlightSummaryResponse,
    FlightTelemetryResponse,
)
from backend.services.flight_service import (
    DEFAULT_FLIGHT_TELEMETRY_LIMIT,
    MAX_FLIGHT_TELEMETRY_LIMIT,
    get_flight_sessions,
    get_flight_summary,
    get_flight_telemetry,
)
from backend.storage import DatasetStorage

router = APIRouter(prefix="/datasets", tags=["flight-replay"])


def get_dataset_storage(request: Request) -> DatasetStorage:
    """Resolve the application-scoped DatasetStorage instance."""
    return request.app.state.dataset_storage


@router.get(
    "/{dataset_id}/flight/summary",
    response_model=FlightSummaryResponse,
    summary="Get historical flight replay capability, streams, coordinates, and summary metrics",
)
async def fetch_flight_summary(
    dataset_id: str,
    storage: DatasetStorage = Depends(get_dataset_storage),
) -> FlightSummaryResponse:
    """Return replay availability, supported frames, unavailable fields, and kinematics summary."""
    return await get_flight_summary(storage, dataset_id)


@router.get(
    "/{dataset_id}/flight/sessions",
    response_model=FlightSessionsResponse,
    summary="List segmented host-clock telemetry sessions for recorded replay",
)
async def fetch_flight_sessions(
    dataset_id: str,
    storage: DatasetStorage = Depends(get_dataset_storage),
) -> FlightSessionsResponse:
    """Return segmented telemetry sessions without bridging clock inversions or gaps."""
    return await get_flight_sessions(storage, dataset_id)


@router.get(
    "/{dataset_id}/flight/telemetry",
    response_model=FlightTelemetryResponse,
    summary="Retrieve bounded, timestamp-aligned telemetry frames for historical replay",
)
async def fetch_flight_telemetry(
    dataset_id: str,
    session_id: int | None = Query(default=None, ge=0),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=DEFAULT_FLIGHT_TELEMETRY_LIMIT, ge=1, le=MAX_FLIGHT_TELEMETRY_LIMIT),
    start_time_ns: int | None = Query(default=None, ge=0),
    end_time_ns: int | None = Query(default=None, ge=0),
    fields: str | None = Query(default=None),
    storage: DatasetStorage = Depends(get_dataset_storage),
) -> FlightTelemetryResponse:
    """Return a bounded, session-isolated slice of timestamp-aligned flight replay samples."""
    return await get_flight_telemetry(
        storage,
        dataset_id,
        session_id=session_id,
        offset=offset,
        limit=limit,
        start_time_ns=start_time_ns,
        end_time_ns=end_time_ns,
        fields=fields,
    )
