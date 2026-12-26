"""可行动的失败诊断：分析区域内没有设施时，给出最近设施距离与建议扩大半径。

只做只读诊断：调用 MapDataService.diagnose_nearby_pharmacies 查询区域中心周边真实设施，
按直线距离近似排序并给出建议分析范围半径；不修改区域、不自动创建任务、不伪造数据。
诊断本身失败时只返回不可用说明，不遮蔽原始失败原因。
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_DIAGNOSTIC_RADIUS_METERS = 3000.0
ACTIONABLE_KIND = "EXPAND_ANALYSIS_RADIUS"


def region_center(region: Any) -> tuple[float, float] | None:
    """从 RegionRecord 读取 WGS84 中心点（centroid 优先，回退 bbox 中心）。"""
    centroid = getattr(region, "centroid", None)
    if isinstance(centroid, (list, tuple)) and len(centroid) >= 2:
        try:
            return float(centroid[0]), float(centroid[1])
        except (TypeError, ValueError):
            pass
    bbox = getattr(region, "bbox", None)
    if isinstance(bbox, (list, tuple)) and len(bbox) == 4:
        try:
            return (float(bbox[0]) + float(bbox[2])) / 2.0, (float(bbox[1]) + float(bbox[3])) / 2.0
        except (TypeError, ValueError):
            pass
    return None


def diagnose_missing_facilities(
    map_data: Any,
    region: Any,
    *,
    facility_label: str = "药店",
    search_radius_m: float = DEFAULT_DIAGNOSTIC_RADIUS_METERS,
    keywords: tuple[str, ...] | list[str] | None = None,
) -> dict[str, Any]:
    """查询区域中心周边的真实设施，返回结构化诊断与可行动建议句。

    返回 ``{"actionable": dict, "messageSuffix": str}``：
    - actionable 包含 kind/nearestFacility/suggestedAnalysisRadiusMeters/distanceType/dataSource/建议句；
    - messageSuffix 可直接追加到任务失败消息后（不可用时给出明确原因，不编造距离）。
    """
    label = (facility_label or "药店").strip() or "药店"
    center = region_center(region)
    base: dict[str, Any] = {
        "kind": ACTIONABLE_KIND,
        "available": False,
        "centerWgs84": [round(center[0], 6), round(center[1], 6)] if center else None,
        "searchedRadiusMeters": None,
        "nearestFacility": None,
        "nearestFacilities": [],
        "suggestedAnalysisRadiusMeters": None,
        "distanceType": "STRAIGHT_LINE_APPROXIMATE",
        "dataSource": "AMAP_POI_DIAGNOSTIC",
        "warnings": [],
        "autoRetry": False,
        "suggestion": None,
    }
    if center is None:
        base["warnings"] = ["区域缺少中心点/bbox，无法诊断周边设施"]
        return {"actionable": base, "messageSuffix": ""}
    try:
        diagnostic = None
        if keywords:
            try:
                diagnostic = map_data.diagnose_nearby_pharmacies(
                    center,
                    search_radius_m=float(search_radius_m),
                    keywords=tuple(str(item) for item in keywords),
                    facility_label=label,
                )
            except TypeError:
                # 兼容只接受 (center, search_radius_m) 的旧诊断实现/测试替身
                diagnostic = None
        if diagnostic is None:
            diagnostic = map_data.diagnose_nearby_pharmacies(center, search_radius_m=float(search_radius_m))
    except Exception as exc:  # noqa: BLE001 - 诊断失败不能遮蔽原始任务错误
        logger.warning("周边 %s 诊断失败 region=%s：%s: %s", label, getattr(region, "regionId", None), type(exc).__name__, exc)
        base["warnings"] = [f"周边诊断调用失败（{type(exc).__name__}）"]
        suffix = f"周边{label}诊断暂不可用（{base['warnings'][0]}）；建议扩大分析范围或稍后重试。"
        base["suggestion"] = suffix
        return {"actionable": base, "messageSuffix": " " + suffix}

    if not isinstance(diagnostic, dict):
        base["warnings"] = ["周边诊断返回结构异常"]
        suffix = f"周边{label}诊断暂不可用；建议扩大分析范围或稍后重试。"
        base["suggestion"] = suffix
        return {"actionable": base, "messageSuffix": " " + suffix}

    warnings = [str(item) for item in (diagnostic.get("warnings") or []) if str(item).strip()]
    nearest = diagnostic.get("nearest") if isinstance(diagnostic.get("nearest"), dict) else None
    nearest_list = [item for item in (diagnostic.get("nearestPharmacies") or []) if isinstance(item, dict)]
    base.update(
        {
            "available": bool(diagnostic.get("available")),
            "centerWgs84": diagnostic.get("centerWgs84") or base["centerWgs84"],
            "searchedRadiusMeters": diagnostic.get("searchedRadiusMeters"),
            "nearestFacility": nearest,
            "nearestFacilities": nearest_list,
            "suggestedAnalysisRadiusMeters": diagnostic.get("suggestedRadiusMeters"),
            "distanceType": diagnostic.get("distanceType") or "STRAIGHT_LINE_APPROXIMATE",
            "dataSource": diagnostic.get("dataSource") or "AMAP_POI_DIAGNOSTIC",
            "warnings": warnings,
            "note": diagnostic.get("note"),
        }
    )
    suggested = diagnostic.get("suggestedRadiusMeters")
    if nearest is not None and suggested:
        distance = float(nearest.get("distanceMeters") or 0.0)
        name = str(nearest.get("name") or f"最近{label}")
        suffix = (
            f"周边诊断：最近{label}「{name}」距分析区域中心约 {distance:.0f} 米（直线近似，不是步行距离）；"
            f"可将分析范围半径扩大到约 {int(suggested)} 米后重试（需重新确认，不会自动创建任务）。"
        )
        base["suggestion"] = suffix
        return {"actionable": base, "messageSuffix": " " + suffix}
    if base["available"] and not warnings:
        searched = int(float(diagnostic.get("searchedRadiusMeters") or search_radius_m))
        suffix = f"周边 {searched} 米内也未检索到{label}；建议更换中心位置或扩大到更大分析范围后重试。"
        base["suggestion"] = suffix
        return {"actionable": base, "messageSuffix": " " + suffix}
    reason = "；".join(warnings[:3]) if warnings else "外部数据源暂不可用"
    suffix = f"周边{label}诊断暂不可用（{reason}）；建议扩大分析范围或稍后重试。"
    base["suggestion"] = suffix
    return {"actionable": base, "messageSuffix": " " + suffix}


def missing_facility_failure_details(actionable: dict[str, Any], base: dict[str, Any] | None = None) -> dict[str, Any]:
    """合并任务失败 details：保留原字段，并加入结构化的 actionable 建议。"""
    details: dict[str, Any] = dict(base or {})
    details["actionable"] = actionable
    if actionable.get("nearestFacility"):
        details["nearestFacility"] = actionable["nearestFacility"]
    if actionable.get("suggestedAnalysisRadiusMeters"):
        details["suggestedAnalysisRadiusMeters"] = actionable["suggestedAnalysisRadiusMeters"]
    if actionable.get("suggestion"):
        details["suggestion"] = actionable["suggestion"]
    return details


__all__ = [
    "ACTIONABLE_KIND",
    "DEFAULT_DIAGNOSTIC_RADIUS_METERS",
    "diagnose_missing_facilities",
    "missing_facility_failure_details",
    "region_center",
]
