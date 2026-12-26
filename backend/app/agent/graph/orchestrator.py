"""任务内部 GIS 节点动态编排器（L4 任务侧）。

此前 L4 规划只发生在会话/工具调用层；本模块把"依据运行参数与真实数据动态决定任务内部节点"
落到任务执行图：

1. **计划生成**（orchestrate_plan 节点）：按 ``newFacilityCount``、数据模式等生成 ``task_plan``，
   为每个 GIS 节点声明执行模式（RUN / BASELINE_ONLY / SKIP）与理由，并声明数据源顺序与图层规划；
2. **条件路由**：``next_node_after(node_name, state)`` 既用于 LangGraph 条件边，也用于 checkpoint
   恢复时的续跑顺序，保证"仅分析现状（k=0）"动态跳过 ``run_optimization``、直接进入 ``build_evidence``；
3. **运行期修订**：真实数据获取阶段发生数据源切换（高德 POI 无结果 → OSM Overpass 备用真实源）
   时，写入 ``revisions`` 并发布 ``task_plan_revised`` 事件/审计；
4. **图层生成顺序**：结果持久化前按实际数据可用性排序/裁剪图层，并把最终 ``layerOrder`` 写回计划。

本模块不调用任何 GIS 算法，只做确定性编排与披露。
"""

from __future__ import annotations

from typing import Any

from app.domain.events import utc_now_iso

TASK_PLAN_VERSION = "task_plan_v1.0.0"

# 计划能力之后的实际执行节点顺序（与 builder.NODE_NAMES 中重节点部分一致）
PIPELINE_ORDER: tuple[str, ...] = (
    "acquire_region_data",
    "normalize_spatial_data",
    "detect_environment",
    "select_algorithm",
    "run_coverage_analysis",
    "generate_candidates",
    "run_optimization",
    "build_evidence",
    "generate_explanation",
    "post_validate",
    "persist_result",
)

STEP_TITLES: dict[str, str] = {
    "acquire_region_data": "定位分析区域并发布数据获取事件",
    "normalize_spatial_data": "真实数据采集（含数据源动态切换）与空间标准化/裁剪",
    "detect_environment": "环境诊断（道路/水系/桥隧/路网连通性）",
    "select_algorithm": "按前置条件选择覆盖/评分/优化算法",
    "run_coverage_analysis": "现状药店服务半径欧氏覆盖分析",
    "generate_candidates": "候选点生成与单点评分（k=0 仅需求基线与步行可达性）",
    "run_optimization": "MCLP / 步行路网多目标组合优化与 What-if",
    "build_evidence": "构建结构化证据包",
    "generate_explanation": "生成解释与报告模板",
    "post_validate": "数字回查与后校验",
    "persist_result": "持久化结果并按数据可用性生成图层",
}

# 图层稳定顺序：底图区域 → 设施 → 环境底图 → 分析结果 → 候选/服务范围
LAYER_ORDER_PREFERENCE: tuple[str, ...] = (
    "region",
    "facilities",
    "roads",
    "waterways",
    "bridges",
    "coverage",
    "uncovered_areas",
    "walking_slopes",
    "candidates",
    "candidate_service_areas",
)


def _effective_int(parameters: Any, name: str) -> int | None:
    if not isinstance(parameters, dict):
        return None
    entry = parameters.get(name)
    if not isinstance(entry, dict):
        return None
    value = entry.get("effectiveValue", entry.get("value"))
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def build_task_plan(state: dict[str, Any], *, facility_label: str = "药店") -> dict[str, Any]:
    """根据已校验参数与数据模式生成任务执行计划（确定性、可审计）。"""
    parameters = state.get("parameters") or {}
    k = _effective_int(parameters, "newFacilityCount")
    requested_mode = str(state.get("requested_data_mode") or "REAL").upper()
    coverage_only = k == 0
    label = (facility_label or "药店").strip() or "药店"

    def step_title(node: str) -> str:
        title = STEP_TITLES.get(node, node)
        if label != "药店":
            title = title.replace("药店", label)
        return title

    steps: list[dict[str, Any]] = []
    for index, node in enumerate(PIPELINE_ORDER, start=1):
        mode = "RUN"
        reason = step_title(node)
        if node == "generate_candidates" and coverage_only:
            mode = "BASELINE_ONLY"
            reason = "newFacilityCount=0：仅计算需求代理基线与步行可达性，不生成候选点、不做单点评分"
        elif node == "run_optimization" and coverage_only:
            mode = "SKIP"
            reason = "newFacilityCount=0：仅分析现状，跳过 MCLP / 步行路网多目标组合优化与 What-if"
        steps.append(
            {
                "step": index,
                "node": node,
                "title": step_title(node),
                "mode": mode,
                "status": "SKIPPED" if mode == "SKIP" else "PLANNED",
                "reason": reason,
            }
        )
    is_mock = requested_mode == "MOCK"
    data_sources = {
        "requestedDataMode": requested_mode,
        "primaryPOI": "AMAP_POI",
        "secondaryPOI": "OSM_OVERPASS_PHARMACY",
        "environment": "MOCK_GENERATOR" if is_mock else "OSM_OVERPASS_ROAD_WATER",
        "sourceOrder": (
            ["MOCK_GENERATOR"] if is_mock else ["AMAP_POI", "OSM_OVERPASS_PHARMACY"]
        ),
        "switchPolicy": (
            "显式 MOCK 模式：不访问真实数据源"
            if is_mock
            else "高德 POI 在分析区域内无结果时动态切换到 OSM Overpass 备用真实源并披露；数据源故障不伪装为区域无数据、不降级为 MOCK"
        ),
    }
    if is_mock:
        for step in steps:
            if step["node"] == "normalize_spatial_data":
                step["reason"] = "显式 MOCK 模式：使用确定性模拟数据生成器，不访问真实数据源"
    return {
        "version": TASK_PLAN_VERSION,
        "createdAt": utc_now_iso(),
        "coverageOnly": coverage_only,
        "optimizationMode": "SKIP" if coverage_only else "RUN",
        "steps": steps,
        "dataSources": data_sources,
        "layerPlan": {
            "preferredOrder": list(LAYER_ORDER_PREFERENCE),
            "policy": "按实际可用数据动态排序：缺失数据层自动省略；候选/服务范围图层仅在产生候选/可行解时生成",
            "layerOrder": [],
            "omitted": [],
        },
        "revision": 0,
        "revisions": [],
        "orchestration": {
            "mode": "DETERMINISTIC",
            "decisions": [],
            "note": "节点级自主编排：每个节点完成后由编排器在 DAG 合法后继中决定下一步（LLM 可用时），决定写入 decisions；偏离确定性路径写入 revisions；LLM 不可用/非法时确定性回退。",
        },
        "note": "任务内部 GIS 节点由本计划与节点级编排器动态编排（k=0 跳过组合优化）；数据源切换与图层顺序在运行期写入 revisions。",
    }


def _step_mode(state: dict[str, Any], node: str) -> str:
    plan = state.get("task_plan") if isinstance(state, dict) else None
    if isinstance(plan, dict):
        for step in plan.get("steps") or []:
            if isinstance(step, dict) and step.get("node") == node:
                return str(step.get("mode") or "RUN")
    return "RUN"


def next_node_after(node_name: str, state: dict[str, Any] | None = None) -> str | None:
    """动态路由：返回 node_name 之后应执行的下一个节点（None 表示流程结束）。

    - 只基于计划里的节点模式；缺失计划时退化为固定顺序，保证旧 checkpoint/单测仍可用；
    - 遇到模式为 SKIP 的节点自动跳过（当前用于 k=0 跳过 run_optimization）。
    """
    state = state or {}
    if node_name == "orchestrate_plan":
        return "acquire_region_data"
    if node_name not in PIPELINE_ORDER:
        return None
    index = PIPELINE_ORDER.index(node_name)
    for candidate in PIPELINE_ORDER[index + 1 :]:
        if _step_mode(state, candidate) == "SKIP":
            continue
        return candidate
    return None


def record_revision(
    plan: dict[str, Any],
    *,
    node: str,
    kind: str,
    reason: str,
    **details: Any,
) -> dict[str, Any]:
    """把运行期调整（数据源切换/图层顺序/跳过）写入计划的 revisions 并返回该修订记录。"""
    revision_number = int(plan.get("revision") or 0) + 1
    entry: dict[str, Any] = {
        "revision": revision_number,
        "at": utc_now_iso(),
        "node": node,
        "kind": kind,
        "reason": reason,
    }
    entry.update({key: value for key, value in details.items() if value is not None})
    plan["revision"] = revision_number
    revisions = plan.get("revisions")
    if not isinstance(revisions, list):
        revisions = []
        plan["revisions"] = revisions
    revisions.append(entry)
    return entry


def arrange_layers(plan: dict[str, Any], layers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按实际生成的图层动态排序并记录 layerOrder / omitted（不伪造缺失图层）。"""
    rank = {layer_id: index for index, layer_id in enumerate(LAYER_ORDER_PREFERENCE)}
    ordered = sorted(
        list(layers),
        key=lambda layer: (rank.get(str(layer.get("layerId")), len(rank)), str(layer.get("layerId"))),
    )
    present = [str(layer.get("layerId")) for layer in ordered]
    layer_plan = plan.get("layerPlan") if isinstance(plan.get("layerPlan"), dict) else {}
    layer_plan["layerOrder"] = present
    layer_plan["omitted"] = [layer_id for layer_id in LAYER_ORDER_PREFERENCE if layer_id not in present]
    layer_plan["arrangedAt"] = utc_now_iso()
    layer_plan["policy"] = (
        "按实际可用数据动态排序：区域 → 现状设施 → 环境底图 → 覆盖/未覆盖 → 坡度 → 候选 → 服务范围；"
        "缺失数据层自动省略并在 omitted 中披露"
    )
    plan["layerPlan"] = layer_plan
    return ordered


__all__ = [
    "LAYER_ORDER_PREFERENCE",
    "PIPELINE_ORDER",
    "TASK_PLAN_VERSION",
    "arrange_layers",
    "build_task_plan",
    "next_node_after",
    "record_revision",
]
