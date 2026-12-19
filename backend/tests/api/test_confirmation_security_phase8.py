"""Phase 8: fail-closed confirmationToken contract and atomic one-time consumption."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

from app.application.agent_dto import AgentChatRequest
from app.application.agent_session_service import AgentSessionService
from app.core.exceptions import AppError
from app.infrastructure.sqlite_store import SqliteStore
from tests.api.test_agent_chat import _fake_district
from tests.conftest import make_settings, wait_task


def _chat(client, **body):
    resp = client.post("/api/v1/agent/chat", json=body)
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def _error_codes(data):
    return [event["data"]["code"] for event in data["uiEvents"] if event["type"] == "error_card" and event.get("data")]


def _prepare_draft(client, sid: str):
    _fake_district(client.app.state.container)
    first = _chat(client, sessionId=sid, message="分析深圳市南山区药店覆盖，推荐 2 家，服务半径 800 米", dataMode="MOCK")
    assert first["canConfirm"] is True and first["taskCreated"] is None
    assert first["confirmationToken"].startswith("confirm_")
    return first


def test_missing_null_empty_and_whitespace_tokens_fail_closed_and_keep_pending_for_retry(client):
    container = client.app.state.container
    sid = "phase8_missing_token"
    first = _prepare_draft(client, sid)
    token = first["confirmationToken"]
    before_pending = container.store.get_agent_session(sid)["pendingConfirmation"]
    assert before_pending["token"] == token

    for label, extra in (
        ("missing", {}),
        ("null", {"confirmationToken": None}),
        ("empty", {"confirmationToken": ""}),
        ("whitespace", {"confirmationToken": "  \t  "}),
    ):
        before_tasks = len(container.store.list_tasks())
        response = _chat(client, sessionId=sid, confirm=True, dataMode="MOCK", **extra)
        assert response["supported"] is False, label
        assert response["taskCreated"] is None, label
        assert response.get("confirmationToken") is None, label
        assert "CONFIRMATION_REQUIRED" in _error_codes(response), label
        assert len(container.store.list_tasks()) == before_tasks, label
        after = container.store.get_agent_session(sid)
        assert after["pendingConfirmation"] == before_pending, label

    # Failed attempts neither consumed nor rotated the pending token: the valid token still works.
    confirmed = _chat(client, sessionId=sid, confirm=True, dataMode="MOCK", confirmationToken=token)
    task = confirmed["taskCreated"]
    assert task is not None and task["taskId"].startswith("task_")
    assert container.store.get_task(task["taskId"]) is not None
    assert container.store.get_agent_session(sid).get("pendingConfirmation") is None
    wait_task(client, task["taskId"], timeout=30)


def test_missing_token_prepare_turn_never_builds_confirmation_grant(client):
    container = client.app.state.container
    sid = "phase8_prepare_no_grant"
    first = _prepare_draft(client, sid)
    before_pending = container.store.get_agent_session(sid)["pendingConfirmation"]
    prepared = container.agent_chat._prepare_turn(  # noqa: SLF001 - direct unit assertion for internal grant state
        AgentChatRequest(sessionId=sid, confirm=True, dataMode="MOCK")
    )
    assert prepared["confirmation_requested"] is False
    assert prepared["confirmation_error"][0] == "CONFIRMATION_REQUIRED"
    assert not prepared.get("initial_state")
    assert container.store.get_agent_session(sid)["pendingConfirmation"] == before_pending
    assert first["confirmationToken"] == before_pending["token"]
    assert container.store.list_tasks() == []


def test_cross_session_token_is_rejected_without_consuming_victim_session(client):
    container = client.app.state.container
    first = _prepare_draft(client, "phase8_cross_a")
    other = _prepare_draft(client, "phase8_cross_b")
    before_pending = container.store.get_agent_session("phase8_cross_a")["pendingConfirmation"]
    response = _chat(
        client,
        sessionId="phase8_cross_a",
        confirm=True,
        dataMode="MOCK",
        confirmationToken=other["confirmationToken"],
    )
    assert response["supported"] is False and response["taskCreated"] is None
    assert "CONFIRMATION_INVALID" in _error_codes(response)
    assert container.store.get_agent_session("phase8_cross_a")["pendingConfirmation"] == before_pending
    assert container.store.list_tasks() == []
    confirmed = _chat(client, sessionId="phase8_cross_a", confirm=True, dataMode="MOCK", confirmationToken=first["confirmationToken"])
    assert confirmed["taskCreated"] is not None


def test_concurrent_confirmation_requests_only_one_creates_task(client):
    container = client.app.state.container
    sid = "phase8_concurrent"
    first = _prepare_draft(client, sid)
    token = first["confirmationToken"]
    barrier = threading.Barrier(2)

    def confirm():
        barrier.wait(timeout=10)
        return container.agent_chat.chat(
            AgentChatRequest(sessionId=sid, confirm=True, confirmationToken=token, dataMode="MOCK")
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: confirm(), range(2)))
    winners = [item for item in results if item.get("taskCreated")]
    losers = [item for item in results if not item.get("taskCreated")]
    assert len(winners) == 1 and len(losers) == 1
    assert "CONFIRMATION_REQUIRED" in _error_codes(losers[0])
    assert len(container.store.list_tasks()) == 1
    task_id = winners[0]["taskCreated"]["taskId"]
    assert container.store.get_task(task_id) is not None
    assert container.store.get_agent_session(sid).get("pendingConfirmation") is None
    wait_task(client, task_id, timeout=30)


def test_sqlite_atomic_consumption_allows_at_most_one_of_two_instances(tmp_path):
    database_url = f"sqlite:///{(tmp_path / 'confirmation-guard.sqlite3').as_posix()}"
    settings = make_settings(database_url=database_url)
    store_a = SqliteStore(settings.database_url)
    store_b = SqliteStore(settings.database_url)
    service_a = AgentSessionService(store_a)
    service_b = AgentSessionService(store_b)
    sid = "phase8_sqlite_concurrent"
    token = "confirm_sqlite_once"
    service_a.session_store.mutate_agent_session(
        sid,
        lambda session: session.update(
            {
                "draft": {"regionId": "region_sqlite"},
                "pendingConfirmation": {
                    "token": token,
                    "regionId": "region_sqlite",
                    "expiresAt": time.time() + 60,
                },
            }
        ),
    )
    barrier = threading.Barrier(2)

    def consume(service: AgentSessionService):
        barrier.wait(timeout=10)
        return service.consume_pending_confirmation(sid, token=token, region_id="region_sqlite")

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(consume, (service_a, service_b)))
    assert sum(1 for result in results if result.ok) == 1
    loser = next(result for result in results if not result.ok)
    assert loser.code == "CONFIRMATION_REQUIRED"
    winner = next(result for result in results if result.ok)
    assert winner.grant and winner.grant["token"] == token
    assert store_a.get_agent_session(sid)["pendingConfirmation"] is None
    assert store_b.get_agent_session(sid)["pendingConfirmation"] is None


def test_failed_task_creation_does_not_reactivate_consumed_token(client, monkeypatch):
    container = client.app.state.container
    sid = "phase8_task_failure"
    first = _prepare_draft(client, sid)

    def boom(**kwargs):
        raise AppError("AGENT_EXECUTION_FAILED", "模拟任务创建失败：执行器不可用", status_code=500)

    monkeypatch.setattr(container.task_service, "create_task", boom)
    failed = _chat(client, sessionId=sid, confirm=True, dataMode="MOCK", confirmationToken=first["confirmationToken"])
    assert failed["taskCreated"] is None
    pending = container.store.get_agent_session(sid).get("pendingConfirmation")
    assert pending is None or pending.get("token") != first["confirmationToken"]
    assert container.store.list_tasks() == []
    again = _chat(client, sessionId=sid, confirm=True, dataMode="MOCK", confirmationToken=first["confirmationToken"])
    assert again["taskCreated"] is None
    assert container.store.list_tasks() == []
