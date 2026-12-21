"""阶段 10：Planner 工具计划（Registry 驱动，明确实际执行 vs TaskExecutor 等价执行）。"""

from __future__ import annotations

from app.agent.conversation.planner import build_analysis_tool_plan
from app.agent.skills.region_skills import build_default_skill_registry
from tests.api.test_agent_chat import _fake_district
from tests.conftest import wait_task


def _chat(client, **body):
    resp = client.post("/api/v1/agent/chat", json=body)
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def test_confirm_capability_plan_lists_registry_tool_plan_for_full_analysis(client):
    container = client.app.state.container
    _fake_district(container)
    sid = "planner_full"
    first = _chat(client, sessionId=sid, message="分析深圳市南山区药店覆盖，推荐 2 家，服务半径 800 米")
    assert first["canConfirm"] is True and first["capabilityPlan"] == {}
    confirmed = _chat(client, sessionId=sid, confirm=True, dataMode="MOCK", confirmationToken=first["confirmationToken"])
    plan = confirmed["capabilityPlan"]
    assert plan["selected"] == ["task.create_analysis"]
    assert confirmed["plannedSkills"] == ["task.create_analysis"]
    assert plan["registryVersion"] == "1.0.0" and plan["registrySkillCount"] == 16
    assert "task.create_analysis" in plan["registeredSkills"] and "optimization.solve_mclp" in plan["registeredSkills"]
    assert plan["allRegisteredPreconditionsSatisfied"] is True and plan["executionMode"] == "CONVERSATION_PLUS_TASK_EXECUTOR"
    steps = plan["toolPlan"]
    assert [item["skill"] for item in steps] == [
        "task.create_analysis",
        "map.locate_region",
        "data.fetch_pharmacy_poi",
        "data.fetch_roads",
        "data.fetch_waterways",
        "spatial.normalize",
        "environment.detect",
        "coverage.euclidean",
        "candidate.generate_and_score",
        "optimization.solve_mclp",
        "explanation.compose",
    ]
    assert [item["step"] for item in steps] == list(range(1, 12))
    assert all(item["registered"] and item["enabled"] and item["satisfied"] and item["status"] == "planned" for item in steps)
    by_skill = {item["skill"]: item for item in steps}
    assert by_skill["task.create_analysis"]["execution"] == "conversation_planner"
    assert by_skill["task.create_analysis"]["invokedViaRegistry"] is True
    registry_executed = {"map.locate_region", "spatial.normalize", "environment.detect", "explanation.compose", "coverage.euclidean", "optimization.solve_mclp"}
    for name in plan["delegatedSkills"]:
        if name in registry_executed:
            assert by_skill[name]["execution"] == "task_executor_registry" and by_skill[name]["invokedViaRegistry"] is True
        else:
            assert by_skill[name]["execution"] == "task_executor_equivalent" and by_skill[name]["invokedViaRegistry"] is False
    assert len(plan["delegatedSkills"]) == 10 and plan["skippedSkills"] == []
    assert "尚未逐节点通过 SkillRegistry 调用" in plan["toolPlanNote"]
    assert "map.locate_region、spatial.normalize、environment.detect、coverage.euclidean、optimization.solve_mclp 与 explanation.compose 由 TaskExecutor 节点" in plan["toolPlanNote"]
    task = confirmed["taskCreated"]
    assert task is not None and wait_task(client, task["taskId"])["status"] == "COMPLETED"


def test_confirm_tool_plan_marks_candidate_and_mclp_skipped_for_coverage_only(client):
    container = client.app.state.container
    _fake_district(container)
    sid = "planner_coverage_only"
    first = _chat(client, sessionId=sid, message="分析深圳市南山区药店覆盖，推荐 2 家，服务半径 800 米")
    # Parameter changes must be their own draft-update turn (new preview + new token).
    edited = _chat(client, sessionId=sid, message="只分析现状", dataMode="MOCK")
    assert edited["canConfirm"] is True and edited["draft"]["parameters"]["newFacilityCount"]["value"] == 0
    assert edited["confirmationToken"] != first["confirmationToken"]
    confirmed = _chat(
        client,
        sessionId=sid,
        confirm=True,
        dataMode="MOCK",
        confirmationToken=edited["confirmationToken"],
    )
    assert confirmed["taskCreated"] is not None
    plan = confirmed["capabilityPlan"]
    by_skill = {item["skill"]: item for item in plan["toolPlan"]}
    for name in ("candidate.generate_and_score", "optimization.solve_mclp"):
        assert by_skill[name]["status"] == "skipped" and "newFacilityCount=0" in by_skill[name]["skipReason"]
        assert name not in plan["delegatedSkills"] and name in plan["skippedSkills"]
    assert plan["allRegisteredPreconditionsSatisfied"] is True and plan["selected"] == ["task.create_analysis"]
    assert "coverage.euclidean" in plan["delegatedSkills"] and "explanation.compose" in plan["delegatedSkills"]


def test_confirm_is_blocked_when_planned_registry_tool_missing(client, monkeypatch):
    container = client.app.state.container
    _fake_district(container)
    # 模拟 Registry 缺少计划内工具：Planner 必须拒绝进入 execute_tools
    monkeypatch.delitem(container.skills._skills, "data.fetch_roads")
    sid = "planner_missing_tool"
    first = _chat(client, sessionId=sid, message="分析深圳市南山区药店覆盖，推荐 2 家，服务半径 800 米")
    assert first["canConfirm"] is True
    blocked = _chat(client, sessionId=sid, confirm=True, dataMode="MOCK", confirmationToken=first["confirmationToken"])
    assert blocked["taskCreated"] is None and blocked["plannedSkills"] == []
    plan = blocked["capabilityPlan"]
    assert plan["selected"] == [] and plan["allRegisteredPreconditionsSatisfied"] is False
    assert "data.fetch_roads" in plan["rejected"] and "task.create_analysis" in plan["rejected"]
    codes = [event["data"].get("code") for event in blocked["uiEvents"] if event["type"] == "error_card"]
    assert "CAPABILITY_PLAN_REJECTED" in codes
    roads = next(item for item in plan["toolPlan"] if item["skill"] == "data.fetch_roads")
    assert roads["registered"] is False and roads["satisfied"] is False


def test_planner_tool_plan_detects_missing_registry_skill():
    registry = build_default_skill_registry()
    registry._skills.pop("data.fetch_roads", None)  # 模拟 Registry 缺少计划内工具（不应绕过 Registry 继续确认执行）
    state = {
        "region_resolved": {"regionId": "region_x"},
        "validation_passed": True,
        "parameter_values": {"newFacilityCount": {"effectiveValue": 2, "validationStatus": "VALID"}},
    }
    plan = build_analysis_tool_plan(state, registry)
    assert plan["allRegisteredPreconditionsSatisfied"] is False
    roads = next(item for item in plan["toolPlan"] if item["skill"] == "data.fetch_roads")
    assert roads["registered"] is False and roads["satisfied"] is False and roads["status"] == "planned"
    assert "data.fetch_roads" in plan["delegatedSkills"]
    assert len(plan["toolPlan"]) == 11
