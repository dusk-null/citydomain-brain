"""P1-6：TaskService/EventPublisher 使用最小端口，InMemoryStore 与 SqliteStore 都满足同一协议。"""

from __future__ import annotations

import inspect
from typing import get_type_hints

from app.application.ports import EventPublisherPort, TaskStorePort
from app.application.task_service import TaskService
from app.infrastructure.events import EventPublisher
from app.infrastructure.sqlite_store import SqliteStore
from app.infrastructure.store import InMemoryStore


def test_both_stores_satisfy_task_store_port_and_publisher_satisfies_event_port(tmp_path):
    memory = InMemoryStore()
    sqlite_store = SqliteStore(f"sqlite:///{(tmp_path / 'ports.sqlite3').as_posix()}")
    assert isinstance(memory, TaskStorePort)
    assert isinstance(sqlite_store, TaskStorePort)
    assert isinstance(EventPublisher(memory), EventPublisherPort)
    assert isinstance(EventPublisher(sqlite_store), EventPublisherPort)


def test_task_service_and_publisher_annotations_do_not_depend_on_concrete_in_memory_store():
    task_hints = get_type_hints(TaskService.__init__)
    assert task_hints["store"] is TaskStorePort
    assert task_hints["publisher"] is EventPublisherPort
    assert get_type_hints(EventPublisher.__init__)["store"] is TaskStorePort
    assert "InMemoryStore" not in inspect.getsource(TaskService.__init__)
