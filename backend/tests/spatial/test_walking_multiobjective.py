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
