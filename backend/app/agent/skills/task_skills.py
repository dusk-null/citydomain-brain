"""任务创建 Skill：只在用户确认后调用 TaskService.create_task（异步任务，实际 GIS 由既有 TaskExecutor 执行）。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from app.agent.skills.base import SkillDefinition, SkillInput
from app.agent.skills.registry import SkillRegistry


class CreateAnalysisTaskInput(SkillInput):
    sessionId: str | None = Field(default=None, max_length=128, description="对话会话 ID，作为任务 sessionId")
    regionId: str = Field(..., min_length=1, max_length=100, description="已确认且已落库的区域 ID")
    applicationType: str = Field(
        default="PHARMACY",
        max_length=64,
        description="行业应用类型标识（由 ApplicationRegistry 校验；内置 PHARMACY，配置化新增行业见 app/applications/*/config.json）",
    )
    userPrompt: str = Field(..., min_length=1, max_length=4000, description="触发本次分析的对话需求（最近一次非确认类用户消息）")
    dataMode: Literal["REAL", "MOCK"] | None = Field(default=None, description="用户确认时选择的数据模式；None 时由后端 Settings.data_mode 兜底")
    confirmed: Literal[True] = Field(..., description="必须由用户明确确认（开始分析/确认按钮/confirm=true）后才允许为 True")
    analysisConfig: dict[str, dict[str, Any]] = Field(
        default_factory=dict,
        description="用户显式修改的参数（USER_EXPLICIT）；每项形如 {参数名:{value, source:'USER_EXPLICIT', userConfirmed:true}}",
    )
    parsedParameters: dict[str, Any] = Field(
        default_factory=dict,
        description="对话解析并确认的 LLM_PARSED 参数纯值（与 analysisConfig 分开，来源不丢失）",
    )
    autoParameters: dict[str, Any] = Field(
        default_factory=dict,
        description="系统按确定性规则自动评估的参数纯值（AUTO_ESTIMATED，如未指定新增数量时的面积配额法）；低于用户/LLM 优先级",
    )


class CreateAnalysisTaskOutput(SkillInput):
    taskId: str
    status: str
    createdAt: str
    sessionId: str
    requestedDataMode: str
    progress: float | None = None


def _create_analysis_task(payload: CreateAnalysisTaskInput, services: Any) -> CreateAnalysisTaskOutput:
    # 任务 Skill 不直接计算任何 GIS/覆盖/优化指标：只调用 Application Service TaskService.create_task，
    # 由既有单 Worker TaskExecutor + 确定性任务图负责执行、SSE、结果与取消/终态保护。
    task = services.task_service.create_task(
        session_id=payload.sessionId,
        region_id=payload.regionId,
        application_type=payload.applicationType,
        user_prompt=payload.userPrompt,
        analysis_config=payload.analysisConfig,
        data_mode=payload.dataMode,
        parsed_parameters=payload.parsedParameters,
        auto_parameters=payload.autoParameters,
    )
    return CreateAnalysisTaskOutput(
        taskId=task.taskId,
        status=task.status.value,
        createdAt=task.createdAt,
        sessionId=task.sessionId,
        requestedDataMode=task.requestedDataMode.value,
        progress=task.progress,
    )


def register_task_skills(registry: SkillRegistry) -> None:
    registry.register(
        SkillDefinition(
            name="task.create_analysis",
            version="1.0.0",
            title="确认后创建分析任务",
            description="把用户已确认的区域与参数交给 TaskService.create_task 创建 QUEUED 异步任务；不在此执行 GIS 计算，结果与阶段进度由既有任务执行器/任务 SSE 提供",
            input_model=CreateAnalysisTaskInput,
            output_model=CreateAnalysisTaskOutput,
            handler=_create_analysis_task,
            preconditions=("region_resolved", "analysis_plan_ready"),
            data_dependencies=("confirmed session draft", "RegionService region", "TaskService / TaskExecutor"),
            timeout_seconds=15.0,
            max_retries=0,
            retry_policy="NONE（任务状态机/终态校验保证不会覆盖终态；重复确认由调用方避免）",
            effect="write",
            risk_level="MEDIUM",
            permissions=("write:task_store", "submit:task_executor"),
        )
    )


__all__ = ["CreateAnalysisTaskInput", "CreateAnalysisTaskOutput", "register_task_skills"]
