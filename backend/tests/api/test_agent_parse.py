"""对话式 /agent/parse：区域意图解析（规则回退 + fake AMap）、先确认后建任务、仅现状覆盖流程。"""

from __future__ import annotations

from app.core.exceptions import AppError
from app.providers.amap.client import DistrictResult, GeocodeResult
from tests.conftest import draw_region, task_events, wait_task


def _fake_district(container):
    def fake_fetch_district(name, city=None, level="DISTRICT"):
        assert name == "南山区" and level == "DISTRICT"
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


def _fake_geocode(container):
    def fake_geocode(address, city=None):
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


def _parse(client, **body):
    resp = client.post("/api/v1/agent/parse", json=body)
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    return data


def _context_from_draft(data):
    draft = data["draft"]
    return {
        "regionId": draft.get("regionId"),
        "parameters": draft.get("parameters", {}),
        "clarificationFields": [f["parameterName"] for f in data.get("clarifications", [])],
    }


def test_agent_parse_admin_region_does_not_create_task_and_preserves_llm_source(client):
    container = client.app.state.container
    _fake_district(container)
    data = _parse(client, sessionId="s_admin", userPrompt="分析南山区药店覆盖，推荐 3 家，服务半径 800 米")
    assert data["supported"] is True
    region = data["regionResolved"]
    assert region["regionId"].startswith("region_")
    assert region["regionType"] == "ADMINISTRATIVE"
    assert region["name"] == "南山区"
    assert region["geometry"]["type"] in ("Polygon", "MultiPolygon")
    assert region["coordinateSystem"] == "WGS84" and region["sourceCoordinateSystem"] == "GCJ02"
    assert data["regionIntent"]["type"] == "ADMINISTRATIVE"
    assert data["regionIntent"]["name"] == "南山区"
    params = data["parameters"]
    assert params["newFacilityCount"]["effectiveValue"] == 3
    assert params["newFacilityCount"]["source"] == "LLM_PARSED"
    assert params["serviceThresholdMeters"]["effectiveValue"] == 800.0
    assert params["serviceThresholdMeters"]["source"] == "LLM_PARSED"
    assert data["canConfirm"] is True and data["needsClarification"] is False and data["needsRegion"] is False
    assert "已在地图上定位该区域" in data["reply"] and "开始分析" in data["reply"]
    assert data["draft"]["regionId"] == region["regionId"]
    # 解析本身绝不创建任务
    assert len(container.store._tasks) == 0  # noqa: SLF001

    # 用户确认后，前端只携带 parsedParameters + regionId；来源必须保持 LLM_PARSED，不得伪装成 USER_EXPLICIT
    resp = client.post(
        "/api/v1/analyses",
        json={
            "sessionId": "s_admin",
            "region": {"regionId": region["regionId"]},
            "userPrompt": "分析南山区药店覆盖，推荐 3 家，服务半径 800 米",
            "dataMode": "MOCK",
            "parsedParameters": {"newFacilityCount": 3, "serviceThresholdMeters": 800},
        },
    )
    assert resp.status_code == 202, resp.text
    task_id = resp.json()["data"]["taskId"]
    final = wait_task(client, task_id)
    assert final["status"] == "COMPLETED", final.get("error")
    assert final["parameters"]["newFacilityCount"]["effectiveValue"] == 3
    assert final["parameters"]["newFacilityCount"]["source"] == "LLM_PARSED"
    assert final["parameters"]["serviceThresholdMeters"]["source"] == "LLM_PARSED"


def test_agent_parse_explicit_override_wins_over_confirmed_parsed(client):
    rid = draw_region(client)
    resp = client.post(
        "/api/v1/analyses",
        json={
            "region": {"regionId": rid},
            "userPrompt": "分析覆盖，推荐 3 家，服务半径 800 米",
            "dataMode": "MOCK",
            "analysisConfig": {"serviceThresholdMeters": {"value": 1000}},
            "parsedParameters": {"newFacilityCount": 3, "serviceThresholdMeters": 800},
        },
    )
    assert resp.status_code == 202, resp.text
    final = wait_task(client, resp.json()["data"]["taskId"])
    assert final["status"] == "COMPLETED", final.get("error")
    assert final["parameters"]["serviceThresholdMeters"]["effectiveValue"] == 1000.0
    assert final["parameters"]["serviceThresholdMeters"]["source"] == "USER_EXPLICIT"
    assert final["parameters"]["newFacilityCount"]["source"] == "LLM_PARSED"


def test_agent_parse_address_buffer_then_clarification_then_coverage_only(client):
    container = client.app.state.container
    _fake_geocode(container)
    first = _parse(client, sessionId="s_addr", userPrompt="在深圳大学附近 3 公里内分析药店覆盖")
    region = first["regionResolved"]
    assert region["regionType"] == "ADDRESS_BUFFER"
    assert region["radiusMeters"] == 3000.0
    assert region["geometry"]["type"] == "Polygon"
    assert first["regionIntent"]["type"] == "ADDRESS_BUFFER"
    assert first["regionIntent"]["address"] == "深圳大学"
    assert first["regionIntent"]["radiusMeters"] == 3000.0
    # 附近的 3 公里是区域范围，不是药店服务半径；服务半径用默认 800 米
    assert first["parameters"]["serviceThresholdMeters"]["effectiveValue"] == 800.0
    assert first["parameters"]["serviceThresholdMeters"]["source"] == "APPLICATION_DEFAULT"
    assert "newFacilityCount" not in first["parameters"]
    assert first["needsClarification"] is True and first["canConfirm"] is False
    assert [f["parameterName"] for f in first["clarifications"]] == ["newFacilityCount"]
    assert "还需要补充" in first["reply"] and "只分析现状" in first["reply"]

    # 用户在对话里补充“只分析现状” → 以会话上下文沿用区域与默认半径，newFacilityCount=0
    second = _parse(
        client,
        sessionId="s_addr",
        userPrompt="改成只分析现状",
        currentRegionId=region["regionId"],
        context=_context_from_draft(first),
    )
    assert second["regionResolved"]["regionId"] == region["regionId"]
    assert second["parameters"]["newFacilityCount"]["effectiveValue"] == 0
    assert second["parameters"]["newFacilityCount"]["source"] == "LLM_PARSED"
    assert second["parameters"]["serviceThresholdMeters"]["effectiveValue"] == 800.0
    assert second["needsClarification"] is False and second["canConfirm"] is True
    assert "仅分析现状" in second["reply"] and "开始分析" in second["reply"]

    resp = client.post(
        "/api/v1/analyses",
        json={
            "sessionId": "s_addr",
            "region": {"regionId": region["regionId"]},
            "userPrompt": "改成只分析现状",
            "dataMode": "MOCK",
            "parsedParameters": {"newFacilityCount": 0},
        },
    )
    assert resp.status_code == 202, resp.text
    task_id = resp.json()["data"]["taskId"]
    final = wait_task(client, task_id)
    assert final["status"] == "COMPLETED", final.get("error")
    assert final["parameters"]["newFacilityCount"]["effectiveValue"] == 0
    assert final["parameters"]["newFacilityCount"]["source"] == "LLM_PARSED"
    assert final["parameters"]["serviceThresholdMeters"]["source"] == "APPLICATION_DEFAULT"

    result = client.get(f"/api/v1/tasks/{task_id}/result").json()["data"]
    assert result["optimization"]["status"] == "SKIPPED_COVERAGE_ONLY"
    assert result["optimization"]["hasSolution"] is False
    assert result["optimization"]["selectionMethod"] == "NONE_COVERAGE_ONLY"
    assert result["selectedCandidateIds"] == []
    assert result["whatIf"] == []
    assert result["metrics"]["coverage"]["areaCoverageRatio"] > 0
    assert result["metrics"]["demandProxy"]["baselineCoverageRatio"] > 0
    assert result["metrics"]["demandProxy"]["baselineCoveredWeight"] > 0
    assert result["evidence"]["topCandidates"] == []
    assert "仅分析现状" in result["summary"] and "未启用" in result["summary"]
    assert "仅分析现状" in result["report"]["summary"]
    assert not any("候选点单点评分" in a.get("role", "") for a in result["algorithms"])
    assert not any("组合优化" in a.get("role", "") for a in result["algorithms"])

    candidates = client.get(f"/api/v1/tasks/{task_id}/candidates").json()["data"]
    assert candidates["items"] == []
    assert candidates["selectionMethod"] == "NONE_COVERAGE_ONLY"
    assert candidates["optimizationStatus"] == "SKIPPED_COVERAGE_ONLY"
    assert candidates["selectedCandidateIds"] == []
    layer_ids = [item["layerId"] for item in client.get(f"/api/v1/tasks/{task_id}/layers").json()["data"]["items"]]
    assert "coverage" in layer_ids and "facilities" in layer_ids
    assert "demand_proxy" not in layer_ids
    assert "candidates" not in layer_ids and "candidate_service_areas" not in layer_ids

    events = task_events(client, task_id)
    assert any(e["eventType"] == "task_completed" for e in events)
    cand_event = next(e for e in events if e["eventType"] == "candidates_generated")
    assert cand_event["data"]["candidateCount"] == 0 and cand_event["data"]["skipped"] is True
    opt_event = next(e for e in events if e["eventType"] == "optimization_completed")
    assert opt_event["data"]["skipped"] is True and opt_event["data"]["selectionMethod"] == "NONE_COVERAGE_ONLY"


def test_agent_parse_drawing_reference_and_incremental_followups(client):
    rid = draw_region(client)
    first = _parse(
        client,
        sessionId="s_draw",
        userPrompt="分析我刚才画的区域，推荐 2 家药店",
        currentRegionId=rid,
    )
    assert first["regionResolved"]["regionId"] == rid
    assert first["regionResolved"]["regionType"] == "USER_DRAWING"
    assert first["regionIntent"]["type"] == "DRAWING_REFERENCE"
    assert first["parameters"]["newFacilityCount"]["effectiveValue"] == 2
    assert first["parameters"]["serviceThresholdMeters"]["source"] == "APPLICATION_DEFAULT"
    assert first["canConfirm"] is True
    assert "已锁定你绘制的区域" in first["reply"] and "顶点" in first["reply"]

    # 改成只分析现状：沿用绘制区域与默认服务半径，覆盖掉上一轮 LLM_PARSED 的推荐数量
    second = _parse(
        client,
        sessionId="s_draw",
        userPrompt="改成只分析现状",
        currentRegionId=rid,
        context=_context_from_draft(first),
    )
    assert second["regionResolved"]["regionId"] == rid
    assert second["parameters"]["newFacilityCount"]["effectiveValue"] == 0
    assert second["parameters"]["serviceThresholdMeters"]["effectiveValue"] == 800.0
    assert second["canConfirm"] is True

    # 继续修改服务半径：保留上一轮 newFacilityCount=0
    third = _parse(
        client,
        sessionId="s_draw",
        userPrompt="把半径改成1000米",
        currentRegionId=rid,
        context=_context_from_draft(second),
    )
    assert third["regionResolved"]["regionId"] == rid
    assert third["parameters"]["newFacilityCount"]["effectiveValue"] == 0
    assert third["parameters"]["serviceThresholdMeters"]["effectiveValue"] == 1000.0
    assert third["parameters"]["serviceThresholdMeters"]["source"] == "LLM_PARSED"
    assert third["canConfirm"] is True


def test_agent_parse_bare_number_answers_pending_clarification(client):
    rid = draw_region(client)
    first = _parse(client, sessionId="s_bare", userPrompt="分析药店覆盖", currentRegionId=rid)
    assert first["needsClarification"] is True
    assert [f["parameterName"] for f in first["clarifications"]] == ["newFacilityCount"]
    second = _parse(
        client,
        sessionId="s_bare",
        userPrompt="两家",
        currentRegionId=rid,
        context=_context_from_draft(first),
    )
    assert second["parameters"]["newFacilityCount"]["effectiveValue"] == 2
    assert second["parameters"]["newFacilityCount"]["source"] == "LLM_PARSED"
    assert second["needsClarification"] is False and second["canConfirm"] is True


def test_agent_parse_invalid_parsed_value_needs_confirmation_not_silent_default(client):
    container = client.app.state.container
    _fake_district(container)
    data = _parse(client, sessionId="s_bad", userPrompt="分析南山区药店覆盖，推荐 2 家，服务半径 10 米")
    assert data["regionResolved"]["name"] == "南山区"
    bad = data["parameters"]["serviceThresholdMeters"]
    assert bad["validationStatus"] == "NEEDS_CONFIRMATION"
    assert bad.get("effectiveValue") is None
    assert "serviceThresholdMeters" in [f["parameterName"] for f in data["clarifications"]]
    assert data["needsClarification"] is True and data["canConfirm"] is False
    assert "不满足约束" in data["reply"] or "还需要补充" in data["reply"]


def test_agent_parse_region_not_found_returns_conversational_clarification(client):
    container = client.app.state.container

    def fake_fetch_district(name, city=None, level="DISTRICT"):
        raise AppError("REGION_NOT_FOUND", f"未找到“{name}”，请补充上级城市或换用完整名称（例如“深圳市南山区”）", status_code=404)

    container.amap.fetch_district = fake_fetch_district
    data = _parse(client, sessionId="s_missing", userPrompt="分析南山区药店覆盖，推荐 2 家，服务半径 800 米")
    assert data["supported"] is True
    assert data["regionResolved"] is None and data["needsRegion"] is True and data["canConfirm"] is False
    assert data["regionError"]["code"] == "REGION_NOT_FOUND"
    assert "区域解析未完成" in data["reply"] and "完整名称" in data["reply"]
    assert data["regionIntent"]["name"] == "南山区"


def test_agent_parse_unsupported_industry_replies_without_resolving_region(client):
    data = _parse(client, sessionId="s_hosp", userPrompt="请分析南山区医院的服务覆盖情况，并推荐 3 家医院")
    assert data["supported"] is False
    assert data["regionResolved"] is None and data["canConfirm"] is False
    assert "仅支持药店" in data["reply"]
    assert data["unsupportedReason"]


def test_agent_parse_drawing_reference_without_current_region(client):
    data = _parse(client, sessionId="s_none", userPrompt="分析刚才画的区域，推荐 2 家药店")
    assert data["supported"] is True
    assert data["regionResolved"] is None and data["needsRegion"] is True
    assert data["regionError"]["code"] == "DRAWING_REGION_MISSING"
    assert "还没有" in data["reply"] or "可指代" in data["reply"] or "当前没有" in data["reply"]
    assert data["canConfirm"] is False
