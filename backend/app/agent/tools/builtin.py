"""内置工具清单（声明式 ToolSpec）：逻辑实现仍在 ``AgentToolLoop``，这里只做自描述挂载。

新增工具优先写成 ``app/agent/tools/plugins/*.py`` 插件；只有核心契约工具才放进本文件。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.agent.tool_schemas import (
    CompareTasksArgs,
    DiagnoseGapArgs,
    ListTasksArgs,
    NoArgs,
    RememberPreferenceArgs,
    ResolveAddressArgs,
    ResolveAdministrativeArgs,
    RunAnalysisArgs,
    RunCodeSandboxArgs,
    TaskIdArgs,
)
from app.agent.tools.registry import ToolRegistry, ToolRuntime, ToolSpec, default_plugin_dir


# --------------------------------------------------------------------- handlers
def _analysis_run_workflow(runtime: ToolRuntime, reason: str = "", region_id: str | None = None) -> Any:
    return runtime.loop._tool_analysis_run_workflow(runtime, reason=reason, region_id=region_id)


def _resolve_administrative(runtime: ToolRuntime, name: str, city: str | None = None, level: str = "DISTRICT") -> Any:
    return runtime.loop._tool_resolve_administrative(runtime, name=name, city=city, level=level)


def _resolve_address(runtime: ToolRuntime, address: str, radius_m: float, city: str | None = None) -> Any:
    return runtime.loop._tool_resolve_address(runtime, address=address, radius_m=radius_m, city=city)


def _list_recent_tasks(runtime: ToolRuntime, limit: int = 5) -> Any:
    return runtime.loop._tool_list_recent_tasks(runtime, limit=limit)


def _get_task_status(runtime: ToolRuntime, task_id: str) -> Any:
    return runtime.loop._tool_get_task_status(runtime, task_id=task_id)


def _result_summary(runtime: ToolRuntime, task_id: str) -> Any:
    return runtime.loop._tool_get_task_result_summary(runtime, task_id=task_id)


def _compare_tasks(runtime: ToolRuntime, task_ids: list[str]) -> Any:
    return runtime.loop._tool_compare_tasks(runtime, task_ids=task_ids)


def _compare_what_if(runtime: ToolRuntime, task_id: str) -> Any:
    return runtime.loop._tool_compare_what_if(runtime, task_id=task_id)


def _diagnose_gap(runtime: ToolRuntime, region_id: str | None = None, task_id: str | None = None, search_radius_m: float = 3000.0) -> Any:
    return runtime.loop._tool_diagnose_analysis_gap(
        runtime, region_id=region_id, task_id=task_id, search_radius_m=search_radius_m
    )


def _cancel_task(runtime: ToolRuntime, task_id: str) -> Any:
    return runtime.loop._tool_cancel_task(runtime, task_id=task_id)


def _retry_task(runtime: ToolRuntime, task_id: str) -> Any:
    return runtime.loop._tool_retry_task(runtime, task_id=task_id)


def _export_report(runtime: ToolRuntime, task_id: str) -> Any:
    return runtime.loop._tool_export_report(runtime, task_id=task_id)


def _task_audit_summary(runtime: ToolRuntime, task_id: str) -> Any:
    return runtime.loop._tool_task_audit_summary(runtime, task_id=task_id)


def _remember_preference(runtime: ToolRuntime, key: str, value: str, note: str = "") -> Any:
    return runtime.loop._tool_remember_preference(runtime, key=key, value=value, note=note)


def _recall_preferences(runtime: ToolRuntime) -> Any:
    return runtime.loop._tool_recall_preferences(runtime)


def _run_code_sandbox(runtime: ToolRuntime, code: str, data: dict[str, Any] | None = None, timeout_seconds: float = 5.0) -> Any:
    return runtime.loop._tool_run_code_sandbox(runtime, code=code, data=data, timeout_seconds=timeout_seconds)


# --------------------------------------------------------------------- specs
def build_builtin_specs() -> list[ToolSpec]:
    return [
        ToolSpec(
            name="analysis_run_workflow",
            description="准备/更新待确认的药店分析草稿（区域解析、参数治理、AUTO_ESTIMATED 自动评估）；不会直接创建任务，用户需在确认卡明确确认。用户要求分析/修改分析时调用一次。",
            args_schema=RunAnalysisArgs,
            handler=_analysis_run_workflow,
            permission="read",
            category="analysis",
        ),
        ToolSpec(
            name="region_resolve_administrative",
            description="直接调用白名单 Skill region.resolve_administrative 解析行政区边界；返回 regionId/面积/中心。",
            args_schema=ResolveAdministrativeArgs,
            handler=_resolve_administrative,
            permission="read",
            category="region",
        ),
        ToolSpec(
            name="region_resolve_address_buffer",
            description="直接调用白名单 Skill region.resolve_address_buffer 解析地址/地标+半径的缓冲区；返回 regionId/面积/半径。",
            args_schema=ResolveAddressArgs,
            handler=_resolve_address,
            permission="read",
            category="region",
        ),
        ToolSpec(
            name="list_recent_tasks",
            description="列出最近任务（taskId/状态/原始需求/时间）；不知道 taskId 时先调用。",
            args_schema=ListTasksArgs,
            handler=_list_recent_tasks,
            permission="read",
            category="query",
        ),
        ToolSpec(
            name="get_task_status",
            description="查询某个 taskId 的任务状态、当前阶段、错误、结果是否就绪。",
            args_schema=TaskIdArgs,
            handler=_get_task_status,
            permission="read",
            category="query",
        ),
        ToolSpec(
            name="get_task_result_summary",
            description="查询已完成任务的结果摘要：区域、参数、覆盖指标、优化状态、数据集、限制。",
            args_schema=TaskIdArgs,
            handler=_result_summary,
            permission="read",
            category="query",
        ),
        ToolSpec(
            name="compare_analysis_tasks",
            description="读取 2–5 个任务的结果进行确定性对比。",
            args_schema=CompareTasksArgs,
            handler=_compare_tasks,
            permission="read",
            category="query",
        ),
        ToolSpec(
            name="compare_what_if_scenarios",
            description="读取某任务已持久化的 What-if 场景（不同新增数量）比较覆盖提升。",
            args_schema=TaskIdArgs,
            handler=_compare_what_if,
            permission="read",
            category="query",
        ),
        ToolSpec(
            name="diagnose_analysis_gap",
            description="只读诊断：任务失败（尤其 DATA_INSUFFICIENT）或无药店时，按区域中心周边直线检索最近药店并给出建议扩大半径；需 region_id 或 task_id。",
            args_schema=DiagnoseGapArgs,
            handler=_diagnose_gap,
            permission="read",
            category="diagnostic",
        ),
        ToolSpec(
            name="cancel_task",
            description="取消运行中/排队中的任务；破坏性操作，仅当用户本轮明确说取消/停止/终止等才允许，否则返回 CONFIRMATION_REQUIRED。",
            args_schema=TaskIdArgs,
            handler=_cancel_task,
            permission="write",
            category="control",
        ),
        ToolSpec(
            name="retry_task",
            description="重试 FAILED/CANCELLED 任务；仅当用户本轮明确要求重试/重新执行时才允许，否则返回 CONFIRMATION_REQUIRED。",
            args_schema=TaskIdArgs,
            handler=_retry_task,
            permission="write",
            category="control",
        ),
        ToolSpec(
            name="export_analysis_report",
            description="把已完成任务结果导出为 Markdown 文件（Word/PDF 可通过返回的 downloadUrl 下载），返回文件路径/字节数/内容预览。",
            args_schema=TaskIdArgs,
            handler=_export_report,
            permission="write",
            category="export",
        ),
        ToolSpec(
            name="get_task_audit_summary",
            description="读取任务审计摘要：skill 调用、阶段、LLM 回退计数、最近条目；不返回巨型原始输出。",
            args_schema=TaskIdArgs,
            handler=_task_audit_summary,
            permission="read",
            category="query",
        ),
        ToolSpec(
            name="remember_user_preference",
            description="仅在用户明确说记住/以后/默认/偏好/长期等时，保存长期用户偏好（key/value/note）。",
            args_schema=RememberPreferenceArgs,
            handler=_remember_preference,
            permission="write",
            category="memory",
        ),
        ToolSpec(
            name="recall_user_preferences",
            description="读取该用户长期偏好（同一 userId 跨会话、跨重启保留）。",
            args_schema=NoArgs,
            handler=_recall_preferences,
            permission="read",
            category="memory",
        ),
        ToolSpec(
            name="run_code_sandbox",
            description=(
                "隔离代码沙箱：执行一小段纯计算 Python（可用 math/statistics/json/collections 等白名单标准库，无网络/文件/进程/系统访问），"
                "输入 data 可在代码中通过变量 DATA 读取，print 输出或赋值 result；用于固定工具算不了的临时统计/清洗/试算。"
                "危险操作：仅当用户本轮明确要求用代码/脚本/Python/沙箱计算时才允许，否则返回 CONFIRMATION_REQUIRED。"
            ),
            args_schema=RunCodeSandboxArgs,
            handler=_run_code_sandbox,
            permission="dangerous",
            category="sandbox",
            gate_action="sandbox_execute",
        ),
    ]


def build_default_tool_registry(settings: Any) -> ToolRegistry:
    """构建注册表：注册内置工具并按配置载入插件目录。"""
    registry = ToolRegistry()
    for spec in build_builtin_specs():
        registry.register(spec)
    configured = getattr(settings, "agent_tool_plugins_dir", "") or ""
    if configured.strip().lower() in {"none", "off", "-"}:
        return registry
    directory = Path(configured).expanduser() if configured.strip() else default_plugin_dir()
    if not directory.is_absolute():
        directory = (Path(__file__).resolve().parents[3] / directory).resolve()
    registry.load_plugins(directory)
    return registry


__all__ = ["build_builtin_specs", "build_default_tool_registry"]
