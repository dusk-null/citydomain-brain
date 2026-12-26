"""Synthetic deterministic tests for edge-snapped walking network, barriers, and lexicographic road objectives."""

from __future__ import annotations

import math

import numpy as np
import pytest
from pyproj import Transformer
from shapely.geometry import Point, Polygon

from app.spatial.accessibility.walking import (
    build_walking_network,
    compute_walking_accessibility,
    evaluate_walking_selection,
    generate_walking_candidate_seeds,
)
from app.spatial.optimization.road_multiobjective import OBJECTIVE_STAGES, solve_road_multiobjective


def _line(coords):
    return {"type": "Feature", "geometry": {"type": "LineString", "coordinates": coords}, "properties": {}}


def _road_features():
    # WGS84 around 35N/113E. L-shaped real geometry: facility at west end, demand at north end.
    return {
        "type": "FeatureCollection",
        "features": [
            {**_line([[113.90, 35.30], [113.94, 35.30], [113.94, 35.34]]), "properties": {"highway": "residential"}},
        ],
    }


def _metric_point(epsg, lng, lat):
    tr = Transformer.from_crs("EPSG:4326", f"EPSG:{epsg}", always_xy=True)
    return tuple(float(v) for v in tr.transform(lng, lat))


def test_walking_network_snaps_to_edge_includes_connector_and_is_longer_than_euclidean():
    network = build_walking_network(_road_features(), 32650)
    assert network.available and network.quality["eligibleWalkFeatureCount"] == 1
    # demand is ~150m north of horizontal road (snaps to edge interior, not vertex); facility on west end
    facility_xy = _metric_point(32650, 113.90, 35.30)
    demand_xy = _metric_point(32650, 113.94, 35.30)  # exactly corner
    # offset demand ~100m north of horizontal road and not at a vertex
    offset_demand = _metric_point(32650, 113.92, 35.3009)
    access, matrix = compute_walking_accessibility(
        network,
        demand_xy=[demand_xy, offset_demand],
        demand_weights=[1.0, 1.0],
        facility_xy=[facility_xy],
        candidate_xy=[],
        threshold_meters=10000.0,
        max_snap_meters=500.0,
    )
    assert access["available"] is True
    distances = matrix["baselineDistancesMeters"]
    assert distances[0] is not None and distances[1] is not None
    euclidean = float(np.linalg.norm(np.asarray(offset_demand) - np.asarray(facility_xy)))
    assert distances[1] >= euclidean  # includes road detour + snap connector
    snap = access["demandSnap"]
    assert snap["snappedCount"] == 2 and snap["maxSnapDistanceMeters"] > 50
    assert access["baselineTravel"]["meanMinutes"] is not None
    expected_mean_minutes = access["baselineTravel"]["meanMeters"] / 1.25 / 60.0
    assert access["baselineTravel"]["meanMinutes"] == pytest.approx(expected_mean_minutes, abs=0.002)
    assert "edge" in access["distanceBasis"] or "吸附" in access["distanceBasis"]
    assert "实时导航" in access["walkSpeedLabel"]


def test_river_crossing_is_blocked_without_bridge_but_bridge_restores_connection():
    # Road across a water polygon; no bridge tag -> no edge. bridge=yes -> edge allowed.
    water_coords = [
        [[113.919, 35.299], [113.921, 35.299], [113.921, 35.301], [113.919, 35.301], [113.919, 35.299]]
    ]
    water = {"type": "FeatureCollection", "features": [{"type": "Feature", "geometry": {"type": "Polygon", "coordinates": water_coords}, "properties": {"natural": "water"}}]}
    crossing_roads = {
        "type": "FeatureCollection",
        "features": [
            {**_line([[113.90, 35.30], [113.918, 35.30], [113.922, 35.30], [113.94, 35.30], [113.94, 35.34]]), "properties": {"highway": "residential"}},
        ],
    }
    no_bridge = build_walking_network(crossing_roads, 32650, water_geojson=water)
    assert no_bridge.quality["waterBlockedEdgeCount"] >= 1
    assert no_bridge.stats["connectedComponentCount"] >= 2
    bridge_roads = {
        "type": "FeatureCollection",
        "features": [{**_line([[113.90, 35.30], [113.94, 35.30]]), "properties": {"highway": "residential", "bridge": "yes"}}],
    }
    bridged = build_walking_network(bridge_roads, 32650, water_geojson=water)
    assert bridged.available and bridged.quality["bridgeEdgeCount"] >= 1
    assert bridged.quality["waterBlockedEdgeCount"] == 0


def test_railway_barrier_crossing_blocks_unless_tunnel_or_bridge():
    barrier = {"type": "FeatureCollection", "features": [{**_line([[113.92, 35.299], [113.92, 35.301]]), "properties": {"kind": "railway", "railway": "rail"}}]}
    blocked = build_walking_network(_road_features(), 32650, barriers_geojson=barrier)
    assert blocked.quality["barrierBlockedEdgeCount"] >= 1
    assert blocked.quality["barrierFeatureCount"] >= 1
    tunnel_roads = {
        "type": "FeatureCollection",
        "features": [{**_line([[113.90, 35.30], [113.94, 35.30]]), "properties": {"highway": "residential", "tunnel": "yes"}}],
    }
    tunneled = build_walking_network(tunnel_roads, 32650, barriers_geojson=barrier)
    assert tunneled.quality["barrierBlockedEdgeCount"] == 0 and tunneled.quality["tunnelEdgeCount"] >= 1


def test_walking_access_discloses_unsnapped_points_and_unavailable_network():
    roads = {"type": "FeatureCollection", "features": [_line([[113.90, 35.30], [113.90, 35.30]]), {**_line([[113.90, 35.30], [113.91, 35.30]]), "properties": {"highway": "footway"}}]}
    network = build_walking_network(roads, 32650)
    far = _metric_point(32650, 114.20, 35.60)
    facility = _metric_point(32650, 113.90, 35.30)
    access, matrix = compute_walking_accessibility(
        network,
        demand_xy=[_metric_point(32650, 113.905, 35.30), far],
        demand_weights=[1.0, 1.0],
        facility_xy=[facility],
        candidate_xy=[],
        threshold_meters=800,
        max_snap_meters=100,
    )
    assert access["available"] and access["demandSnap"]["unsnappedCount"] == 1
    assert matrix["baselineDistancesMeters"][1] is None
    assert access["baselineUnreachableDemandCount"] == 1
    empty = build_walking_network({"type": "FeatureCollection", "features": []}, 32650)
    no_access, no_matrix = compute_walking_accessibility(empty, demand_xy=[(0, 0)], demand_weights=[1.0], facility_xy=[], candidate_xy=[], threshold_meters=800)
    assert no_access["available"] is False and no_access["status"] == "INSUFFICIENT_NO_WALKING_NETWORK"
    assert no_matrix["available"] is False
    assert "步行时间" not in no_access.get("baselineTravel", {})


def _solve(**kwargs):
    kwargs.setdefault("time_limit_seconds", 3.0)
    kwargs.setdefault("threshold_meters", 100.0)
    return solve_road_multiobjective(
        demand_weights=kwargs.pop("demand_weights"),
        baseline_distances=kwargs.pop("baseline_distances"),
        candidate_distances=kwargs.pop("candidate_distances"),
        **kwargs,
    )


def test_road_multiobjective_requires_coverage_gain_first_then_improves_travel_distance_tie():
    # baseline outside threshold; both candidates cover demand, candidate 1 is much closer.
    result = _solve(demand_weights=[1.0], baseline_distances=[200.0], candidate_distances=[[90.0, 20.0]], threshold_meters=100.0, k=1)
    assert result.status == "OPTIMAL" and result.selected_indices == [1]
    assert result.objective_weight == pytest.approx(1.0)
    assert result.extra["objectiveBreakdown"]["afterMeanTravelMeters"] == pytest.approx(20.0)
    assert result.extra["objectiveStages"] == OBJECTIVE_STAGES


def test_road_multiobjective_pcenter_tie_after_equal_coverage_and_mean_distance():
    # Both candidates cover both demands; same mean, candidate 1 has lower worst distance.
    result = _solve(
        demand_weights=[1.0, 1.0],
        baseline_distances=[1000.0, 1000.0],
        candidate_distances=[[100.0, 390.0], [700.0, 410.0]],
        threshold_meters=1000.0,
        k=1,
    )
    assert result.status == "OPTIMAL"
    assert result.selected_indices == [1]
    breakdown = result.extra["objectiveBreakdown"]
    assert breakdown["afterMeanTravelMeters"] == pytest.approx(400.0)
    assert breakdown["afterWorstTravelMeters"] == pytest.approx(410.0)


def test_road_multiobjective_overlap_tie_keeps_coverage_and_mean_but_prefers_less_shared_demand():
    # A={d0,d1}, B={d0,d2}, C={d1,d2}; all pairs cover all demands with equal mean/worst.
    # Overlap weights with [3,2,1]: AB=3, AC=2, BC=1 -> choose B,C after higher-priority objectives are tied.
    result = _solve(
        demand_weights=[3.0, 2.0, 1.0],
        baseline_distances=[500.0, 500.0, 500.0],
        candidate_distances=[
            [50.0, 50.0, 500.0],
            [50.0, 500.0, 50.0],
            [500.0, 50.0, 50.0],
        ],
        threshold_meters=100.0,
        k=2,
    )
    assert result.status == "OPTIMAL"
    assert result.selected_indices == [1, 2]
    assert result.objective_weight == pytest.approx(6.0)
    assert result.extra["objectiveBreakdown"]["afterMeanTravelMeters"] == pytest.approx(50.0)


def test_road_multiobjective_user_requests_three_but_only_two_candidates_selected_is_honest():
    result = _solve(
        demand_weights=[1.0, 1.0],
        baseline_distances=[500.0, 500.0],
        candidate_distances=[[100.0, 500.0], [500.0, 100.0]],
        threshold_meters=100.0,
        k=3,
    )
    assert result.status == "OPTIMAL" and result.selected_indices == [0, 1]
    assert result.extra["candidateShortfall"] == 1
    assert result.extra["selectionShortfall"] == 1
    assert result.extra["requestedFacilityCount"] == 3
    assert len(result.selected_indices) == 2


def test_road_multiobjective_full_coverage_with_travel_improvement_is_allowed_but_no_improvement_is_not():
    access = _solve(
        demand_weights=[1.0],
        baseline_distances=[40.0],
        candidate_distances=[[10.0]],
        threshold_meters=100.0,
        k=1,
    )
    assert access.status == "OPTIMAL" and access.selected_indices == [0]
    assert access.objective_weight == 0.0
    assert access.extra["objectiveBreakdown"]["meanTravelImprovementMeters"] == pytest.approx(30.0)
    no_gain = _solve(
        demand_weights=[1.0],
        baseline_distances=[40.0],
        candidate_distances=[[40.0]],
        threshold_meters=100.0,
        k=1,
    )
    assert no_gain.status == "NO_UNMET_DEMAND" and no_gain.selected_indices == []


def test_auto_full_coverage_does_not_recommend_only_for_travel_time_improvement():
    """AUTO budget + full coverage: distance micro-improvement is not a new coverage need."""
    suppressed = _solve(
        demand_weights=[1.0],
        baseline_distances=[40.0],
        candidate_distances=[[10.0]],
        threshold_meters=100.0,
        k=1,
        allow_travel_only=False,
    )
    assert suppressed.status == "NO_UNMET_DEMAND"
    assert suppressed.selected_indices == []
    # Explicit user budgets keep the travel-distance optimization semantics.
    explicit = _solve(
        demand_weights=[1.0],
        baseline_distances=[40.0],
        candidate_distances=[[10.0]],
        threshold_meters=100.0,
        k=1,
    )
    assert explicit.status == "OPTIMAL" and explicit.selected_indices == [0]


def test_road_multiobjective_statuses_do_not_treat_missing_distances_as_zero():
    no_candidate = _solve(demand_weights=[1.0], baseline_distances=[None], candidate_distances=[], threshold_meters=100.0, k=1)
    assert no_candidate.status == "NO_CANDIDATES"
    no_link = _solve(demand_weights=[1.0], baseline_distances=[None], candidate_distances=[[None]], threshold_meters=100.0, k=1)
    assert no_link.status == "NO_COVERAGE_GAIN" and no_link.selected_indices == []


def test_walking_selection_reports_overlap_and_pairwise_road_gaps():
    matrix = {
        "weights": [1.0, 1.0],
        "candidateCount": 2,
        "baselineDistancesMeters": [50.0, 50.0],
        "candidateDistancesMeters": [[50.0, 50.0], [50.0, 100.0]],
        "candidateCandidateDistancesMeters": [[0.0, None], [None, 0.0]],
        "thresholdMeters": 100.0,
    }
    evaluation = evaluate_walking_selection(matrix, [0, 1])
    assert evaluation["overlapWithExistingRatio"] == 1.0
    assert evaluation["pairwiseRoadDistanceMetersMean"] is None
    assert evaluation["pairwiseRoadDistanceAvailableCount"] == 0
    assert evaluation["pairwiseRoadDistanceUnavailablePairCount"] == 1
    assert len(evaluation["perCandidate"]) == 2


def test_walking_selection_compares_travel_only_on_common_reachable_demands():
    # Demand 0 is unreachable from baseline; candidate makes it reachable. Comparing all after
    # demands would falsely make mean travel look worse; only common demand 1 is compared.
    matrix = {
        "weights": [1.0, 1.0],
        "candidateCount": 1,
        "baselineDistancesMeters": [None, 100.0],
        "candidateDistancesMeters": [[50.0], [50.0]],
        "candidateCandidateDistancesMeters": [[0.0]],
        "thresholdMeters": 80.0,
    }
    evaluation = evaluate_walking_selection(matrix, [0])
    assert evaluation["baselineMeanTravelMeters"] == pytest.approx(100.0)
    assert evaluation["afterMeanTravelMeters"] == pytest.approx(50.0)
    assert evaluation["meanTravelImprovementMeters"] == pytest.approx(50.0)
    assert evaluation["travelComparableDemandCount"] == 1
    assert evaluation["newlyReachableDemandCount"] == 1
    assert evaluation["newlyReachableWeight"] == pytest.approx(1.0)


def test_walking_candidate_seeds_are_on_road_inside_region_and_not_edge_midpoint_cluster():
    network = build_walking_network(_road_features(), 32650)
    region = Polygon([_metric_point(32650, 113.899, 35.299), _metric_point(32650, 113.941, 35.299), _metric_point(32650, 113.941, 35.341), _metric_point(32650, 113.899, 35.341)])
    seeds = generate_walking_candidate_seeds(network, region, grid_spacing_meters=500, max_candidates=8, existing_xy=[], min_distance_to_existing_meters=0)
    assert 1 <= len(seeds) <= 8
    from shapely.ops import unary_union

    road_union = unary_union(network.edge_lines)
    assert all(road_union.distance(Point(x, y)) < 0.1 for x, y in seeds)
    # all seeds are from sampled real edges inside region, not an arbitrary artificial scatter
    assert all(region.buffer(0.1).covers(Point(x, y)) for x, y in seeds)
    if len(seeds) >= 2:
        min_pair = min(math.hypot(a[0] - b[0], a[1] - b[1]) for i, a in enumerate(seeds) for b in seeds[i + 1 :])
        assert min_pair > 20


def _point_feature(lng, lat, **props):
    return {"type": "Feature", "geometry": {"type": "Point", "coordinates": [lng, lat]}, "properties": props}


def _two_segment_road(properties=None):
    return {
        "type": "FeatureCollection",
        "features": [
            {**_line([[113.90, 35.30], [113.91, 35.30], [113.92, 35.30]]), "properties": {"highway": "residential", **(properties or {})}},
        ],
    }


def test_crossing_signal_wait_is_converted_to_impedance_and_partial_edge_uses_ratio():
    epsg = 32650
    crossing = {"type": "FeatureCollection", "features": [_point_feature(113.91, 35.30, highway="crossing", crossing="traffic_signals")]}
    without = build_walking_network(_two_segment_road(), epsg)
    with_crossing = build_walking_network(_two_segment_road(), epsg, crossings_geojson=crossing)
    assert with_crossing.quality["crossingNodeCount"] == 1 and with_crossing.quality["crossingMatchedCount"] == 1
    assert with_crossing.quality["crossingWaitSecondsApplied"] == pytest.approx(20.0)
    assert with_crossing.quality["crossingPenaltyEdgeCount"] == 1
    assert with_crossing.quality["realTimeTrafficModeled"] is False

    facility = _metric_point(epsg, 113.90, 35.30)
    demand = _metric_point(epsg, 113.92, 35.30)
    base_access, base_matrix = compute_walking_accessibility(without, demand_xy=[demand], demand_weights=[1.0], facility_xy=[facility], candidate_xy=[], threshold_meters=10000.0)
    access, matrix = compute_walking_accessibility(with_crossing, demand_xy=[demand], demand_weights=[1.0], facility_xy=[facility], candidate_xy=[], threshold_meters=10000.0)
    extra_meters = 20.0 * 1.25  # 信号灯 20 s × 基准 1.25 m/s
    assert matrix["baselineDistancesMeters"][0] == pytest.approx(base_matrix["baselineDistancesMeters"][0] + extra_meters, abs=0.05)
    assert access["crossingWaitSecondsApplied"] == pytest.approx(20.0)
    assert "嵌" in access["distanceBasis"] or "吸附" in access["distanceBasis"]

    # 需求点位于含过街等待的边内部时，按沿边比例折算阻抗（不是直接加整段或只算几何位置）
    segment_len = without.edge_lengths[0]
    mid_demand = _metric_point(epsg, 113.905, 35.30)
    _mid_access, mid_matrix = compute_walking_accessibility(with_crossing, demand_xy=[mid_demand], demand_weights=[1.0], facility_xy=[facility], candidate_xy=[], threshold_meters=10000.0)
    assert mid_matrix["baselineDistancesMeters"][0] == pytest.approx(0.5 * (segment_len + extra_meters), abs=0.05)


def test_steps_incline_and_surface_tags_multiply_edge_impedance():
    epsg = 32650
    facility = _metric_point(epsg, 113.90, 35.30)
    demand = _metric_point(epsg, 113.902, 35.30)

    def distance_for(properties):
        roads = {"type": "FeatureCollection", "features": [{**_line([[113.90, 35.30], [113.902, 35.30]]), "properties": {"highway": "footway", **properties}}]}
        network = build_walking_network(roads, epsg)
        _access, matrix = compute_walking_accessibility(network, demand_xy=[demand], demand_weights=[1.0], facility_xy=[facility], candidate_xy=[], threshold_meters=10000.0)
        return float(matrix["baselineDistancesMeters"][0]), network

    plain_distance, _plain = distance_for({})
    steps_distance, steps_net = distance_for({"highway": "steps"})
    assert steps_net.quality["stepsEdgeCount"] == 1
    assert steps_distance == pytest.approx(plain_distance * 2.2, rel=0.01)

    incline_distance, incline_net = distance_for({"incline": "10%"})
    assert incline_net.quality["inclineTaggedEdgeCount"] == 1 and incline_net.quality["inclineMaxPercent"] == pytest.approx(10.0)
    assert incline_distance == pytest.approx(plain_distance * 1.4, rel=0.01)

    cobble_distance, cobble_net = distance_for({"surface": "cobblestone"})
    assert cobble_net.quality["surfacePenalizedEdgeCount"] == 1
    assert cobble_distance == pytest.approx(plain_distance * 1.35, rel=0.01)


def test_wheelchair_accessible_mode_excludes_steps_and_restricted_ways():
    epsg = 32650
    roads = {
        "type": "FeatureCollection",
        "features": [
            {**_line([[113.90, 35.30], [113.902, 35.30]]), "properties": {"highway": "residential"}},
            {**_line([[113.902, 35.30], [113.904, 35.30]]), "properties": {"highway": "steps"}},
            {**_line([[113.904, 35.30], [113.906, 35.30]]), "properties": {"highway": "footway", "wheelchair": "no"}},
        ],
    }
    standard = build_walking_network(roads, epsg)
    assert standard.quality["accessibilityMode"] == "STANDARD"
    assert standard.quality["wheelchairRestrictedEdgeCount"] == 2 and standard.quality["eligibleWalkFeatureCount"] == 3
    accessible = build_walking_network(roads, epsg, wheelchair_accessible=True)
    assert accessible.quality["accessibilityMode"] == "WHEELCHAIR_ACCESSIBLE"
    assert accessible.quality["eligibleWalkFeatureCount"] == 1
    assert accessible.quality["excludedFeatures"].get("WHEELCHAIR_RESTRICTED") == 1
    assert accessible.quality["excludedFeatures"].get("STEPS_WITHOUT_WHEELCHAIR_RAMP") == 1


def _disconnected_roads():
    # 两条平行道路，端点相距约 66.7 m（0.0006° 纬度），无任何共享节点
    return {
        "type": "FeatureCollection",
        "features": [
            {**_line([[113.90, 35.30], [113.904, 35.30]]), "properties": {"highway": "residential"}},
            {**_line([[113.90, 35.3006], [113.904, 35.3006]]), "properties": {"highway": "residential"}},
        ],
    }


def test_gap_bridge_repairs_disconnected_components_with_disclosure_and_reason():
    epsg = 32650
    facility = _metric_point(epsg, 113.901, 35.30)
    demand = _metric_point(epsg, 113.901, 35.3006)

    bridged = build_walking_network(_disconnected_roads(), epsg, gap_bridge_max_meters=100.0)
    assert bridged.quality["componentCountBeforeGapBridge"] == 2
    assert bridged.quality["componentCountAfterGapBridge"] == 1
    assert bridged.quality["gapBridgeCount"] == 1
    assert bridged.quality["gapBridgeMaxGapMeters"] == pytest.approx(66.7, abs=1.0)
    assert bridged.quality["status"] == "DEGRADED"
    assert any("虚拟连接" in w and "virtualGapBridge" in w for w in bridged.warnings)
    access, matrix = compute_walking_accessibility(bridged, demand_xy=[demand], demand_weights=[1.0], facility_xy=[facility], candidate_xy=[], threshold_meters=5000.0)
    assert matrix["baselineDistancesMeters"][0] is not None and matrix["baselineDistancesMeters"][0] > 0
    assert access["gapBridgeCount"] == 1 and access["remainingDisconnectedComponents"] == 1
    assert access["demandRecords"][0]["unreachableReason"] is None

    # 间隙超过阈值：不桥接，不允许用直线距离替代；明确给出跨分量原因与计数
    unbridged = build_walking_network(_disconnected_roads(), epsg, gap_bridge_max_meters=30.0)
    assert unbridged.quality["gapBridgeCount"] == 0 and unbridged.quality["componentCountAfterGapBridge"] == 2
    access_u, matrix_u = compute_walking_accessibility(unbridged, demand_xy=[demand], demand_weights=[1.0], facility_xy=[facility], candidate_xy=[], threshold_meters=5000.0)
    assert matrix_u["baselineDistancesMeters"][0] is None
    assert access_u["demandRecords"][0]["unreachableReason"] == "CROSS_COMPONENT_UNREACHABLE"
    assert access_u["unreachableDemandByReason"] == {"CROSS_COMPONENT_UNREACHABLE": 1}
    assert any("互不连通" in w for w in unbridged.warnings)


def _straight_road(properties=None):
    return {
        "type": "FeatureCollection",
        "features": [{**_line([[113.90, 35.30], [113.902, 35.30]]), "properties": {"highway": "residential", **(properties or {})}}],
    }


def test_dem_sampling_estimates_slope_for_untagged_edges_and_prefers_osm_tag():
    epsg = 32650
    calls: list[list[tuple[float, float]]] = []

    def sampler(points):
        calls.append(list(points))
        return [100.0 if p[0] < 113.901 else 118.0 for p in points]

    baseline = build_walking_network(_straight_road(), epsg)
    assert baseline.quality["demStatus"] == "NOT_ENABLED"
    assert baseline.quality["slopeSourceCounts"] == {"FLAT": 1}
    assert any("未启用 DEM" in w for w in baseline.warnings)

    dem = build_walking_network(_straight_road(), epsg, elevation_sampler=sampler, dem_min_edge_length_meters=20.0)
    assert dem.quality["demStatus"] == "SAMPLED"
    assert dem.quality["demSampledEdgeCount"] == 1 and dem.quality["demRejectedEdgeCount"] == 0
    assert dem.quality["slopeSourceCounts"] == {"DEM_SAMPLED": 1}
    assert dem.quality["inclineDataStatus"] == "DEM_SAMPLED"
    assert dem.quality["demRequestedPointCount"] == 2 and dem.quality["demReturnedPointCount"] == 2
    assert calls and len(calls[0]) == 2
    u, v = dem.edge_nodes[0]
    edge = dem.graph[u][v]
    length = float(dem.edge_lengths[0])
    assert edge["slopeSource"] == "DEM_SAMPLED" and edge["slopeDirection"] == "UP"
    assert edge["slopePercent"] == pytest.approx(abs(18.0) / length * 100.0, rel=1e-3)
    assert edge["slopeFactor"] == pytest.approx(1.0 + 4.0 * abs(18.0) / length, rel=1e-3)
    # 阻抗增量 = 4 × |Δh| = 72 等效米
    assert edge["weight"] == pytest.approx(length + 72.0, rel=1e-3)
    facility = _metric_point(epsg, 113.90, 35.30)
    demand = _metric_point(epsg, 113.902, 35.30)
    access, matrix = compute_walking_accessibility(dem, demand_xy=[demand], demand_weights=[1.0], facility_xy=[facility], candidate_xy=[], threshold_meters=10000.0)
    assert matrix["baselineDistancesMeters"][0] == pytest.approx(length + 72.0, rel=1e-3)
    assert access["demSampledEdgeCount"] == 1 and "DEM" in access["modelLimitations"][0]
    assert not any("未启用 DEM" in w for w in dem.warnings)

    # OSM incline 标签优先：已有标签的路段不调用 DEM 采样
    def must_not_call(points):
        raise AssertionError("tagged slope should not call DEM")

    tagged = build_walking_network(_straight_road({"incline": "10%"}), epsg, elevation_sampler=must_not_call)
    assert tagged.quality["slopeSourceCounts"] == {"TAGGED": 1}
    assert tagged.quality["demStatus"] == "NO_ELIGIBLE_EDGE" and tagged.quality["demSampledEdgeCount"] == 0
    assert tagged.quality["inclineDataStatus"] == "OSM_TAG_ONLY"

    # 短于最小边长的路段不做 DEM 采样
    short = build_walking_network(_straight_road(), epsg, elevation_sampler=must_not_call, dem_min_edge_length_meters=100000.0)
    assert short.quality["demStatus"] == "NO_ELIGIBLE_EDGE" and short.quality["slopeSourceCounts"] == {"FLAT": 1}


def test_dem_noise_failure_and_sample_limit_are_disclosed():
    epsg = 32650

    noisy = build_walking_network(_straight_road(), epsg, elevation_sampler=lambda points: [0.0, 500.0])
    assert noisy.quality["demSampledEdgeCount"] == 0 and noisy.quality["demRejectedEdgeCount"] == 1
    assert noisy.quality["demStatus"] == "UNAVAILABLE" and noisy.quality["status"] == "DEGRADED"
    assert any("超过 35%" in w for w in noisy.warnings)
    assert all(edge[2]["slopeSource"] == "FLAT" for edge in noisy.graph.edges(data=True))

    def broken(points):
        raise RuntimeError("dem offline")

    failed = build_walking_network(_straight_road(), epsg, elevation_sampler=broken)
    assert failed.quality["demStatus"] == "UNAVAILABLE"
    assert "RuntimeError" in str(failed.quality["demError"])
    assert any("DEM 高程采样失败" in w for w in failed.warnings)

    limited = build_walking_network(_straight_road(), epsg, elevation_sampler=lambda points: [10.0] * len(points), dem_max_sample_points=1)
    assert limited.quality["demStatus"] == "SAMPLE_LIMITED"
    assert limited.quality["demSampleLimitReached"] is True
    assert limited.quality["demSampledEdgeCount"] == 0 and limited.quality["status"] == "DEGRADED"
    assert any("上限过低" in w for w in limited.warnings)


def _traffic_snapshot(status: str, polyline: list[list[float]]) -> dict:
    return {
        "provider": "AMAP",
        "method": "AMAP_TRAFFIC_STATUS_RECTANGLE",
        "available": True,
        "status": "AVAILABLE",
        "observedAt": "2026-12-25T10:00:00Z",
        "roadCount": 1,
        "segmentCount": 1,
        "warnings": [],
        "roads": [{"name": "测试路", "status": status, "polyline": polyline}],
    }


def test_realtime_traffic_vehicle_proxy_scales_impedance_with_explicit_disclosure():
    epsg = 32650
    roads = _straight_road()
    facility = _metric_point(epsg, 113.90, 35.30)
    demand = _metric_point(epsg, 113.902, 35.30)
    base_net = build_walking_network(roads, epsg)
    base_access, base_matrix = compute_walking_accessibility(base_net, demand_xy=[demand], demand_weights=[1.0], facility_xy=[facility], candidate_xy=[], threshold_meters=10000.0)
    assert base_net.quality["realTimeTrafficModeled"] is False and base_net.quality["trafficDataStatus"] == "NOT_ENABLED"
    assert base_access["realTimeTrafficModeled"] is False
    assert any("实时路况未接入" in item for item in base_access["modelLimitations"])

    snapshot = _traffic_snapshot("CONGESTED", [[113.90, 35.30], [113.902, 35.30]])
    net = build_walking_network(roads, epsg, traffic_snapshot=snapshot, traffic_match_buffer_meters=30.0)
    assert net.quality["realTimeTrafficModeled"] is True
    assert net.quality["trafficDataStatus"] == "AVAILABLE"
    assert net.quality["trafficStatusEdgeCounts"] == {"CONGESTED": 1}
    assert net.quality["trafficMatchedEdgeCount"] == 1 and net.quality["trafficFactorAppliedEdgeCount"] == 1
    assert net.quality["trafficFactorMax"] == pytest.approx(1.35)
    assert net.quality["trafficModel"] == "VEHICLE_PROXY"
    assert any("机动车口径代理" in w for w in net.warnings)
    access, matrix = compute_walking_accessibility(net, demand_xy=[demand], demand_weights=[1.0], facility_xy=[facility], candidate_xy=[], threshold_meters=10000.0)
    assert matrix["baselineDistancesMeters"][0] == pytest.approx(base_matrix["baselineDistancesMeters"][0] * 1.35, rel=1e-3)
    assert access["realTimeTrafficModeled"] is True and access["trafficDataStatus"] == "AVAILABLE"
    assert any("机动车口径代理" in item for item in access["modelLimitations"])
    assert "车行路况" in access["trafficNote"]

    # 垂直相交的路况（横向道路）不应匹配到纵向步行边
    perpendicular = _traffic_snapshot("CONGESTED", [[113.901, 35.298], [113.901, 35.302]])
    perp_net = build_walking_network(roads, epsg, traffic_snapshot=perpendicular)
    assert perp_net.quality["realTimeTrafficModeled"] is False and perp_net.quality["trafficDataStatus"] == "NO_MATCHED_EDGES"
    assert any("未匹配到同向步行边" in w for w in perp_net.warnings)

    # 路况不可用 / 无道路：显式披露失败，不改变阻抗
    unavailable = {**_traffic_snapshot("UNKNOWN", []), "available": False, "status": "UNAVAILABLE", "warnings": ["高德交通态势获取失败（x）"]}
    failed_net = build_walking_network(roads, epsg, traffic_snapshot=unavailable)
    assert failed_net.quality["realTimeTrafficModeled"] is False
    assert any("实时路况未接入" in w for w in failed_net.warnings)
    u, v = failed_net.edge_nodes[0]
    assert failed_net.graph[u][v]["weight"] == pytest.approx(base_net.graph[base_net.edge_nodes[0][0]][base_net.edge_nodes[0][1]]["weight"])

    # 路况状态全为未知：不视为已建模，也不改变阻抗
    unknown_net = build_walking_network(roads, epsg, traffic_snapshot=_traffic_snapshot("UNKNOWN", [[113.90, 35.30], [113.902, 35.30]]))
    assert unknown_net.quality["realTimeTrafficModeled"] is False
    assert any("状态均为未知" in w for w in unknown_net.warnings)
    u2, v2 = unknown_net.edge_nodes[0]
    assert unknown_net.graph[u2][v2]["weight"] == pytest.approx(base_net.graph[u][v]["weight"])
