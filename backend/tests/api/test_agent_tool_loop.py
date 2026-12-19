"""阶段 21：LLM 自主 tool-calling 多步循环 + 任务查询/比较工具。"""

from __future__ import annotations

import json

from langchain_core.messages import AIMessage

from tests.api.test_agent_chat import _fake_district
from tests.conftest import create_task, draw_region, wait_task


def _chat(client, **body):
    resp = client.post("/api/v1/agent/chat", json=body)
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


class _BoundBase:
    def __init__(self):
        self.invocations: list[list] = []

    def invoke(self, messages):
        self.invocations.append(list(messages))
        return self._next(messages)


def _tool_messages(messages):
    return [m for m in messages if getattr(m, "type", "") == "tool"]


def _install_fake_loop(container, bound) -> None:
    class _FakeLLM:
        def bind_tools(self, tools):
            # 验证工具确实以函数 schema 绑定给 LLM（真实路径由 ChatOpenAI.bind_tools 生成）
            assert {"analysis_run_workflow", "list_recent_tasks", "get_task_status", "get_task_result_summary", "compare_analysis_tasks", "compare_what_if_scenarios"} <= {t.name for t in tools}
            return bound

    loop = container.agent_chat.agent_loop
    loop.available = True
    loop._build_llm = lambda: _FakeLLM()  # type: ignore[method-assign]


def test_llm_loop_can_chain_list_tasks_then_get_result_summary(client):
    container = client.app.state.container
    region_id = draw_region(client)
    task_id = create_task(client, region_id, prompt="查询用的已完成任务，推荐 2 家，半径 800 米", data_mode="MOCK", analysis_config={"newFacilityCount": {"value": 2, "source": "USER_EXPLICIT"}})
    assert wait_task(client, task_id, timeout=30)["status"] == "COMPLETED"

    class QueryBound(_BoundBase):
        def _next(self, messages):
            tools = _tool_messages(messages)
            if len(tools) == 0:
                return AIMessage(content="", tool_calls=[{"name": "list_recent_tasks", "args": {"limit": 5}, "id": "call_list", "type": "tool_call"}])
            if len(tools) == 1:
                # 第一步只拿最近任务列表，第二步把观察到的 taskId 用于查询结果摘要
                return AIMessage(content="", tool_calls=[{"name": "get_task_result_summary", "args": {"task_id": task_id}, "id": "call_result", "type": "tool_call"}])
            payload = json.loads(tools[-1].content)
            assert payload["ok"] is True and payload["taskId"] == task_id
            return AIMessage(content=f"最近的已完成为 {task_id}，总面积覆盖率与优化结果已从任务结果读取。")

    bound = QueryBound()
    _install_fake_loop(container, bound)
    data = _chat(client, sessionId="loop_query", message="查看最近任务的结果")
    assert data["parseSource"] == "LLM_AGENT" and data["supported"] is True
    assert data["taskCreated"] is None and data["regionError"] is None and data["draft"] is None
    assert task_id in data["reply"] and "已完成" in data["reply"]
    trace = data["turnAudit"]["agentLoop"]
    assert trace["toolCalls"] == 2 and trace["steps"] == 3 and trace["status"] == "PASSED"
    assert [c["tool"] for c in trace["calls"]] == ["list_recent_tasks", "get_task_result_summary"]
    assert all(c["status"] == "SUCCESS" for c in trace["calls"])
    assert trace["calls"][1]["arguments"]["task_id"] == task_id
    assert data["budget"]["loopToolCalls"] == 2
    assert len(bound.invocations) == 3
    # 第二轮 invoke 的上下文里确实有第一轮工具结果（tool_call_id 对应），不是伪造的第二步
    assert any(getattr(m, "type", "") == "tool" and getattr(m, "tool_call_id", "") == "call_list" for m in bound.invocations[1])


def test_llm_loop_calls_analysis_workflow_tool_and_creates_real_task(client, monkeypatch):
    container = client.app.state.container
    _fake_district(container)

    class WorkflowBound(_BoundBase):
        def _next(self, messages):
            tools = _tool_messages(messages)
            if len(tools) == 0:
                return AIMessage(content="", tool_calls=[{"name": "analysis_run_workflow", "args": {}, "id": "call_workflow", "type": "tool_call"}])
            payload = json.loads(tools[-1].content)
            assert payload["ok"] is True and payload["taskId"] is None and payload["canConfirm"] is True
            return AIMessage(content="已通过分析工作流生成待确认草稿，请确认后开始分析。")

    bound = WorkflowBound()
    _install_fake_loop(container, bound)
    data = _chat(client, sessionId="loop_analysis", message="分析深圳市南山区药店覆盖", dataMode="MOCK")
    assert data["taskCreated"] is None and data["canConfirm"] is True
    assert data["confirmationToken"].startswith("confirm_")
    assert data["turnAudit"]["agentLoop"]["toolCalls"] == 1
    assert data["turnAudit"]["agentLoop"]["calls"][0]["tool"] == "analysis_run_workflow"
    assert data["turnAudit"]["agentLoop"]["calls"][0]["status"] == "SUCCESS"
    assert data["parameters"]["newFacilityCount"]["source"] == "AUTO_ESTIMATED"
    confirmed = _chat(client, sessionId="loop_analysis", confirm=True, dataMode="MOCK", confirmationToken=data["confirmationToken"])
    task = confirmed["taskCreated"]
    assert task is not None and task["taskId"].startswith("task_")
    final = wait_task(client, task["taskId"], timeout=30)
    assert final["status"] == "COMPLETED", final.get("error")


def test_task_query_and_compare_tools_return_deterministic_persisted_evidence(client):
    container = client.app.state.container
    region_id = draw_region(client)
    task_id = create_task(client, region_id, prompt="对比工具测试任务，推荐 2 家，半径 800 米", data_mode="MOCK", analysis_config={"newFacilityCount": {"value": 2, "source": "USER_EXPLICIT"}})
    assert wait_task(client, task_id, timeout=30)["status"] == "COMPLETED"
    loop = container.agent_chat.agent_loop
    listed = loop._list_recent_tasks(5)  # noqa: SLF001
    assert listed["ok"] and any(t["taskId"] == task_id for t in listed["tasks"])
    status = loop._get_task_status(task_id)  # noqa: SLF001
    assert status["ok"] and status["status"] == "COMPLETED" and status["resultReady"] is True
    summary = loop._result_summary(task_id)  # noqa: SLF001
    assert summary["ok"] is True and summary["taskId"] == task_id
    assert summary["coverage"] and summary["optimization"]["hasSolution"] is True
    assert any(ds["dataMode"] == "MOCK" for ds in summary["datasets"])
    comparison = loop._compare_tasks([task_id, task_id])  # noqa: SLF001
    assert comparison["ok"] and comparison["count"] == 2
    assert comparison["tasks"][0]["optimizationStatus"] == summary["optimization"]["status"]
    what_if = loop._compare_what_if(task_id)  # noqa: SLF001
    assert what_if["ok"] and what_if["count"] >= 1
    assert all("facilityCount" in s and "coverageRatioAfter" in s for s in what_if["scenarios"])
    missing = loop._result_summary("task_missing")  # noqa: SLF001
    assert missing["ok"] is False and missing["error"] == "TASK_NOT_FOUND"


def test_llm_loop_reflection_verifier_rejects_fabricated_task_id_and_gets_corrected(client):
    container = client.app.state.container

    class FabricatingBound(_BoundBase):
        def _next(self, messages):
            tools = _tool_messages(messages)
            if len(tools) == 0:
                return AIMessage(content="", tool_calls=[{"name": "list_recent_tasks", "args": {"limit": 5}, "id": "call_list_bad", "type": "tool_call"}])
            reflected = any(
                getattr(m, "type", "") == "system" and "自检发现问题" in str(getattr(m, "content", ""))
                for m in messages
            )
            if reflected:
                return AIMessage(content="更正：当前没有可引用的真实任务 ID，不能编造任务。")
            return AIMessage(content="任务 task_fake999 已完成，覆盖率 99%。")

    bound = FabricatingBound()
    _install_fake_loop(container, bound)
    data = _chat(client, sessionId="loop_reflection", message="查看最近任务的结果")
    assert data["parseSource"] == "LLM_AGENT"
    assert "没有可引用" in data["reply"] and "task_fake999" not in data["reply"]
    trace = data["turnAudit"]["agentLoop"]
    assert trace["reflections"] == 1 and trace["steps"] == 3
    assert trace["toolCalls"] == 1
