"""Agent 对话/解析的请求与响应 DTO（Application 持有的纯 Pydantic 契约，不依赖 FastAPI）。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.domain.location_context import SelectedLocationContext
from app.domain.parameter import ParameterValue
from app.domain.region import RegionRecord


class AgentUserLocation(BaseModel):
    """前端浏览器定位上送的当前位置（WGS84）；仅用于用户明确说“当前位置/我的位置”等意图。"""

    longitude: float = Field(..., ge=-180.0, le=180.0, description="经度 WGS84")
    latitude: float = Field(..., ge=-90.0, le=90.0, description="纬度 WGS84")
    accuracy: float = Field(default=0.0, ge=0.0, le=1_000_000.0, description="定位精度（米，可选）")


class AgentParameterEntry(BaseModel):
    """会话草稿里的参数条目（值 + 来源）；只用于上下文继承，最终由后端重新校验。"""

    model_config = ConfigDict(extra="ignore")
    value: Any = None
    source: str | None = None


class AgentParseContext(BaseModel):
    model_config = ConfigDict(extra="ignore")
    regionId: str | None = Field(default=None, max_length=100)
    parameters: dict[str, AgentParameterEntry] = Field(default_factory=dict)
    clarificationFields: list[str] = Field(default_factory=list)


class AgentParseRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")
    session_id: str | None = Field(default=None, alias="sessionId", max_length=128)
    user_prompt: str = Field(..., alias="userPrompt", min_length=1, max_length=4000)
    current_region_id: str | None = Field(default=None, alias="currentRegionId", max_length=100)
    context: AgentParseContext | None = None
    user_location: AgentUserLocation | None = Field(default=None, alias="userLocation")


class AgentChatRequest(BaseModel):
    """POST /api/v1/agent/chat 请求体。

    阶段 2：普通 message 只解析/定位/回显；用户确认（confirm=true 或“开始分析/确认”消息）且草稿校验通过后，
    才通过白名单 task.create_analysis Skill 调用 TaskService.create_task（异步任务）。
    """

    model_config = ConfigDict(populate_by_name=True, extra="ignore")
    session_id: str | None = Field(default=None, alias="sessionId", max_length=128, description="多轮会话 ID；缺省时由服务端生成并返回")
    message: str = Field("", max_length=4000, description="用户本轮自然语言输入；confirm=true 时可为空")
    current_region_id: str | None = Field(default=None, alias="currentRegionId", max_length=100, description="当前地图 regionStore 中的区域 ID")
    context: AgentParseContext | None = Field(default=None, description="前端会话草稿（可选）；不传时沿用服务端 sessionId 草稿")
    user_id: str | None = Field(default=None, alias="userId", max_length=128, description="可选匿名长期记忆键；缺省使用 sessionId")
    confirm: bool = Field(default=False, description="用户点击「开始分析」确认按钮时为 true：跳过重新解析，按会话草稿确认并创建任务")
    confirmation_token: str | None = Field(default=None, alias="confirmationToken", max_length=128, description="服务端签发、绑定待确认会话草稿的一次性确认凭据；LLM 工具无法伪造")
    data_mode: Literal["REAL", "MOCK"] | None = Field(default=None, alias="dataMode", description="确认时选择的数据模式；None 由后端 Settings.data_mode 兜底")
    user_location: AgentUserLocation | None = Field(default=None, alias="userLocation", description="浏览器当前位置（WGS84），用于“当前位置/我的位置”区域解析")
    location_context: SelectedLocationContext | None = Field(
        default=None,
        alias="locationContext",
        description="统一当前选定位置上下文（MAP_POI/ADDRESS/BROWSER_GPS，WGS84）",
    )
    require_browser_gps: bool = Field(
        default=False,
        alias="requireBrowserGps",
        description="本轮明确要求真实浏览器当前位置；不得回退到 MAP_POI/ADDRESS 上下文",
    )

    @model_validator(mode="after")
    def _require_message_or_confirm(self) -> AgentChatRequest:
        if not self.confirm and not self.message.strip():
            raise ValueError("message 不能为空（confirm=true 时可不传消息）")
        return self


class AgentUiEvent(BaseModel):
    """对话接口返回给前端的 UI 事件（不是任务 SSE 事件，不进入 17 个任务事件注册表）。"""

    type: str = Field(description="agent_text / region_resolved / clarification_required / confirmation_required / error_card；后续阶段会追加 task_created")
    data: dict[str, Any] = Field(default_factory=dict)


class AgentChatWorkflowInfo(BaseModel):
    graph: str = "agent_conversation"
    nodes: list[str] = Field(default_factory=list)
    parseSource: str | None = None
    warnings: list[str] = Field(default_factory=list)


class AgentChatProgressEvent(BaseModel):
    """`POST /agent/chat/stream` 的 SSE `agent_progress` data schema（轻量，不携带 GeoJSON）。"""

    sessionId: str | None = None
    turnId: str | None = None
    node: str = Field(description="start 或对话图节点名：parse_intent / ... / execute_tools")
    status: str = Field(description="started | completed")


class AgentChatStreamError(BaseModel):
    """`POST /agent/chat/stream` 的 SSE `agent_error` data schema。"""

    sessionId: str | None = None
    turnId: str | None = None
    code: str
    message: str


class AgentTurnAudit(BaseModel):
    """阶段 7：单轮对话审计（随响应返回，并写入会话内存 turnAuditLog；不同于任务的持久审计日志）。"""

    turnId: str
    at: str
    parseSource: str | None = None
    llm: dict[str, Any] = Field(default_factory=dict)
    budget: dict[str, Any] = Field(default_factory=dict)
    needsClarification: bool = False
    needsRegion: bool = False
    taskCreated: str | None = None


class AgentChatResponse(BaseModel):
    """POST /api/v1/agent/chat data 字段的 Pydantic 响应 schema。"""

    sessionId: str
    turnId: str
    reply: str
    supported: bool = True
    parseSource: str | None = None
    warning: str | None = None
    warnings: list[str] = Field(default_factory=list)
    regionIntent: dict[str, Any] = Field(default_factory=dict)
    regionResolved: RegionRecord | None = None
    regionError: dict[str, Any] | None = None
    needsRegion: bool = False
    parameters: dict[str, ParameterValue] = Field(default_factory=dict)
    parameterCatalog: list[dict[str, Any]] = Field(default_factory=list)
    clarifications: list[dict[str, Any]] = Field(default_factory=list)
    needsClarification: bool = False
    canConfirm: bool = False
    confirmationToken: str | None = Field(default=None, description="服务端签发的确认凭据；仅当 canConfirm=true 时下发，用户确认时回传")
    draft: dict[str, Any] | None = None
    uiEvents: list[AgentUiEvent] = Field(default_factory=list)
    pendingInteraction: dict[str, Any] | None = Field(
        default=None,
        description="服务端会话绑定的待补充交互摘要（如 MAP_LOCATION_DISAMBIGUATION）；前端只展示，不作为可信状态回传",
    )
    skillCalls: list[dict[str, Any]] = Field(default_factory=list)
    workflow: AgentChatWorkflowInfo = Field(default_factory=AgentChatWorkflowInfo)
    # 阶段 2：只有用户确认且 task.create_analysis Skill 成功后才出现
    taskCreated: dict[str, Any] | None = Field(default=None, description="创建成功的任务摘要 {taskId,status,createdAt,sessionId,requestedDataMode,progress}；未确认/失败时为 null")
    plannedSkills: list[str] = Field(default_factory=list, description="本轮 Planner 从白名单 Registry 选中的 Skill（未确认时为空）")
    capabilityPlan: dict[str, Any] = Field(default_factory=dict, description="Planner + Registry 前置条件检查记录（可审计）")
    budget: dict[str, Any] = Field(default_factory=dict, description="阶段 6 本轮预算摘要：elapsedMs/tokenUsage/toolCallsUsed/clarificationRounds 及对应上限")
    turnAudit: AgentTurnAudit | None = Field(default=None, description="阶段 7 当前对话回合审计：parseSource/LLM 元数据/预算/任务创建结果（确认轮 skipped=true）")
    updatedAt: str
