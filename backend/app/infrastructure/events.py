"""SSE 事件发布器：只允许发布注册表内事件；事件仅追加，供断线重连回放。"""

from __future__ import annotations

import logging
from typing import Any

from app.domain.events import EventEnvelope, new_event
from app.infrastructure.store import InMemoryStore

logger = logging.getLogger(__name__)


class EventPublisher:
    def __init__(self, store: InMemoryStore) -> None:
        self.store = store

    def publish(self, task_id: str, event_type: str, data: dict[str, Any] | None = None) -> EventEnvelope:
        event = new_event(task_id, event_type, data or {})
        self.store.append_event(event)
        logger.info("event task=%s type=%s eventId=%s", task_id, event_type, event.eventId)
        return event
