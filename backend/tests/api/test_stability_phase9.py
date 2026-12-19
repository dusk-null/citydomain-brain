"""Phase 9 stability: terminal cancellation race and SQLite transaction rollback."""

from __future__ import annotations

import time

import pytest

from app.application.task_service import TaskService
from app.applications.registry import ApplicationRegistry
from app.core.exceptions import AppError
from app.domain.enums import DataMode, TaskStatus
from app.domain.task import TaskRecord
from app.infrastructure.events import EventPublisher
from app.infrastructure.sqlite_store import SqliteStore
from tests.conftest import make_settings


def _task(task_id: str = "task_phase9_race") -> TaskRecord:
    return TaskRecord(
        taskId=task_id,
        sessionId="phase9_session",
        threadId="phase9_thread",
        status=TaskStatus.QUEUED,
        regionId="region_phase9",
        userPrompt="stability",
        requestedDataMode=DataMode.MOCK,
    )


def test_sqlite_cancel_cannot_overwrite_terminal_state_across_instances(tmp_path):
    database_url = f"sqlite:///{(tmp_path / 'phase9-race.sqlite3').as_posix()}"
    settings = make_settings(database_url=database_url)
    store_a = SqliteStore(settings.database_url)
    store_b = SqliteStore(settings.database_url)
    task_id = "task_phase9_race"
    store_a.create_task(_task(task_id), {}, {}, {})
    claimed = store_a.claim_queued_task(task_id, "2026-01-01T00:00:00Z", owner_id="worker_a", lease_seconds=60)
    assert claimed is not None and claimed.status == TaskStatus.RUNNING

    # Instance A completes the task; instance B's cancel request was already in flight.
    store_a.set_task_status(task_id, TaskStatus.COMPLETED, currentStage="COMPLETED", progress=None)
    cancelled, previous = store_b.request_cancel(task_id)
    assert cancelled is None and previous == TaskStatus.COMPLETED
    assert store_a.get_task(task_id).status == TaskStatus.COMPLETED
    assert store_b.get_task(task_id).status == TaskStatus.COMPLETED
    assert store_b.get_task(task_id).finishedAt is not None

    # Service-level duplicate/terminal cancel also maps to existing explicit error contract.
    service_b = TaskService(settings, store_b, ApplicationRegistry(), EventPublisher(store_b))
    with pytest.raises(AppError) as exc:
        service_b.cancel_task(task_id)
    assert exc.value.code == "TASK_NOT_CANCELLABLE"
    assert store_a.get_task(task_id).status == TaskStatus.COMPLETED


@pytest.mark.parametrize("terminal", [TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED])
def test_terminal_tasks_are_never_recancelled(tmp_path, terminal):
    database_url = f"sqlite:///{(tmp_path / f'phase9-{terminal.value.lower()}.sqlite3').as_posix()}"
    settings = make_settings(database_url=database_url)
    store = SqliteStore(settings.database_url)
    task_id = f"task_phase9_{terminal.value.lower()}"
    store.create_task(_task(task_id), {}, {}, {})
    assert store.claim_queued_task(task_id, "2026-01-01T00:00:00Z", owner_id="worker_t", lease_seconds=60) is not None
    store.set_task_status(task_id, terminal, currentStage=terminal.value, progress=None)
    before = store.get_task(task_id)
    cancelled, previous = store.request_cancel(task_id)
    assert cancelled is None and previous == terminal
    after = store.get_task(task_id)
    assert after.status == terminal
    assert after.finishedAt == before.finishedAt


def test_sqlite_session_mutator_exception_rolls_back_pending_state(tmp_path):
    database_url = f"sqlite:///{(tmp_path / 'phase9-rollback.sqlite3').as_posix()}"
    settings = make_settings(database_url=database_url)
    store = SqliteStore(settings.database_url)
    sid = "phase9_rollback_session"
    original = {
        "draft": {"regionId": "region_a"},
        "pendingConfirmation": {"token": "confirm_before", "regionId": "region_a", "expiresAt": time.time() + 60},
    }
    store.mutate_agent_session(sid, lambda session: session.update(original))
    before = store.get_agent_session(sid)

    def broken_mutate(session: dict) -> None:
        session["pendingConfirmation"] = None
        session["draft"] = {"regionId": "region_broken"}
        raise RuntimeError("simulated transaction failure")

    with pytest.raises(RuntimeError, match="simulated transaction failure"):
        store.mutate_agent_session(sid, broken_mutate)
    assert store.get_agent_session(sid) == before
    assert store.get_agent_session(sid)["pendingConfirmation"]["token"] == "confirm_before"


def test_sqlite_task_update_mutator_exception_rolls_back_terminal_state(tmp_path):
    database_url = f"sqlite:///{(tmp_path / 'phase9-task-rollback.sqlite3').as_posix()}"
    settings = make_settings(database_url=database_url)
    store = SqliteStore(settings.database_url)
    task_id = "task_phase9_task_rollback"
    store.create_task(_task(task_id), {}, {}, {})

    def broken_update(task: TaskRecord) -> None:
        task.status = TaskStatus.COMPLETED
        raise RuntimeError("simulated task transaction failure")

    with pytest.raises(RuntimeError, match="simulated task transaction failure"):
        store.update_task(task_id, broken_update)
    assert store.get_task(task_id).status == TaskStatus.QUEUED
