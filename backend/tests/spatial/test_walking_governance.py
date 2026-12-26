"""Boundary/governance tests for walking builder, access, and solver result validation."""

from __future__ import annotations

import pytest

from app.spatial.accessibility.walking import build_walking_network, compute_walking_accessibility, snap_points_to_network
from app.spatial.accessibility.walking_access import _edge_impedance
from app.spatial.optimization.mclp import McplpSolution
from app.spatial.optimization.road_multiobjective import solve_road_multiobjective
from app.spatial.optimization.solver_validation import SolverResultValidationError, validate_solver_solution


def _roads(*features):
    return {"type": "FeatureCollection", "features": list(features)}


def _road(coords, **props):
    return {
        "type": "Feature",
        "geometry": {"type": "LineString", "coordinates": coords},
        "properties": {"highway": "residential", **props},
    }


def test_duplicate_endpoint_edge_uses_lower_impedance_and_keeps_geometry_length_in_sync():
    heavy = _road([[113.90, 35.30], [113.92, 35.30]], surface="mud")
    preferred = _road([[113.90, 35.30], [113.92, 35.30]], surface="asphalt")
    network = build_walking_network(_roads(heavy, preferred), 32650)
    assert network.available and len(network.edge_lines) == 1
    u, v = network.edge_nodes[0]
    edge = network.graph[u][v]
    assert edge["surface"] == "asphalt"
    assert network.edge_lengths[0] == pytest.approx(edge["lengthMeters"])
    assert network.edge_lengths[0] == pytest.approx(network.edge_lines[0].length, abs=0.02)
    assert network.quality["duplicateEndpointEdgeCount"] == 1


def test_invalid_coordinate_points_are_counted_and_degrade_network_quality():
    bad_and_good = _road([[999.0, 999.0], [113.90, 35.30], [113.92, 35.30]])
    network = build_walking_network(_roads(bad_and_good), 32650)
    assert network.available
    assert network.quality["invalidCoordinatePointCount"] == 1
    assert network.quality["status"] == "DEGRADED"
    assert any("越界" in warning for warning in network.warnings)


def test_snapping_to_a_candidate_edge_missing_from_graph_is_explicitly_invalid_not_zero():
    roads = _roads(
        _road([[113.90, 35.30], [113.92, 35.30]]),
        _road([[113.95, 35.32], [113.96, 35.32]]),
    )
    network = build_walking_network(roads, 32650)
    missing_edge = network.edge_nodes[0]
    network.graph.remove_edge(*missing_edge)
    assert network.available  # remaining edge keeps the network object usable
    snaps = snap_points_to_network(network, [network.edge_lines[0].interpolate(0.5, normalized=True).coords[0]])
    assert snaps[0].valid is False
    assert snaps[0].reason == "EDGE_NOT_IN_GRAPH"
    assert _edge_impedance(network, missing_edge) is None
    access, _matrix = compute_walking_accessibility(
        network,
        demand_xy=[network.edge_lines[0].interpolate(0.5, normalized=True).coords[0]],
        demand_weights=[1.0],
        facility_xy=[],
        candidate_xy=[],
        threshold_meters=800,
        max_snap_meters=500,
    )
    assert access["baselineUnreachableDemandCount"] == 1
    assert access["baselineTravel"]["meanMeters"] is None
    assert access["unreachableDemandByReason"]["EDGE_NOT_IN_GRAPH"] == 1


@pytest.mark.parametrize("kwargs", [
    {"threshold_meters": 0},
    {"threshold_meters": float("nan")},
    {"max_snap_meters": 0},
    {"max_snap_meters": float("inf")},
])
def test_invalid_threshold_or_snap_limit_fails_explicitly(kwargs):
    network = build_walking_network(_roads(_road([[113.90, 35.30], [113.92, 35.30]])), 32650)
    arguments = {"threshold_meters": 800, "max_snap_meters": 500, **kwargs}
    with pytest.raises(ValueError, match="finite positive"):
        compute_walking_accessibility(
            network,
            demand_xy=[],
            demand_weights=[],
            facility_xy=[],
            candidate_xy=[],
            **arguments,
        )


def test_unsnapped_candidate_is_ineligible_for_primary_solver_and_result_validator():
    solution = solve_road_multiobjective(
        demand_weights=[1.0],
        baseline_distances=[200.0],
        candidate_distances=[[50.0, None]],
        threshold_meters=100.0,
        k=2,
        eligible_candidates=[True, False],
    )
    assert solution.status == "OPTIMAL"
    assert solution.selected_indices == [0]
    invalid = McplpSolution(status="OPTIMAL", objective_weight=1.0, selected_indices=[0, 1])
    with pytest.raises(SolverResultValidationError, match="unsnapped/ineligible"):
        validate_solver_solution(invalid, candidate_count=2, k=2, eligible_candidates=[True, False])
    with pytest.raises(SolverResultValidationError, match="out of range"):
        validate_solver_solution(
            McplpSolution(status="OPTIMAL", objective_weight=1.0, selected_indices=[3]),
            candidate_count=2,
            k=2,
        )
