"""P1-5：最终任务结果的 provenance 必须与真实执行过程一致（Overpass/AMap/MOCK/降级/近似）。"""

from __future__ import annotations

import json

from app.domain.dataset import UnifiedDataset, make_dataset_id
from app.domain.provenance import build_provenance
from app.spatial.coordinate.gcj02 import wgs84_to_gcj02
from tests.conftest import create_task, draw_region, make_client, make_settings, wait_task

FORBIDDEN_STALE_TEXT = ("本地 PBF", "本地 OSM PBF", "PBF 快照")


def _dataset(
    dataset_type: str,
    provider: str,
    features: list[dict],
    *,
    data_mode: str = "REAL",
    source_cs: str = "WGS84",
    quality: str = "GOOD",
    meta: dict | None = None,
) -> UnifiedDataset:
    return UnifiedDataset(
        dataset_id=make_dataset_id(provider, dataset_type),
        dataset_type=dataset_type,
        provider=provider,
        data_mode=data_mode,
        source_crs=source_cs,
        source_coordinate_system=source_cs,
        internal_crs=source_cs,
        feature_count=len(features),
        quality_status=quality,
        geojson={"type": "FeatureCollection", "features": features},
        raw_reference="test://provenance",
        meta=meta or {},
    )


def test_mock_task_provenance_is_synthetic_and_never_claims_real_or_pbf():
    with make_client(make_settings(data_mode="MOCK")) as c:
        rid = draw_region(c)
        tid = create_task(c, rid, data_mode="MOCK", analysis_config={"newFacilityCount": {"value": 1, "source": "USER_EXPLICIT"}})
        final = wait_task(c, tid, timeout=30)
        assert final["status"] == "COMPLETED", final.get("error")
        result = c.get(f"/api/v1/tasks/{tid}/result").json()["data"]
        payload_text = json.dumps(result, ensure_ascii=False)
        assert not any(term in payload_text for term in FORBIDDEN_STALE_TEXT)
        quality = result["dataQuality"]
        assert quality["isMock"] is True and quality["effectiveDataMode"] == "MOCK"
        provenance = quality["provenance"]
        assert provenance
        assert {item["provider"] for item in provenance} == {"MOCK"}
        assert {item["retrievalMethod"] for item in provenance} == {"MOCK_SYNTHETIC"}
        assert {item["dataMode"] for item in provenance} == {"MOCK"}
        assert all(item["retrievalStatus"] == "SIMULATED" for item in provenance)
        assert "MOCK_SYNTHETIC" in quality["checks"][-1]["note"]
        assert "本地 PBF" not in quality["checks"][-1]["note"]


def test_real_task_provenance_and_incomplete_water_trigger_amap_approximation():
    settings = make_settings(data_mode="REAL")
    with make_client(settings) as c:
        container = c.app.state.container
        strategy = container.applications.get("PHARMACY")
        pharmacy_keywords = set(strategy.config.get("facilityPoiKeywords") or ["药店"])
        anchor_keywords = set(strategy.internal.get("demandAnchorKeywords") or [])

        def amap_ds(type_: str, features: list[dict], *, source_cs: str = "WGS84", quality: str = "GOOD"):
            return _dataset(
                type_, "AMAP", features, source_cs=source_cs, quality=quality,
                meta={"provenance": build_provenance(
                    data_source="AMAP", retrieval_method="AMAP_POLYGON_SEARCH", fetched_at="2026-12-19T00:00:00Z",
                    completeness="COMPLETE" if features else "NO_DATA",
                )},
            )

        pharmacy_features = [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [113.925 + i * 0.005, 22.525 + i * 0.003]},
                "properties": {"poiId": f"ph_{i}", "name": f"测试药店{i}", "address": "测试地址"},
            }
            for i in range(4)
        ]
        park_wgs = (113.935, 22.53)
        park_gcj = wgs84_to_gcj02(*park_wgs)
        park_features = [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [park_gcj[0], park_gcj[1]]},
                "properties": {"poiId": "park_1", "name": "测试公园", "address": "测试公园地址"},
            }
        ]

        def fake_fetch_pois(keyword, bbox, dataset_type="PHARMACY_POI", max_pages=1):
            if keyword in pharmacy_keywords:
                return amap_ds(dataset_type, pharmacy_features)
            if dataset_type == "WATER_RISK_POI" or keyword in {"公园", "湖泊", "水库", "湿地"}:
                return amap_ds(dataset_type, park_features if keyword == "公园" else [], source_cs="GCJ02")
            if keyword in anchor_keywords:
                return amap_ds(dataset_type, [], quality="INSUFFICIENT")
            return amap_ds(dataset_type, [], quality="INSUFFICIENT")

        container.amap.fetch_pois = fake_fetch_pois

        partial_reason = "OSM 水系数据不完整（PARTIAL）：relation 成员缺失"
        road = {
            "type": "Feature", "geometry": {"type": "LineString", "coordinates": [[113.92, 22.525], [113.95, 22.535]]},
            "properties": {"name": "测试路", "highway": "residential"},
        }
        stream = {
            "type": "Feature", "geometry": {"type": "LineString", "coordinates": [[113.92, 22.522], [113.95, 22.525]]},
            "properties": {"name": "测试河", "waterway": "stream", "kind": "waterway"},
        }

        def fake_osm_bundle(bbox):
            return {
                "roads": _dataset(
                    "ROAD", "OSM", [road],
                    meta={"retrievalMethod": "OSM_OVERPASS_LIVE", "provenance": build_provenance(
                        data_source="OSM", retrieval_method="OSM_OVERPASS_LIVE", fetched_at="2026-12-19T00:00:01Z",
                        completeness="COMPLETE",
                    )},
                ),
                "waterways": _dataset(
                    "WATERWAY", "OSM", [stream], quality="DEGRADED",
                    meta={
                        "retrievalMethod": "OSM_OVERPASS_LIVE",
                        "waterCompleteness": "PARTIAL",
                        "waterIssues": ["relation[1]:relation_member_missing_geometry_outer"],
                        "provenance": build_provenance(
                            data_source="OSM", retrieval_method="OSM_OVERPASS_LIVE", fetched_at="2026-12-19T00:00:01Z",
                            completeness="PARTIAL", degradation_reason=partial_reason,
                        ),
                    },
                ),
                "bridges": _dataset("BRIDGE_TUNNEL", "OSM", [], quality="DEGRADED", meta={
                    "retrievalMethod": "OSM_OVERPASS_LIVE",
                    "provenance": build_provenance(
                        data_source="OSM", retrieval_method="OSM_OVERPASS_LIVE", fetched_at="2026-12-19T00:00:01Z",
                        completeness="NO_DATA",
                    ),
                }),
            }

        container.map_data.osm.fetch_bundle = fake_osm_bundle
        rid = draw_region(c)
        tid = create_task(
            c, rid, data_mode="REAL",
            analysis_config={
                "newFacilityCount": {"value": 2, "source": "USER_EXPLICIT"},
                "serviceThresholdMeters": {"value": 800.0, "source": "USER_EXPLICIT"},
            },
        )
        final = wait_task(c, tid, timeout=30)
        assert final["status"] == "COMPLETED", final.get("error")
        result = c.get(f"/api/v1/tasks/{tid}/result").json()["data"]
        payload_text = json.dumps(result, ensure_ascii=False)
        assert not any(term in payload_text for term in FORBIDDEN_STALE_TEXT)

        quality = result["dataQuality"]
        assert quality["effectiveDataMode"] == "REAL" and quality["isMock"] is False
        provenance = quality["provenance"]
        by_type = {(item["provider"], item["datasetType"]): item for item in provenance}
        assert by_type[("AMAP", "PHARMACY_POI")]["retrievalMethod"] == "AMAP_POLYGON_SEARCH"
        assert by_type[("OSM", "ROAD")]["retrievalMethod"] == "OSM_OVERPASS_LIVE"
        water = by_type[("OSM", "WATERWAY")]
        assert water["retrievalMethod"] == "OSM_OVERPASS_LIVE"
        assert water["completeness"] == "PARTIAL"
        assert water["approximate"] is True
        assert water["degradationReason"] and "近似" in water["degradationReason"]
        assert quality["checks"][-1]["note"].find("OSM_OVERPASS_LIVE") >= 0
        assert quality["checks"][-1]["note"].find("AMAP_POLYGON_SEARCH") >= 0
        assert "approximate=True" in quality["checks"][-1]["note"]

        # 不完整的 OSM 水系（即使已存在一条河流）必须触发 AMap 近似兜底，并在结果中披露为近似。
        assert any("公园/湖泊/水库/湿地" in warning and "近似" in warning for warning in result["dataQuality"]["warnings"])
        assert any("近似" in item and "不等同真实水体边界" in item for item in result["limitations"])
        # 被裁剪后的数据集 metadata 也应带 provenance（供报告/前端审计）
        ds_water = next(ds for ds in result["datasets"] if ds["datasetType"] == "WATERWAY")
        assert ds_water["meta"]["provenance"]["approximate"] is True
