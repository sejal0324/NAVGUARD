"""Bounded, thread-safe live telemetry ring buffer and slow-client-safe broadcaster."""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, field
import threading
import uuid

from fastapi import status

from backend.errors import BackendApiError
from backend.schemas.live import LiveTelemetrySnapshot


@dataclass
class LiveSubscriber:
    """Bounded per-subscriber delivery handle."""

    subscriber_id: str
    queue: asyncio.Queue[LiveTelemetrySnapshot | None]
    loop: asyncio.AbstractEventLoop | None = None
    dropped_count: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def enqueue_coalescing(self, snapshot: LiveTelemetrySnapshot | None) -> bool:
        """Enqueue latest snapshot (or shutdown None sentinel) without blocking.

        Drops the oldest queued frame when full. Returns True if a frame was dropped.
        """
        dropped = False
        try:
            self.queue.put_nowait(snapshot)
        except asyncio.QueueFull:
            try:
                self.queue.get_nowait()
                dropped = True
            except asyncio.QueueEmpty:
                pass
            try:
                self.queue.put_nowait(snapshot)
            except asyncio.QueueFull:
                dropped = True
        if dropped:
            with self._lock:
                self.dropped_count += 1
        return dropped

    @property
    def total_dropped(self) -> int:
        with self._lock:
            return self.dropped_count


class LiveTelemetryBroadcaster:
    """Maintains a bounded snapshot ring buffer and fans out frames to bounded subscribers."""

    def __init__(
        self,
        *,
        ring_buffer_size: int = 3000,
        client_queue_size: int = 32,
        max_clients: int = 16,
    ) -> None:
        if ring_buffer_size < 1:
            raise ValueError("ring_buffer_size must be >= 1.")
        if client_queue_size < 1:
            raise ValueError("client_queue_size must be >= 1.")
        if max_clients < 1:
            raise ValueError("max_clients must be >= 1.")

        self._ring_buffer_size = ring_buffer_size
        self._client_queue_size = client_queue_size
        self._max_clients = max_clients

        self._lock = threading.RLock()
        self._ring: deque[LiveTelemetrySnapshot] = deque(maxlen=ring_buffer_size)
        self._latest: LiveTelemetrySnapshot | None = None
        self._subscribers: dict[str, LiveSubscriber] = {}
        self._dropped_frames_total = 0
        self._active = False
        self._closed = False

    @property
    def is_active(self) -> bool:
        with self._lock:
            return self._active

    def start(self) -> None:
        """Mark the broadcaster active for live telemetry distribution."""
        with self._lock:
            if not self._closed:
                self._active = True

    def stop_and_notify(self, terminal_snapshot: LiveTelemetrySnapshot) -> int:
        """Deliver a final state-transition snapshot and mark the broadcaster inactive."""
        count = self.publish(terminal_snapshot)
        with self._lock:
            self._active = False
        return count

    def close_all(self) -> None:
        """Signal all active WebSocket subscribers to exit cleanly on app shutdown."""
        with self._lock:
            self._closed = True
            self._active = False
            subscribers = list(self._subscribers.values())

        for sub in subscribers:
            if sub.loop is not None and not sub.loop.is_closed():
                try:
                    sub.loop.call_soon_threadsafe(sub.enqueue_coalescing, None)
                except RuntimeError:
                    pass
            else:
                sub.enqueue_coalescing(None)

    @property
    def ring_buffer_capacity(self) -> int:
        return self._ring_buffer_size

    @property
    def client_queue_size(self) -> int:
        return self._client_queue_size

    @property
    def max_clients(self) -> int:
        return self._max_clients

    def subscribe(
        self, loop: asyncio.AbstractEventLoop | None = None
    ) -> LiveSubscriber:
        """Register a bounded subscriber queue for live telemetry snapshots."""
        with self._lock:
            if len(self._subscribers) >= self._max_clients:
                raise BackendApiError(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    code="LIVE_SUBSCRIBER_LIMIT_REACHED",
                    message=(
                        f"Maximum live telemetry subscribers reached ({self._max_clients})."
                    ),
                    details={"max_clients": self._max_clients},
                )
            sub_id = uuid.uuid4().hex
            sub = LiveSubscriber(
                subscriber_id=sub_id,
                queue=asyncio.Queue(maxsize=self._client_queue_size),
                loop=loop,
            )
            self._subscribers[sub_id] = sub
            return sub

    def unsubscribe(self, subscriber_id: str) -> None:
        """Remove a subscriber cleanly."""
        with self._lock:
            self._subscribers.pop(subscriber_id, None)

    def _deliver_to_subscriber(
        self, sub: LiveSubscriber, snapshot: LiveTelemetrySnapshot
    ) -> None:
        if sub.enqueue_coalescing(snapshot):
            with self._lock:
                self._dropped_frames_total += 1

    def publish(self, snapshot: LiveTelemetrySnapshot) -> int:
        """Append snapshot to bounded ring buffer and dispatch to all subscribers."""
        with self._lock:
            self._ring.append(snapshot)
            self._latest = snapshot
            subscribers = list(self._subscribers.values())

        for sub in subscribers:
            if sub.loop is not None and not sub.loop.is_closed():
                try:
                    sub.loop.call_soon_threadsafe(
                        self._deliver_to_subscriber, sub, snapshot
                    )
                except RuntimeError:
                    # Event loop closed concurrently during shutdown.
                    pass
            else:
                self._deliver_to_subscriber(sub, snapshot)

        return len(subscribers)

    def get_latest(self) -> LiveTelemetrySnapshot | None:
        with self._lock:
            return self._latest

    def clear_latest(self) -> None:
        """Clear only the latest snapshot pointer while preserving ring-buffer history."""
        with self._lock:
            self._latest = None

    def get_history(
        self,
        limit: int = 200,
        *,
        session_id: str | None = None,
    ) -> list[LiveTelemetrySnapshot]:
        if limit <= 0:
            return []
        with self._lock:
            items = list(self._ring)
            if session_id is not None:
                items = [s for s in items if s.session_id == session_id]
            if limit >= len(items):
                return items
            return items[-limit:]

    def get_session_ids(self) -> list[str]:
        """Return ordered unique non-null session IDs currently retained in the ring buffer."""
        with self._lock:
            seen: list[str] = []
            seen_set: set[str] = set()
            for snap in self._ring:
                sid = snap.session_id
                if sid is not None and sid not in seen_set:
                    seen_set.add(sid)
                    seen.append(sid)
            return seen

    def clear_history(self) -> None:
        with self._lock:
            self._ring.clear()
            self._latest = None

    def metrics(self) -> dict[str, int]:
        with self._lock:
            return {
                "active_subscribers": len(self._subscribers),
                "ring_buffer_size": len(self._ring),
                "ring_buffer_capacity": self._ring_buffer_size,
                "dropped_frames_total": self._dropped_frames_total,
            }
