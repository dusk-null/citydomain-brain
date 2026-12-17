"""性能基准：小 / 中 / 大合成区域（纯空间引擎，确定性、可复现）。

运行（在 backend 目录）：
    python scripts/benchmark.py
结果写入 ../docs/samples/benchmark-results.json 并打印摘要。
"""

from __future__ import annotations

import json
import math
import random
import sys
import time
import tracemalloc
from pathlib import Path

import numpy as np
from shapely.geometry import Point, Polygon

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.applications.pharmacy.strategy import get_pharmacy_strategy  # noqa: E402
from app.spatial.candidates.generator import generate_candidates  # noqa: E402
from app.spatial.coordinate.projection import project_to_metric  # noqa: E402
from app.spatial.coverage.euclidean import analyze_euclidean_coverage  # noqa: E402
from app.spatial.demand.proxy import generate_demand_grid  # noqa: E402
from app.spatial.optimization.mclp import solve_mclp  # noqa: E402

CENTER_LNG = 113.93
CENTER_LAT = 22.53
THRESHOLD_M = 500.0
FACILITY_DENSITY_PER_KM2 = 2.0
SIZES = [
    ("small", 2.0, "约 4 km² 小区块（约 2 km 见方）"),
    ("medium", 8.0, "约 64 km² 中型区块（约 8 km 见方）"),
    ("large", 16.0, "约 256 km² 大型区块（约 16 km 见方）"),
]


def _square_region(side_km: float) -> Polygon:
    dlat = side_km / 110.57
    dlng = side_km / (111.32 * math.cos(math.radians(CENTER_LAT)))
    minx, maxx = CENTER_LNG - dlng / 2, CENTER_LNG + dlng / 2
    miny, maxy = CENTER_LAT - dlat / 2, CENTER_LAT + dlat / 2
    return Polygon([(minx, miny), (maxx, miny), (maxx, maxy), (minx, maxy), (minx, miny)])


def _facilities(region: Polygon, count: int, seed: int) -> list[tuple[float, float]]:
    rng = random.Random(seed)
    region_metric, _ = project_to_metric(region)
    minx, miny, maxx, maxy = region_metric.bounds
    pts: list[tuple[float, float]] = []
    from pyproj import Transformer

    inv = Transformer.from_crs(f"EPSG:{32649}", "EPSG:4326", always_xy=True)
    while len(pts) < count:
        x = rng.uniform(minx, maxx)
        y = rng.uniform(miny, maxy)
        if region_metric.covers(Point(x, y)):
            lng, lat = inv.transform(x, y)
            pts.append((lng, lat))
    return pts


def run_case(label: str, side_km: float, description: str) -> dict:
    strategy = get_pharmacy_strategy()
    internal = strategy.internal
    region = _square_region(side_km)
    region_metric, epsg = project_to_metric(region)
    area_km2 = region_metric.area / 1_000_000.0
    facilities = _facilities(region, max(3, int(round(area_km2 * FACILITY_DENSITY_PER_KM2))), seed=42)
    k = 3
    result: dict = {
        "label": label,
        "description": description,
        "areaSquareKilometers": round(area_km2, 3),
        "facilityCount": len(facilities),
        "thresholdMeters": THRESHOLD_M,
        "k": k,
        "timingsMs": {},
        "steps": {},
    }

    tracemalloc.start()
    wall_start = time.perf_counter()

    t0 = time.perf_counter()
    coverage = analyze_euclidean_coverage(region, facilities, THRESHOLD_M, epsg=epsg, buffer_resolution=16)
    result["timingsMs"]["coverageAnalysis"] = round((time.perf_counter() - t0) * 1000, 2)
    result["steps"]["coverage"] = {
        "areaCoverageRatio": round(coverage.area_coverage_ratio, 6),
        "coveredAreaKm2": round(coverage.covered_area_square_meters / 1e6, 3),
    }

    t0 = time.perf_counter()
    demand = generate_demand_grid(
        region,
        spacing_meters=float(internal["demandGridMeters"]),
        max_points=int(internal["maxDemandPoints"]),
        anchors_lnglat=None,
        epsg=epsg,
    )
    result["timingsMs"]["demandGrid"] = round((time.perf_counter() - t0) * 1000, 2)
    result["steps"]["demandGrid"] = {"pointCount": len(demand.points), "spacingMeters": round(demand.spacing_meters, 2)}

    t0 = time.perf_counter()
    candidates = generate_candidates(
        uncovered_metric=coverage.uncovered_metric,
        epsg=epsg,
        existing_lnglat=facilities,
        demand_points=demand.points,
        threshold_meters=THRESHOLD_M,
        grid_spacing_meters=float(internal["candidateGridMeters"]),
        max_candidates=int(internal["maxCandidates"]),
        min_distance_to_existing_meters=float(internal["minDistanceToExistingMeters"]),
        water_exclusion_buffer_meters=float(internal["waterExclusionBufferMeters"]),
        water_metric=None,
        roads_metric=None,
        scoring_weights=strategy.weights,
        scoring_version=strategy.scoring_version,
        road_score_decay_meters=float(internal["roadScoreDecayMeters"]),
        facility_label=strategy.facilityLabel,
        limitations_common=strategy.disclaimers,
    )
    result["timingsMs"]["candidateGenerationAndScoring"] = round((time.perf_counter() - t0) * 1000, 2)
    result["steps"]["candidates"] = {
        "candidateCount": len(candidates.candidates),
        "unavailableDimensions": candidates.unavailable_dimensions,
        "weightsApplied": candidates.weights_applied,
    }

    # 覆盖矩阵：需求点 × 候选点，与工作流中实现同口径
    demand_xy = np.array([(p.x, p.y) for p in demand.points], dtype=float) if demand.points else np.empty((0, 2))
    demand_w = np.array([p.weight for p in demand.points], dtype=float) if demand.points else np.empty(0)
    existing_xy = (
        np.array(
            [project_to_metric(Point(lng, lat), epsg)[0].coords[0] for lng, lat in facilities],
            dtype=float,
        )
        if facilities
        else np.empty((0, 2))
    )
    baseline_mask = np.zeros(len(demand_xy), dtype=bool)
    if len(existing_xy) and len(demand_xy):
        diff = demand_xy[:, None, :] - existing_xy[None, :, :]
        baseline_mask = np.any(np.sum(diff * diff, axis=2) <= THRESHOLD_M * THRESHOLD_M, axis=1)
    weights = [0.0 if baseline_mask[i] else float(demand_w[i]) for i in range(len(demand_xy))]
    covering: list[list[int]] = []
    cand_xy = np.array([(c.x, c.y) for c in sorted(candidates.candidates, key=lambda c: c.index)], dtype=float) if candidates.candidates else np.empty((0, 2))
    if len(cand_xy) and len(demand_xy):
        for start in range(0, len(demand_xy), 500):
            chunk = demand_xy[start : start + 500]
            diff = chunk[:, None, :] - cand_xy[None, :, :]
            mask = np.sum(diff * diff, axis=2) <= THRESHOLD_M * THRESHOLD_M
            for row in mask:
                covering.append(np.flatnonzero(row).astype(int).tolist())
    else:
        covering = [[] for _ in range(len(demand_xy))]

    t0 = time.perf_counter()
    solution = solve_mclp(
        weights,
        covering,
        k,
        time_limit_seconds=5.0,
        candidate_count=len(cand_xy),
    )
    result["timingsMs"]["mclpOptimization"] = round((time.perf_counter() - t0) * 1000, 2)
    result["steps"]["optimization"] = {
        "status": solution.status,
        "objectiveValue": round(solution.objective_weight, 6),
        "selectedCount": len(solution.selected_indices),
        "solveTimeMs": round(solution.solve_time_ms, 2),
        "gap": solution.gap,
    }

    result["timingsMs"]["totalMeasuredCore"] = round((time.perf_counter() - wall_start) * 1000, 2)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    result["peakTracedMemoryMB"] = round(peak / (1024 * 1024), 2)
    return result


def main() -> None:
    results = []
    for label, side, description in SIZES:
        item = run_case(label, side, description)
        results.append(item)
        t = item["timingsMs"]
        print(
            f"[{label:6s}] area={item['areaSquareKilometers']:7.2f} km² facilities={item['facilityCount']:4d} "
            f"candidates={item['steps']['candidates']['candidateCount']:3d} demand={item['steps']['demandGrid']['pointCount']:4d} "
            f"coverage={t['coverageAnalysis']:.0f}ms demandGrid={t['demandGrid']:.0f}ms "
            f"candidates={t['candidateGenerationAndScoring']:.0f}ms mclp={t['mclpOptimization']:.0f}ms "
            f"status={item['steps']['optimization']['status']} peakMem={item['peakTracedMemoryMB']:.1f}MB"
        )
    out_dir = BACKEND_DIR.parent / "docs" / "samples"
    out_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "environment": "Windows 11 x64 / Python 3.14.10 / deterministic synthetic grid, threshold 500m, k=3, uniform demand proxy, 2 facilities per km², no road layer (roadAccessibility unavailable)",
        "results": results,
    }
    out_file = out_dir / "benchmark-results.json"
    out_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"saved -> {out_file}")


if __name__ == "__main__":
    main()
