"""阶段 17：未指定新增数量时，按确定性规则自动评估 k（不询问用户、不交给 LLM 猜测）。

规则：AUTO_AREA_QUOTA_V1
- 目标新增覆盖配额 = 区域面积 × 45%（经验性「服务面积配额」，不是真实人口/需求最优）
- 每个新增药店提供一份服务半径圆面积 = π × r²
- k = clamp(ceil(0.45 × 区域面积 / (π × r²)), 1, 12)

这是规划用的**默认配额**：后续 TaskExecutor 仍会用真实数据做欧氏覆盖、需求代理、候选评分与
MCLP（在 k 下选最优组合）；k 本身不来自 LLM，也不保证「最优」；用户可显式指定 0–12 家覆盖本默认。
结果参数来源标记为 AUTO_ESTIMATED，并在 validationMessage / 结果参数中保留依据。
"""

from __future__ import annotations

import math

AUTO_FACILITY_RULE = "AREA_QUOTA_V1"
AUTO_FACILITY_RULE_VERSION = "1.0.0"
AUTO_FACILITY_TARGET_RATIO = 0.45
AUTO_FACILITY_MIN = 1
AUTO_FACILITY_MAX = 12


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
        f"向上取整并限制在 {AUTO_FACILITY_MIN}–{AUTO_FACILITY_MAX} 家 → 自动推荐新增 {k} 家。"
        "该数量为确定性面积配额默认值（非用户指定、非 LLM 猜测、非人口最优）；后续 MCLP 在此 k 下选最优组合，"
        "可在参数设置中手动改为 0–12 家。"
    )
    return int(k), rationale


__all__ = [
    "AUTO_FACILITY_RULE",
    "AUTO_FACILITY_RULE_VERSION",
    "AUTO_FACILITY_TARGET_RATIO",
    "estimate_new_facility_count",
]
