"""阶段 6：对话失败模式/预算上限测试（澄清轮次、Token、耗时、工具调用、非法 State、流式失败事件）。"""

from __future__ import annotations

import time

from app.schemas.agent import AgentChatResponse, AgentChatStreamError
from tests.api.test_agent_chat import _fake_district
from tests.api.test_agent_chat_stream import _read_stream


def _chat(client, **body):
    resp = client.post("/api/v1/agent/chat", json=body)
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    AgentChatResponse.model_validate(data)
    return data


def _error_codes(data: dict) -> list[str]:
    return [event["data"]["code"] for event in data["uiEvents"] if event["type"] == "error_card" and event.get("data")]


def test_clarification_round_limit_returns_error_card_without_task(client, monkeypatch):
    container = client.app.state.container
    _fake_district(container)
    monkeypatch.setattr(container.settings, "agent_max_clarification_rounds", 2)
    # 阶段 17：缺 newFacilityCount 不再追问；用显式非法 radius 制造需要澄清的回合（持续存在于会话草稿）
    prompt = "分析深圳市南山区药店覆盖"  # 不在本轮 prompt 写半径，显式非法 threshold 才能进入澄清
    sid = "fail_clar_rounds"
    invalid_radius_context = {"parameters": {"serviceThresholdMeters": {"value": 999999, "source": "USER_EXPLICIT"}}}
    first = _chat(client, sessionId=sid, message=prompt, context=invalid_radius_context)
    assert first["needsClarification"] is True and first["taskCreated"] is None
    assert first["clarifications"][0]["parameterName"] == "serviceThresholdMeters"
    assert first["budget"]["clarificationRounds"] == 1
    second = _chat(client, sessionId=sid, message=prompt)
    assert second["needsClarification"] is True and second["taskCreated"] is None
    assert second["budget"]["clarificationRounds"] == 2

    blocked = _chat(client, sessionId=sid, message=prompt)
    assert blocked["supported"] is False and blocked["taskCreated"] is None
    assert "CLARIFICATION_LIMIT_EXCEEDED" in _error_codes(blocked)
    assert "上限" in blocked["reply"] and blocked["budget"]["errorCode"] == "CLARIFICATION_LIMIT_EXCEEDED"
    assert blocked["draft"] is None

    # 用户手动补齐参数后先重新生成确认卡（绕过旧澄清轮次），再显式确认创建任务（不是永久封死）
    region_id = first["regionResolved"]["regionId"]
    recovered = _chat(
        client,
        sessionId=sid,
        message="分析深圳市南山区药店覆盖",
        dataMode="MOCK",
        context={
            "regionId": region_id,
            "parameters": {
                "newFacilityCount": {"value": 0, "source": "USER_EXPLICIT"},
                "serviceThresholdMeters": {"value": 800, "source": "USER_EXPLICIT"},
            },
        },
    )
    assert recovered["supported"] is True and recovered["canConfirm"] is True and recovered["taskCreated"] is None
    assert recovered["confirmationToken"].startswith("confirm_")
    confirmed = _chat(
        client,
        sessionId=sid,
        confirm=True,
        dataMode="MOCK",
        confirmationToken=recovered["confirmationToken"],
    )
    assert confirmed["taskCreated"] is not None
    assert confirmed["taskCreated"]["taskId"].startswith("task_")
    assert any(event["type"] == "task_created" for event in confirmed["uiEvents"])


def test_token_budget_exceeded_returns_error_and_no_task(client, monkeypatch):
    container = client.app.state.container
    _fake_district(container)
    original = container.parser.parse

    def fake_parse(prompt: str, application_type: str = "PHARMACY"):
        outcome = original(prompt, application_type)
        outcome.source = "LLM"
        outcome.token_usage = {"input_tokens": 90, "output_tokens": 10, "total_tokens": 100}
        return outcome

    monkeypatch.setattr(container.parser, "parse", fake_parse)
    monkeypatch.setattr(container.settings, "agent_max_tokens_per_turn", 50)
    data = _chat(client, sessionId="fail_token_budget", message="分析深圳市南山区药店覆盖，推荐 2 家，服务半径 800 米")
    assert data["supported"] is False and data["taskCreated"] is None
    assert "AGENT_TOKEN_BUDGET_EXCEEDED" in _error_codes(data)
    assert "token" in data["reply"].lower()
    assert data["budget"]["maxTokensPerTurn"] == 50


def test_timeout_budget_returns_error_before_region_task(client, monkeypatch):
    container = client.app.state.container
    _fake_district(container)
    original = container.parser.parse

    def slow_parse(prompt: str, application_type: str = "PHARMACY"):
        time.sleep(0.12)
        return original(prompt, application_type)

    monkeypatch.setattr(container.parser, "parse", slow_parse)
    monkeypatch.setattr(container.settings, "agent_turn_timeout_seconds", 0.05)
    data = _chat(client, sessionId="fail_time_budget", message="分析深圳市南山区药店覆盖，推荐 2 家，服务半径 800 米")
    assert data["supported"] is False and data["taskCreated"] is None
    assert "AGENT_TIME_BUDGET_EXCEEDED" in _error_codes(data)
    assert data["regionResolved"] is None
    assert data["budget"]["maxElapsedSeconds"] == 0.05


def test_tool_call_limit_blocks_task_creation(client, monkeypatch):
    container = client.app.state.container
    _fake_district(container)
    first = _chat(client, sessionId="fail_tool_limit", message="分析深圳市南山区药店覆盖，推荐 2 家，服务半径 800 米")
    assert first["canConfirm"] is True
    monkeypatch.setattr(container.settings, "agent_max_tool_calls", 0)
    blocked = _chat(client, sessionId="fail_tool_limit", confirm=True, dataMode="MOCK", confirmationToken=first["confirmationToken"])
    assert blocked["taskCreated"] is None
    assert "TOOL_CALL_LIMIT_EXCEEDED" in _error_codes(blocked)
    assert not any(call.get("name") == "task.create_analysis" for call in blocked["skillCalls"])
    assert blocked["budget"]["toolCallsUsed"] == 0 and blocked["budget"]["maxToolCalls"] == 0


def test_invalid_state_returns_error_card_instead_of_fake_success(client, monkeypatch):
    container = client.app.state.container
    agent_chat = container.agent_chat

    def fake_invoke(state):
        return {"supported": True, "task_created": None, "draft": {"bad": object()}}

    monkeypatch.setattr(agent_chat.graph, "invoke", fake_invoke)
    resp = client.post("/api/v1/agent/chat", json={"sessionId": "fail_state", "message": "分析深圳市南山区药店覆盖"})
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    AgentChatResponse.model_validate(data)
    assert data["supported"] is False and data["taskCreated"] is None
    assert "AGENT_STATE_INVALID" in _error_codes(data)
    assert "状态校验失败" in data["reply"]


def test_stream_budget_and_execution_errors_emit_agent_error_not_result(client, monkeypatch):
    container = client.app.state.container
    _fake_district(container)
    original = container.parser.parse

    def fake_parse(prompt: str, application_type: str = "PHARMACY"):
        outcome = original(prompt, application_type)
        outcome.source = "LLM"
        outcome.token_usage = {"total_tokens": 999}
        return outcome

    monkeypatch.setattr(container.parser, "parse", fake_parse)
    monkeypatch.setattr(container.settings, "agent_max_tokens_per_turn", 10)
    events = _read_stream(client, {"sessionId": "fail_stream_budget", "message": "分析深圳市南山区药店覆盖，推荐 2 家，服务半径 800 米"})
    names = [name for name, _ in events]
    assert names[-1] == "agent_error" and "agent_result" not in names
    error = events[-1][1]
    AgentChatStreamError.model_validate(error)
    assert error["code"] == "AGENT_TOKEN_BUDGET_EXCEEDED" and "token" in error["message"].lower()

    # 执行器异常（非预算）→ 也必须是 agent_error 失败事件
    monkeypatch.setattr(container.settings, "agent_max_tokens_per_turn", 8000)
    agent_chat = container.agent_chat

    def broken_stream(state, stream_mode="updates"):
        raise RuntimeError("simulated graph failure")
        yield  # pragma: no cover

    monkeypatch.setattr(agent_chat.graph, "stream", broken_stream)
    events2 = _read_stream(client, {"sessionId": "fail_stream_error", "message": "分析深圳市南山区药店覆盖"})
    names2 = [name for name, _ in events2]
    assert names2[-1] == "agent_error" and "agent_result" not in names2
    error2 = events2[-1][1]
    AgentChatStreamError.model_validate(error2)
    assert error2["code"] == "AGENT_EXECUTION_FAILED"
