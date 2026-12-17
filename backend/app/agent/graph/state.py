"""LangGraph State：只保存可序列化数据（字符串/数字/布尔/列表/字典）。

GeoDataFrame、Shapely Geometry、文件句柄、HTTP Client 一律不进入 State；
重几何结果通过 workspace 引用（result_ref 字符串）并在节点内按 task_id 访问。
"""

from __future__ import annotations

from typing import Any, TypedDict


class AnalysisState(TypedDict, total=False):
    task_id: str
    session_id: str
    thread_id: str
    user_prompt: str
    application_type: str
    region_id: str

    requested_data_mode: str
    effective_data_mode: str | None

    parsed_intent: dict[str, Any]
    parse_source: str
    extracted_parameters: dict[str, Any]
    parameters: dict[str, Any]
    clarifications: list[dict[str, Any]]
    awaiting_clarification: bool

    algorithm_plan: dict[str, Any]
    region_resolved: dict[str, Any]
    dataset_refs: list[str]

    quality_report: dict[str, Any]
    environment_summary: dict[str, Any]
    coverage_metrics: dict[str, Any]
    candidates_summary: dict[str, Any]
    optimization_summary: dict[str, Any]

    evidence: dict[str, Any]
    explanation: dict[str, Any]
    report: dict[str, Any]
    summary: str
    post_validation: dict[str, Any]
    limitations: list[str]
    warnings: list[str]
    error: dict[str, Any] | None
