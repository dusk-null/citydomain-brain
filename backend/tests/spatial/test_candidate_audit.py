"""Candidate generation audit: real staged counts/reasons and no-demand vs constraint-zero."""

from __future__ import annotations

from shapely.geometry import GeometryCollection, Point, Polygon, box

import app.spatial.candidates.generator as generator_module
from app.spatial.candidates.generator import generate_candidates
from app.spatial.coordinate.projection import project_to_metric


def _base(geometry, epsg, **overrides):
    kwargs = dict(
        uncovered_metric=geometry,
        region_metric=geometry,
        epsg=epsg,
        existing_lnglat=[],
        demand_points=[],
        threshold_meters=800.0,
        grid_spacing_meters=80.0,
        max_candidates=24,
        min_distance_to_existing_meters=0.0,
        water_exclusion_buffer_meters=0.0,
        water_metric=None,
        roads_metric=None,
        scoring_weights={"demandDensity": 0.4, "coverageGap": 0.35, "roadAccessibility": 0.25},
        scoring_version="audit-test",
        road_score_decay_meters=300.0,
        facility_label="药店",
        limitations_common=[],
    )
    kwargs.update(overrides)
    return generate_candidates(**kwargs)


def test_candidate_audit_marks_not_executed_when_no_uncovered_area():
    result = _base(Polygon(), 32650)
    audit = result.audit
    assert result.candidates == []
    assert audit["rawCandidateCount"] is None
    assert audit["afterRegionFilterCount"] is None
    assert audit["afterConstraintFilterCount"] is None
    assert audit["afterDeduplicationCount"] is None
    assert audit["afterGeometryValidationCount"] is None
    assert audit["finalCandidateCount"] == 0
    assert audit["mclpInputCandidateCount"] is None
    assert audit["mclpSelectedCount"] is None
    raw_stage = next(stage for stage in audit["stages"] if stage["stage"] == "RAW_GENERATION")
    assert raw_stage["executed"] is False and raw_stage["reason"] == "NO_UNCOVERED_AREA"
    assert audit["filterReasonCounts"]["OUTSIDE_REGION"] == 0


def test_raw_candidates_can_be_filtered_outside_region_with_reason_count():
    # Bounding box is large; only two tiny corner polygons are inside. Grid points miss both.
    geometry = GeometryCollection([box(0, 0, 10, 10), box(990, 990, 1000, 1000)])
    result = _base(geometry, 32650, grid_spacing_meters=40.0)
    audit = result.audit
    assert result.candidates == []
    assert audit["rawCandidateCount"] > 0
    assert audit["afterRegionFilterCount"] == 0
    assert audit["afterConstraintFilterCount"] == 0
    assert audit["finalCandidateCount"] == 0
    assert audit["filterReasonCounts"]["OUTSIDE_REGION"] > 0
    assert audit["stages"][0]["executed"] is True


def test_business_constraint_filter_zero_is_classified_too_close_to_existing():
    region_wgs = box(113.90, 35.30, 113.91, 35.31)
    region_metric, epsg = project_to_metric(region_wgs)
    result = _base(
        region_metric,
        epsg,
        existing_lnglat=[(113.905, 35.305)],
        min_distance_to_existing_meters=1_000_000.0,
    )
    audit = result.audit
    assert result.candidates == []
    assert audit["rawCandidateCount"] > 0
    assert audit["afterRegionFilterCount"] > 0
    assert audit["afterConstraintFilterCount"] == 0
    assert audit["finalCandidateCount"] == 0
    assert audit["filterReasonCounts"]["TOO_CLOSE_TO_EXISTING_FACILITY"] > 0
    assert audit["filterReasonCounts"]["OUTSIDE_REGION"] >= 0


def test_invalid_coordinates_are_rejected_with_explicit_reason(monkeypatch):
    region = GeometryCollection([box(500_000, 3_900_000, 500_200, 3_900_200)])
    monkeypatch.setattr(
        generator_module,
        "_grid_candidates",
        lambda geometry, spacing: ([Point(float("nan"), 3_900_100)], 1, 0),
    )
    result = _base(region, 32650)
    audit = result.audit
    assert result.candidates == []
    assert audit["filterReasonCounts"]["INVALID_COORDINATES"] > 0
    assert audit["afterConstraintFilterCount"] == 0
    assert audit["finalCandidateCount"] == 0


def test_duplicate_candidates_are_deduplicated_and_counted(monkeypatch):
    region = box(500_000, 3_900_000, 500_200, 3_900_200)
    point = Point(500_100, 3_900_100)
    monkeypatch.setattr(
        generator_module,
        "_grid_candidates",
        lambda geometry, spacing: ([point, Point(point.x, point.y)], 2, 0),
    )
    result = _base(region, 32650, max_candidates=10)
    audit = result.audit
    assert len(result.candidates) == 1
    assert audit["rawCandidateCount"] == 2
    assert audit["afterDeduplicationCount"] == 1
    assert audit["afterGeometryValidationCount"] == 1
    assert audit["filterReasonCounts"]["DUPLICATE_CANDIDATE"] == 1
    assert audit["finalCandidateCount"] == 1
    assert audit["mclpInputCandidateCount"] is None
    assert audit["mclpSelectedCount"] is None


def test_report_text_for_full_coverage_does_not_claim_three_new_facilities_are_needed():
    from app.application.report_builder import build_report_bundle

    evidence = {
        "applicationType": "PHARMACY",
        "displayName": "药店选址",
        "region": {"name": "测试区域", "areaSquareMeters": 3_140_331.16},
        "parameters": {
            "newFacilityCount": {"effectiveValue": 3, "source": "AUTO_ESTIMATED"},
            "serviceThresholdMeters": {"effectiveValue": 800.0},
        },
        "metrics": {
            "coverage": {
                "regionAreaSquareMeters": 3_140_331.16,
                "coveredAreaSquareMeters": 3_140_331.16,
                "uncoveredAreaSquareMeters": 0.0,
                "areaCoverageRatio": 1.0,
                "thresholdMeters": 800.0,
                "facilityCount": 36,
                "metricCrs": "EPSG:32649",
            },
            "demandProxy": {
                "baselineCoverageRatio": 1.0,
                "totalDemandWeight": 36.0,
                "baselineCoveredWeight": 36.0,
                "totalUncoveredWeight": 0.0,
                "basisLabel": "真实 AMap 居住类 POI 密度代理（非人口数据）",
            },
            "optimization": {"status": "NO_UNMET_DEMAND", "hasSolution": False, "objectiveValue": 0.0},
            "whatIf": [],
        },
        "selectedCandidateIds": [],
        "selectedFacilityCount": 0,
        "candidateCount": 0,
        "suggestedFacilityCount": 0,
        "environment": {},
        "quality": {},
        "dataMode": {"requestedDataMode": "REAL", "effectiveDataMode": "REAL"},
        "datasets": [],
        "algorithms": [],
        "scoring": {},
        "limitations": [],
    }
    summary = build_report_bundle(evidence)["summary"]
    assert "业务建议新增数量为 0 家" in summary
    assert "NO_UNMET_DEMAND" in summary
    assert "MCLP 组合优化未得到可行解" not in summary


def test_road_network_seeded_candidates_can_be_generated_when_euclidean_uncovered_area_is_empty():
    from shapely.geometry import box

    region = box(500_000, 3_900_000, 500_400, 3_900_400)
    seeds = [(500_100.0, 3_900_100.0), (500_300.0, 3_900_300.0)]
    result = _base(
        Polygon(),
        32650,
        region_metric=region,
        road_candidate_points_metric=seeds,
        water_exclusion_buffer_meters=0.0,
        max_candidates=2,
    )
    assert len(result.candidates) == 2
    assert result.audit["candidateGenerationMode"] == "ROAD_NETWORK_EDGE_SAMPLE"
    assert result.audit["rawCandidateCount"] == 2
    assert result.audit["afterRegionFilterCount"] == 2
    assert result.audit["finalCandidateCount"] == 2
    assert all(c.generationSource == "ROAD_NETWORK_EDGE_SAMPLE" for c in result.candidates)
    assert all(c.locationNature == "POTENTIAL_SPATIAL_CANDIDATE_NOT_BUILDABLE" for c in result.candidates)
    assert not any("现状面积覆盖率已达100%" in w for w in result.warnings)
