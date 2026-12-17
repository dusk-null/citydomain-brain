"""任务全链路、数据模式、澄清、取消、SSE 契约与图层测试（MOCK 数据，不访问外网）。"""

from __future__ import annotations

import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

from app.domain.events import EVENT_TYPES
from tests.conftest import (
    create_task,
    draw_region,
    make_client,
    make_settings,
    task_events,
    wait_task,
)

EXPECTED_LAYER_IDS = {
    "region",
    "facilities",
    "roads",
    "waterways",
    "bridges",
    "coverage",
    "uncovered_areas",
    "demand_proxy",
    "candidates",
    "candidate_service_areas",
}


def _completed_mock(client: TestClient) -> tuple[str, dict]:
    rid = draw_region(client)
    tid = create_task(client, rid, data_mode="MOCK")
    final = wait_task(client, tid, timeout=30)
    assert final["status"] == "COMPLETED", final.get("error")
    return tid, final


# --------------------------------------------------------------------- happy path
def test_mock_analysis_full_chain_and_contract(client):
    tid, final = _completed_mock(client)
    assert final["taskId"] == tid
    assert final["currentStage"] == "COMPLETED"
    assert final["progress"] is None
    assert final["requestedDataMode"] == "MOCK"
    assert final["effectiveDataMode"] == "MOCK"
    assert final["threadId"].startswith("thread_")
    assert final["sessionId"].startswith("session_")

    res = client.get(f"/api/v1/tasks/{tid}/result")
    assert res.status_code == 200
    body = res.json()
    assert body["success"] and body["requestId"]
    data = body["data"]

    # 摘要/指标/口径
    assert "模拟数据" in data["summary"] and "MOCK" in data["summary"]
    cov = data["metrics"]["coverage"]
    assert cov["distanceType"] == "EUCLIDEAN"
    assert cov["facilityCount"] >= 5
    assert cov["thresholdMeters"] == 800.0
    assert 0.0 <= cov["areaCoverageRatio"] <= 1.0
    assert cov["coveredAreaSquareMeters"] + cov["uncoveredAreaSquareMeters"] == pytest.approx(cov["regionAreaSquareMeters"], rel=1e-4)
    assert cov["algorithmName"] == "EUCLIDEAN_BUFFER_UNION" and cov["algorithmVersion"]
    assert cov["denominator"]
    demand = data["metrics"]["demandProxy"]
    assert demand["isProxy"] is True and demand["notPopulation"] is True
    assert demand["anchorCount"] > 0 and demand["totalDemandWeight"] > 0
    assert demand["basis"] == "ANCHOR_POI_DENSITY_PROXY"  # MOCK 也提供需求锚点
    assert "非人口" in demand["basisLabel"] or "非真实人口" in demand["basisLabel"]
    assert data["dataMode"]["requestedDataMode"] == "MOCK"
    assert data["dataMode"]["effectiveDataMode"] == "MOCK"
    assert data["dataQuality"]["isMock"] is True
    assert data["dataQuality"]["overallStatus"] == "DEGRADED"
    assert all(ds["dataMode"] == "MOCK" and ds["provider"] == "MOCK" for ds in data["datasets"])
    assert data["dataQuality"]["checks"]
    assert any(c["name"] == "networkCoverage" and c["status"] == "NOT_ENABLED" for c in data["dataQuality"]["checks"])
    assert any(c["name"] == "populationData" and c["status"] == "NOT_AVAILABLE" for c in data["dataQuality"]["checks"])
    assert any("并非真实人口" in lim or "不是真实人口" in lim for lim in data["limitations"])
    assert any("可建设地块" in lim for lim in data["limitations"])

    # 参数来源追踪
    count_param = data["parameters"]["newFacilityCount"]
    assert count_param["value"] == 3 and count_param["effectiveValue"] == 3
    assert count_param["source"] == "LLM_PARSED"  # 来自 userPrompt 的解析值（规则解析离线回退，来源语义仍为解析值）
    assert count_param["validationStatus"] == "VALID"
    assert count_param["userConfirmed"] is False
    threshold_param = data["parameters"]["serviceThresholdMeters"]
    assert threshold_param["effectiveValue"] == 800.0
    assert any(p["name"] == "newFacilityCount" for p in data["parameterCatalog"])

    # 报告与解释（LLM 未启用时使用确定性模板）
    assert data["report"]["sections"] and len(data["report"]["sections"]) >= 6
    assert data["report"]["markdown"].startswith("# ")
    assert data["explanation"]["llmUsed"] is False
    assert data["explanation"]["narration"]
    assert data["explanation"]["validation"] in ("TEMPLATE_ONLY", "FALLBACK_TO_TEMPLATE")
    assert data["evidence"]["taskId"] == tid
    assert data["algorithms"] and any(a["name"] == "MCLP_CP_SAT" for a in data["algorithms"])

    # 优化/What-if
    opt = data["optimization"]
    assert opt["selectionMethod"] in ("MCLP_CP_SAT", "SINGLE_POINT_SCORE_RANKING_NOT_OPTIMIZED", "NONE_NO_CANDIDATES")
    assert opt["status"] in ("OPTIMAL", "FEASIBLE", "NO_CANDIDATES", "NO_UNMET_DEMAND", "TIMEOUT", "INFEASIBLE", "INVALID_INPUT")
    assert data["selectedCandidateIds"] == opt.get("selectedCandidateIds", [])
    if opt["hasSolution"]:
        assert data["selectedCandidateIds"] and len(data["selectedCandidateIds"]) <= 3
    counts = sorted(s["facilityCount"] for s in data["whatIf"])
    assert {1, 2, 3} <= set(counts)
    for scenario in data["whatIf"]:
        assert scenario["solver"] == "OR-Tools CP-SAT"
        assert "不代表真实人口" in scenario["assumption"]
        if scenario["hasSolution"]:
            assert scenario["selectedCount"] <= scenario["facilityCount"]
            assert 0 <= scenario["coverageRatioBefore"] <= 1
            assert scenario["coverageRatioAfter"] >= scenario["coverageRatioBefore"] - 1e-9
        else:
            assert scenario["coverageRatioAfter"] is None


def test_candidates_contract_and_single_point_vs_optimization(client):
    tid, _ = _completed_mock(client)
    r = client.get(f"/api/v1/tasks/{tid}/candidates")
    assert r.status_code == 200
    payload = r.json()["data"]
    assert payload["coordinateSystem"] == "WGS84"
    assert payload["selectionMethod"] in ("MCLP_CP_SAT", "SINGLE_POINT_SCORE_RANKING_NOT_OPTIMIZED", "NONE_NO_CANDIDATES")
    assert payload["algorithmName"] == "MCLP_CP_SAT" and payload["algorithmVersion"]
    items = payload["items"]
    assert items
    assert [it["rank"] for it in items] == list(range(1, len(items) + 1))
    for it in items:
        assert it["candidateId"].startswith("cand_")
        assert it["coordinateSystem"] == "WGS84"
        assert 0.0 <= it["score"] <= 1.0
        assert it["reasons"] and it["limitations"]
        assert set(it["scoreBreakdown"]) == {"demandDensity", "coverageGap", "roadAccessibility"}
        assert it["selectionGroup"] in ("MCLP", "NOT_SELECTED")
        assert isinstance(it["selectedByOptimization"], bool)
        # WGS84 坐标应落在绘制区域附近
        assert 113.9 < it["longitude"] < 113.97 and 22.5 < it["latitude"] < 22.56
    selected = [it for it in items if it["selectedByOptimization"]]
    assert [it["candidateId"] for it in selected] == payload["selectedCandidateIds"]
    assert payload["selectedCount"] == len(selected)
    assert payload["requestedFacilityCount"] == 3
    if payload["optimizationStatus"] in ("OPTIMAL", "FEASIBLE"):
        assert payload["selectionMethod"] == "MCLP_CP_SAT"
        assert 0 < len(selected) <= 3
        assert all(it["selectionGroup"] == "MCLP" for it in selected)
        assert [it["optimizationRank"] for it in selected] == list(range(1, len(selected) + 1))
    else:
        assert not selected and payload["selectionMethod"] != "MCLP_CP_SAT"
    assert payload["scoring"]["weightsOriginal"]
    assert abs(sum(payload["scoring"]["weightsApplied"].values()) - 1.0) < 1e-5 or not payload["scoring"]["weightsApplied"]
    assert payload["demandGrid"]["isProxy"] is True
    # 单点评分排序与组合优化是两种不同结果：记录二者，供前端明确区分
    assert "singlePointRank" in items[0]


def test_explicit_analysis_config_overrides_prompt_values(client):
    rid = draw_region(client)
    tid = create_task(
        client,
        rid,
        prompt="请分析药店覆盖并推荐 3 家药店，服务半径 600 米",
        data_mode="MOCK",
        analysis_config={
            "newFacilityCount": {"value": 1, "source": "USER_EXPLICIT", "userConfirmed": True},
            "serviceThresholdMeters": {"value": 1000, "source": "USER_EXPLICIT", "userConfirmed": True},
        },
    )
    final = wait_task(client, tid)
    assert final["status"] == "COMPLETED", final.get("error")
    p = final["parameters"]
    assert p["newFacilityCount"]["effectiveValue"] == 1
    assert p["newFacilityCount"]["source"] == "USER_EXPLICIT"
    assert p["newFacilityCount"]["userConfirmed"] is True
    assert p["serviceThresholdMeters"]["effectiveValue"] == 1000.0
    assert p["serviceThresholdMeters"]["source"] == "USER_EXPLICIT"
    candidates = client.get(f"/api/v1/tasks/{tid}/candidates").json()["data"]
    assert candidates["requestedFacilityCount"] == 1
    if candidates["optimizationStatus"] in ("OPTIMAL", "FEASIBLE"):
        assert candidates["selectedCount"] <= 1


def test_default_threshold_used_when_prompt_has_no_threshold(client):
    rid = draw_region(client)
    tid = create_task(client, rid, prompt="分析药店覆盖，推荐 2 家药店", data_mode="MOCK")
    final = wait_task(client, tid)
    assert final["status"] == "COMPLETED", final.get("error")
    p = final["parameters"]
    assert p["serviceThresholdMeters"]["value"] == 800.0
    assert p["serviceThresholdMeters"]["source"] == "APPLICATION_DEFAULT"
    assert p["newFacilityCount"]["source"] == "LLM_PARSED" and p["newFacilityCount"]["effectiveValue"] == 2


@pytest.mark.parametrize(
    "config",
    [
        {"newFacilityCount": {"value": 99}},
        {"newFacilityCount": {"value": -1}},
        {"serviceThresholdMeters": {"value": 10}},
        {"unknownParameter": {"value": 1}},
        {"newFacilityCount": {"value": "three"}},
    ],
)
def test_invalid_explicit_config_rejected_not_defaulted(client, config):
    rid = draw_region(client)
    r = client.post(
        "/api/v1/analyses",
        json={"region": {"regionId": rid}, "userPrompt": "分析覆盖", "analysisConfig": config, "dataMode": "MOCK"},
    )
    assert r.status_code == 422
    body = r.json()
    assert body["success"] is False
    assert body["code"] == "ANALYSIS_CONFIG_INVALID"
    assert body["details"]["errors"]


def test_unsupported_application_type_rejected(client):
    rid = draw_region(client)
    r = client.post("/api/v1/analyses", json={"region": {"regionId": rid}, "applicationType": "HOSPITAL", "dataMode": "MOCK"})
    assert r.status_code == 422
    assert r.json()["code"] == "UNSUPPORTED_APPLICATION"


def test_unsupported_industry_in_prompt_fails_task_explicitly(client):
    rid = draw_region(client)
    tid = create_task(client, rid, prompt="请分析南山区医院的服务覆盖情况，并推荐 3 家医院", data_mode="MOCK")
    final = wait_task(client, tid)
    assert final["status"] == "FAILED"
    assert final["error"]["code"] == "UNSUPPORTED_APPLICATION"
    events = task_events(client, tid)
    assert events[-1]["eventType"] == "task_failed"
    assert any(e["eventType"] == "task_failed" and e["data"]["code"] == "UNSUPPORTED_APPLICATION" for e in events)


# --------------------------------------------------------------------- clarification
def test_clarification_flow_resumes_same_task(client):
    rid = draw_region(client)
    tid = create_task(client, rid, prompt="请分析当前药店的覆盖情况", data_mode="MOCK")
    waiting = wait_task(client, tid, timeout=20)
    assert waiting["status"] == "WAITING_CLARIFICATION"
    assert waiting["progress"] is None
    assert waiting["clarification"]["required"] is True
    fields = waiting["clarification"]["fields"]
    assert [f["parameterName"] for f in fields] == ["newFacilityCount"]
    assert fields[0]["unit"] == "家" and fields[0]["minimum"] == 0 and fields[0]["maximum"] == 12
    assert fields[0]["question"] and fields[0]["reason"]
    assert waiting["parameters"]["serviceThresholdMeters"]["source"] == "APPLICATION_DEFAULT"
    assert "newFacilityCount" not in waiting["parameters"]

    # 等待澄清时结果未就绪
    r = client.get(f"/api/v1/tasks/{tid}/result")
    assert r.status_code == 409
    assert r.json()["code"] == "RESULT_NOT_READY"

    events = task_events(client, tid)
    types = [e["eventType"] for e in events]
    assert "clarification_required" in types
    assert "task_completed" not in types
    clar = next(e for e in events if e["eventType"] == "clarification_required")
    assert clar["data"]["fields"][0]["parameterName"] == "newFacilityCount"
    assert clar["data"]["taskStatus"] == "WAITING_CLARIFICATION"

    # 非法澄清答案：仍保持等待澄清
    bad = client.post(f"/api/v1/tasks/{tid}/clarifications", json={"answers": {"newFacilityCount": -1}})
    assert bad.status_code == 422
    assert bad.json()["code"] == "ANALYSIS_CONFIG_INVALID"
    assert client.get(f"/api/v1/tasks/{tid}").json()["data"]["status"] == "WAITING_CLARIFICATION"

    # 有效答案：恢复同一任务（taskId 不变）
    ok_resp = client.post(f"/api/v1/tasks/{tid}/clarifications", json={"answers": {"newFacilityCount": 2}})
    assert ok_resp.status_code == 200, ok_resp.text
    assert ok_resp.json()["data"]["taskId"] == tid
    final = wait_task(client, tid, timeout=30)
    assert final["status"] == "COMPLETED", final.get("error")
    assert final["clarification"] is None
    p = final["parameters"]
    assert p["newFacilityCount"]["effectiveValue"] == 2
    assert p["newFacilityCount"]["source"] == "USER_EXPLICIT"
    assert p["newFacilityCount"]["userConfirmed"] is True
    assert p["newFacilityCount"]["validationStatus"] == "VALID"
    res = client.get(f"/api/v1/tasks/{tid}/result").json()["data"]
    assert res["parameters"]["newFacilityCount"]["effectiveValue"] == 2
    assert res["selectedCandidateIds"] is not None
    # 再次提交澄清：任务已是终态，返回明确错误
    again = client.post(f"/api/v1/tasks/{tid}/clarifications", json={"answers": {"newFacilityCount": 1}})
    assert again.status_code == 409
    assert again.json()["code"] == "CLARIFICATION_NOT_REQUIRED"


def test_clarification_unknown_field_rejected(client):
    rid = draw_region(client)
    tid = create_task(client, rid, prompt="请分析当前药店的覆盖情况", data_mode="MOCK")
    assert wait_task(client, tid)["status"] == "WAITING_CLARIFICATION"
    resp = client.post(f"/api/v1/tasks/{tid}/clarifications", json={"answers": {"foo": 1}})
    assert resp.status_code == 422
    assert resp.json()["code"] == "ANALYSIS_CONFIG_INVALID"
    # 空 answers 由 Pydantic 拒绝为 INVALID_REQUEST
    empty = client.post(f"/api/v1/tasks/{tid}/clarifications", json={"answers": {}})
    assert empty.status_code == 422
    assert empty.json()["code"] == "INVALID_REQUEST"


def test_cancel_waiting_clarification_task(client):
    rid = draw_region(client)
    tid = create_task(client, rid, prompt="请分析当前药店的覆盖情况", data_mode="MOCK")
    assert wait_task(client, tid)["status"] == "WAITING_CLARIFICATION"
    r = client.post(f"/api/v1/tasks/{tid}/cancel")
    assert r.status_code == 200
    assert r.json()["data"] == {"taskId": tid, "status": "CANCELLED"}
    final = client.get(f"/api/v1/tasks/{tid}").json()["data"]
    assert final["status"] == "CANCELLED"
    assert final["finishedAt"]
    events = task_events(client, tid)
    assert events[-1]["eventType"] == "task_cancelled"
    assert events[-1]["data"]["previousStatus"] == "WAITING_CLARIFICATION"
    again = client.post(f"/api/v1/tasks/{tid}/cancel")
    assert again.status_code == 409
    assert again.json()["code"] == "TASK_NOT_CANCELLABLE"
    assert "TASK_NOT_CANCELLED" not in again.text
    clar = client.post(f"/api/v1/tasks/{tid}/clarifications", json={"answers": {"newFacilityCount": 2}})
    assert clar.status_code == 409
    assert clar.json()["code"] == "CLARIFICATION_NOT_REQUIRED"


# --------------------------------------------------------------------- terminal/cancel
def test_cancel_completed_task_returns_TASK_NOT_CANCELLABLE(client):
    tid, _ = _completed_mock(client)
    r = client.post(f"/api/v1/tasks/{tid}/cancel")
    assert r.status_code == 409
    body = r.json()
    assert body["success"] is False
    assert body["code"] == "TASK_NOT_CANCELLABLE"
    assert body["message"] == "当前任务处于终态，无法取消"
    assert body["details"]["status"] == "COMPLETED"
    assert "TASK_NOT_CANCELLED" not in r.text
    assert client.get(f"/api/v1/tasks/{tid}").json()["data"]["status"] == "COMPLETED"


def test_unknown_task_returns_task_not_found(client):
    for path in ("/api/v1/tasks/task_missing", "/api/v1/tasks/task_missing/result", "/api/v1/tasks/task_missing/candidates", "/api/v1/tasks/task_missing/layers"):
        r = client.get(path)
        assert r.status_code == 404
        assert r.json()["code"] == "TASK_NOT_FOUND"
    r = client.post("/api/v1/tasks/task_missing/cancel")
    assert r.status_code == 404 and r.json()["code"] == "TASK_NOT_FOUND"


def test_cancel_running_task_is_cooperative_and_terminal_state_is_kept(client, monkeypatch):
    container = client.app.state.container
    original = container.map_data.acquire
    entered = threading.Event()
    release = threading.Event()

    def slow_acquire(region, requested, strategy):
        entered.set()
        release.wait(timeout=10)
        return original(region, requested, strategy)

    monkeypatch.setattr(container.map_data, "acquire", slow_acquire)
    rid = draw_region(client)
    tid = create_task(client, rid, data_mode="MOCK")
    assert entered.wait(5), "worker did not reach data acquisition"
    # 等待 currentStage 更新
    deadline = time.time() + 5
    while time.time() < deadline:
        stage = client.get(f"/api/v1/tasks/{tid}").json()["data"]["currentStage"]
        if stage == "ACQUIRING_DATA":
            break
        time.sleep(0.02)

    r = client.post(f"/api/v1/tasks/{tid}/cancel")
    assert r.status_code == 200
    assert r.json()["data"]["status"] == "CANCELLED"
    assert client.get(f"/api/v1/tasks/{tid}").json()["data"]["status"] == "CANCELLED"
    release.set()
    deadline = time.time() + 5
    while time.time() < deadline and tid in container.workspaces:
        time.sleep(0.03)
    time.sleep(0.1)
    final = client.get(f"/api/v1/tasks/{tid}").json()["data"]
    assert final["status"] == "CANCELLED"
    assert final["currentStage"] == "CANCELLED"
    assert final["error"] is None
    types = [e["eventType"] for e in task_events(client, tid)]
    assert "task_started" in types and "task_cancelled" in types
    assert "task_completed" not in types and "task_failed" not in types
    assert types[-1] == "task_cancelled"
    # 终态后再次取消：TASK_NOT_CANCELLABLE
    assert client.post(f"/api/v1/tasks/{tid}/cancel").json()["code"] == "TASK_NOT_CANCELLABLE"


# --------------------------------------------------------------------- data modes
def test_real_failure_never_silently_falls_back_to_mock():
    settings = make_settings(data_mode="MOCK", amap_web_service_key="", osm_pbf_path="missing.pbf")
    with make_client(settings) as c:
        rid = draw_region(c)
        tid = create_task(c, rid, data_mode="REAL")
        final = wait_task(c, tid)
        assert final["status"] == "FAILED"
        assert final["error"]["code"] == "DATA_PROVIDER_ERROR"
        assert final["requestedDataMode"] == "REAL"
        assert final["effectiveDataMode"] is None
        events = task_events(c, tid)
        types = [e["eventType"] for e in events]
        assert "task_failed" in types
        assert "task_completed" not in types
        assert "data_mode_fallback" not in types
        assert "data_acquisition_completed" not in types
        assert c.get(f"/api/v1/tasks/{tid}/result").json()["code"] == "RESULT_NOT_READY"
        assert c.get(f"/api/v1/tasks/{tid}/candidates").json()["code"] == "RESULT_NOT_READY"


def test_auto_without_allow_fails_instead_of_mock():
    settings = make_settings(data_mode="MOCK", allow_auto_mock_fallback=False, amap_web_service_key="")
    with make_client(settings) as c:
        rid = draw_region(c)
        tid = create_task(c, rid, data_mode="AUTO")
        final = wait_task(c, tid)
        assert final["status"] == "FAILED"
        assert final["requestedDataMode"] == "AUTO"
        assert final["effectiveDataMode"] is None
        assert final["error"]["details"].get("fallbackAllowed") is False
        assert final["error"]["details"].get("effectiveDataMode") == "NONE"
        types = [e["eventType"] for e in task_events(c, tid)]
        assert "data_mode_fallback" not in types


def test_auto_with_allow_falls_back_with_full_disclosure():
    settings = make_settings(data_mode="MOCK", allow_auto_mock_fallback=True, amap_web_service_key="")
    with make_client(settings) as c:
        rid = draw_region(c)
        tid = create_task(c, rid, data_mode="AUTO")
        final = wait_task(c, tid, timeout=30)
        assert final["status"] == "COMPLETED", final.get("error")
        assert final["requestedDataMode"] == "AUTO"
        assert final["effectiveDataMode"] == "MOCK"
        fallback = final["dataModeFallback"]
        assert fallback["fallbackApplied"] is True
        assert fallback["requestedDataMode"] == "AUTO"
        assert fallback["effectiveDataMode"] == "MOCK"
        assert "DATA_PROVIDER_ERROR" in fallback["reason"]
        events = task_events(c, tid)
        types = [e["eventType"] for e in events]
        assert "data_mode_fallback" in types
        assert types.index("data_acquisition_started") < types.index("data_mode_fallback") < types.index("data_acquisition_completed")
        fallback_event = next(e for e in events if e["eventType"] == "data_mode_fallback")
        assert fallback_event["data"]["effectiveDataMode"] == "MOCK"
        result = c.get(f"/api/v1/tasks/{tid}/result").json()["data"]
        assert result["dataMode"]["requestedDataMode"] == "AUTO"
        assert result["dataMode"]["effectiveDataMode"] == "MOCK"
        assert result["dataMode"]["fallback"]["fallbackApplied"] is True
        assert result["dataQuality"]["isMock"] is True
        assert "AUTO 已降级为 MOCK" in result["summary"]
        assert any("降级" in lim and "MOCK" in lim for lim in result["limitations"])
        layers = c.get(f"/api/v1/tasks/{tid}/layers").json()["data"]["items"]
        assert all(layer["dataMode"] == "MOCK" for layer in layers)
        cands = c.get(f"/api/v1/tasks/{tid}/candidates").json()["data"]
        assert cands["items"]
        assert all(it["coordinateSystem"] == "WGS84" for it in cands["items"])


def test_default_data_mode_comes_from_settings(client):
    rid = draw_region(client)
    r = client.post("/api/v1/analyses", json={"region": {"regionId": rid}, "userPrompt": "分析药店覆盖，推荐 2 家药店"})
    assert r.status_code == 202
    assert r.json()["data"]["requestedDataMode"] == "MOCK"
    tid = r.json()["data"]["taskId"]
    assert wait_task(client, tid)["status"] == "COMPLETED"


# --------------------------------------------------------------------- layers / SSE
def test_layers_metadata_and_geojson_endpoints(client):
    tid, _ = _completed_mock(client)
    r = client.get(f"/api/v1/tasks/{tid}/layers")
    assert r.status_code == 200
    listing = r.json()["data"]
    ids = {layer["layerId"] for layer in listing["items"]}
    assert EXPECTED_LAYER_IDS <= ids
    assert listing["count"] == len(listing["items"])
    meta = {layer["layerId"]: layer for layer in listing["items"]}
    for layer in listing["items"]:
        assert layer["coordinateSystem"] == "WGS84"
        assert layer["featureCount"] >= 0
        assert layer["qualityStatus"] in ("GOOD", "DEGRADED", "INSUFFICIENT")
        assert isinstance(layer["warnings"], list)
        assert layer["dataMode"] == "MOCK"
        assert layer["url"] == f"/api/v1/tasks/{tid}/layers/{layer['layerId']}"
        assert "geojson" not in layer

    for layer_id in ("region", "facilities", "coverage", "uncovered_areas", "candidates", "demand_proxy"):
        lr = client.get(f"/api/v1/tasks/{tid}/layers/{layer_id}")
        assert lr.status_code == 200, lr.text
        body = lr.json()["data"]
        assert body["layerId"] == layer_id
        assert body["coordinateSystem"] == "WGS84" and "WGS84" in body["coordinateSemantic"]
        geo = body["geojson"]
        assert geo["type"] == "FeatureCollection"
        assert len(geo["features"]) == body["featureCount"] == meta[layer_id]["featureCount"]
        if layer_id != "candidates" or geo["features"]:
            types = {f["geometry"]["type"] for f in geo["features"]}
            if layer_id == "coverage":
                assert types <= {"Polygon", "MultiPolygon"}
            elif layer_id in ("region", "uncovered_areas"):
                assert types <= {"Polygon", "MultiPolygon"}
            elif layer_id in ("facilities", "candidates", "demand_proxy"):
                assert types == {"Point"}
        if layer_id == "candidates":
            props = [f["properties"] for f in geo["features"]]
            assert all(p["selectionGroup"] in ("MCLP", "NOT_SELECTED") for p in props)
            selected_features = [p for p in props if p["selectedByOptimization"]]
            assert len(selected_features) == len(client.get(f"/api/v1/tasks/{tid}/candidates").json()["data"]["selectedCandidateIds"])
        if layer_id == "candidate_service_areas":
            assert body["featureCount"] >= 1
        assert body["featureCount"] <= meta[layer_id]["featureCount"]

    # coverage + uncovered 面积与结果指标一致（独立图层可复核）
    cov_layer = client.get(f"/api/v1/tasks/{tid}/layers/coverage").json()["data"]
    uncov_layer = client.get(f"/api/v1/tasks/{tid}/layers/uncovered_areas").json()["data"]
    result = client.get(f"/api/v1/tasks/{tid}/result").json()["data"]
    cov_features = cov_layer["geojson"]["features"]
    uncov_features = uncov_layer["geojson"]["features"]
    if cov_features:
        assert cov_features[0]["properties"]["areaSquareMeters"] == pytest.approx(result["metrics"]["coverage"]["coveredAreaSquareMeters"], rel=1e-4)
    if uncov_features:
        assert uncov_features[0]["properties"]["areaSquareMeters"] == pytest.approx(result["metrics"]["coverage"]["uncoveredAreaSquareMeters"], rel=1e-4)
    demand_layer = client.get(f"/api/v1/tasks/{tid}/layers/demand_proxy").json()["data"]
    assert demand_layer["isProxy"] is True
    assert any("真实人口" in w for w in meta["demand_proxy"]["warnings"])
    assert meta["demand_proxy"]["qualityStatus"] == "DEGRADED"

    missing = client.get(f"/api/v1/tasks/{tid}/layers/not_a_layer")
    assert missing.status_code == 404 and missing.json()["code"] == "LAYER_NOT_FOUND"


def test_sse_events_contract_order_and_replay(client):
    tid, _ = _completed_mock(client)
    events = task_events(client, tid)
    assert len(events) >= 15
    ids = [e["eventId"] for e in events]
    assert all(i.startswith("evt_") for i in ids)
    assert len(ids) == len(set(ids)), "eventId must be unique"
    types = [e["eventType"] for e in events]
    assert types[0] == "task_started" and types[-1] == "task_completed"
    assert set(types) <= set(EVENT_TYPES)
    for required in (
        "task_started",
        "region_resolved",
        "parameter_resolution_completed",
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
    ):
        assert required in types, f"missing {required}"
    for e in events:
        assert set(e) == {"eventId", "taskId", "eventType", "timestamp", "data"}
        assert e["taskId"] == tid
        assert e["timestamp"].endswith("Z")
        assert isinstance(e["data"], dict)
    # 事件顺序：算法选择在覆盖分析之前，覆盖分析在候选生成之前，组合优化在生成候选之后
    assert types.index("algorithm_selected") < types.index("coverage_analysis_completed") < types.index("candidates_generated") < types.index("optimization_completed")
    # 优化事件中必须给出选中候选，且与结果一致
    opt_event = next(e for e in events if e["eventType"] == "optimization_completed")
    result = client.get(f"/api/v1/tasks/{tid}/result").json()["data"]
    assert opt_event["data"]["selectedCandidateIds"] == result["selectedCandidateIds"]
    assert opt_event["data"]["selectionMethod"] == result["optimization"]["selectionMethod"]
    # layer_ready 只推引用，不推大 GeoJSON
    layer_events = [e for e in events if e["eventType"] == "layer_ready"]
    assert len(layer_events) >= 9
    for e in layer_events:
        assert "geojson" not in e["data"]
        assert e["data"]["url"].endswith(e["data"]["layerId"])
        assert "featureCount" in e["data"]
    # 重连回放：Last-Event-ID 之后只返回后续事件
    mid = events[5]
    replay = task_events(client, tid, headers={"Last-Event-ID": mid["eventId"]})
    assert [e["eventId"] for e in replay] == ids[6:]
    # 查询参数 lastEventId 同样生效
    replay_q = client.get(f"/api/v1/tasks/{tid}/events", params={"lastEventId": mid["eventId"]})
    parsed_q = [json.loads(line[6:]) for line in replay_q.text.splitlines() if line.startswith("data: ")]
    assert [e["eventId"] for e in parsed_q] == ids[6:]
    # 未知 Last-Event-ID：从头回放，不报错（客户端按 eventId 去重）
    unknown = task_events(client, tid, headers={"Last-Event-ID": "evt_unknown"})
    assert [e["eventId"] for e in unknown] == ids
    # 已是终态且 Last-Event-ID 指向最后事件：流立即结束，无重复内容
    empty = client.get(f"/api/v1/tasks/{tid}/events", headers={"Last-Event-ID": ids[-1]})
    assert empty.status_code == 200
    assert "data: " not in empty.text


def test_sse_client_disconnect_does_not_stop_background_task(client, monkeypatch):
    container = client.app.state.container
    original = container.map_data.acquire
    entered = threading.Event()
    release = threading.Event()
    got_first_event = threading.Event()
    stream_errors: list[BaseException] = []

    def slow_acquire(region, requested, strategy):
        entered.set()
        release.wait(timeout=10)
        return original(region, requested, strategy)

    monkeypatch.setattr(container.map_data, "acquire", slow_acquire)
    rid = draw_region(client)
    tid = create_task(client, rid, data_mode="MOCK")
    assert entered.wait(5)

    def read_one_event_then_disconnect():
        try:
            with client.stream("GET", f"/api/v1/tasks/{tid}/events") as response:
                assert response.status_code == 200
                for line in response.iter_lines():
                    if line.startswith("data: "):
                        got_first_event.set()
                        break  # 离开 with 关闭 SSE 连接，模拟浏览器断线
        except BaseException as exc:  # noqa: BLE001
            stream_errors.append(exc)

    reader = threading.Thread(target=read_one_event_then_disconnect, daemon=True)
    reader.start()
    assert got_first_event.wait(5), "SSE did not deliver first event"
    reader.join(timeout=5)
    # 断线后任务状态仍为 RUNNING，不会被标记 FAILED/CANCELLED
    assert client.get(f"/api/v1/tasks/{tid}").json()["data"]["status"] == "RUNNING"
    release.set()
    final = wait_task(client, tid, timeout=30)
    assert final["status"] == "COMPLETED", final.get("error")
    # 断线期间产生的事件仍完整保留，可重连回放
    events = task_events(client, tid)
    types = [e["eventType"] for e in events]
    assert types[-1] == "task_completed"
    assert "optimization_completed" in types and "layer_ready" in types
    assert len(types) >= 15
    assert not stream_errors or all("closed" in str(e).lower() or "cancel" in str(e).lower() for e in stream_errors)


def test_events_for_unknown_task_returns_404(client):
    r = client.get("/api/v1/tasks/task_missing/events")
    assert r.status_code == 404
    assert r.json()["code"] == "TASK_NOT_FOUND"
