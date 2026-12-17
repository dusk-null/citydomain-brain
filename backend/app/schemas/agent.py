"""/agent/parse 请求 DTO：先解析意图与区域、返回待确认草稿，不直接创建任务。"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.domain.parameter import ParameterValue
from app.domain.region import RegionRecord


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


class AgentChatRequest(BaseModel):
    """POST /api/v1/agent/chat 请求体（阶段 1：解析/定位/回显参数，不创建任务）。"""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")
    session_id: str | None = Field(default=None, alias="sessionId", max_length=128, description="多轮会话 ID；缺省时由服务端生成并返回")
    message: str = Field(..., min_length=1, max_length=4000, description="用户本轮自然语言输入")
    current_region_id: str | None = Field(default=None, alias="currentRegionId", max_length=100, description="当前地图 regionStore 中的区域 ID")
    context: AgentParseContext | None = Field(default=None, description="前端会话草稿（可选）；不传时沿用服务端 sessionId 草稿")


class AgentUiEvent(BaseModel):
    """对话接口返回给前端的 UI 事件（不是任务 SSE 事件，不进入 17 个任务事件注册表）。"""

    type: str = Field(description="agent_text / region_resolved / clarification_required / confirmation_required / error_card；后续阶段会追加 task_created")
    data: dict[str, Any] = Field(default_factory=dict)


class AgentChatWorkflowInfo(BaseModel):
    graph: str = "agent_conversation"
    nodes: list[str] = Field(default_factory=list)
    parseSource: str | None = None
    warnings: list[str] = Field(default_factory=list)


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
    draft: dict[str, Any] | None = None
    uiEvents: list[AgentUiEvent] = Field(default_factory=list)
    skillCalls: list[dict[str, Any]] = Field(default_factory=list)
    workflow: AgentChatWorkflowInfo = Field(default_factory=AgentChatWorkflowInfo)
    updatedAt: str
