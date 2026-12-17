"""任务状态机、取消语义与事件注册表测试。"""

from __future__ import annotations

import pytest

from app.application.task_service import TaskService
from app.applications.registry import ApplicationRegistry
from app.domain.enums import ALLOWED_TRANSITIONS, TERMINAL_STATUSES, TaskStatus, can_transition
from app.domain.events import EVENT_TYPES, TERMINAL_EVENTS, new_event
from app.domain.task import TaskRecord
from app.infrastructure.events import EventPublisher
from app.infrastructure.store import InMemoryStore
from tests.conftest import make_settings


def test_terminal_states_have_no_outgoing_transitions():
    for status in (TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED):
        assert status in TERMINAL_STATUSES
        assert ALLOWED_TRANSITIONS[status] == frozenset()
        for target in TaskStatus:
            assert not can_transition(status, target)


@pytest.mark.parametrize(
    ("src", "dst"),
    [
        (TaskStatus.QUEUED, TaskStatus.RUNNING),
        (TaskStatus.QUEUED, TaskStatus.CANCELLED),
        (TaskStatus.RUNNING, TaskStatus.WAITING_CLARIFICATION),
        (TaskStatus.RUNNING, TaskStatus.COMPLETED),
        (TaskStatus.RUNNING, TaskStatus.FAILED),
        (TaskStatus.RUNNING, TaskStatus.CANCELLED),
        (TaskStatus.WAITING_CLARIFICATION, TaskStatus.QUEUED),
        (TaskStatus.WAITING_CLARIFICATION, TaskStatus.CANCELLED),
    ],
)
def test_valid_transitions(src, dst):
    assert can_transition(src, dst)


@pytest.mark.parametrize(
    ("src", "dst"),
    [
        (TaskStatus.QUEUED, TaskStatus.COMPLETED),
        (TaskStatus.QUEUED, TaskStatus.WAITING_CLARIFICATION),
        (TaskStatus.COMPLETED, TaskStatus.QUEUED),
        (TaskStatus.COMPLETED, TaskStatus.CANCELLED),
        (TaskStatus.FAILED, TaskStatus.RUNNING),
        (TaskStatus.CANCELLED, TaskStatus.QUEUED),
        (TaskStatus.WAITING_CLARIFICATION, TaskStatus.COMPLETED),
    ],
)
def test_invalid_transitions_rejected(src, dst):
    assert not can_transition(src, dst)


def _deps():
    settings = make_settings()
    store = InMemoryStore()
    publisher = EventPublisher(store)
    service = TaskService(settings, store, ApplicationRegistry(), publisher)
    return settings, store, publisher, service


def _task(task_id="task_x", status=TaskStatus.RUNNING):
    return TaskRecord(taskId=task_id, sessionId="s", threadId="t", regionId="r", status=status, requestedDataMode="MOCK")


def test_store_rejects_illegal_transition():
    store = InMemoryStore()
    store.create_task(_task(status=TaskStatus.COMPLETED), {})
    with pytest.raises(ValueError):
        store.set_task_status("task_x", TaskStatus.CANCELLED)


@pytest.mark.parametrize("status", [TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED])
def test_cancel_terminal_task_returns_TASK_NOT_CANCELLABLE_error(status):
    _, store, publisher, service = _deps()
    store.create_task(_task(status=status), {})
    with pytest.raises(Exception) as info:
        service.cancel_task("task_x")
    err = info.value
    assert err.code == "TASK_NOT_CANCELLABLE"
    assert err.status_code == 409
    # 状态不被改写，也不会发布取消事件
    assert store.get_task("task_x").status == status
    assert store.get_events("task_x") == []


def test_error_code_is_not_confused_with_status_value():
    assert "CANCELLED" in {s.value for s in TaskStatus}
    assert "TASK_NOT_CANCELLABLE" not in {s.value for s in TaskStatus}
    assert "TASK_NOT_CANCELLED" not in " ".join(EVENT_TYPES)


def test_cancel_active_task_sets_flag_and_cancelled_status_and_event():
    _, store, publisher, service = _deps()
    store.create_task(_task(status=TaskStatus.RUNNING), {})
    result = service.cancel_task("task_x")
    assert result == {"taskId": "task_x", "status": "CANCELLED"}
    assert store.get_task("task_x").status == TaskStatus.CANCELLED
    assert store.get_task("task_x").finishedAt is not None
    assert store.is_cancel_requested("task_x") is True
    events = store.get_events("task_x")
    assert [e.eventType for e in events] == ["task_cancelled"]
    # 再次取消终态：不可取消
    with pytest.raises(Exception) as info:
        service.cancel_task("task_x")
    assert info.value.code == "TASK_NOT_CANCELLABLE"


def test_cancel_unknown_task_is_task_not_found():
    _, _, _, service = _deps()
    with pytest.raises(Exception) as info:
        service.cancel_task("missing")
    assert info.value.code == "TASK_NOT_FOUND"
    assert info.value.status_code == 404


def test_waiting_clarification_can_be_cancelled():
    _, store, _, service = _deps()
    store.create_task(_task(status=TaskStatus.WAITING_CLARIFICATION), {})
    assert service.cancel_task("task_x")["status"] == "CANCELLED"


def test_event_registry_contains_contract_events():
    expected = {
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
    }
    assert expected <= set(EVENT_TYPES)
    assert TERMINAL_EVENTS == {"task_completed", "task_failed", "task_cancelled"}
    with pytest.raises(ValueError):
        new_event("task_x", "unknown_event", {})


def test_event_envelope_contract():
    event = new_event("task_1", "task_started", {"stage": "PARSING_INTENT"})
    data = event.model_dump(mode="json")
    assert set(data) == {"eventId", "taskId", "eventType", "timestamp", "data"}
    assert data["eventId"].startswith("evt_")
    assert data["taskId"] == "task_1"
    assert data["eventType"] == "task_started"
    assert data["timestamp"].endswith("Z")
