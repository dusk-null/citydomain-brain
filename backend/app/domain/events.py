"""SSE 事件注册表与 envelope。后端发布、前端解析、契约测试共用同一份清单。"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field

# 《05-API接口设计文档》第 4 节事件注册表（17 个）
EVENT_TYPES: tuple[str, ...] = (
    "task_started",
    "region_resolved",
    "parameter_resolution_completed",
    "clarification_required",
    "data_acquisition_started",
    "data_acquisition_completed",
    "spatial_data_normalized",
    "environment_detected",
    "algorithm_selected",
    "coverage_analysis_completed",
    "candidates_generated",
    "optimization_completed",
    "layer_ready",
    "task_completed",
    "task_failed",
    "task_cancelled",
    "data_mode_fallback",
    "task_plan_created",
    "task_plan_revised",
)
EVENT_TYPE_SET: frozenset[str] = frozenset(EVENT_TYPES)
TERMINAL_EVENTS: frozenset[str] = frozenset({"task_completed", "task_failed", "task_cancelled"})


def utc_now() -> datetime:
    return datetime.now(UTC)


def utc_now_iso() -> str:
    return utc_now().isoformat().replace("+00:00", "Z")


class EventEnvelope(BaseModel):
    eventId: str
    taskId: str
    eventType: str
    timestamp: str
    data: dict[str, Any] = Field(default_factory=dict)


def new_event(task_id: str, event_type: str, data: dict[str, Any] | None = None) -> EventEnvelope:
    if event_type not in EVENT_TYPE_SET:
        raise ValueError(f"未注册的 SSE 事件类型: {event_type}")
    return EventEnvelope(
        eventId=f"evt_{uuid.uuid4().hex}",
        taskId=task_id,
        eventType=event_type,
        timestamp=utc_now_iso(),
        data=data or {},
    )
