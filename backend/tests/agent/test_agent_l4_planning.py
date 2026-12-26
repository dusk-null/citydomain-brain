"""L4 规划能力测试：显式计划、失败诊断重规划、重复失败阻断、周边药店诊断。"""

from __future__ import annotations

import json
from types import SimpleNamespace

from langchain_core.messages import AIMessage, SystemMessage

from app.agent.tool_loop import AgentToolLoop
from app.agent.tool_schemas import AgentPlanOutput, PlanStep
from app.application.map_data_service import MapDataService
from app.spatial.coordinate.gcj02 import wgs84_to_gcj02
from tests.conftest import draw_region, make_settings


def _outcome_trace(outcome) -> dict:
    calls = outcome.tool_trace
    return {"calls": calls, "steps": outcome.steps, "toolCalls": outcome.tool_calls, "plan": outcome.plan, "replans": outcome.replans}


class _FakeBound:
    """按消息内容决定下一步：首次工具调用 → 工具返回后 → 最终回答。"""

    def __init__(self, script):
        self.script = script
        self.invocations: list[list] = []

    def invoke(self, messages):
        self.invocations.append(list(messages))
        return self.script(messages)


def test_explicit_plan_is_generated_injected_and_tracked_on_tool_loop(client):
    container = client.app.state.container
    loop: AgentToolLoop = container.agent_chat.agent_loop
    plan_invocations: list[list] = []

    class StructuredPlanner:
        def invoke(self, messages):
            plan_invocations.append(list(messages))
            plan = AgentPlanOutput(
                goal="查看最近任务",
                steps=[PlanStep(tool="list_recent_tasks", purpose="列出最近任务", expectedObservation="任务列表")],
                fallbackStrategy="若工具失败则说明原因，不编造任务",
            )
            raw = AIMessage(content="", usage_metadata={"input_tokens": 30, "output_tokens": 20, "total_tokens": 50})
            return {"parsed": plan, "raw": raw}

    plan_seen_in_loop: list[bool] = []

    class Bound:
        def invoke(self, messages):
            has_plan = any(
                isinstance(m, SystemMessage) and "本轮执行计划" in str(m.content) and "list_recent_tasks" in str(m.content)
                for m in messages
            )
            plan_seen_in_loop.append(has_plan)
            tools = [m for m in messages if getattr(m, "type", "") == "tool"]
            if not tools:
                return AIMessage(
                    content="",
                    tool_calls=[{"name": "list_recent_tasks", "args": {"limit": 3}, "id": "call_list", "type": "tool_call"}],
                )
            payload = json.loads(tools[-1].content)
            assert payload["ok"] is True
            return AIMessage(content="当前没有可引用的任务记录，不能编造任务。")

    class FakeLLM:
        def with_structured_output(self, schema, include_raw=False):
            assert schema is AgentPlanOutput and include_raw is True
            return StructuredPlanner()

        def bind_tools(self, tools):
            names = {t.name for t in tools}
            assert "diagnose_analysis_gap" in names
            return Bound()

    loop._build_llm = lambda model=None: FakeLLM()  # type: ignore[method-assign]
    outcome = loop.run(prompt="查看最近任务", history=[], run_workflow=lambda region_id: {})
    assert outcome is not None
    assert plan_invocations, "应先调用规划器生成计划"
    plan_text = "\n".join(str(getattr(m, "content", "")) for m in plan_invocations[0])
    assert "可用工具" in plan_text and "diagnose_analysis_gap" in plan_text and "查看最近任务" in plan_text
    assert plan_seen_in_loop == [True, True], "规划应与工具循环共享同一计划提示"
    plan = outcome.plan
    assert plan and plan["source"] == "LLM" and plan["promptVersion"] == "agent_plan_v1.0.0"
    assert plan["goal"] == "查看最近任务"
    assert plan["steps"][0]["tool"] == "list_recent_tasks" and plan["steps"][0]["status"] == "done"
    assert outcome.token_usage.get("total_tokens") == 50, "规划调用 token 应计入本轮预算"
    assert outcome.replans == []
    trace = _outcome_trace(outcome)
    assert trace["toolCalls"] == 1 and trace["calls"][0]["toolOk"] is True


def test_tool_failure_triggers_replan_and_blocks_repeated_failed_call(client):
    container = client.app.state.container
    loop: AgentToolLoop = container.agent_chat.agent_loop
    captured: dict[str, list] = {"replan_messages": []}

    class Bound:
        def __init__(self):
            self.calls = 0

        def invoke(self, messages):
            self.calls += 1
            replan_messages = [
                str(m.content)
                for m in messages
                if isinstance(m, SystemMessage) and "失败或返回 ok=false" in str(m.content)
            ]
            if replan_messages:
                captured["replan_messages"] = replan_messages
            tools = [m for m in messages if getattr(m, "type", "") == "tool"]
            if not tools:
                return AIMessage(
                    content="",
                    tool_calls=[{"name": "get_task_result_summary", "args": {"task_id": "task_missing"}, "id": "call_bad", "type": "tool_call"}],
                )
            last = json.loads(tools[-1].content)
            if last.get("error") == "REPEATED_FAILED_CALL":
                return AIMessage(content="任务查询失败：未找到该任务，未编造结果。")
            if len(tools) == 1:
                # 观察失败后换用其他只读工具重规划
                return AIMessage(
                    content="",
                    tool_calls=[{"name": "list_recent_tasks", "args": {"limit": 3}, "id": "call_list", "type": "tool_call"}],
                )
            return AIMessage(content="任务查询失败后改为查看最近任务，仍未找到可引用任务。")

    class FakeLLM:
        def bind_tools(self, tools):
            return Bound()

    loop._build_llm = lambda model=None: FakeLLM()  # type: ignore[method-assign]
    outcome = loop.run(prompt="查一下任务 task_missing 的结果", history=[], run_workflow=lambda region_id: {})
    assert outcome is not None
    assert outcome.plan is None, "规划器不可用时应回退 ReAct，不阻断"
    assert len(outcome.replans) == 1
    replan = outcome.replans[0]
    assert replan["failedTool"] == "get_task_result_summary" and replan["toTool"] == "list_recent_tasks"
    assert replan["status"] == "ATTEMPTED" and replan["failedError"] == "TASK_NOT_FOUND"
    assert captured["replan_messages"], "失败工具结果后应注入重规划提示"
    assert "get_task_result_summary" in captured["replan_messages"][0]
    assert "diagnose_analysis_gap" in captured["replan_messages"][0]
    calls = outcome.tool_trace
    assert [c["tool"] for c in calls] == ["get_task_result_summary", "list_recent_tasks"]
    assert calls[0]["toolOk"] is False and calls[0]["toolError"] == "TASK_NOT_FOUND"
    assert calls[1]["toolOk"] is True

    # 重复同一失败调用会被直接阻断，不重复执行
    class RepeatBound:
        def invoke(self, messages):
            tools = [m for m in messages if getattr(m, "type", "") == "tool"]
            if not tools:
                return AIMessage(
                    content="",
                    tool_calls=[{"name": "get_task_result_summary", "args": {"task_id": "task_missing"}, "id": "call_bad_1", "type": "tool_call"}],
                )
            if len(tools) == 1:
                return AIMessage(
                    content="",
                    tool_calls=[{"name": "get_task_result_summary", "args": {"task_id": "task_missing"}, "id": "call_bad_2", "type": "tool_call"}],
                )
            return AIMessage(content="任务查询失败，未找到任务，未编造结果。")

    class RepeatLLM:
        def bind_tools(self, tools):
            return RepeatBound()

    loop._build_llm = lambda model=None: RepeatLLM()  # type: ignore[method-assign]
    repeated = loop.run(prompt="再查一次 task_missing", history=[], run_workflow=lambda region_id: {})
    assert repeated is not None
    assert repeated.tool_calls == 1, "重复失败调用不应再次执行"
    assert len(repeated.tool_trace) == 2
    assert repeated.tool_trace[1]["error"] == "REPEATED_FAILED_CALL"
    assert repeated.tool_trace[1]["toolOk"] is False


def test_map_data_service_diagnoses_nearby_pharmacies_with_suggestion():
    center = (114.061, 35.299)
    # 目标药店在中心以东约 0.0065 经度（约 600m），高德返回 GCJ02 坐标
    w_lng, w_lat = 114.061 + 0.0065, 35.299
    g_lng, g_lat = wgs84_to_gcj02(w_lng, w_lat)
    calls: list[tuple[str, str]] = []

    class FakeAmap:
        def fetch_pois(self, keyword, bbox_gcj02, *, dataset_type="POI", max_pages=10):
            calls.append((keyword, dataset_type))
            features = []
            if keyword == "药店":
                features = [
                    {
                        "type": "Feature",
                        "geometry": {"type": "Point", "coordinates": [g_lng, g_lat]},
                        "properties": {"name": "测试大药房", "address": "测试路 1 号"},
                    }
                ]
            return SimpleNamespace(geojson={"type": "FeatureCollection", "features": features})

    service = MapDataService(make_settings(), FakeAmap(), None, None)
    result = service.diagnose_nearby_pharmacies(center, search_radius_m=3000.0)
    assert result["available"] is True and result["distanceType"] == "STRAIGHT_LINE_APPROXIMATE"
    assert result["nearest"]["name"] == "测试大药房"
    assert 560.0 <= result["nearest"]["distanceMeters"] <= 640.0
    expected_suggested = int(-(-result["nearest"]["distanceMeters"] // 100) * 100 + 100)
    assert result["suggestedRadiusMeters"] == expected_suggested and result["suggestedRadiusMeters"] >= 600
    assert all("诊断" not in w for w in result["warnings"])
    assert ("药店", "PHARMACY_DIAGNOSTIC_POI") in calls and ("药房", "PHARMACY_DIAGNOSTIC_POI") in calls

    class EmptyAmap:
        def fetch_pois(self, keyword, bbox_gcj02, *, dataset_type="POI", max_pages=10):
            return SimpleNamespace(geojson={"type": "FeatureCollection", "features": []})

    empty = MapDataService(make_settings(), EmptyAmap(), None, None).diagnose_nearby_pharmacies(center)
    assert empty["available"] is True and empty["nearest"] is None and empty["suggestedRadiusMeters"] is None
    assert any("未检索到药店" in w for w in empty["warnings"])

    class BrokenAmap:
        def fetch_pois(self, keyword, bbox_gcj02, *, dataset_type="POI", max_pages=10):
            raise RuntimeError("amap offline")

    broken = MapDataService(make_settings(), BrokenAmap(), None, None).diagnose_nearby_pharmacies(center)
    assert broken["available"] is False and broken["nearest"] is None
    assert any("周边药店检索" in w and "RuntimeError" in w for w in broken["warnings"])


def test_diagnose_tool_returns_actionable_recommendation_for_region(client):
    container = client.app.state.container
    region_id = draw_region(client)
    loop: AgentToolLoop = container.agent_chat.agent_loop
    called: dict = {}

    def fake_diagnose(center, *, search_radius_m=3000.0, **kwargs):
        called["center"] = center
        called["radius"] = search_radius_m
        return {
            "available": True,
            "centerWgs84": [center[0], center[1]],
            "searchedRadiusMeters": search_radius_m,
            "nearest": {"name": "医心堂大药房", "address": "测试街", "distanceMeters": 624.0},
            "nearestPharmacies": [{"name": "医心堂大药房", "address": "测试街", "distanceMeters": 624.0}],
            "suggestedRadiusMeters": 800,
            "dataSource": "AMAP_POI_DIAGNOSTIC",
            "distanceType": "STRAIGHT_LINE_APPROXIMATE",
            "warnings": [],
        }

    container.map_data.diagnose_nearby_pharmacies = fake_diagnose  # type: ignore[method-assign]
    result = loop._diagnose_analysis_gap(region_id=region_id, search_radius_m=2000.0)  # noqa: SLF001
    assert result["ok"] is True and result["regionId"] == region_id
    assert called["radius"] == 2000.0 and len(called["center"]) == 2
    assert result["nearest"]["name"] == "医心堂大药房" and result["suggestedRadiusMeters"] == 800
    assert "624" in result["recommendation"] and "800" in result["recommendation"]
    assert "不会自动创建任务" in result["recommendation"]
    missing = loop._diagnose_analysis_gap()  # noqa: SLF001
    assert missing["ok"] is False and missing["error"] == "REGION_ID_REQUIRED"


def test_attach_agent_loop_surfaces_plan_and_replans_in_turn_audit():
    from app.application.agent_chat_service import AgentChatService

    outcome = SimpleNamespace(
        final_text="ok",
        pipeline_response=None,
        tool_trace=[{"step": 1, "tool": "list_recent_tasks", "status": "SUCCESS", "toolOk": True}],
        llm_audit={"promptVersion": "agent_loop_v3.2.0", "validation": {"status": "PASSED"}, "fallbackReason": None},
        steps=2,
        tool_calls=1,
        token_usage={"total_tokens": 123},
        reflections=0,
        verification=None,
        plan={"goal": "查看任务", "steps": [{"step": 1, "tool": "list_recent_tasks", "status": "done"}]},
        replans=[{"failedTool": "get_task_result_summary", "toTool": "list_recent_tasks"}],
    )
    response: dict = {"turnAudit": {}, "budget": {}}
    AgentChatService._attach_agent_loop(response, outcome)  # noqa: SLF001
    trace = response["turnAudit"]["agentLoop"]
    assert trace["plan"]["goal"] == "查看任务"
    assert trace["replans"] == [{"failedTool": "get_task_result_summary", "toTool": "list_recent_tasks"}]
    assert trace["replanCount"] == 1 and trace["traceVersion"] == "agent_loop_v3.2.0"
    assert response["budget"]["loopSteps"] == 2 and response["budget"]["loopToolCalls"] == 1
    assert response["budget"]["tokenUsage"] == {"total_tokens": 123}
