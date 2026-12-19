"""P1-2：ToolLoop 必须执行统一耗时/token 预算（模型前后、工具前后、累计、SSE 错误、取消信号）。"""

from __future__ import annotations

import time

import pytest
from langchain_core.messages import AIMessage

from app.agent.conversation.budget import AgentTurnCancelled
from tests.api.test_agent_chat_stream import _read_stream
from tests.api.test_agent_tool_loop import _install_fake_loop


def _chat(client, **body):
    resp = client.post("/api/v1/agent/chat", json=body)
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def _usage(total: int) -> dict[str, int]:
    return {"input_tokens": total // 2, "output_tokens": total - total // 2, "total_tokens": total}


class _UsageBound:
    def __init__(self, usage: int = 60):
        self.invocations: list[list] = []
        self.usage = usage

    def invoke(self, messages):
        self.invocations.append(list(messages))
        tools = [m for m in messages if getattr(m, "type", "") == "tool"]
        if len(tools) >= 2:
            return AIMessage(content="已根据工具结果完成说明。", usage_metadata=_USAGE_SMALL)
        return AIMessage(
            content="",
            tool_calls=[{"name": "list_recent_tasks", "args": {"limit": 2}, "id": "call_list", "type": "tool_call"}],
            usage_metadata=_USAGE_SMALL if self.usage is None else _usage(self.usage),
        )


_USAGE_SMALL = {"input_tokens": 5, "output_tokens": 5, "total_tokens": 10}


def test_loop_token_budget_stops_after_model_call_and_records_actual_usage(client, monkeypatch):
    container = client.app.state.container
    bound = _UsageBound(usage=60)
    _install_fake_loop(container, bound)
    monkeypatch.setattr(container.settings, "agent_max_tokens_per_turn", 50)
    data = _chat(client, sessionId="loop_budget_tokens", message="查看最近任务")
    assert data["supported"] is False and data["taskCreated"] is None
    codes = [e["data"]["code"] for e in data["uiEvents"] if e["type"] == "error_card"]
    assert "AGENT_TOKEN_BUDGET_EXCEEDED" in codes
    assert data["budget"]["tokenUsage"]["total_tokens"] == 60
    assert data["budget"]["maxTokensPerTurn"] == 50
    assert len(bound.invocations) == 1  # 模型返回后立即停止，不再执行工具或第二轮调用


def test_loop_token_budget_accumulates_across_multiple_model_calls(client, monkeypatch):
    container = client.app.state.container
    bound = _UsageBound(usage=60)
    _install_fake_loop(container, bound)
    monkeypatch.setattr(container.settings, "agent_max_tokens_per_turn", 100)
    data = _chat(client, sessionId="loop_budget_accum", message="查看最近任务")
    assert data["supported"] is False and data["taskCreated"] is None
    codes = [e["data"]["code"] for e in data["uiEvents"] if e["type"] == "error_card"]
    assert "AGENT_TOKEN_BUDGET_EXCEEDED" in codes
    assert data["budget"]["tokenUsage"]["total_tokens"] == 120
    assert len(bound.invocations) == 2  # 第二轮模型返回后超过累计预算，不再继续


def test_loop_time_budget_checked_after_model_call(client, monkeypatch):
    container = client.app.state.container

    class SlowBound(_UsageBound):
        def invoke(self, messages):
            self.invocations.append(list(messages))
            time.sleep(0.08)
            return AIMessage(content="模型回复", usage_metadata=_USAGE_SMALL)

    bound = SlowBound()
    _install_fake_loop(container, bound)
    monkeypatch.setattr(container.settings, "agent_turn_timeout_seconds", 0.05)
    data = _chat(client, sessionId="loop_budget_time", message="查看最近任务")
    assert data["supported"] is False and data["taskCreated"] is None
    codes = [e["data"]["code"] for e in data["uiEvents"] if e["type"] == "error_card"]
    assert "AGENT_TIME_BUDGET_EXCEEDED" in codes
    assert len(bound.invocations) == 1
    assert data["budget"]["tokenUsage"]["total_tokens"] == 10


def test_loop_time_budget_checked_after_tool_execution(client, monkeypatch):
    container = client.app.state.container
    loop = container.agent_chat.agent_loop
    original = loop._list_recent_tasks

    def slow_list(limit: int = 5):
        time.sleep(0.08)
        return original(limit)

    monkeypatch.setattr(loop, "_list_recent_tasks", slow_list)
    bound = _UsageBound(usage=None)
    _install_fake_loop(container, bound)
    monkeypatch.setattr(container.settings, "agent_turn_timeout_seconds", 0.05)
    data = _chat(client, sessionId="loop_budget_tool_time", message="查看最近任务")
    assert data["supported"] is False and data["taskCreated"] is None
    codes = [e["data"]["code"] for e in data["uiEvents"] if e["type"] == "error_card"]
    assert "AGENT_TIME_BUDGET_EXCEEDED" in codes
    assert len(bound.invocations) == 1  # 工具执行后检查到超时，不再进入第二轮模型调用
    assert data["budget"]["toolCallsUsed"] == 1
    assert data["budget"]["tokenUsage"]["total_tokens"] == 10


def test_loop_stream_returns_budget_error_event(client, monkeypatch):
    container = client.app.state.container
    bound = _UsageBound(usage=60)
    _install_fake_loop(container, bound)
    monkeypatch.setattr(container.settings, "agent_max_tokens_per_turn", 50)
    events = _read_stream(client, {"sessionId": "loop_budget_stream", "message": "查看最近任务"})
    names = [name for name, _ in events]
    assert names[-1] == "agent_error" and "agent_result" not in names
    assert events[-1][1]["code"] == "AGENT_TOKEN_BUDGET_EXCEEDED"
    assert len(bound.invocations) == 1


def test_loop_supports_cancel_signal_before_model_invocation(client):
    container = client.app.state.container
    loop = container.agent_chat.agent_loop
    called: list[int] = []

    def cancel_check():
        called.append(1)
        raise AgentTurnCancelled()

    class NeverBound:
        def invoke(self, messages):  # pragma: no cover
            raise AssertionError("cancel signal must stop before model invocation")

    class FakeLLM:
        def bind_tools(self, tools):
            return NeverBound()

    loop.available = True
    loop._build_llm = lambda: FakeLLM()  # type: ignore[method-assign]
    with pytest.raises(AgentTurnCancelled) as info:
        loop.run(prompt="查看最近任务", history=[], run_workflow=lambda _: {}, cancel_check=cancel_check)
    assert info.value.code == "AGENT_CANCELLED"
    assert called and info.value.token_usage == {} and info.value.tool_calls == 0
