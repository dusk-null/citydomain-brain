"""Agent 结构化输出模型。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class ParsedRequest(BaseModel):
    """LLM 结构化解析结果（所有字段都需经后端二次校验）。"""

    applicationType: Literal["PHARMACY", "UNSUPPORTED", "UNKNOWN"] = Field(description="仅药店场景受支持。用户明确要求医院、学校、便利店等其他设施时填 UNSUPPORTED；无法判断时填 UNKNOWN。")
    goal: Literal["COVERAGE_AND_SITING", "COVERAGE_ONLY", "WHAT_IF", "UNKNOWN"] = Field(default="UNKNOWN", description="用户的分析目标")
    newFacilityCount: int | None = Field(default=None, description="用户明确提出的新增/推荐设施数量；未提及必须为 null，不得猜测")
    serviceThresholdMeters: float | None = Field(default=None, description="用户明确提出的服务半径/覆盖阈值，单位米；未提及必须为 null，不得使用默认值填充")
    unsupportedReason: str | None = Field(default=None, description="当 applicationType=UNSUPPORTED 时说明原因")
    confidence: float = Field(default=0.0, ge=0.0, le=1.0, description="对解析结果的置信度 0-1")
