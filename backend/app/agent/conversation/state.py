"""对话 Agent LangGraph State。

全部字段均为可 JSON 序列化的标量/列表/字典（TypedDict）。严禁在此保存
GeoDataFrame、Shapely Geometry、文件句柄、HTTP Client、Pydantic 模型实例或数据库连接；
运行时依赖通过 builder/Container 注入的 Application 服务与 Ports 访问，State 不承载服务对象。
"""

from __future__ import annotations

from typing import Any, TypedDict


class AgentConversationState(TypedDict, total=False):
    # ---- 会话 / 本轮输入（str / None）
    session_id: str
    turn_id: str
    user_message: str
    current_region_id: str | None
    context_region_id: str | None
    base_region_id: str | None
    # 浏览器上送的当前位置（WGS84）；仅 USER_LOCATION 意图使用，不持久化到草稿
    user_location: dict[str, float] | None
    # 统一当前选定位置上下文（MAP_POI / ADDRESS / BROWSER_GPS，WGS84）与真实 GPS 强制标志
    location_context: dict[str, Any] | None
    require_browser_gps: bool
    # 阶段 24：LLM 直接调用 Region Skill 后，把已解析 regionId 强制交给后续工作流复用
    region_override_id: str | None
    updated_at: str

    # ---- 失败模式/预算（阶段 6）：全部可 JSON 序列化
    turn_started_monotonic: float
    deadline_monotonic: float | None
    token_usage: dict[str, Any] | None
    tool_calls_used: int

    # ---- 确认 / 任务创建（阶段 2）
    confirmation_requested: bool
    confirmation_grant: dict[str, Any] | None
    auto_start_requested: bool
    task_prompt: str
    requested_data_mode: str | None
    next_action: str
    capability_plan: dict[str, Any]
    planned_skills: list[str]
    task_created: dict[str, Any] | None

    # ---- 输入上下文（dict[str, dict] / list[str]）
    context_parameters: dict[str, dict[str, Any]]
    context_clarification_fields: list[str]
    # 当前轮是“既有草稿的上下文修改”时，由服务端确定性识别得到；随 LangGraph State 传递
    draft_update_intent: dict[str, Any] | None
    context_region_intent: dict[str, Any]

    # ---- parse_intent 输出
    application_type: str
    supported: bool
    parse_source: str
    parse_warning: str | None
    llm_audit: dict[str, Any] | None
    parsed_intent: dict[str, Any]
    region_intent: dict[str, Any]

    # ---- extract_parameters / resolve_parameters / validate_parameters
    extracted_parameters: dict[str, Any]
    parameter_values: dict[str, dict[str, Any]]
    parameter_catalog: list[dict[str, Any]]
    explicit_errors: dict[str, str]
    validation_errors: dict[str, str]
    clarifications: list[dict[str, Any]]
    awaiting_clarification: bool
    validation_passed: bool

    # ---- resolve_region_intent（Skill 执行结果）
    region_resolved: dict[str, Any] | None
    region_error: dict[str, Any] | None
    region_reused: bool
    region_skill: str | None
    location_selection: dict[str, Any] | None
    skill_calls: list[dict[str, Any]]

    # ---- 最终输出草稿 / uiEvents / Skill 审计
    warnings: list[str]
    needs_region: bool
    can_confirm: bool
    reply: str
    ui_events: list[dict[str, Any]]
    draft: dict[str, Any] | None


CONVERSATION_STATE_FIELDS: dict[str, str] = {
    name: str(annotation).replace("typing.", "") for name, annotation in AgentConversationState.__annotations__.items()
}


__all__ = ["AgentConversationState", "CONVERSATION_STATE_FIELDS"]
