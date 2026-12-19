"""Application 使用的最小端口协议（Infrastructure 的 InMemoryStore/SqliteStore/EventPublisher 实现）。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol, runtime_checkable

from app.domain.enums import TaskStatus
from app.domain.events import EventEnvelope
from app.domain.region import RegionRecord
from app.domain.task import TaskRecord


class RegionStorePort(Protocol):
    def add_region(self, region: RegionRecord) -> None: ...

    def get_region(self, region_id: str) -> RegionRecord | None: ...


@runtime_checkable
class TaskStorePort(Protocol):
    # 两个存储实现共用的进程内/数据库写锁（Container 仍负责组装具体实现）
    lock: Any

    def create_task(
        self,
        task: TaskRecord,
        explicit_config: dict[str, Any],
        parsed_config: dict[str, Any] | None = None,
        auto_config: dict[str, Any] | None = None,
    ) -> None: ...

    def get_task(self, task_id: str) -> TaskRecord | None: ...

    def set_task_status(self, task_id: str, status: TaskStatus, **fields) -> TaskRecord: ...

    def get_region(self, region_id: str) -> RegionRecord | None: ...

    def get_explicit_config(self, task_id: str) -> dict[str, Any]: ...

    def set_explicit_config(self, task_id: str, config: dict[str, Any]) -> None: ...

    def reset_task_for_retry(self, task_id: str) -> TaskRecord | None: ...

    def request_cancel(self, task_id: str) -> tuple[TaskRecord | None, TaskStatus | None]: ...

    def update_task(self, task_id: str, mutator: Callable[[TaskRecord], None]) -> TaskRecord: ...

    def append_event(self, event: EventEnvelope) -> None: ...

    def get_audit_log(self, task_id: str) -> list[dict[str, Any]]: ...

    def get_result(self, task_id: str) -> dict[str, Any] | None: ...

    def get_candidates(self, task_id: str) -> dict[str, Any] | None: ...

    def get_layer_payloads(self, task_id: str) -> dict[str, dict[str, Any]]: ...

    def get_layer(self, task_id: str, layer_id: str) -> dict[str, Any] | None: ...


@runtime_checkable
class EventPublisherPort(Protocol):
    def publish(self, task_id: str, event_type: str, data: dict[str, Any] | None = None) -> EventEnvelope: ...


__all__ = ["RegionStorePort", "TaskStorePort", "EventPublisherPort"]
