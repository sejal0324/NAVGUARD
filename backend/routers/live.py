"""REST and WebSocket endpoints for read-only live PX4 SITL MAVLink telemetry."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import anyio
from fastapi import APIRouter, Depends, Query, Request, WebSocket, WebSocketDisconnect, status

from backend.errors import BackendApiError
from backend.live.service import LiveTelemetryService
from backend.schemas.live import (
    LiveConnectionState,
    LiveErrorInfo,
    LiveHistoryResponse,
    LiveServiceStatus,
    LiveTelemetrySnapshot,
    LiveWebSocketEnvelope,
)
from backend.serialization import dumps_json_safe

router = APIRouter(prefix="/live", tags=["live-telemetry"])


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def get_live_service(request: Request) -> LiveTelemetryService:
    """Resolve the application-scoped LiveTelemetryService singleton."""
    return request.app.state.live_service


def _require_live_enabled(service: LiveTelemetryService) -> None:
    if not service.config.enabled:
        raise BackendApiError(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            code="LIVE_MAVLINK_DISABLED",
            message=(
                "Live MAVLink monitoring is disabled in configuration "
                "(set NAVGUARD_LIVE_MAVLINK_ENABLED=true to enable)."
            ),
            details={"live_mavlink_enabled": False},
        )


@router.get(
    "/status",
    response_model=LiveServiceStatus,
    summary="Get read-only live MAVLink service, heartbeat, and subscriber status",
)
def get_live_status(
    service: LiveTelemetryService = Depends(get_live_service),
) -> LiveServiceStatus:
    """Return operational status without exposing internal filesystem paths or secrets."""
    return service.get_status()


@router.post(
    "/start",
    response_model=LiveServiceStatus,
    summary="Start the read-only PX4 SITL MAVLink receiver",
)
async def start_live_receiver(
    service: LiveTelemetryService = Depends(get_live_service),
) -> LiveServiceStatus:
    """Start the singleton passive MAVLink receiver (idempotent if already running)."""
    return await anyio.to_thread.run_sync(service.start)


@router.post(
    "/stop",
    response_model=LiveServiceStatus,
    summary="Stop the read-only PX4 SITL MAVLink receiver",
)
async def stop_live_receiver(
    service: LiveTelemetryService = Depends(get_live_service),
) -> LiveServiceStatus:
    """Stop receiver thread, close UDP socket, and notify WebSocket subscribers."""
    return await anyio.to_thread.run_sync(service.stop)


@router.get(
    "/snapshot",
    response_model=LiveTelemetrySnapshot,
    summary="Retrieve the latest normalized live telemetry snapshot",
)
def get_live_snapshot(
    service: LiveTelemetryService = Depends(get_live_service),
) -> LiveTelemetrySnapshot:
    """Return the latest normalized telemetry frame with missing fields preserved as null."""
    _require_live_enabled(service)
    snapshot = service.get_latest_snapshot()
    if snapshot is None:
        raise BackendApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="LIVE_SNAPSHOT_UNAVAILABLE",
            message="No live telemetry snapshot is available yet.",
            details={"connection_state": service.get_status().connection_state},
        )
    return snapshot


@router.get(
    "/history",
    response_model=LiveHistoryResponse,
    summary="Retrieve bounded recent normalized live telemetry history",
)
def get_live_history(
    limit: int = Query(default=200, ge=1),
    session_id: str | None = Query(default=None),
    current_session_only: bool = Query(default=False),
    service: LiveTelemetryService = Depends(get_live_service),
) -> LiveHistoryResponse:
    """Return a bounded, timestamp-ordered copy of recent live telemetry snapshots."""
    _require_live_enabled(service)
    svc_status = service.get_status()
    hard_max = min(service.config.max_history_limit, service.config.ring_buffer_size)
    limit_applied = min(limit, hard_max)

    if current_session_only:
        if svc_status.session_id is None or (
            session_id is not None and session_id != svc_status.session_id
        ):
            samples: list[LiveTelemetrySnapshot] = []
            session_filter = svc_status.session_id
        else:
            session_filter = svc_status.session_id
            samples = service.get_history(limit=limit_applied, session_id=session_filter)
    else:
        session_filter = session_id
        samples = service.get_history(limit=limit_applied, session_id=session_filter)

    return LiveHistoryResponse(
        enabled=svc_status.enabled,
        read_only=True,
        connection_state=svc_status.connection_state,
        session_id=svc_status.session_id,
        session_filter=session_filter,
        session_ids_in_buffer=service.get_history_session_ids(),
        limit_requested=limit,
        limit_applied=limit_applied,
        max_limit=hard_max,
        returned_count=len(samples),
        total_buffered=svc_status.ring_buffer_size,
        samples=samples,
    )


async def _send_ws_envelope(
    websocket: WebSocket,
    envelope: LiveWebSocketEnvelope,
    *,
    timeout_s: float,
) -> None:
    payload_text = dumps_json_safe(envelope.model_dump(by_alias=True))
    await asyncio.wait_for(websocket.send_text(payload_text), timeout=timeout_s)


async def _wait_for_client_disconnect(websocket: WebSocket) -> None:
    try:
        while True:
            message = await websocket.receive()
            if message.get("type") == "websocket.disconnect":
                return
    except (WebSocketDisconnect, RuntimeError):
        return


@router.websocket("/stream")
async def stream_live_telemetry(websocket: WebSocket) -> None:
    """WebSocket stream delivering normalized live telemetry, state changes, and heartbeats."""
    service: LiveTelemetryService = websocket.app.state.live_service
    send_timeout_s = service.config.ws_send_timeout_s

    if not service.config.enabled:
        await websocket.accept()
        try:
            await _send_ws_envelope(
                websocket,
                LiveWebSocketEnvelope(
                    type="error",
                    timestamp_utc=_utc_now_iso(),
                    connection_state="DISABLED",
                    error=LiveErrorInfo(
                        code="LIVE_MAVLINK_DISABLED",
                        message="Live MAVLink monitoring is disabled in configuration.",
                        details={"live_mavlink_enabled": False},
                    ),
                ),
                timeout_s=send_timeout_s,
            )
            await websocket.close(code=1008, reason="Live MAVLink monitoring is disabled.")
        except (WebSocketDisconnect, asyncio.TimeoutError, RuntimeError):
            pass
        return

    try:
        subscriber = service.subscribe(loop=asyncio.get_running_loop())
    except BackendApiError as err:
        await websocket.accept()
        try:
            await _send_ws_envelope(
                websocket,
                LiveWebSocketEnvelope(
                    type="error",
                    timestamp_utc=_utc_now_iso(),
                    connection_state=service.get_status().connection_state,
                    error=LiveErrorInfo(
                        code=err.code,
                        message=err.message,
                        details=err.details,
                    ),
                ),
                timeout_s=send_timeout_s,
            )
            await websocket.close(code=1013, reason="Maximum WebSocket subscribers reached.")
        except (WebSocketDisconnect, asyncio.TimeoutError, RuntimeError):
            pass
        return

    await websocket.accept()
    disconnect_task = asyncio.create_task(_wait_for_client_disconnect(websocket))

    try:
        initial_status = service.get_status()
        await _send_ws_envelope(
            websocket,
            LiveWebSocketEnvelope(
                type="status",
                timestamp_utc=_utc_now_iso(),
                session_id=initial_status.session_id,
                connection_state=initial_status.connection_state,
                status=initial_status,
            ),
            timeout_s=send_timeout_s,
        )

        last_state: LiveConnectionState = initial_status.connection_state
        last_session_id: str | None = initial_status.session_id
        latest = service.get_latest_snapshot()
        if (
            latest is not None
            and initial_status.connection_state in ("LIVE", "STALE")
            and initial_status.session_id is not None
            and latest.session_id == initial_status.session_id
        ):
            await _send_ws_envelope(
                websocket,
                LiveWebSocketEnvelope(
                    type="telemetry_snapshot",
                    timestamp_utc=latest.published_at_utc,
                    session_id=latest.session_id,
                    connection_state=latest.connection_state,
                    seq=latest.seq,
                    snapshot=latest,
                ),
                timeout_s=send_timeout_s,
            )
            last_state = latest.connection_state
            last_session_id = latest.session_id

        hb_interval_s = service.config.ws_heartbeat_interval_s

        while not disconnect_task.done():
            get_task = asyncio.create_task(subscriber.queue.get())
            done, _ = await asyncio.wait(
                {get_task, disconnect_task},
                timeout=hb_interval_s,
                return_when=asyncio.FIRST_COMPLETED,
            )

            if disconnect_task in done:
                get_task.cancel()
                try:
                    await get_task
                except BaseException:
                    pass
                break

            if get_task not in done:
                get_task.cancel()
                try:
                    await get_task
                except BaseException:
                    pass

                curr_status = service.get_status()
                if (
                    curr_status.connection_state != last_state
                    or curr_status.session_id != last_session_id
                ):
                    await _send_ws_envelope(
                        websocket,
                        LiveWebSocketEnvelope(
                            type="connection_state",
                            timestamp_utc=_utc_now_iso(),
                            session_id=curr_status.session_id,
                            previous_state=last_state,
                            connection_state=curr_status.connection_state,
                            reason=(
                                "receiver_stopped"
                                if curr_status.connection_state == "DISCONNECTED"
                                and not service.is_running
                                else None
                            ),
                        ),
                        timeout_s=send_timeout_s,
                    )
                    last_state = curr_status.connection_state
                    last_session_id = curr_status.session_id

                await _send_ws_envelope(
                    websocket,
                    LiveWebSocketEnvelope(
                        type="heartbeat",
                        timestamp_utc=_utc_now_iso(),
                        session_id=curr_status.session_id,
                        connection_state=curr_status.connection_state,
                        status=curr_status,
                    ),
                    timeout_s=send_timeout_s,
                )
                continue

            item = get_task.result()
            if item is None:
                await _send_ws_envelope(
                    websocket,
                    LiveWebSocketEnvelope(
                        type="connection_state",
                        timestamp_utc=_utc_now_iso(),
                        session_id=service.get_status().session_id,
                        previous_state=last_state,
                        connection_state="DISCONNECTED",
                        reason="server_shutdown",
                    ),
                    timeout_s=send_timeout_s,
                )
                await websocket.close(code=1001, reason="Server shutting down.")
                break

            if item.connection_state != last_state or item.session_id != last_session_id:
                if item.connection_state == "DISCONNECTED" and not service.is_running:
                    reason: str | None = "receiver_stopped"
                elif (
                    item.connection_state == "LIVE"
                    and last_state == "LIVE"
                    and last_session_id is not None
                    and item.session_id is not None
                    and item.session_id != last_session_id
                ):
                    reason = "px4_reboot"
                else:
                    reason = None
                await _send_ws_envelope(
                    websocket,
                    LiveWebSocketEnvelope(
                        type="connection_state",
                        timestamp_utc=item.published_at_utc,
                        session_id=item.session_id,
                        previous_state=last_state,
                        connection_state=item.connection_state,
                        seq=item.seq,
                        reason=reason,
                    ),
                    timeout_s=send_timeout_s,
                )
                last_state = item.connection_state
                last_session_id = item.session_id

            await _send_ws_envelope(
                websocket,
                LiveWebSocketEnvelope(
                    type="telemetry_snapshot",
                    timestamp_utc=item.published_at_utc,
                    session_id=item.session_id,
                    connection_state=item.connection_state,
                    seq=item.seq,
                    snapshot=item,
                ),
                timeout_s=send_timeout_s,
            )
    except (WebSocketDisconnect, asyncio.TimeoutError, RuntimeError):
        pass
    finally:
        disconnect_task.cancel()
        try:
            await disconnect_task
        except BaseException:
            pass
        service.unsubscribe(subscriber.subscriber_id)
