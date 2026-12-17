"""阶段 10：Planner 的工具计划（只从 SkillRegistry 白名单生成，不绕过 Registry）。

Planner 在用户确认且校验通过后，为确定性任务执行流水线生成显式的工具计划：
- task.create_analysis：由对话图 execute_tools 通过 Registry 执行（创建异步任务）；
- 后续分析/解释能力：由 TaskExecutor 既有 17 节点确定性流水线**等价执行**，本阶段
  仍不是逐节点调用这些 Skill；计划中的每个工具都在 Registry 中已注册、enabled、preconditions 满足。
- newFacilityCount=0（仅分析现状）时 candidate.generate_and_score / optimization.solve_mclp 标记 skipped。

不在本模块计算任何指标或写任务/区域状态。
"""

from __future__ import annotations

from typing import Any

from app.agent.skills.registry import SkillRegistry


def _check_for(skills: SkillRegistry, name: str, preconditions: dict[str, bool] | None = None) -> dict[str, Any]:
    return skills.check(name, preconditions or {})


def build_analysis_tool_plan(state: dict[str, Any], skills: SkillRegistry) -> dict[str, Any]:
    """构建 Registry 驱动的工具计划；返回可 JSON 序列化的 dict（不含具体指标）。"""
    params = state.get("parameter_values") or {}
    count_item = params.get("newFacilityCount") if isinstance(params, dict) else None
    raw_count = count_item.get("effectiveValue") if isinstance(count_item, dict) else None
    try:
        facility_count = int(raw_count) if raw_count is not None else 0
    except (TypeError, ValueError):
        facility_count = 0
    coverage_only = facility_count == 0
    task_check = _check_for(skills, "task.create_analysis", {"region_resolved": bool(state.get("region_resolved")), "analysis_plan_ready": bool(state.get("validation_passed"))})
    steps: list[dict[str, Any]] = []

    def add(name: str, phase: str, execution: str, check: dict[str, Any] | None = None, *, skipped: bool = False, skip_reason: str | None = None) -> None:
        check = check if check is not None else _check_for(skills, name, {})
        item: dict[str, Any] = {
            "step": len(steps) + 1,
            "skill": name,
            "phase": phase,
            "execution": execution,
            "status": "skipped" if skipped else "planned",
            "registered": bool(check.get("registered")),
            "enabled": bool(check.get("enabled")),
            "satisfied": bool(check.get("satisfied")),
            "invokedViaRegistry": execution in ("conversation_planner", "task_executor_registry"),
            "registryCheck": check,
        }
        if skip_reason:
            item["skipReason"] = skip_reason
        steps.append(item)

    # 唯一由对话图白名单实际执行的工具：task.create_analysis（确认+校验通过后才计划）
    add("task.create_analysis", "task_creation", "conversation_planner", task_check)
    # 后续分析流水线：Registry 全部登记；由 TaskExecutor 既有确定性节点等价执行（尚未逐节点调用 Skill）
    add("map.locate_region", "map", "task_executor_registry")
    add("data.fetch_pharmacy_poi", "data", "task_executor_equivalent")
    add("data.fetch_roads", "data", "task_executor_equivalent")
    add("data.fetch_waterways", "data", "task_executor_equivalent")
    add("spatial.normalize", "spatial", "task_executor_registry")
    # 阶段 11：这两个任务节点已改为经 Registry 调白名单 Skill（toolbox 仍调用既有算法/生成器）
    add("environment.detect", "environment", "task_executor_registry")
    add("coverage.euclidean", "analysis", "task_executor_registry")
    skip_reason = "newFacilityCount=0：仅分析现状，不生成候选/不做 MCLP（TaskExecutor 同样跳过）" if coverage_only else None
    add("candidate.generate_and_score", "candidates", "task_executor_equivalent", skipped=coverage_only, skip_reason=skip_reason)
    add("optimization.solve_mclp", "optimization", "task_executor_registry", skipped=coverage_only, skip_reason=skip_reason)
    add("explanation.compose", "explanation", "task_executor_registry")

    required = [item for item in steps if item["status"] == "planned" and item["phase"] != "task_creation"]
    skipped = [item for item in steps if item["status"] == "skipped"]
    all_ok = bool(task_check.get("satisfied")) and all(item["satisfied"] for item in required)
    return {
        "toolPlan": steps,
        "toolPlanVersion": "1.0.0",
        "toolCount": len(steps),
        "delegatedSkills": [item["skill"] for item in required],
        "skippedSkills": [item["skill"] for item in skipped],
        "allRegisteredPreconditionsSatisfied": all_ok,
        "executionMode": "CONVERSATION_PLUS_TASK_EXECUTOR",
        "note": (
            "工具计划由 Registry 生成：task.create_analysis 由对话图白名单实际执行；"
            "map.locate_region、spatial.normalize、environment.detect、coverage.euclidean、optimization.solve_mclp 与 explanation.compose 由 TaskExecutor 节点"
            "经 SkillRegistry 实际调用；其余能力由既有 TaskExecutor 17 节点确定性流水线等价执行，尚未逐节点通过 SkillRegistry 调用。"
            "候选/优化在 newFacilityCount=0 时跳过。"
        ),
    }


__all__ = ["build_analysis_tool_plan"]
