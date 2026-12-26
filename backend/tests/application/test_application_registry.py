"""配置驱动行业策略框架测试：自动发现、配置校验、动态解析与端到端任务。"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from app.agent.rule_parser import rule_parse
from app.applications.base import ApplicationConfigError, validate_application_config
from app.applications.registry import ApplicationRegistry
from app.core.exceptions import AppError
from tests.conftest import draw_region, make_client, make_settings, wait_task

PHARMACY_CONFIG = json.loads(
    (Path(__file__).resolve().parents[2] / "app" / "applications" / "pharmacy" / "config.json").read_text(encoding="utf-8")
)


def _charging_station_config() -> dict:
    config = copy.deepcopy(PHARMACY_CONFIG)
    config.update(
        {
            "applicationType": "CHARGING_STATION",
            "displayName": "充电站选址与服务覆盖分析",
            "facilityLabel": "充电站",
            "aliases": ["充电站", "充电桩"],
            "diagnosticKeywords": ["充电站", "充电桩"],
            "facilityPoiKeywords": ["充电站"],
            "osmFallback": {"key": "amenity", "value": "charging_station", "datasetType": "CHARGING_STATION_POI"},
            "disclaimers": ["充电站候选点为待核查的分析位置，不构成建设审批或投资建议。"],
        }
    )
    return config


def test_default_registry_auto_discovers_pharmacy_and_reports_supported():
    registry = ApplicationRegistry()
    assert registry.supported() == ["PHARMACY"]
    assert registry.default_type() == "PHARMACY"
    strategy = registry.get("pharmacy")
    assert strategy.applicationType == "PHARMACY" and strategy.facilityLabel == "药店"
    assert "药店" in strategy.aliases and strategy.osm_fallback["value"] == "pharmacy"
    assert strategy.diagnostic_keywords == ["药店", "药房"]
    with pytest.raises(AppError) as exc:
        registry.get("HOSPITAL")
    assert exc.value.code == "UNSUPPORTED_APPLICATION"
    assert exc.value.details["supported"] == ["PHARMACY"]
    assert "药店（PHARMACY）" in exc.value.message


def test_registry_auto_discovers_new_industry_from_config_directory(tmp_path):
    (tmp_path / "pharmacy").mkdir()
    (tmp_path / "pharmacy" / "config.json").write_text(json.dumps(PHARMACY_CONFIG, ensure_ascii=False), encoding="utf-8")
    (tmp_path / "charging_station").mkdir()
    (tmp_path / "charging_station" / "config.json").write_text(
        json.dumps(_charging_station_config(), ensure_ascii=False), encoding="utf-8"
    )
    (tmp_path / "_template").mkdir()
    (tmp_path / "_template" / "config.json").write_text("{not-json}", encoding="utf-8")  # 下划线目录必须忽略

    registry = ApplicationRegistry(tmp_path)
    assert registry.supported() == ["CHARGING_STATION", "PHARMACY"]
    strategy = registry.get("CHARGING_STATION")
    assert strategy.displayName == "充电站选址与服务覆盖分析"
    assert strategy.facilityLabel == "充电站" and strategy.aliases == ["充电站", "充电桩"]
    assert strategy.parameter_schema()[0]["name"] == "newFacilityCount"
    assert strategy.osm_fallback == {"key": "amenity", "value": "charging_station", "datasetType": "CHARGING_STATION_POI"}
    assert "充电站（CHARGING_STATION）" in registry.supported_summary()
    assert registry.default_type() == "PHARMACY"
    described = {item["applicationType"]: item for item in registry.describe()}
    assert described["CHARGING_STATION"]["facilityLabel"] == "充电站"


def test_config_validation_rejects_invalid_industry_configs():
    bad_missing = copy.deepcopy(_charging_station_config())
    del bad_missing["facilityLabel"]
    with pytest.raises(ApplicationConfigError) as missing:
        validate_application_config(bad_missing)
    assert "facilityLabel" in str(missing.value)

    bad_type = copy.deepcopy(_charging_station_config())
    bad_type["applicationType"] = "charging-station!"
    with pytest.raises(ApplicationConfigError):
        validate_application_config(bad_type)

    duplicate = copy.deepcopy(_charging_station_config())
    duplicate["parameterSpecs"].append(copy.deepcopy(duplicate["parameterSpecs"][0]))
    with pytest.raises(ApplicationConfigError) as dup:
        validate_application_config(duplicate)
    assert "重复" in str(dup.value)

    bad_score = copy.deepcopy(_charging_station_config())
    bad_score["scoring"]["weights"]["demandDensity"] = "heavy"
    with pytest.raises(ApplicationConfigError):
        validate_application_config(bad_score)


def test_rule_parser_recognizes_dynamically_registered_industry():
    registry = ApplicationRegistry()
    registry.register_config(_charging_station_config(), source="<test>")
    parsed = rule_parse("分析南山区充电站覆盖，推荐 2 家，服务半径 500 米", applications=registry)
    assert parsed.applicationType == "CHARGING_STATION"
    assert parsed.newFacilityCount == 2 and parsed.serviceThresholdMeters == 500.0
    # 未注册的设施仍识别为不支持
    hospital = rule_parse("分析南山区医院覆盖，推荐 2 家", applications=registry)
    assert hospital.applicationType == "UNSUPPORTED"
    assert "仅支持" in (hospital.unsupportedReason or "") and "药店（PHARMACY）" in (hospital.unsupportedReason or "")

    # 注册医院后，同一个词从“不支持”变为受支持行业
    hospital_config = copy.deepcopy(PHARMACY_CONFIG)
    hospital_config.update(
        {
            "applicationType": "HOSPITAL",
            "displayName": "医院选址与服务覆盖分析",
            "facilityLabel": "医院",
            "aliases": ["医院", "诊所"],
            "diagnosticKeywords": ["医院", "诊所"],
            "facilityPoiKeywords": ["医院"],
            "osmFallback": {"key": "amenity", "value": "hospital", "datasetType": "HOSPITAL_POI"},
        }
    )
    registry.register_config(hospital_config, source="<test>")
    parsed_hospital = rule_parse("分析南山区医院覆盖，推荐 3 家，服务半径 1500 米", applications=registry)
    assert parsed_hospital.applicationType == "HOSPITAL"
    assert parsed_hospital.newFacilityCount == 3 and parsed_hospital.serviceThresholdMeters == 1500.0
    assert rule_parse("分析南山区学校覆盖", applications=registry).applicationType == "UNSUPPORTED"


def test_new_industry_chat_flow_creates_task_with_registered_application_type(client):
    from tests.api.test_selected_location_context import _context
    from tests.interaction.scenario_runner import ConversationScenario

    container = client.app.state.container
    container.applications.register_config(_charging_station_config(), source="<test>")
    scenario = ConversationScenario(client=client, session_id="charging_station_chat")
    first = scenario.chat(
        "分析当前位置500米内的充电站，推荐 2 家",
        locationContext=_context(name="测试中心"),
    )
    assert first["supported"] is True and first["canConfirm"] is True and first["taskCreated"] is None
    assert scenario.draft()["applicationType"] == "CHARGING_STATION"
    assert first["regionResolved"]["radiusMeters"] == pytest.approx(500.0)
    assert "充电站" in first["reply"] and "药店服务半径" not in first["reply"]
    assert scenario.tasks() == []
    confirmed = scenario.confirm()
    task_created = confirmed["taskCreated"]
    assert task_created is not None, confirmed.get("reply")
    final = wait_task(client, task_created["taskId"], timeout=35)
    assert final["status"] == "COMPLETED", final.get("error")
    result = client.get(f"/api/v1/tasks/{task_created['taskId']}/result").json()["data"]
    assert result["applicationType"] == "CHARGING_STATION"
    assert result["displayName"] == "充电站选址与服务覆盖分析"
    layers = client.get(f"/api/v1/tasks/{task_created['taskId']}/layers").json()["data"]["items"]
    assert any(item["title"] == "现有充电站 POI" for item in layers)


def test_new_industry_runs_mock_task_end_to_end_after_config_registration():
    settings = make_settings(data_mode="MOCK")
    with make_client(settings) as c:
        container = c.app.state.container
        container.applications.register_config(_charging_station_config(), source="<test>")
        parse_result = container.request_parsing.parse("分析南山区充电站覆盖，推荐 2 家，服务半径 500 米", "CHARGING_STATION")
        assert parse_result.parsed.applicationType == "CHARGING_STATION"
        assert parse_result.supported is True

        rid = draw_region(c)
        resp = c.post(
            "/api/v1/analyses",
            json={
                "region": {"regionId": rid},
                "applicationType": "CHARGING_STATION",
                "userPrompt": "分析充电站覆盖，推荐 2 家，服务半径 500 米",
                "dataMode": "MOCK",
                "analysisConfig": {"newFacilityCount": {"value": 2, "source": "USER_EXPLICIT"}},
            },
        )
        assert resp.status_code == 202, resp.text
        tid = resp.json()["data"]["taskId"]
        final = wait_task(c, tid, timeout=35)
        assert final["status"] == "COMPLETED", final.get("error")
        result = c.get(f"/api/v1/tasks/{tid}/result").json()["data"]
        assert result["applicationType"] == "CHARGING_STATION"
        assert result["displayName"] == "充电站选址与服务覆盖分析"
        assert "充电站" in result["summary"] and "药店" not in result["summary"]
        assert "充电站" in result["report"]["sections"][0]["paragraphs"][1]
        assert result["metrics"]["coverage"]["facilityCount"] > 0
        assert result["datasets"] and all(ds["provider"] != "MOCK" or ds["dataMode"] == "MOCK" for ds in result["datasets"])
        layers = c.get(f"/api/v1/tasks/{tid}/layers").json()["data"]["items"]
        facilities = next(item for item in layers if item["layerId"] == "facilities")
        assert facilities["title"] == "现有充电站 POI"
        plan = result["taskPlan"]
        assert plan["coverageOnly"] is False
        title_step = next(step for step in plan["steps"] if step["node"] == "run_coverage_analysis")
        assert "充电站" in title_step["title"]

        # 未注册行业请求仍被明确拒绝
        bad = c.post(
            "/api/v1/analyses",
            json={"region": {"regionId": rid}, "applicationType": "HOSPITAL", "userPrompt": "分析医院覆盖", "dataMode": "MOCK"},
        )
        assert bad.status_code == 422
        assert bad.json()["code"] == "UNSUPPORTED_APPLICATION"
