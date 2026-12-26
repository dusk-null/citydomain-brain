"""步行道路坡度图层（walking_slopes）导出与分级测试。"""

from __future__ import annotations

from types import SimpleNamespace

from app.application.layer_builder import _slope_bucket, build_layers
from app.spatial.accessibility.walking import build_walking_network

EPSG = 32650


def _road():
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "LineString", "coordinates": [[113.90, 35.30], [113.902, 35.30]]},
                "properties": {"highway": "residential"},
            }
        ],
    }


def _workspace(network):
    region = SimpleNamespace(
        regionId="r1",
        name="测试区域",
        regionType="POLYGON",
        areaSquareMeters=1_000_000.0,
        source="TEST",
        sourceCoordinateSystem="WGS84",
        sourceProvider="TEST",
        geometry={"type": "Polygon", "coordinates": [[[113.89, 35.29], [113.91, 35.29], [113.91, 35.31], [113.89, 35.31], [113.89, 35.29]]]},
        repairOperations=[],
        warnings=[],
    )
    return SimpleNamespace(
        region=region,
        datasets={},
        coverage=None,
        demand_grid=None,
        walking_access={"available": True, "status": "GOOD", "warnings": []},
        walking_network=network,
        candidate_result=None,
        selection_method="",
    )


def test_slope_bucket_thresholds():
    assert _slope_bucket(0.0) == "FLAT"
    assert _slope_bucket(1.99) == "FLAT"
    assert _slope_bucket(2.0) == "GENTLE"
    assert _slope_bucket(4.99) == "GENTLE"
    assert _slope_bucket(5.0) == "MODERATE"
    assert _slope_bucket(7.99) == "MODERATE"
    assert _slope_bucket(8.0) == "STEEP"
    assert _slope_bucket(-12.0) == "STEEP"


def test_walking_slope_layer_exports_dem_sampled_edges_as_wgs84_lines():
    network = build_walking_network(_road(), EPSG, elevation_sampler=lambda points: [100.0, 107.0], dem_min_edge_length_meters=20.0)
    assert network.quality["demStatus"] == "SAMPLED" and network.quality["demSampledEdgeCount"] == 1
    layers = build_layers(_workspace(network), effective_mode="REAL")
    layer = next(item for item in layers if item["layerId"] == "walking_slopes")
    assert layer["layerType"] == "walking_slopes" and layer["source"] == "WALKING_NETWORK"
    assert layer["featureCount"] == len(layer["geojson"]["features"]) == 1
    feature = layer["geojson"]["features"][0]
    assert feature["geometry"]["type"] == "LineString"
    coords = feature["geometry"]["coordinates"]
    assert coords[0][0] == 113.9 and coords[0][1] == 35.3
    props = feature["properties"]
    assert props["slopeSource"] == "DEM_SAMPLED" and props["sourceLabel"] == "DEM 采样"
    assert props["slopePercent"] > 2.0 and props["slopeBucket"] in {"GENTLE", "MODERATE", "STEEP"}
    assert props["slopeFactor"] == 1.0 + 4.0 * props["slopePercent"] / 100.0
    assert props["demElevationDeltaMeters"] == 7.0
    assert layer["demStatus"] == "SAMPLED" and layer["demSampledEdgeCount"] == 1
    assert layer["slopeThresholdsPercent"] == {"GENTLE": 2.0, "MODERATE": 5.0, "STEEP": 8.0}
    assert layer["warnings"] and "非实测" in layer["warnings"][0]


def test_walking_slope_layer_marks_untagged_flat_edges_and_omits_when_no_network():
    network = build_walking_network(_road(), EPSG)
    layers = build_layers(_workspace(network), effective_mode="REAL")
    layer = next(item for item in layers if item["layerId"] == "walking_slopes")
    props = layer["geojson"]["features"][0]["properties"]
    assert props["slopePercent"] == 0.0 and props["slopeBucket"] == "FLAT" and props["slopeSource"] == "FLAT"
    assert any("DEM 采样状态" in w for w in layer["warnings"])

    ws_empty = _workspace(network)
    ws_empty.walking_network = None
    assert all(item["layerId"] != "walking_slopes" for item in build_layers(ws_empty, effective_mode="REAL"))
