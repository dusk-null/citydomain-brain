"""分析任务接口请求 DTO。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class RegionRef(BaseModel):
    model_config = ConfigDict(extra="ignore")
    region_id: str = Field(..., alias="regionId", min_length=1, max_length=100)


class ParameterInput(BaseModel):
    """analysisConfig 中的参数对象；服务端始终按 USER_EXPLICIT 来源处理用户提交的值。"""

    model_config = ConfigDict(extra="ignore")
    value: Any = None
    source: str | None = None
    userConfirmed: bool | None = None


class AnalysisCreateRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")
    session_id: str | None = Field(None, alias="sessionId", max_length=128)
    region: RegionRef
    application_type: str = Field("PHARMACY", alias="applicationType", max_length=64)
    user_prompt: str = Field("", alias="userPrompt", max_length=4000)
    analysis_config: dict[str, ParameterInput] = Field(default_factory=dict, alias="analysisConfig")
    # /agent/parse 已解析、用户确认后携带的 LLM_PARSED 参数（纯值）；与 analysisConfig（USER_EXPLICIT）分开保留来源
    parsed_parameters: dict[str, Any] = Field(default_factory=dict, alias="parsedParameters")
    data_mode: Literal["REAL", "MOCK", "AUTO"] | None = Field(None, alias="dataMode")


class ClarificationSubmitRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    answers: dict[str, Any] = Field(..., min_length=1)
