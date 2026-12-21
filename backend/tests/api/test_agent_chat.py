"""/agent/chat 阶段 1–2：最小 LangGraph 对话图、白名单区域/任务 Skill、多轮草稿与确认后任务创建测试。"""

from __future__ import annotations

import json

from app.agent.conversation.builder import CONVERSATION_NODE_NAMES
from app.agent.conversation.state import CONVERSATION_STATE_FIELDS
from app.core.exceptions import AppError
from app.providers.amap.client import DistrictResult, GeocodeResult
from app.schemas.agent import AgentChatResponse
from tests.conftest import draw_region, wait_task


def _fake_district(container, *, ambiguous_without_city: bool = False):
    calls: list[tuple] = []

    def fake_fetch_district(name, city=None, level="DISTRICT"):
        calls.append((name, city, level))
        if ambiguous_without_city and city is None:
            raise AppError(
                "REGION_NOT_FOUND",
                "行政区名称“南山区”不唯一，请提供 city 或上级城市以区分",
                {"candidates": ["南山区(440305)", "南山区(230404)"]},
                status_code=409,
            )
        return DistrictResult(
            name="南山区",
            adcode="440305",
            center_lng=113.930478,
            center_lat=22.533191,
            geometry={
                "type": "Polygon",
                "coordinates": [[[113.925, 22.525], [113.955, 22.525], [113.955, 22.545], [113.925, 22.545], [113.925, 22.525]]],
            },
            geometry_type="Polygon",
            level="district",
        )

    container.amap.fetch_district = fake_fetch_district
    return calls


def _fake_geocode(container):
    calls: list[tuple] = []

    def fake_geocode(address, city=None):
        calls.append((address, city))
        return GeocodeResult(
            longitude=113.930478,
            latitude=22.533191,
            coordinateSystem="GCJ02",
            formattedAddress="广东省深圳市南山区深圳大学",
            provider="AMAP",
            adcode="440305",
            city="深圳市",
            district="南山区",
            level="兴趣点",
        )

    container.amap.geocode = fake_geocode
    return calls


def _chat(client, **body):
    resp = client.post("/api/v1/agent/chat", json=body)
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert payload["success"] is True
    data = payload["data"]
    # 新接口的 data 必须严格通过公开 Pydantic 响应 schema，且整体可 JSON 序列化
    AgentChatResponse.model_validate(data)
    json.dumps(data, ensure_ascii=False)
    return data


def _event_types(data):
    return [event["type"] for event in data["uiEvents"]]


# --------------------------------------------------------------------------- graph / skill
def test_chat_uses_minimal_langgraph_and_whitelisted_region_skill(client):
    container = client.app.state.container
    calls = _fake_district(container)
    data = _chat(
        client,
        sessionId="chat_admin",
        message="分析深圳市南山区药店覆盖，推荐 3 家，服务半径 800 米",
    )
    assert data["supported"] is True
    assert data["workflow"]["graph"] == "agent_conversation"
    assert data["workflow"]["nodes"] == list(CONVERSATION_NODE_NAMES)
    assert CONVERSATION_NODE_NAMES == (
        "parse_intent",
        "extract_parameters",
        "resolve_region_intent",
        "resolve_parameters",
        "validate_parameters",
        "check_clarification",
        "plan_capabilities",
        "execute_tools",
    )
    assert data["parseSource"] == "RULE"
    assert data["regionResolved"]["regionType"] == "ADMINISTRATIVE"
    assert data["regionResolved"]["name"] == "南山区"
    assert data["regionResolved"]["city"] == "深圳市"
    assert data["regionResolved"]["coordinateSystem"] == "WGS84"
    assert data["regionResolved"]["sourceCoordinateSystem"] == "GCJ02"
    assert calls == [("南山区", "深圳市", "DISTRICT")]
    assert data["parameters"]["newFacilityCount"]["effectiveValue"] == 3
    assert data["parameters"]["newFacilityCount"]["source"] == "LLM_PARSED"
    assert data["parameters"]["serviceThresholdMeters"]["effectiveValue"] == 800.0
    assert data["canConfirm"] is True and data["needsClarification"] is False and data["needsRegion"] is False
    assert data["clarifications"] == []
    assert data["skillCalls"] and data["skillCalls"][0]["name"] == "region.resolve_administrative"
    assert data["skillCalls"][0]["status"] == "SUCCESS" and data["skillCalls"][0]["attempts"] == 1
    assert data["skillCalls"][0]["error"] is None
    assert data["workflow"]["parseSource"] == "RULE"
    assert _event_types(data) == ["region_resolved", "confirmation_required", "agent_text"]
    assert data["uiEvents"][0]["data"]["regionId"] == data["regionResolved"]["regionId"]
    assert "geometry" not in data["uiEvents"][0]["data"]  # uiEvent 轻量，不携带大 GeoJSON
    assert "已在地图上定位该区域" in data["reply"] and "开始分析" in data["reply"]
    assert data["draft"]["regionId"] == data["regionResolved"]["regionId"]
    assert len(container.store._tasks) == 0  # noqa: SLF001 - 阶段 1 绝不能创建任务


def test_chat_state_fields_are_serializable_contract_only():
    assert set(CONVERSATION_STATE_FIELDS) >= {
        "user_message",
        "context_parameters",
        "parsed_intent",
        "extracted_parameters",
        "region_intent",
        "region_resolved",
        "region_error",
        "parameter_values",
        "clarifications",
        "can_confirm",
        "reply",
        "ui_events",
        "draft",
    }
    joined = " ".join(CONVERSATION_STATE_FIELDS.values()).lower()
    for banned in ("geodataframe", "shapely", "geometry", "filehandle", "httpclient", "client"):
        # 字段名里允许无几何实例；只断言类型注解没有任何复杂对象类型
        assert banned not in joined, f"State 中出现禁止类型 {banned}: {CONVERSATION_STATE_FIELDS}"
    for declared in CONVERSATION_STATE_FIELDS.values():
        assert any(token in declared for token in ("str", "int", "float", "bool", "dict", "list", "None", "Any"))


def test_skill_registry_is_whitelist_with_schema_preconditions_and_audit(client):
    container = client.app.state.container
    registry = container.skills
    assert registry.names() == [
        "region.resolve_administrative",
        "region.resize_buffer",
        "region.resolve_address_buffer",
        "region.use_current_drawing",
        "region.resolve_user_location",
        "task.create_analysis",
        "map.locate_region",
        "data.fetch_pharmacy_poi",
        "data.fetch_roads",
        "data.fetch_waterways",
        "spatial.normalize",
        "coverage.euclidean",
        "environment.detect",
        "candidate.generate_and_score",
        "optimization.solve_mclp",
        "explanation.compose",
    ]
    described = registry.describe_all()
    assert described["registryVersion"] == "1.0.0"
    by_name = {item["name"]: item for item in described["skills"]}
    for name in registry.names():
        item = by_name[name]
        for field in (
            "version",
            "inputSchema",
            "outputSchema",
            "preconditions",
            "dataDependencies",
            "timeoutSeconds",
            "maxRetries",
            "retryPolicy",
            "riskLevel",
            "enabled",
        ):
            assert field in item, f"{name} 缺少 {field}"
        assert isinstance(item["inputSchema"], dict) and item["inputSchema"].get("type") == "object"
        assert isinstance(item["outputSchema"], dict)

    # 未注册工具必须被白名单拒绝，不执行任何逻辑
    unknown = registry.execute("shell.exec", {"command": "whoami"}, services=container.application_services, preconditions={"application_supported": True})
    assert unknown.status == "FAILED" and unknown.attempts == 0
    assert unknown.error and unknown.error["code"] == "SKILL_NOT_REGISTERED"

    # 输入 schema 校验（禁止未知字段 + 必填缺失）
    invalid = registry.execute("region.resolve_administrative", {"unexpected": "x"}, services=container.application_services, preconditions={"application_supported": True})
    assert invalid.status == "FAILED" and invalid.attempts == 0
    assert invalid.error and invalid.error["code"] == "SKILL_INPUT_INVALID"
    assert invalid.error["details"]["errors"]

    # 前置条件检查：无当前区域时 use_current_drawing 在执行 handler 前被拒绝
    check = registry.check("region.use_current_drawing", {"application_supported": True})
    assert check["satisfied"] is False and check["missing"] == ["current_region_available"]
    rejected = registry.execute(
        "region.use_current_drawing",
        {"regionId": "region_x"},
        services=container.application_services,
        preconditions={"application_supported": True},
    )
    assert rejected.status == "FAILED" and rejected.attempts == 0 and rejected.output is None
    assert rejected.error and rejected.error["code"] == "SKILL_PRECONDITION_FAILED"
    assert rejected.error["details"]["missing"] == ["current_region_available"]


# --------------------------------------------------------------------------- region ambiguity
def test_chat_district_ambiguity_asks_for_city_instead_of_guessing(client):
    container = client.app.state.container
    _fake_district(container, ambiguous_without_city=True)
    data = _chat(client, sessionId="chat_ambiguous", message="分析南山区药店覆盖，推荐 3 家，服务半径 800 米")
    assert data["supported"] is True
    assert data["regionResolved"] is None
    assert data["needsRegion"] is True
    assert data["regionError"]["code"] == "REGION_NOT_FOUND"
    assert "不唯一" in data["regionError"]["message"]
    assert "不会猜测默认城市" in data["regionError"]["message"]
    assert data["canConfirm"] is False
    assert data["skillCalls"][0]["name"] == "region.resolve_administrative"
    assert data["skillCalls"][0]["status"] == "FAILED"
    assert data["skillCalls"][0]["error"]["code"] == "REGION_NOT_FOUND"
    assert _event_types(data) == ["clarification_required", "agent_text"]
    assert data["uiEvents"][0]["data"]["scope"] == "region"
    assert data["draft"]["regionId"] is None
    assert len(container.store._regions) == 0  # noqa: SLF001 - 不得猜测城市产生区域


# --------------------------------------------------------------------------- address + multi-turn
def test_chat_address_buffer_and_multiturn_followups_use_session_draft(client):
    container = client.app.state.container
    geocode_calls = _fake_geocode(container)
    first = _chat(client, sessionId="chat_addr", message="在河南师范大学平原湖校区附近 3 公里内分析药店覆盖")
    assert first["regionIntent"]["type"] == "ADDRESS_BUFFER"
    assert first["regionIntent"]["address"] == "河南师范大学平原湖校区"
    assert first["regionResolved"]["regionType"] == "ADDRESS_BUFFER"
    assert first["regionResolved"]["radiusMeters"] == 3000.0
    assert geocode_calls == [("河南师范大学平原湖校区", None)]
    assert first["skillCalls"][0]["name"] == "region.resolve_address_buffer"
    assert first["skillCalls"][0]["status"] == "SUCCESS"
    assert first["parameters"]["serviceThresholdMeters"]["effectiveValue"] == 800.0
    assert first["parameters"]["serviceThresholdMeters"]["source"] == "APPLICATION_DEFAULT"
    # 阶段 17：未指定新增数量不再追问；按「区域面积配额法」自动评估（28.26 km² × 45% ÷ π×0.8² ≈ 6.33 → 7 家）
    assert first["parameters"]["newFacilityCount"]["effectiveValue"] == 7
    assert first["parameters"]["newFacilityCount"]["source"] == "AUTO_ESTIMATED"
    assert "自动评估" in first["parameters"]["newFacilityCount"]["validationMessage"]
    assert first["needsClarification"] is False
    assert first["clarifications"] == []
    # 即使新增数量由系统自动评估，创建任务也必须经过服务端待确认状态 + 用户确认
    assert first["taskCreated"] is None and first["canConfirm"] is True
    assert first["confirmationToken"].startswith("confirm_")
    assert _event_types(first) == ["region_resolved", "confirmation_required", "agent_text"]
    assert not any(call["name"] == "task.create_analysis" for call in first["skillCalls"])
    first_region_id = first["regionResolved"]["regionId"]
    confirmed = _chat(client, sessionId="chat_addr", confirm=True, dataMode="MOCK", confirmationToken=first["confirmationToken"])
    assert confirmed["taskCreated"] is not None and confirmed["taskCreated"]["taskId"].startswith("task_")
    assert wait_task(client, confirmed["taskCreated"]["taskId"], timeout=30)["status"] == "COMPLETED"

    # 多轮：不传 context/currentRegionId，仅 sessionId 沿用服务端草稿（区域 + 参数）
    second = _chat(client, sessionId="chat_addr", message="改成只分析现状")
    assert second["regionResolved"]["regionId"] == first_region_id
    assert second["regionIntent"]["type"] == "DRAWING_REFERENCE" or second["regionIntent"]["type"] == "NONE"
    assert second["skillCalls"][0]["name"] == "region.use_current_drawing"
    assert second["parameters"]["newFacilityCount"]["effectiveValue"] == 0
    assert second["parameters"]["newFacilityCount"]["source"] == "LLM_PARSED"
    assert second["parameters"]["serviceThresholdMeters"]["effectiveValue"] == 800.0
    assert second["needsClarification"] is False and second["canConfirm"] is True
    assert "仅分析现状" in second["reply"] and "开始分析" in second["reply"]
    assert _event_types(second) == ["region_resolved", "confirmation_required", "agent_text"]
    assert second["uiEvents"][1]["data"]["parameters"]["newFacilityCount"]["value"] == 0

    third = _chat(client, sessionId="chat_addr", message="推荐 2 家，把半径改成1000米")
    assert third["regionResolved"]["regionId"] == first_region_id
    assert third["parameters"]["newFacilityCount"]["effectiveValue"] == 2
    assert third["parameters"]["newFacilityCount"]["source"] == "LLM_PARSED"
    assert third["parameters"]["serviceThresholdMeters"]["effectiveValue"] == 1000.0
    assert third["parameters"]["serviceThresholdMeters"]["source"] == "LLM_PARSED"
    assert third["canConfirm"] is True
    assert len(geocode_calls) == 1  # 追问没有重新做地理编码/缓冲区，只读 existing region


def test_chat_bare_number_overrides_auto_estimated_count(client):
    container = client.app.state.container
    _fake_district(container)
    # 不带“分析/覆盖/推荐”等动作词：只补齐区域+阈值草稿，不触发自动开始
    first = _chat(client, sessionId="chat_bare", message="深圳市南山区，服务半径 800 米")
    assert first["needsClarification"] is False
    assert first["parameters"]["newFacilityCount"]["source"] == "AUTO_ESTIMATED"
    assert first["parameters"]["newFacilityCount"]["effectiveValue"] == 2  # 测试区域 6.84 km² × 45% ÷ π×0.8² ≈ 1.53 → 2
    assert first["canConfirm"] is True and first["taskCreated"] is None
    # 自动评估只是默认：用户用纯数量短回答“三家”可覆盖它，来源变为 LLM_PARSED（不静默覆盖用户）
    second = _chat(client, sessionId="chat_bare", message="三家")
    assert second["parameters"]["newFacilityCount"]["effectiveValue"] == 3
    assert second["parameters"]["newFacilityCount"]["source"] == "LLM_PARSED"
    assert second["needsClarification"] is False and second["canConfirm"] is True
    assert second["taskCreated"] is None
    assert second["regionResolved"]["regionId"] == first["regionResolved"]["regionId"]


# --------------------------------------------------------------------------- drawing reference
def test_chat_drawing_reference_uses_current_region_skill_and_followup(client):
    rid = draw_region(client)
    first = _chat(client, sessionId="chat_draw", message="用刚才画的区域重新跑，推荐 2 家药店", currentRegionId=rid)
    assert first["regionIntent"]["type"] == "DRAWING_REFERENCE"
    assert first["regionResolved"]["regionId"] == rid
    assert first["regionResolved"]["regionType"] == "USER_DRAWING"
    assert first["skillCalls"][0]["name"] == "region.use_current_drawing"
    assert first["skillCalls"][0]["status"] == "SUCCESS"
    assert first["parameters"]["newFacilityCount"]["effectiveValue"] == 2
    assert first["parameters"]["serviceThresholdMeters"]["source"] == "APPLICATION_DEFAULT"
    assert first["canConfirm"] is True
    assert "已锁定你绘制的区域" in first["reply"] and "顶点" in first["reply"]
    assert _event_types(first) == ["region_resolved", "confirmation_required", "agent_text"]

    second = _chat(client, sessionId="chat_draw", message="改成只分析现状")
    assert second["regionResolved"]["regionId"] == rid
    assert second["parameters"]["newFacilityCount"]["effectiveValue"] == 0
    assert second["canConfirm"] is True
    assert "已沿用当前区域" in second["reply"] or "已锁定你绘制的区域" in second["reply"]


def test_chat_drawing_reference_without_current_region_is_blocked_by_precondition(client):
    data = _chat(client, sessionId="chat_none", message="分析我刚才画的区域，推荐 2 家药店")
    assert data["supported"] is True
    assert data["regionResolved"] is None and data["needsRegion"] is True
    assert data["regionError"]["code"] == "DRAWING_REGION_MISSING"
    assert data["skillCalls"] and data["skillCalls"][0]["name"] == "region.use_current_drawing"
    assert data["skillCalls"][0]["status"] == "FAILED"
    assert data["skillCalls"][0]["error"]["code"] == "SKILL_PRECONDITION_FAILED"
    assert data["skillCalls"][0]["attempts"] == 0
    assert data["canConfirm"] is False
    assert _event_types(data) == ["clarification_required", "agent_text"]
    assert "还没有可指代的绘制" in data["reply"]


# --------------------------------------------------------------------------- governance / errors
def test_chat_invalid_parsed_threshold_needs_confirmation_not_defaulted(client):
    container = client.app.state.container
    _fake_district(container)
    data = _chat(client, sessionId="chat_bad", message="分析深圳市南山区药店覆盖，推荐 2 家，服务半径 10 米")
    bad = data["parameters"]["serviceThresholdMeters"]
    assert bad["validationStatus"] == "NEEDS_CONFIRMATION"
    assert bad.get("effectiveValue") is None
    assert "serviceThresholdMeters" in [f["parameterName"] for f in data["clarifications"]]
    assert data["needsClarification"] is True and data["canConfirm"] is False
    assert any(e["type"] == "clarification_required" and e["data"].get("scope") == "parameters" for e in data["uiEvents"])


def test_chat_invalid_explicit_context_value_is_rejected_not_defaulted(client):
    container = client.app.state.container
    _fake_district(container)
    data = _chat(
        client,
        sessionId="chat_explicit_bad",
        message="分析深圳市南山区药店覆盖，服务半径 800 米",
        context={"parameters": {"newFacilityCount": {"value": 99, "source": "USER_EXPLICIT"}}},
    )
    bad = data["parameters"]["newFacilityCount"]
    assert bad["source"] == "USER_EXPLICIT"
    assert bad["validationStatus"] == "INVALID"
    assert bad.get("effectiveValue") is None
    assert "newFacilityCount" in [f["parameterName"] for f in data["clarifications"]]
    assert data["needsClarification"] is True and data["canConfirm"] is False
    assert any("用户显式参数未通过校验" in str(f.get("reason")) for f in data["clarifications"])


# --------------------------------------------------------------------------- Phase 2: confirm -> task
def test_chat_confirm_creates_task_and_runs_existing_deterministic_pipeline(client):
    container = client.app.state.container
    _fake_district(container)
    prompt = "分析深圳市南山区药店覆盖，推荐 3 家，服务半径 800 米"
    first = _chat(client, sessionId="chat_confirm", message=prompt, dataMode="MOCK")
    assert first["canConfirm"] is True and first["taskCreated"] is None
    assert first["plannedSkills"] == [] and first["capabilityPlan"] == {}
    assert _event_types(first) == ["region_resolved", "confirmation_required", "agent_text"]
    region_id = first["regionResolved"]["regionId"]
    assert len(container.store._tasks) == 0  # noqa: SLF001 - 未确认绝不建任务

    confirmed = _chat(client, sessionId="chat_confirm", message="开始分析", dataMode="MOCK", confirmationToken=first["confirmationToken"])
    assert confirmed["parseSource"] == "CONFIRMATION"
    assert confirmed["canConfirm"] is False
    task = confirmed["taskCreated"]
    assert task and task["taskId"].startswith("task_") and task["status"] == "QUEUED"
    assert task["requestedDataMode"] == "MOCK" and task["sessionId"] == "chat_confirm"
    assert confirmed["plannedSkills"] == ["task.create_analysis"]
    assert confirmed["capabilityPlan"]["selected"] == ["task.create_analysis"]
    assert confirmed["capabilityPlan"]["checks"][0]["satisfied"] is True
    assert [call["name"] for call in confirmed["skillCalls"]] == ["region.use_current_drawing", "task.create_analysis"]
    assert confirmed["skillCalls"][-1]["status"] == "SUCCESS"
    assert _event_types(confirmed) == ["region_resolved", "task_created", "agent_text"]
    assert "confirmation_required" not in _event_types(confirmed)
    assert confirmed["uiEvents"][1]["data"]["taskId"] == task["taskId"]
    assert "创建分析任务" in confirmed["reply"] and task["taskId"] in confirmed["reply"]
    # 确认时未重新调用高德/LLM：技能只有复用当前区域 + 任务创建
    assert len(container.store._tasks) == 1  # noqa: SLF001

    final = wait_task(client, task["taskId"], timeout=30)
    assert final["status"] == "COMPLETED", final.get("error")
    assert final["regionId"] == region_id
    assert final["effectiveDataMode"] == "MOCK"
    assert final["userPrompt"] == prompt  # 确认回合不把“开始分析”写进任务需求
    params = final["parameters"]
    assert params["newFacilityCount"]["effectiveValue"] == 3 and params["newFacilityCount"]["source"] == "LLM_PARSED"
    assert params["serviceThresholdMeters"]["effectiveValue"] == 800.0 and params["serviceThresholdMeters"]["source"] == "LLM_PARSED"
    assert final["requestedDataMode"] == "MOCK"
    # 任务结果由既有任务图/结果接口提供（对话图只负责确认后创建任务）
    result = client.get(f"/api/v1/tasks/{task['taskId']}/result")
    assert result.status_code == 200
    assert result.json()["data"]["metrics"]["coverage"]["areaCoverageRatio"] >= 0


def test_chat_confirm_button_flag_without_message_accepts_matching_draft_context(client):
    container = client.app.state.container
    _fake_district(container)
    first = _chat(client, sessionId="chat_confirm_flag", message="分析深圳市南山区药店覆盖，推荐 3 家，服务半径 800 米")
    assert first["canConfirm"] is True
    confirmed = _chat(
        client,
        sessionId="chat_confirm_flag",
        confirm=True,  # 点击按钮：不需要 message；不能重新调用 LLM 解析“开始分析”
        dataMode="MOCK",
        confirmationToken=first["confirmationToken"],
        context={
            "regionId": first["regionResolved"]["regionId"],
            "parameters": {
                "newFacilityCount": {"value": 3, "source": "LLM_PARSED"},
                "serviceThresholdMeters": {"value": 800.0, "source": "LLM_PARSED"},
            },
        },
    )
    assert confirmed["parseSource"] == "CONFIRMATION"
    task = confirmed["taskCreated"]
    assert task and task["taskId"].startswith("task_")
    final = wait_task(client, task["taskId"], timeout=30)
    assert final["status"] == "COMPLETED", final.get("error")
    assert final["parameters"]["newFacilityCount"]["source"] == "LLM_PARSED"
    assert final["parameters"]["serviceThresholdMeters"]["effectiveValue"] == 800.0
    assert final["parameters"]["serviceThresholdMeters"]["source"] == "LLM_PARSED"
    assert final["userPrompt"] == "分析深圳市南山区药店覆盖，推荐 3 家，服务半径 800 米"


def test_chat_confirm_with_pending_clarification_does_not_create_task(client):
    container = client.app.state.container
    _fake_district(container)
    first = _chat(
        client,
        sessionId="chat_confirm_pending",
        message="分析深圳市南山区药店覆盖",
        dataMode="MOCK",
        context={"parameters": {"serviceThresholdMeters": {"value": 999999, "source": "USER_EXPLICIT"}}},
    )
    assert first["needsClarification"] is True and first["canConfirm"] is False
    assert [field["parameterName"] for field in first["clarifications"]] == ["serviceThresholdMeters"]
    assert first["taskCreated"] is None

    attempted = _chat(client, sessionId="chat_confirm_pending", message="开始分析", dataMode="MOCK")
    assert attempted["supported"] is False
    assert attempted["taskCreated"] is None
    assert attempted["plannedSkills"] == [] and attempted["capabilityPlan"] == {}
    assert attempted["skillCalls"] == [] and attempted["canConfirm"] is False
    assert any(event["type"] == "error_card" and event["data"]["code"] == "CONFIRMATION_REQUIRED" for event in attempted["uiEvents"])
    assert attempted["parseSource"] == "ERROR"
    assert len(container.store._tasks) == 0  # noqa: SLF001 - 缺参确认不能建任务


def test_chat_confirmation_text_without_any_draft_does_not_create_task(client):
    container = client.app.state.container
    data = _chat(client, sessionId="chat_no_draft", message="开始分析", dataMode="MOCK")
    assert data["supported"] is False
    assert data["taskCreated"] is None and data["plannedSkills"] == []
    assert data["regionResolved"] is None and data["regionError"] is None
    assert data["parseSource"] == "ERROR"
    assert any(event["type"] == "error_card" and event["data"]["code"] == "CONFIRMATION_REQUIRED" for event in data["uiEvents"])
    assert len(container.store._tasks) == 0  # noqa: SLF001


def test_chat_task_creation_failure_is_reported_not_faked(client, monkeypatch):
    container = client.app.state.container
    _fake_district(container)
    first = _chat(client, sessionId="chat_task_fail", message="分析深圳市南山区药店覆盖，推荐 2 家，服务半径 800 米", dataMode="MOCK")
    assert first["canConfirm"] is True

    def boom(**kwargs):
        raise AppError("AGENT_EXECUTION_FAILED", "模拟任务创建失败：执行器不可用", status_code=500)

    monkeypatch.setattr(container.task_service, "create_task", boom)
    failed = _chat(client, sessionId="chat_task_fail", message="开始分析", dataMode="MOCK", confirmationToken=first["confirmationToken"])
    assert failed["taskCreated"] is None
    assert failed["canConfirm"] is False
    assert "创建分析任务失败" in failed["reply"] and "模拟任务创建失败" in failed["reply"]
    assert _event_types(failed) == ["region_resolved", "error_card", "agent_text"]
    assert failed["skillCalls"][-1]["name"] == "task.create_analysis"
    assert failed["skillCalls"][-1]["status"] == "FAILED"
    assert failed["skillCalls"][-1]["error"]["code"] == "AGENT_EXECUTION_FAILED"
    assert len(container.store._tasks) == 0  # noqa: SLF001


def test_chat_unsupported_industry_does_not_call_skill_or_create_task(client):
    container = client.app.state.container
    data = _chat(client, sessionId="chat_hosp", message="请分析南山区医院的服务覆盖情况，并推荐 3 家医院")
    assert data["supported"] is False
    assert data["regionResolved"] is None and data["canConfirm"] is False
    assert data["skillCalls"] == []
    assert _event_types(data) == ["error_card"]
    assert "仅支持药店" in data["reply"]
    assert len(container.store._tasks) == 0  # noqa: SLF001
    assert len(container.store._regions) == 0  # noqa: SLF001
