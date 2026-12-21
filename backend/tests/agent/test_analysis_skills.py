"""阶段 8：白名单 GIS/数据/解释工具（map.locate_region、data.fetch_*、spatial.normalize、environment.detect、explanation.compose）。"""

from __future__ import annotations

from tests.conftest import create_task, draw_region, wait_task


def _exec(container, name: str, payload: dict):
    return container.skills.execute(name, payload, services=container.application_services)


def test_skill_registry_http_description_exposes_stage8_tools(client):
    resp = client.get("/api/v1/agent/skills")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["registryVersion"] == "1.0.0"
    by_name = {item["name"]: item for item in data["skills"]}
    assert len(by_name) == 16 and "region.resolve_user_location" in by_name and "region.resize_buffer" in by_name
    for name in (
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
        "task.create_analysis",
    ):
        item = by_name[name]
        assert item["enabled"] is True
        assert item["inputSchema"]["type"] == "object" and item["outputSchema"]["type"] == "object"
        assert item["timeoutSeconds"] > 0 and isinstance(item["permissions"], list)
    # 目录自描述只读；未执行任何工具，不创建任务
    assert "taskCreated" not in data


def test_locate_region_skill_returns_viewport_from_region_store(client):
    container = client.app.state.container
    rid = draw_region(client)
    res = _exec(container, "map.locate_region", {"regionId": rid})
    assert res.success, res.error
    out = res.output
    assert out["regionId"] == rid and out["fit"] is True
    assert len(out["center"]) == 2 and len(out["bbox"]) == 4
    assert out["internalCoordinateSystem"] == "WGS84" and out["displayCoordinateSystem"] == "GCJ02"
    failed = _exec(container, "map.locate_region", {"regionId": "region_missing_stage8"})
    assert failed.status == "FAILED" and failed.error and failed.error["code"]


def test_data_fetch_skills_return_mock_layers_and_share_acquisition_cache(client):
    container = client.app.state.container
    rid = draw_region(client)
    names = {
        "pharmacies": "data.fetch_pharmacy_poi",
        "roads": "data.fetch_roads",
        "waterways": "data.fetch_waterways",
    }
    fetched: dict[str, dict] = {}
    cache_flags: list[bool] = []
    for layer, name in names.items():
        res = _exec(container, name, {"regionId": rid, "requestedDataMode": "MOCK"})
        assert res.success, res.error
        out = res.output
        assert out["layer"] == layer and out["regionId"] == rid and out["applicationType"] == "PHARMACY"
        assert out["requestedDataMode"] == "MOCK" and out["effectiveDataMode"] == "MOCK"
        assert isinstance(out["dataset"], dict) and "geojson" in out["dataset"]
        assert out["warnings"], "MOCK 必须披露模拟数据模式"
        cache_flags.append(out["cacheUsed"])
        fetched[layer] = out["dataset"]
    # 同区域/模式/行业的 data.fetch_* 复用同一次 MapDataService.acquire 结果
    assert cache_flags == [False, True, True]

    # 输入 schema/未知区域必须显式失败，不伪装成功
    bad_mode = _exec(container, "data.fetch_pharmacy_poi", {"regionId": rid, "requestedDataMode": "BOGUS"})
    assert bad_mode.status == "FAILED" and bad_mode.error["code"] == "SKILL_INPUT_INVALID"
    missing = _exec(container, "data.fetch_road_not_registered", {"regionId": rid})
    assert missing.status == "FAILED" and missing.error["code"] == "SKILL_NOT_REGISTERED"


def test_normalize_and_environment_skills_chain_with_fetched_mock_layers(client):
    container = client.app.state.container
    rid = draw_region(client)
    datasets: dict[str, dict] = {}
    for layer, name in (
        ("pharmacies", "data.fetch_pharmacy_poi"),
        ("roads", "data.fetch_roads"),
        ("waterways", "data.fetch_waterways"),
    ):
        res = _exec(container, name, {"regionId": rid, "requestedDataMode": "MOCK"})
        assert res.success, res.error
        datasets[layer] = res.output["dataset"]

    normalized = _exec(container, "spatial.normalize", {"regionId": rid, "datasets": datasets})
    assert normalized.success, normalized.error
    norm_out = normalized.output
    assert norm_out["regionId"] == rid
    assert set(norm_out["datasetKeys"]) >= {"pharmacies", "roads", "waterways"}
    assert set(norm_out["featureCounts"]) >= {"pharmacies", "roads", "waterways"}
    assert all(isinstance(count, int) and count >= 0 for count in norm_out["featureCounts"].values())
    assert norm_out["warnings"] and "覆盖" in norm_out["warnings"][0]

    env = _exec(container, "environment.detect", {"regionId": rid, "datasets": norm_out["datasets"], "dataMode": "MOCK"})
    assert env.success, env.error
    environment = env.output["environment"]
    assert env.output["dataMode"] == "MOCK" and environment["dataMode"] == "MOCK"
    assert "summary" in environment and environment["areaSquareKilometers"] > 0
    assert environment["roadFeatureCount"] >= 0 and environment["waterFeatureCount"] >= 0
    assert environment["warnings"], "MOCK 环境摘要必须披露模拟数据"

    empty = _exec(container, "spatial.normalize", {"regionId": rid, "datasets": {}})
    assert empty.status == "FAILED" and empty.error["code"] == "NORMALIZE_INPUT_EMPTY"


def test_coverage_euclidean_skill_uses_existing_facilities_and_threshold(client):
    container = client.app.state.container
    rid = draw_region(client)
    fetched = _exec(container, "data.fetch_pharmacy_poi", {"regionId": rid, "requestedDataMode": "MOCK"})
    assert fetched.success, fetched.error
    res = _exec(
        container,
        "coverage.euclidean",
        {"regionId": rid, "pharmaciesDataset": fetched.output["dataset"], "thresholdMeters": 800},
    )
    assert res.success, res.error
    out = res.output
    assert out["regionId"] == rid and out["thresholdMeters"] == 800
    metrics = out["metrics"]
    assert 0.0 <= metrics["areaCoverageRatio"] <= 1.0
    assert metrics["distanceType"] == "EUCLIDEAN" and metrics["thresholdMeters"] == 800
    assert out["facilityCount"] == metrics["facilityCount"]
    assert "不包含候选点/MCLP/What-if" in out["note"]
    invalid = _exec(container, "coverage.euclidean", {"regionId": rid, "pharmaciesDataset": fetched.output["dataset"], "thresholdMeters": 0})
    assert invalid.status == "FAILED" and invalid.error["code"] == "SKILL_INPUT_INVALID"


def test_candidate_generate_and_score_skill_from_mock_datasets(client):
    container = client.app.state.container
    rid = draw_region(client)
    layers: dict[str, dict] = {}
    for layer, name in (
        ("pharmacies", "data.fetch_pharmacy_poi"),
        ("roads", "data.fetch_roads"),
        ("waterways", "data.fetch_waterways"),
    ):
        res = _exec(container, name, {"regionId": rid, "requestedDataMode": "MOCK"})
        assert res.success, res.error
        layers[layer] = res.output["dataset"]
    res = _exec(
        container,
        "candidate.generate_and_score",
        {
            "regionId": rid,
            "pharmaciesDataset": layers["pharmacies"],
            "roadsDataset": layers["roads"],
            "waterwaysDataset": layers["waterways"],
            "thresholdMeters": 800,
            "newFacilityCount": 2,
        },
    )
    assert res.success, res.error
    out = res.output
    assert out["requestedFacilityCount"] == 2 and out["coverageOnly"] is False and out["skipped"] is False
    assert out["candidateCount"] == len(out["candidates"])
    assert out["demandPointCount"] > 0 and out["demandGridIsProxy"] is True and out["demandGridNotPopulation"] is True
    assert out["selectedCandidateIds"] == [] and "未运行 MCLP" in out["note"]
    assert isinstance(out["scoring"], dict) and "version" in out["scoring"]
    if out["candidateCount"] > 0:
        assert len(out["singlePointTopIds"]) == min(5, out["candidateCount"])
        first = out["candidates"][0]
        assert first["candidateId"].startswith("cand_") and "score" in first and "scoreBreakdown" in first

    zero = _exec(
        container,
        "candidate.generate_and_score",
        {
            "regionId": rid,
            "pharmaciesDataset": layers["pharmacies"],
            "thresholdMeters": 800,
            "newFacilityCount": 0,
        },
    )
    assert zero.success, zero.error
    assert zero.output["candidateCount"] == 0 and zero.output["skipped"] is True and zero.output["coverageOnly"] is True
    assert zero.output["selectedCandidateIds"] == []


def test_solve_mclp_skill_calls_existing_solver_on_small_problem(client):
    container = client.app.state.container
    res = _exec(
        container,
        "optimization.solve_mclp",
        {"weights": [1.0, 2.0, 3.0], "covering": [[0], [0, 1], [1]], "k": 1, "timeLimitSeconds": 2.0},
    )
    assert res.success, res.error
    solution = res.output["solution"]
    assert solution["status"] in ("OPTIMAL", "FEASIBLE")
    assert solution["hasSolution"] is True and solution["selectedIndices"] == [1]
    assert abs(solution["objectiveValue"] - 5.0) <= 1e-6
    assert res.output["timeLimitSeconds"] == 2.0
    bad = _exec(container, "optimization.solve_mclp", {"weights": [1.0], "covering": [[0], [1]], "k": 1})
    assert bad.status == "FAILED" and bad.error["code"] == "MCLP_INPUT_INVALID"


def test_task_graph_invokes_environment_and_explanation_via_skill_registry(client, monkeypatch):
    container = client.app.state.container
    rid = draw_region(client)
    original_execute = container.skills.execute
    calls: list[str] = []

    def spying_execute(name, raw_input, **kwargs):
        calls.append(name)
        return original_execute(name, raw_input, **kwargs)

    monkeypatch.setattr(container.skills, "execute", spying_execute)
    tid = create_task(client, rid, data_mode="MOCK")
    finished = wait_task(client, tid)
    assert finished["status"] == "COMPLETED", finished.get("error")
    # 阶段 11–16：任务图的六个节点现在真的经 Registry 白名单执行；其余任务节点仍走既有直接流水线
    assert "map.locate_region" in calls and "spatial.normalize" in calls
    assert "environment.detect" in calls and "explanation.compose" in calls and "coverage.euclidean" in calls
    assert "optimization.solve_mclp" in calls
    assert "task.create_analysis" not in calls  # 本测试走 /tasks 直接创建，不经过对话 Planner
    result = client.get(f"/api/v1/tasks/{tid}/result").json()["data"]
    assert result["environment"]["dataMode"] == "MOCK"
    assert "areaSquareKilometers" in result["environment"]
    assert result["explanation"]["validation"] in ("TEMPLATE_ONLY", "PASSED_NUMBER_GROUNDING")
    assert result["postValidation"]["passed"] is True


def test_explanation_compose_skill_uses_template_when_llm_disabled(client):
    container = client.app.state.container
    evidence = {
        "metrics": {"coverage": {"areaCoverageRatio": 0.1}},
        "parameters": {},
        "dataMode": {"effectiveDataMode": "MOCK"},
        "selectedCandidateIds": [],
    }
    res = _exec(container, "explanation.compose", {"evidence": evidence, "templateSummary": "测试模板摘要：仅用于验证 compose 工具。"})
    assert res.success, res.error
    out = res.output
    assert out["templateSummary"].startswith("测试模板摘要")
    assert out["narration"] == out["templateSummary"]
    assert out["llmUsed"] is False and out["validation"] == "TEMPLATE_ONLY"
    assert out["audit"]["promptVersion"] == "explanation_v1.0.0" and out["audit"]["attempts"] == 0

    empty = _exec(container, "explanation.compose", {"evidence": {}})
    assert empty.status == "FAILED" and empty.error["code"] == "EXPLANATION_INPUT_INVALID"
