"""任务领域模型（对外字段使用 API 契约的 camelCase）。"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from app.domain.enums import DataMode, TaskStatus
from app.domain.events import utc_now_iso
from app.domain.parameter import ParameterValue


class ClarificationFieldModel(BaseModel):
    parameterName: str
    question: str
    reason: str
    suggestedValue: Any = None
    minimum: float | None = None
    maximum: float | None = None
    unit: str | None = None
    allowedValues: list[Any] | None = None


class ClarificationState(BaseModel):
    required: bool = True
    fields: list[ClarificationFieldModel] = Field(default_factory=list)
    message: str = "缺少必要参数或参数需要确认，请补充后继续任务"


class TaskError(BaseModel):
    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)
    stage: str | None = None


class TaskRecord(BaseModel):
    taskId: str
    sessionId: str
    threadId: str
    status: TaskStatus = TaskStatus.QUEUED
    applicationType: str = "PHARMACY"
    regionId: str
    userPrompt: str = ""
    requestedDataMode: DataMode
    effectiveDataMode: DataMode | None = None
    currentStage: str = "QUEUED"
    progress: float | None = None  # 无法可靠计算百分比，始终为 null
    createdAt: str = Field(default_factory=utc_now_iso)
    updatedAt: str = Field(default_factory=utc_now_iso)
    startedAt: str | None = None
    finishedAt: str | None = None
    error: TaskError | None = None
    clarification: ClarificationState | None = None
    parameters: dict[str, ParameterValue] | None = None
    dataModeFallback: dict[str, Any] | None = None
    warnings: list[str] = Field(default_factory=list)

    def api_dump(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude_none=False)
