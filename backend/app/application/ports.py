"""Application 使用的抽象端口（由 Infrastructure 的内存存储实现）。"""

from __future__ import annotations

from typing import Protocol

from app.domain.enums import TaskStatus
from app.domain.region import RegionRecord
from app.domain.task import TaskRecord


class RegionStorePort(Protocol):
    def add_region(self, region: RegionRecord) -> None: ...

    def get_region(self, region_id: str) -> RegionRecord | None: ...


class TaskStorePort(Protocol):
    def get_task(self, task_id: str) -> TaskRecord | None: ...

    def set_task_status(self, task_id: str, status: TaskStatus, **fields) -> TaskRecord: ...
