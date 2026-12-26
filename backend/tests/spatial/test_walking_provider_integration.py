"""步行网络节点接入 DEM 采样与实时路况的装配测试（不访问外部网络）。"""

from __future__ import annotations

from types import SimpleNamespace

from app.agent.graph.network_nodes import NetworkNodesMixin
from app.application.workspace import TaskWorkspace
from app.domain.dataset import UnifiedDataset, make_dataset_id
from tests.conftest import make_settings

EPSG = 32650
BBOX = (113.89, 35.29, 113.93, 35.33)


def _roads_dataset():
    features = [
        {
            "type": "Feature",
            "geometry": {"type": "LineString", "coordinates": [[113.90, 35.30], [113.902, 35.30]]},
            "properties": {"highway": "residential"},
        }
    ]
    return UnifiedDataset(
        dataset_id=make_dataset_id("OSM", "ROAD"),
        dataset_type="ROAD",
        provider="OSM",
        data_mode="REAL",
        feature_count=len(features),
        quality_status="GOOD",
        geojson={"type": "FeatureCollection", "features": features},
    )


def _workspace() -> TaskWorkspace:
    ws = TaskWorkspace(task_id="task_walking_wiring")
    ws.region = SimpleNamespace(bbox=BBOX)  # type: ignore[assignment]
    ws.datasets = {"roads": _roads_dataset()}
    return ws


class _Nodes(NetworkNodesMixin):
    def __init__(self, settings, map_data):
        self.settings = settings
        self.map_data = map_data


class FakeMapData:
    def __init__(self, *, fail_traffic: bool = False):
        self.fail_traffic = fail_traffic
        self.elevation_calls = 0
        self.traffic_bboxes: list[tuple[float, float, float, float]] = []

    def walking_elevation_sampler(self):
        def sampler(points):
            self.elevation_calls += 1
            return [100.0 if p[0] < 113.901 else 118.0 for p in points]

        return sampler

    def fetch_realtime_traffic(self, bbox):
        self.traffic_bboxes.append(tuple(float(v) for v in bbox))
        if self.fail_traffic:
            return {"available": False, "status": "UNAVAILABLE", "provider": "AMAP", "roadCount": 0, "segmentCount": 0, "roads": [], "warnings": ["模拟高德失败"]}
        return {
            "provider": "AMAP",
            "method": "AMAP_TRAFFIC_STATUS_RECTANGLE",
            "available": True,
            "status": "AVAILABLE",
            "observedAt": "2026-12-25T10:00:00Z",
            "roadCount": 1,
            "segmentCount": 1,
            "roads": [{"name": "测试路", "status": "CONGESTED", "polyline": [[113.90, 35.30], [113.901, 35.30], [113.902, 35.30]]}],
            "warnings": [],
        }


def test_walking_network_node_injects_dem_sampler_and_traffic_snapshot():
    settings = make_settings(walking_dem_enabled=True, walking_realtime_traffic_enabled=True)
    map_data = FakeMapData()
    ws = _workspace()
    network = _Nodes(settings, map_data)._build_ws_walking_network(ws, EPSG, "REAL")
    assert network is not None and network.available
    assert map_data.elevation_calls == 1
    assert map_data.traffic_bboxes == [BBOX]
    assert network.quality["demStatus"] == "SAMPLED" and network.quality["demSampledEdgeCount"] == 1
    assert network.quality["realTimeTrafficModeled"] is True and network.quality["trafficFactorMax"] == 1.35
    assert ws.walking_network is network


def test_walking_network_node_degrades_when_providers_fail_or_disabled():
    # 关闭两个增强项：不调用外部能力，仍给出明确未接入状态
    settings = make_settings(walking_dem_enabled=False, walking_realtime_traffic_enabled=False)
    map_data = FakeMapData()
    ws = _workspace()
    network = _Nodes(settings, map_data)._build_ws_walking_network(ws, EPSG, "REAL")
    assert network is not None and map_data.elevation_calls == 0 and map_data.traffic_bboxes == []
    assert network.quality["demStatus"] == "NOT_ENABLED"
    assert network.quality["trafficDataStatus"] == "NOT_ENABLED" and network.quality["realTimeTrafficModeled"] is False

    # 路况失败仍构建网络并披露；DEM 采样异常也降级为平地并披露
    settings_on = make_settings(walking_dem_enabled=True, walking_realtime_traffic_enabled=True)
    ws_fail = _workspace()

    class FailingDem(FakeMapData):
        def walking_elevation_sampler(self):
            def sampler(points):
                raise RuntimeError("dem offline")

            return sampler

    failing = FailingDem(fail_traffic=True)
    network_fail = _Nodes(settings_on, failing)._build_ws_walking_network(ws_fail, EPSG, "REAL")
    assert network_fail is not None and network_fail.available
    assert network_fail.quality["demStatus"] == "UNAVAILABLE"
    assert network_fail.quality["trafficDataStatus"] == "UNAVAILABLE"
    assert any("DEM 高程采样失败" in w for w in network_fail.warnings)
    assert any("实时路况未接入" in w for w in network_fail.warnings)
    assert network_fail.quality["status"] == "DEGRADED"
