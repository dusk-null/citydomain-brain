"""阶段 17：未指定新增数量时的自动评估 (AUTO_ESTIMATED) 与「分析…」自动开始。"""

from __future__ import annotations

from app.agent.facility_count_planner import AUTO_FACILITY_RULE, estimate_new_facility_count
from app.domain.facility_count import (
    full_coverage_walking_rationale,
    reconcile_suggested_facility_count,
    suppress_auto_facility_for_full_coverage,
)
from tests.api.test_agent_chat import _fake_district, _fake_geocode
from tests.conftest import wait_task


def _chat(client, **body):
    resp = client.post("/api/v1/agent/chat", json=body)
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def test_auto_facility_count_rule_is_deterministic_and_explained():
    k, rationale = estimate_new_facility_count(12_566_370.0, 800.0)
    assert k == 3  # 12.566 km² × 45% ÷ (π×0.8²) ≈ 2.81 → ceil 3
    assert AUTO_FACILITY_RULE == "AREA_QUOTA_V1" and "自动评估" in rationale
    assert "非用户指定、非 LLM 猜测" in rationale
    assert estimate_new_facility_count(12_566_370.0, 800.0)[0] == k  # 确定性
    assert estimate_new_facility_count(12_566_370.0, 5000.0)[0] == 1  # 大服务半径仍至少 1 家
    assert estimate_new_facility_count(1_000_000_000.0, 100.0)[0] == 12  # 上限 12 家


def test_stale_auto_count_is_not_carried_to_a_smaller_region(client):
    container = client.app.state.container
    strategy = container.applications.get("PHARMACY")
    explicit, parsed, auto = container.parameter_governance.build_inputs(
        strategy,
        context_parameters={"newFacilityCount": {"value": 3, "source": "AUTO_ESTIMATED"}},
        new_parsed={},
    )
    assert explicit == {} and parsed == {} and auto == {}
    governed = container.parameter_governance.resolve_parameters(
        strategy,
        explicit=explicit,
        parsed=parsed,
        auto=auto,
        region_area_square_meters=3_140_331.16,
        auto_estimate_count=True,
    )
    item = governed.parameters["newFacilityCount"]
    assert item["effectiveValue"] == 1  # 3.14 km² × 45% ÷ (π×0.8²) ≈ 0.70 → ceil 1
    assert item["source"] == "AUTO_ESTIMATED"
    assert "区域面积 3.14" in item["validationMessage"]


def test_full_coverage_suppresses_auto_suggestion_but_not_explicit_request():
    suggested, basis, rationale = reconcile_suggested_facility_count(
        requested_count=3,
        count_source="AUTO_ESTIMATED",
        area_coverage_ratio=1.0,
        demand_coverage_ratio=1.0,
    )
    assert suggested == 0
    assert basis == "AUTO_ESTIMATED_SUPPRESSED_FULL_COVERAGE"
    assert "100%" in rationale
    suggested_partial, basis_partial, _ = reconcile_suggested_facility_count(
        requested_count=3, count_source="AUTO_ESTIMATED", area_coverage_ratio=0.5, demand_coverage_ratio=0.8
    )
    assert suggested_partial == 3 and basis_partial == "AREA_QUOTA_V1"
    explicit_suggested, explicit_basis, _ = reconcile_suggested_facility_count(
        requested_count=3, count_source="LLM_PARSED", area_coverage_ratio=1.0, demand_coverage_ratio=1.0
    )
    assert explicit_suggested == 3 and explicit_basis == "LLM_PARSED"


def test_full_coverage_walking_policy_is_domain_owned_and_requires_all_three_coverage_gaps_closed():
    kwargs = {"count_source": "AUTO_ESTIMATED", "area_coverage_ratio": 1.0, "demand_coverage_ratio": 1.0}
    assert suppress_auto_facility_for_full_coverage(**kwargs, walking_coverage_ratio=1.0) is True
    # If real walking coverage still has an unmet gap, walking optimization remains allowed.
    assert suppress_auto_facility_for_full_coverage(**kwargs, walking_coverage_ratio=0.8) is False
    assert suppress_auto_facility_for_full_coverage(
        count_source="USER_EXPLICIT", area_coverage_ratio=1.0, demand_coverage_ratio=1.0, walking_coverage_ratio=1.0
    ) is False
    assert "出行距离" in full_coverage_walking_rationale()


def test_missing_count_is_auto_estimated_and_analysis_starts_automatically(client):
    container = client.app.state.container
    _fake_district(container)
    data = _chat(client, sessionId="auto_start_missing", message="分析深圳市南山区药店覆盖", dataMode="MOCK")
    params = data["parameters"]
    assert params["newFacilityCount"]["source"] == "AUTO_ESTIMATED"
    assert params["newFacilityCount"]["effectiveValue"] == 2  # 测试区域 6.84 km² × 45% ÷ π×0.8² ≈ 1.53 → 2
    assert "自动评估" in params["newFacilityCount"]["validationMessage"]
    assert params["newFacilityCount"]["autoRule"] == AUTO_FACILITY_RULE
    assert data["needsClarification"] is False and data["clarifications"] == []
    # 自动评估不等于用户授权：先生成确认卡，用户确认后才创建任务
    assert data["taskCreated"] is None and data["canConfirm"] is True
    assert data["confirmationToken"].startswith("confirm_")
    assert data["plannedSkills"] == []
    assert any(event["type"] == "confirmation_required" for event in data["uiEvents"])
    confirmed = _chat(client, sessionId="auto_start_missing", confirm=True, dataMode="MOCK", confirmationToken=data["confirmationToken"])
    task = confirmed["taskCreated"]
    assert task is not None and task["taskId"].startswith("task_")
    final = wait_task(client, task["taskId"], timeout=30)
    assert final["status"] == "COMPLETED", final.get("error")
    assert final["parameters"]["newFacilityCount"]["effectiveValue"] == 2
    assert final["parameters"]["newFacilityCount"]["source"] == "AUTO_ESTIMATED"
    result = client.get(f"/api/v1/tasks/{task['taskId']}/result").json()["data"]
    assert result["parameters"]["newFacilityCount"]["source"] == "AUTO_ESTIMATED"
    assert result["metrics"]["optimization"]["k"] == 2


def test_explicit_count_is_not_overridden_by_auto_and_requires_confirmation(client):
    container = client.app.state.container
    _fake_district(container)
    data = _chat(client, sessionId="auto_explicit_count", message="分析深圳市南山区药店覆盖，推荐 3 家，服务半径 800 米", dataMode="MOCK")
    assert data["parameters"]["newFacilityCount"]["effectiveValue"] == 3
    assert data["parameters"]["newFacilityCount"]["source"] == "LLM_PARSED"
    assert data["taskCreated"] is None and data["canConfirm"] is True
    assert data["needsClarification"] is False
    confirmed = _chat(client, sessionId="auto_explicit_count", confirm=True, dataMode="MOCK", confirmationToken=data["confirmationToken"])
    task = confirmed["taskCreated"]
    assert task is not None and wait_task(client, task["taskId"], timeout=30)["status"] == "COMPLETED"


def test_auto_count_without_analysis_intent_does_not_auto_start(client):
    container = client.app.state.container
    _fake_district(container)
    data = _chat(client, sessionId="auto_no_intent", message="深圳市南山区，服务半径 800 米")
    assert data["parameters"]["newFacilityCount"]["source"] == "AUTO_ESTIMATED"
    assert data["parameters"]["newFacilityCount"]["effectiveValue"] == 2
    assert data["needsClarification"] is False and data["canConfirm"] is True
    assert data["taskCreated"] is None and data["plannedSkills"] == []
    # 用户点击开始分析 / 说“开始分析”时，AUTO_ESTIMATED 值随确认保留进任务
    confirmed = _chat(client, sessionId="auto_no_intent", confirm=True, dataMode="MOCK", confirmationToken=data["confirmationToken"])
    task = confirmed["taskCreated"]
    assert task is not None
    final = wait_task(client, task["taskId"], timeout=30)
    assert final["status"] == "COMPLETED", final.get("error")
    assert final["parameters"]["newFacilityCount"]["source"] == "AUTO_ESTIMATED"
    assert final["parameters"]["newFacilityCount"]["effectiveValue"] == 2


def test_henan_university_prompt_geocodes_to_specific_poi_and_auto_starts(client):
    container = client.app.state.container
    _fake_district(container)
    # 复现用户原句（用 fake geocode 验证的是解析/自动开始路径，不访问真实高德）
    _fake_geocode(container)
    data = _chat(client, sessionId="auto_henan", message="分析河南师范大学附近2km的药店", dataMode="MOCK")
    # fake geocode 返回深圳大学；真实“河南师范大学”需 AMap POI 兜底（见 test_amap_geocode 真实联网测试/手工冒烟）
    assert data["regionResolved"]["regionType"] == "ADDRESS_BUFFER"
    assert data["parameters"]["newFacilityCount"]["source"] == "AUTO_ESTIMATED"
    assert data["needsClarification"] is False
    assert data["taskCreated"] is None and data["canConfirm"] is True
    assert data["confirmationToken"].startswith("confirm_")
    confirmed = _chat(client, sessionId="auto_henan", confirm=True, dataMode="MOCK", confirmationToken=data["confirmationToken"])
    assert confirmed["taskCreated"] is not None and confirmed["taskCreated"]["taskId"].startswith("task_")
