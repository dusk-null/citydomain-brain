"""确定性新增设施数量评估规则（AREA_QUOTA_V1，Domain 业务规则）。"""

from __future__ import annotations

import math

AUTO_FACILITY_RULE = "AREA_QUOTA_V1"
AUTO_FACILITY_RULE_VERSION = "1.0.0"
AUTO_FACILITY_TARGET_RATIO = 0.45
AUTO_FACILITY_MIN = 1
AUTO_FACILITY_MAX = 12
FULL_COVERAGE_MIN_RATIO = 0.999999
SUPPRESSED_FULL_COVERAGE_BASIS = "AUTO_ESTIMATED_SUPPRESSED_FULL_COVERAGE"


def is_full_coverage(ratio: float | None) -> bool:
    try:
        return float(ratio or 0.0) >= FULL_COVERAGE_MIN_RATIO
    except (TypeError, ValueError):
        return False


def suppress_auto_facility_for_full_coverage(
    *,
    count_source: str,
    area_coverage_ratio: float | None,
    demand_coverage_ratio: float | None,
    walking_coverage_ratio: float | None = None,
) -> bool:
    """AUTO budget + full coverage is not a new-coverage need.

    Walking distance micro-improvement is accepted only when coverage is not already
    complete; explicit/user-requested budgets are never suppressed by this rule.
    """
    if count_source != "AUTO_ESTIMATED":
        return False
    ratios = (area_coverage_ratio, demand_coverage_ratio)
    if walking_coverage_ratio is not None:
        ratios = (*ratios, walking_coverage_ratio)
    return all(is_full_coverage(ratio) for ratio in ratios)


def full_coverage_walking_rationale() -> str:
    return (
        "现状面积覆盖率、需求代理覆盖率与真实步行路网基线覆盖率均已达到 100%；"
        "没有新增覆盖的代理需求。自动评估预算不将出行距离的小幅改善作为推荐新增的理由，"
        "业务建议新增数量调整为 0 家，不推荐候选点。"
    )


def estimate_new_facility_count(area_square_meters: float, threshold_meters: float) -> tuple[int, str]:
    area_km2 = max(0.0, float(area_square_meters or 0.0)) / 1_000_000.0
    radius_km = max(0.0, float(threshold_meters or 0.0)) / 1000.0
    service_area_km2 = math.pi * radius_km * radius_km
    raw = (area_km2 * AUTO_FACILITY_TARGET_RATIO / service_area_km2) if service_area_km2 > 0 else 0.0
    k = max(AUTO_FACILITY_MIN, min(AUTO_FACILITY_MAX, math.ceil(raw))) if raw > 0 else AUTO_FACILITY_MIN
    rationale = (
        f"自动评估·区域面积配额法 {AUTO_FACILITY_RULE} v{AUTO_FACILITY_RULE_VERSION}："
        f"区域面积 {area_km2:.2f} km² × 目标新增覆盖配额 {AUTO_FACILITY_TARGET_RATIO:.0%} ÷ 单店服务圆面积 "
        f"{service_area_km2:.2f} km²（服务半径 {float(threshold_meters or 0.0):g} m）= {raw:.2f}，"
        f"向上取整并限制在 {AUTO_FACILITY_MIN}–{AUTO_FACILITY_MAX} 家 → 自动估算新增 {k} 家。"
        "该数量为确定性面积配额粗略初始估算（非用户指定、非 LLM 猜测、非人口最优，也不等于已验证建设需求）；"
        "最终是否建议新增以真实覆盖诊断与 MCLP 结果为准，"
        "可在参数设置中手动改为 0–12 家。"
    )
    return int(k), rationale


def reconcile_suggested_facility_count(
    *,
    requested_count: int,
    count_source: str,
    area_coverage_ratio: float,
    demand_coverage_ratio: float,
) -> tuple[int, str, str]:
    """业务建议数量与用户请求/面积配额输入分离；覆盖已充分时自动建议归零。

    仅在 AUTO_ESTIMATED 的粗略面积配额下抑制机械新增；用户显式/LLM 明确要求
    的新增数量不被自动改写，只作为请求预算交给 MCLP。
    """
    requested = max(0, int(requested_count or 0))
    if suppress_auto_facility_for_full_coverage(
        count_source=count_source,
        area_coverage_ratio=area_coverage_ratio,
        demand_coverage_ratio=demand_coverage_ratio,
    ):
        return (
            0,
            SUPPRESSED_FULL_COVERAGE_BASIS,
            "现状面积覆盖率与需求代理覆盖率均已达到100%，没有新增覆盖的代理需求；"
            "停止沿用面积配额自动建议，建议新增数量调整为0（不是用户请求的覆盖-only分析）。",
        )
    if count_source == "AUTO_ESTIMATED":
        return (
            requested,
            "AREA_QUOTA_V1",
            "现状覆盖尚有未满足代理需求；自动面积配额值仅作为粗略初始预算，仍须经过候选生成和 MCLP 真实求解验证。",
        )
    return (
        requested,
        str(count_source or "REQUESTED"),
        "新增数量来自用户/LLM 请求或应用默认参数，不由面积覆盖率自动改写；实际推荐以 MCLP 选中结果为准。",
    )


__all__ = [
    "AUTO_FACILITY_RULE",
    "AUTO_FACILITY_RULE_VERSION",
    "AUTO_FACILITY_TARGET_RATIO",
    "FULL_COVERAGE_MIN_RATIO",
    "SUPPRESSED_FULL_COVERAGE_BASIS",
    "estimate_new_facility_count",
    "full_coverage_walking_rationale",
    "is_full_coverage",
    "reconcile_suggested_facility_count",
    "suppress_auto_facility_for_full_coverage",
]
