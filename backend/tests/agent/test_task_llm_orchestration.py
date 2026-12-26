"""任务内节点级 LLM 自主编排测试（DAG 校验、决策回退、数据源偏好、失败切换重试）。"""

from __future__ import annotations

from types import SimpleNamespace

from app.agent.graph.llm_orchestrator import (
    TASK_ORCHESTRATION_PROMPT_VERSION,
    TaskOrchestrationDecision,
    TaskOrchestrator,
    allowed_next_nodes,
    can_skip_node,
    deterministic_next_node,
)
from app.core.exceptions import AppError
from app.domain.dataset import UnifiedDataset, make_dataset_id
from tests.conftest import create_task, draw_region, make_client, make_settings, task_events, wait_task

# ------------------------------------------------------------------ DAG 规则


def _params(k: int) -> dict:
    return {"newFacilityCount": {"effectiveValue": k, "source": "USER_EXPLICIT"}}


def _state(k: int = 2, **extra) -> dict:
    return {"parameters": _params(k), "requested_data_mode": "REAL", **extra}


def test_allowed_next_nodes_follow_dag_prerequisites_and_skip_policy():
    # 归一化之后：环境诊断与算法选择都可执行
    done = ["acquire_region_data", "normalize_spatial_data"]
    allowed = allowed_next_nodes("normalize_spatial_data", _state(2), done)
    assert allowed == ["detect_environment", "select_algorithm"]
    assert deterministic_next_node("normalize_spatial_data", _state(2)) == "detect_environment"

    # 先选算法（延迟环境诊断）：覆盖分析或补做环境诊断都合法
    done2 = [*done, "select_algorithm"]
    assert allowed_next_nodes("select_algorithm", _state(2), done2) == ["detect_environment", "run_coverage_analysis"]

    # k=0：组合优化不可选，候选后只能直接进入证据构建（默认环境诊断已完成）
    done_k0 = [*done, "detect_environment", "select_algorithm", "run_coverage_analysis", "generate_candidates"]
    assert allowed_next_nodes("generate_candidates", _state(0), done_k0) == ["build_evidence"]
    assert can_skip_node("run_optimization", _state(0)) is True
    assert can_skip_node("run_optimization", _state(2)) is False
    assert can_skip_node("detect_environment", _state(0)) is False

    # k>0：不能跳过组合优化；若环境诊断还未做，则可先补环境诊断
    done_k2 = list(done_k0)
    assert allowed_next_nodes("generate_candidates", _state(2), done_k2) == ["run_optimization"]
    done_env_pending = [*done, "select_algorithm", "run_coverage_analysis", "generate_candidates"]
    assert allowed_next_nodes("generate_candidates", _state(2), done_env_pending) == ["detect_environment", "run_optimization"]
    done_opt_env_pending = [*done_env_pending, "run_optimization"]
    assert allowed_next_nodes("run_optimization", _state(2), done_opt_env_pending) == ["detect_environment"]
    # 环境诊断完成后才能构建证据
    assert allowed_next_nodes("detect_environment", _state(2), [*done_opt_env_pending, "detect_environment"]) == ["build_evidence"]


# ------------------------------------------------------------------ LLM 决策器


class _FakeStructuredLLM:
    def __init__(self, result):
        self._result = result
        self.invocations: list[list] = []

    def with_structured_output(self, schema, include_raw: bool = False):
        parent = self

        class _Structured:
            def invoke(self, messages):
                parent.invocations.append(messages)
                if isinstance(parent._result, Exception):
                    raise parent._result
                raw = SimpleNamespace(usage_metadata={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15})
                return {"parsed": parent._result, "raw": raw}

        return _Structured()


def _llm_settings():
    return make_settings(
        deepseek_api_key="test-key",
        agent_llm_enabled=True,
        agent_task_dynamic_orchestration=True,
        agent_task_orchestration_max_retries=1,
    )


def test_task_orchestrator_llm_choice_validation_and_deterministic_fallback(monkeypatch):
    orch = TaskOrchestrator(_llm_settings())
    assert orch.available is True
    decision = TaskOrchestrationDecision(action="next", nextNode="select_algorithm", sourcePreference="AUTO", reason="先选算法")
    fake = _FakeStructuredLLM(decision)
    monkeypatch.setattr(orch, "_build_llm", lambda: fake)
    result = orch.decide_next(
        current_node="normalize_spatial_data",
        allowed_next=["detect_environment", "select_algorithm"],
        deterministic_next="detect_environment",
        state=_state(2),
        observations={"facilityCount": 4},
    )
    assert result["source"] == "LLM" and result["nextNode"] == "select_algorithm" and result["action"] == "reorder"
    assert result["tokenUsage"]["total_tokens"] == 15
    assert result["promptVersion"] == TASK_ORCHESTRATION_PROMPT_VERSION
    assert len(fake.invocations) == 1
    # 请求上下文包含合法候选与观测
    sent = str(fake.invocations[0][1].content)
    assert "select_algorithm" in sent and "facilityCount" in sent

    # 非法 nextNode：拒绝并回退确定性后继
    bad = _FakeStructuredLLM(TaskOrchestrationDecision(action="next", nextNode="persist_result", reason="乱选"))
    monkeypatch.setattr(orch, "_build_llm", lambda: bad)
    fallback = orch.decide_next(
        current_node="normalize_spatial_data",
        allowed_next=["detect_environment", "select_algorithm"],
        deterministic_next="detect_environment",
        state=_state(2),
    )
    assert fallback["source"] == "DETERMINISTIC" and fallback["nextNode"] == "detect_environment"
    assert str(fallback["fallbackReason"]).startswith("INVALID_NEXT_NODE:")

    # LLM 抛错：回退确定性后继，不阻断任务
    broken = _FakeStructuredLLM(RuntimeError("llm down"))
    monkeypatch.setattr(orch, "_build_llm", lambda: broken)
    failed = orch.decide_next(
        current_node="normalize_spatial_data",
        allowed_next=["detect_environment", "select_algorithm"],
        deterministic_next="detect_environment",
        state=_state(2),
    )
    assert failed["source"] == "DETERMINISTIC" and failed["nextNode"] == "detect_environment"
    assert "RuntimeError" in str(failed["fallbackReason"])


def test_task_orchestrator_skips_llm_when_no_choice_or_no_llm(monkeypatch):
    # 无 LLM Key：即使有多个候选也只回退确定性
    disabled = TaskOrchestrator(make_settings())
    assert disabled.available is False
    result = disabled.decide_next(
        current_node="normalize_spatial_data",
        allowed_next=["detect_environment", "select_algorithm"],
        deterministic_next="detect_environment",
        state=_state(2),
    )
    assert result["source"] == "DETERMINISTIC" and result["nextNode"] == "detect_environment"
    assert result["fallbackReason"] == "LLM_DISABLED"

    # 唯一合法后继：不浪费 LLM 调用
    orch = TaskOrchestrator(_llm_settings())
    fake = _FakeStructuredLLM(RuntimeError("should not be called"))
    monkeypatch.setattr(orch, "_build_llm", lambda: fake)
    forced = orch.decide_next(
        current_node="run_optimization",
        allowed_next=["detect_environment"],
        deterministic_next="detect_environment",
        state=_state(2),
    )
    assert forced["source"] == "DETERMINISTIC" and forced["nextNode"] == "detect_environment"
    assert fake.invocations == []


def test_task_orchestrator_source_preference_and_failure_retry_rules(monkeypatch):
    orch = TaskOrchestrator(_llm_settings())
    pref = TaskOrchestrationDecision(action="next", nextNode="acquire_region_data", sourcePreference="OSM", reason="直接用 OSM")
    monkeypatch.setattr(orch, "_build_llm", lambda: _FakeStructuredLLM(pref))
    result = orch.decide_next(
        current_node="orchestrate_plan",
        allowed_next=["acquire_region_data"],
        deterministic_next="acquire_region_data",
        state=_state(2),
    )
    assert result["source"] == "LLM" and result["sourcePreference"] == "OSM"

    retry = TaskOrchestrationDecision(action="retry", sourcePreference="OSM", reason="高德故障，改用 OSM")
    monkeypatch.setattr(orch, "_build_llm", lambda: _FakeStructuredLLM(retry))
    decided = orch.decide_after_failure(
        node="normalize_spatial_data",
        error_code="DATA_PROVIDER_ERROR",
        error_message="amap timeout",
        attempt=1,
        max_retries=1,
        current_source_preference="AUTO",
        state=_state(2),
    )
    assert decided["action"] == "retry" and decided["sourcePreference"] == "OSM" and decided["source"] == "LLM"

    # 没换数据源不算重试
    same = orch.decide_after_failure(
        node="normalize_spatial_data",
        error_code="DATA_PROVIDER_ERROR",
        error_message="amap timeout",
        attempt=1,
        max_retries=1,
        current_source_preference="OSM",
        state=_state(2),
    )
    assert same["action"] == "fail"

    # 错误码/节点不在白名单或超过重试上限：不调用 LLM，直接 fail
    fake = _FakeStructuredLLM(RuntimeError("should not be called"))
    monkeypatch.setattr(orch, "_build_llm", lambda: fake)
    non_retryable = orch.decide_after_failure(
        node="build_evidence",
        error_code="DATA_PROVIDER_ERROR",
        error_message="x",
        attempt=1,
        max_retries=1,
        current_source_preference="AUTO",
        state=_state(2),
    )
    exhausted = orch.decide_after_failure(
        node="normalize_spatial_data",
        error_code="DATA_PROVIDER_ERROR",
        error_message="x",
        attempt=2,
        max_retries=1,
        current_source_preference="AUTO",
        state=_state(2),
    )
    assert non_retryable["action"] == "fail" and exhausted["action"] == "fail"
    assert fake.invocations == []


# ------------------------------------------------------------------ 集成：伪编排器


class _FakeTaskOrchestrator:
    """测试替身：可用、按规则返回 LLM 决策；记录调用以便断言。"""

    available = True

    def __init__(self, *, plan_preference: str = "AUTO", reorder_after: str | None = None, retry_with: str | None = None) -> None:
        self.plan_preference = plan_preference
        self.reorder_after = reorder_after
        self.retry_with = retry_with
        self.next_calls: list[dict] = []
        self.failure_calls: list[dict] = []

    def _decision(self, **overrides) -> dict:
        base = {
            "action": "next",
            "nextNode": None,
            "sourcePreference": "AUTO",
            "source": "LLM",
            "reason": "测试编排决策",
            "promptVersion": TASK_ORCHESTRATION_PROMPT_VERSION,
            "model": "fake-orchestrator",
            "tokenUsage": {"total_tokens": 12},
            "fallbackReason": None,
            "elapsedMs": 1.0,
        }
        base.update(overrides)
        return base

    def decide_next(self, *, current_node, allowed_next, deterministic_next, state, observations=None, facility_label="药店"):
        self.next_calls.append(
            {
                "currentNode": current_node,
                "allowedNext": list(allowed_next),
                "deterministicNext": deterministic_next,
                "observations": observations or {},
            }
        )
        if current_node == "orchestrate_plan" and self.plan_preference != "AUTO":
            return self._decision(
                nextNode="acquire_region_data",
                sourcePreference=self.plan_preference,
                action="next",
                reason=f"任务编排器选择数据源偏好 {self.plan_preference}",
            )
        if self.reorder_after is not None and current_node == self.reorder_after:
            target = "select_algorithm" if "select_algorithm" in allowed_next else deterministic_next
            return self._decision(
                action="reorder",
                nextNode=target,
                reason="先选择算法，把环境诊断延后到证据构建之前",
            )
        return self._decision(nextNode=deterministic_next)

    def decide_after_failure(self, *, node, error_code, error_message, attempt, max_retries, current_source_preference, state):
        self.failure_calls.append(
            {
                "node": node,
                "errorCode": error_code,
                "attempt": attempt,
                "maxRetries": max_retries,
                "currentSourcePreference": current_source_preference,
            }
        )
        if self.retry_with:
            return self._decision(
                action="retry",
                sourcePreference=self.retry_with,
                reason=f"高德数据源故障，切换 {self.retry_with} 重试当前节点",
            )
        return self._decision(action="fail", reason="不重试")


def _dataset(dataset_type: str, provider: str = "OSM", features: list[dict] | None = None, *, quality: str = "GOOD") -> UnifiedDataset:
    feats = features or []
    return UnifiedDataset(
        dataset_id=make_dataset_id(provider, dataset_type),
        dataset_type=dataset_type,
        provider=provider,
        data_mode="REAL",
        feature_count=len(feats),
        quality_status=quality,
        geojson={"type": "FeatureCollection", "features": feats},
    )


def _osm_features(base_lng: float = 113.926, base_lat: float = 22.526) -> list[dict]:
    return [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [base_lng + i * 0.002, base_lat + i * 0.001]},
            "properties": {"name": f"OSM 药店{i}", "amenity": "pharmacy"},
        }
        for i in range(4)
    ]


def _fake_osm_bundle(bbox):
    return {
        "roads": _dataset("ROAD", "OSM", []),
        "waterways": _dataset("WATERWAY", "OSM", []),
        "bridges": _dataset("BRIDGE_TUNNEL", "OSM", [], quality="DEGRADED"),
    }


def test_task_reorders_nodes_via_orchestrator_and_records_revisions():
    settings = make_settings(data_mode="MOCK")
    with make_client(settings) as c:
        container = c.app.state.container
        fake = _FakeTaskOrchestrator(reorder_after="normalize_spatial_data")
        container.nodes.task_orchestrator = fake
        rid = draw_region(c)
        tid = create_task(
            c,
            rid,
            data_mode="MOCK",
            analysis_config={"newFacilityCount": {"value": 2, "source": "USER_EXPLICIT"}},
        )
        final = wait_task(c, tid, timeout=45)
        assert final["status"] == "COMPLETED", final.get("error")
        result = c.get(f"/api/v1/tasks/{tid}/result").json()["data"]
        plan = result["taskPlan"]
        assert plan["orchestration"]["mode"] == "LLM_ORCHESTRATED"
        decisions = plan["orchestration"]["decisions"]
        reorder = next(item for item in decisions if item["afterNode"] == "normalize_spatial_data")
        assert reorder["source"] == "LLM" and reorder["nextNode"] == "select_algorithm"
        assert reorder["action"] == "reorder" and reorder["deterministicNext"] == "detect_environment"
        # 归一化之后确实给了两个合法候选
        call = next(item for item in fake.next_calls if item["currentNode"] == "normalize_spatial_data")
        assert call["allowedNext"] == ["detect_environment", "select_algorithm"]
        revisions = plan["revisions"]
        reorder_rev = next(item for item in revisions if item["kind"] == "STEP_REORDER")
        assert reorder_rev["fromNode"] == "detect_environment" and reorder_rev["toNode"] == "select_algorithm"
        assert reorder_rev["decidedBy"] == "LLM" and "环境诊断" in reorder_rev["reason"]
        # 实际执行顺序：算法选择事件早于环境诊断事件（环境被延迟到证据构建前）
        events = task_events(c, tid)
        types = [item["eventType"] for item in events]
        assert types.index("algorithm_selected") < types.index("environment_detected")
        revised = [item for item in events if item["eventType"] == "task_plan_revised"]
        assert any(item["data"].get("revision", {}).get("kind") == "STEP_REORDER" for item in revised)


def test_task_uses_osm_first_when_orchestrator_chooses_osm_and_skips_amap_poi():
    settings = make_settings(data_mode="REAL")
    with make_client(settings) as c:
        container = c.app.state.container
        fake = _FakeTaskOrchestrator(plan_preference="OSM")
        container.nodes.task_orchestrator = fake
        pharmacy_amap_calls: list[str] = []

        def fake_amap_fetch(keyword, bbox, dataset_type="PHARMACY_POI", max_pages=1):
            if dataset_type == "PHARMACY_POI":
                pharmacy_amap_calls.append(keyword)
                raise AssertionError("编排器已选择 OSM 优先，不应调用高德药店 POI")
            return _dataset(dataset_type, "AMAP", [])

        container.amap.fetch_pois = fake_amap_fetch

        def fake_osm_facilities(bbox, **kwargs):
            assert kwargs["osm_key"] == "amenity" and kwargs["osm_value"] == "pharmacy"
            return _dataset("PHARMACY_POI", "OSM", _osm_features()).model_copy(
                update={"meta": {"retrievalMethod": "OSM_OVERPASS_PHARMACY"}}
            )

        container.map_data.osm.fetch_facilities = fake_osm_facilities
        container.map_data.osm.fetch_bundle = _fake_osm_bundle
        rid = draw_region(c)
        tid = create_task(
            c,
            rid,
            data_mode="REAL",
            analysis_config={"newFacilityCount": {"value": 0, "source": "USER_EXPLICIT"}},
        )
        final = wait_task(c, tid, timeout=45)
        assert final["status"] == "COMPLETED", final.get("error")
        result = c.get(f"/api/v1/tasks/{tid}/result").json()["data"]
        plan = result["taskPlan"]
        assert pharmacy_amap_calls == []
        assert plan["dataSources"]["sourcePreference"] == "OSM"
        assert plan["dataSources"]["effectivePreference"] == "OSM_OVERPASS"
        pref_rev = next(item for item in plan["revisions"] if item["kind"] == "SOURCE_PREFERENCE")
        assert pref_rev["sourcePreference"] == "OSM" and pref_rev["decidedBy"] == "LLM"
        switch = next(item for item in plan["revisions"] if item["kind"] == "DATA_SOURCE_SWITCH")
        assert switch["fromSource"] == "AMAP_POI_SKIPPED_BY_ORCHESTRATOR"
        assert switch["toSource"] == "OSM_OVERPASS_PHARMACY"
        assert fake.next_calls[0]["currentNode"] == "orchestrate_plan"
        assert result["datasets"] and result["dataMode"]["effectiveDataMode"] == "REAL"
        # 切换原因在结果中可追溯（数据集元数据/限制披露/摘要任意位置）
        assert "任务编排器决定跳过 AMAP" in str(result)


def test_task_retries_normalize_with_switched_source_after_provider_error():
    settings = make_settings(data_mode="REAL", agent_task_orchestration_max_retries=1)
    with make_client(settings) as c:
        container = c.app.state.container
        fake = _FakeTaskOrchestrator(retry_with="OSM")
        container.nodes.task_orchestrator = fake
        pharmacy_amap_attempts: list[str] = []

        def failing_amap(keyword, bbox, dataset_type="PHARMACY_POI", max_pages=1):
            if dataset_type == "PHARMACY_POI":
                pharmacy_amap_attempts.append(keyword)
                raise AppError("DATA_PROVIDER_ERROR", "高德 POI 服务超时", {"provider": "AMAP"}, 503)
            return _dataset(dataset_type, "AMAP", [])

        container.amap.fetch_pois = failing_amap

        def fake_osm_facilities(bbox, **kwargs):
            return _dataset("PHARMACY_POI", "OSM", _osm_features()).model_copy(
                update={"meta": {"retrievalMethod": "OSM_OVERPASS_PHARMACY"}}
            )

        container.map_data.osm.fetch_facilities = fake_osm_facilities
        container.map_data.osm.fetch_bundle = _fake_osm_bundle
        rid = draw_region(c)
        tid = create_task(
            c,
            rid,
            data_mode="REAL",
            analysis_config={"newFacilityCount": {"value": 0, "source": "USER_EXPLICIT"}},
        )
        final = wait_task(c, tid, timeout=60)
        assert final["status"] == "COMPLETED", final.get("error")
        # 第一次尝试调用高德失败；重试切换 OSM 后不再调用高德药店 POI
        assert len(pharmacy_amap_attempts) == 1
        assert fake.failure_calls and fake.failure_calls[0]["node"] == "normalize_spatial_data"
        assert fake.failure_calls[0]["errorCode"] == "DATA_PROVIDER_ERROR"
        assert fake.failure_calls[0]["currentSourcePreference"] == "AUTO"
        result = c.get(f"/api/v1/tasks/{tid}/result").json()["data"]
        plan = result["taskPlan"]
        retry_rev = next(item for item in plan["revisions"] if item["kind"] == "NODE_RETRY")
        assert retry_rev["fromSource"] == "AUTO" and retry_rev["toSource"] == "OSM"
        assert retry_rev["errorCode"] == "DATA_PROVIDER_ERROR" and retry_rev["decidedBy"] == "LLM"
        retry_decision = next(item for item in plan["orchestration"]["decisions"] if item["action"] == "retry")
        assert retry_decision["errorCode"] == "DATA_PROVIDER_ERROR" and retry_decision["toSource"] == "OSM"
        events = task_events(c, tid)
        revised = [item for item in events if item["eventType"] == "task_plan_revised"]
        assert any(item["data"].get("revision", {}).get("kind") == "NODE_RETRY" for item in revised)
