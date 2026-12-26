"""Agent 回复参数/区域句子的共享格式化（确定性文案；不包含业务决策）。"""

from __future__ import annotations

from typing import Any

SOURCE_LABELS = {
    "USER_EXPLICIT": "用户显式输入",
    "LLM_PARSED": "LLM 解析·待确认",
    "AUTO_ESTIMATED": "自动评估·面积配额法",
    "APPLICATION_DEFAULT": "行业默认值",
}


def fmt_value(value: Any) -> str:
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


def area_km2(region: dict[str, Any]) -> str:
    return f"{float(region.get('areaSquareMeters') or 0.0) / 1_000_000.0:.2f}"


def format_region_reply(
    region: dict[str, Any],
    *,
    reused: bool,
    user_location_phrase: bool = True,
    facility_label: str = "药店",
) -> str:
    region_type = str(region.get("regionType") or "")
    prefix = "已沿用当前区域" if reused else "已解析区域"
    if region_type == "USER_DRAWING":
        source = region.get("sourceCoordinateSystem") or "WGS84"
        return (
            f"已锁定你绘制的区域：{region.get('geometryType')}，面积约 {area_km2(region)} km²，"
            f"顶点 {region.get('vertexCount')} 个（源坐标 {source} → 内部 WGS84）。已在地图上定位该区域。"
        )
    if region_type == "ADMINISTRATIVE":
        name = region.get("name") or "行政区"
        city = region.get("city") or ""
        display = f"{city}{name}" if city and not name.startswith(city) else name
        if name.endswith(("省", "自治区", "特别行政区")):
            level_label = "省/自治区"
        elif name.endswith("市"):
            level_label = "地级市"
        else:
            level_label = "区/县"
        return (
            f"{prefix}：{display}（行政区·{level_label}；高德 GCJ-02 → 内部 WGS84；"
            f"{region.get('geometryType')}，面积约 {area_km2(region)} km²）。已在地图上定位该区域。"
        )
    if region_type == "ADDRESS_BUFFER":
        radius = fmt_value(region.get("radiusMeters")) if region.get("radiusMeters") is not None else "?"
        if user_location_phrase and region.get("sourceProvider") == "USER_LOCATION":
            location_source = region.get("locationSource") or "BROWSER_GPS"
            location_name = region.get("locationName") or ("我的真实位置" if location_source == "BROWSER_GPS" else "选定地点")
            if location_source == "BROWSER_GPS":
                return (
                    f"已根据你的真实当前位置解析分析区域：{location_name}附近 {radius} 米"
                    f"（分析范围半径，决定地图分析边界；中心位置来源：浏览器定位；WGS84 → 内部 WGS84；"
                    f"服务端米制缓冲区 {region.get('geometryType')}，面积约 {area_km2(region)} km²）。已在地图上定位该区域。"
                )
            source_label = "用户明确选定的地图地点" if location_source == "MAP_POI" else "用户提供的地址"
            return (
                f"已根据当前选定位置解析分析区域：{location_name}附近 {radius} 米"
                f"（分析范围半径，决定地图分析边界；中心地点：{location_name}；中心位置来源：{source_label}；WGS84 → 内部 WGS84；"
                f"服务端米制缓冲区 {region.get('geometryType')}，面积约 {area_km2(region)} km²）。已在地图上定位该区域。"
            )
        display = region.get("name") or region.get("formattedAddress") or "地址"
        provider_address = str(region.get("formattedAddress") or "")
        address_clause = f"高德解析地址：{provider_address}；" if provider_address and provider_address != display else ""
        return (
            f"{prefix}：{display}（分析范围半径 {radius} 米，决定地图分析边界；{address_clause}"
            f"服务端米制缓冲区 {region.get('geometryType')}，面积约 {area_km2(region)} km²；高德 GCJ-02 → 内部 WGS84）。"
            "已在地图上定位该区域。"
        )
    return f"{prefix}：{region.get('name') or region.get('regionId')}（{region.get('geometryType')}，约 {area_km2(region)} km²）。已在地图上定位该区域。"


def format_params_sentence(parameters: dict[str, dict[str, Any]], *, facility_label: str = "药店") -> str:
    parts: list[str] = []
    for name, item in parameters.items():
        source = str(item.get("source") or "")
        source_label = SOURCE_LABELS.get(source, source)
        if item.get("validationStatus") != "VALID" or item.get("effectiveValue") is None:
            continue
        if name == "serviceThresholdMeters":
            parts.append(f"{facility_label}服务半径 {fmt_value(item.get('effectiveValue'))} 米（{source_label}）")
        elif name == "newFacilityCount":
            if source == "AUTO_ESTIMATED":
                # Internal deterministic budget input for GIS/MCLP; not a user-facing
                # recommendation and intentionally not shown in pre-analysis chat/card.
                continue
            if int(item["effectiveValue"]) == 0:
                parts.append(f"仅分析现状，不推荐新增{facility_label}（{source_label}）")
            else:
                parts.append(f"优化预算上限 {int(item['effectiveValue'])} 家（{source_label}；最终以 GIS/MCLP 结果为准）")
        else:
            parts.append(f"{name} = {fmt_value(item.get('effectiveValue'))}（{source_label}）")
    return "参数：" + "；".join(parts) + "。" if parts else ""


def format_clarification_sentence(clarifications: list[dict[str, Any]], *, facility_label: str = "药店") -> str:
    asks: list[str] = []
    for field in clarifications:
        name = field.get("parameterName")
        if name == "newFacilityCount":
            asks.append(f"请补充优化预算（新增{facility_label}数量 k，0–12 家；0 表示只分析现状、不推荐新增），可直接回复“只分析现状”或“推荐 2 家”")
        elif name == "serviceThresholdMeters":
            unit = field.get("unit") or "米"
            asks.append(
                f"请补充{facility_label}服务半径（{field.get('minimum') or 100}–{field.get('maximum') or 5000} {unit}），例如“服务半径 800 米”"
            )
        else:
            asks.append(str(field.get("question") or f"请补充 {name}"))
    return "还需要补充：" + "；".join(asks) + "。"


__all__ = ["SOURCE_LABELS", "fmt_value", "area_km2", "format_region_reply", "format_params_sentence", "format_clarification_sentence"]
