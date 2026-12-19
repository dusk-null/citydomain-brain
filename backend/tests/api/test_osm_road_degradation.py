"""OSM 道路缺失时 REAL 模式显式降级（不失败、不伪造、不切 MOCK）。"""

from __future__ import annotations

from app.domain.dataset import UnifiedDataset, make_dataset_id
from tests.conftest import create_task, draw_region, make_client, make_settings, wait_task


def _dataset(dataset_type: str, provider: str = "OSM", features: list[dict] | None = None, *, quality: str = "GOOD", data_mode: str = "REAL") -> UnifiedDataset:
    feats = features or []
    return UnifiedDataset(
        dataset_id=make_dataset_id(provider, dataset_type),
        dataset_type=dataset_type,
        provider=provider,
        data_mode=data_mode,
        feature_count=len(feats),
        quality_status=quality,
        geojson={"type": "FeatureCollection", "features": feats},
    )


def test_real_analysis_degrades_explicitly_when_osm_roads_missing():
    settings = make_settings(data_mode="REAL")
    with make_client(settings) as c:
        container = c.app.state.container
        strategy = container.applications.get("PHARMACY")
        pharmacy_keywords = set(strategy.config.get("facilityPoiKeywords") or ["药店"])
        pharmacy_features = [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [113.925 + i * 0.002, 22.525 + i * 0.001]},
                "properties": {"name": f"测试药店{i}", "typecode": "090000"},
            }
            for i in range(4)
        ]

        def fake_fetch_pois(keyword, bbox, dataset_type="PHARMACY_POI", max_pages=1):
            if keyword in pharmacy_keywords:
                return _dataset(dataset_type, "AMAP", pharmacy_features)
            return _dataset("DEMAND_ANCHOR_POI", "AMAP", [], quality="DEGRADED")

        container.amap.fetch_pois = fake_fetch_pois

        def empty_bundle(bbox):
            return {
                "roads": _dataset("ROAD", quality="INSUFFICIENT"),
                "waterways": _dataset("WATERWAY", quality="INSUFFICIENT"),
                "bridges": _dataset("BRIDGE_TUNNEL", quality="DEGRADED"),
            }

        container.map_data.osm.fetch_bundle = empty_bundle
        rid = draw_region(c)
        tid = create_task(c, rid, data_mode="REAL")
        final = wait_task(c, tid, timeout=30)
        assert final["status"] == "COMPLETED", final.get("error")
        assert final["requestedDataMode"] == "REAL" and final["effectiveDataMode"] == "REAL"
        result = c.get(f"/api/v1/tasks/{tid}/result").json()["data"]
        dataset_types = {ds["datasetType"] for ds in result["datasets"]}
        assert "PHARMACY_POI" in dataset_types and "ROAD" not in dataset_types
        assert all(ds["dataMode"] == "REAL" and ds["provider"] != "MOCK" for ds in result["datasets"])
        assert result["dataQuality"]["isMock"] is False and result["dataQuality"]["overallStatus"] == "DEGRADED"
        env = result["environment"]
        assert env["roadFeatureCount"] == 0 and env["roadLengthKilometers"] == 0.0
        assert any("道路数据缺失" in w for w in env["warnings"])
        assert any("未使用 MOCK 数据替代" in item and "道路数据缺失" in item for item in result["limitations"])
        assert result["dataMode"]["effectiveDataMode"] == "REAL" and result["dataMode"]["fallback"] is None
