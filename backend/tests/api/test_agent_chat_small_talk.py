"""寒暄/问候（hello/你好）快速回应：友好回复、不落澄清、不改草稿、不创建任务；流式同样正常。"""

from __future__ import annotations

from app.schemas.agent import AgentChatResponse
from tests.api.test_agent_chat import _fake_district
from tests.api.test_agent_chat_stream import _read_stream
from tests.conftest import wait_task


def _chat(client, **body):
    resp = client.post("/api/v1/agent/chat", json=body)
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    AgentChatResponse.model_validate(data)
    return data


def test_hello_returns_friendly_reply_without_clarification_or_task(client):
    for message in ("hello", "Hello!", "你好", "hi~"):
        data = _chat(client, sessionId=f"greet_{message}", message=message)
        assert data["supported"] is True and data["parseSource"] == "SMALL_TALK"
        assert "城域智脑" in data["reply"] and "深圳市南山区" in data["reply"]
        assert data["needsRegion"] is False and data["needsClarification"] is False
        assert data["clarifications"] == [] and data["regionError"] is None
        assert data["regionResolved"] is None and data["taskCreated"] is None
        assert data["skillCalls"] == [] and data["plannedSkills"] == []
        assert [event["type"] for event in data["uiEvents"]] == ["agent_text"]
        assert data["turnAudit"]["parseSource"] == "SMALL_TALK"
        assert data["turnAudit"]["llm"]["skipped"] is True and data["turnAudit"]["llm"]["attempts"] == 0
        assert data["budget"]["elapsedMs"] >= 0


def test_greeting_preserves_existing_session_draft_and_does_not_create_task(client):
    container = client.app.state.container
    _fake_district(container)
    sid = "greet_keep_draft"
    first = _chat(client, sessionId=sid, message="分析深圳市南山区药店覆盖，推荐 2 家，服务半径 800 米")
    assert first["canConfirm"] is True and first["draft"]["regionId"]
    hello = _chat(client, sessionId=sid, message="hello!")
    assert hello["parseSource"] == "SMALL_TALK" and hello["taskCreated"] is None and hello["draft"] is None
    # 寒暄没有修改草稿：仍可直接确认并创建任务（真正调用 back-end 校验）
    confirmed = _chat(client, sessionId=sid, confirm=True, dataMode="MOCK", confirmationToken=first["confirmationToken"])
    task = confirmed["taskCreated"]
    assert task is not None and task["taskId"].startswith("task_")
    assert wait_task(client, task["taskId"])["status"] == "COMPLETED"


def test_greeting_stream_emits_progress_and_result_error_free(client):
    events = _read_stream(client, {"sessionId": "greet_stream", "message": "hello"})
    names = [name for name, _ in events]
    assert names[0] == "agent_progress" and names[-1] == "agent_result"
    assert "agent_error" not in names
    progress = [data for name, data in events if name == "agent_progress"]
    assert progress[0]["node"] == "start" and progress[0]["status"] == "started"
    final = events[-1][1]
    AgentChatResponse.model_validate(final)
    assert final["parseSource"] == "SMALL_TALK" and final["supported"] is True
    assert "城域智脑" in final["reply"] and final["taskCreated"] is None
    assert final["needsClarification"] is False and final["needsRegion"] is False
    assert [event["type"] for event in final["uiEvents"]] == ["agent_text"]
