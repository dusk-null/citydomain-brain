"""/agent/parse 请求 DTO：先解析意图与区域、返回待确认草稿，不直接创建任务。"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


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
