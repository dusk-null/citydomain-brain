"""领域枚举与常量。"""

from __future__ import annotations

from enum import StrEnum


class RegionType(StrEnum):
    ADMINISTRATIVE = "ADMINISTRATIVE"
    ADDRESS_BUFFER = "ADDRESS_BUFFER"
    USER_DRAWING = "USER_DRAWING"


class CoordinateSystem(StrEnum):
    WGS84 = "WGS84"
    GCJ02 = "GCJ02"


class DataMode(StrEnum):
    REAL = "REAL"
    MOCK = "MOCK"
    AUTO = "AUTO"


class QualityStatus(StrEnum):
    GOOD = "GOOD"
    DEGRADED = "DEGRADED"
    INSUFFICIENT = "INSUFFICIENT"


class ParameterSource(StrEnum):
    USER_EXPLICIT = "USER_EXPLICIT"
    LLM_PARSED = "LLM_PARSED"
    AUTO_ESTIMATED = "AUTO_ESTIMATED"  # 阶段 17：系统按确定性规则自动评估（非用户输入、非 LLM 猜测）
    APPLICATION_DEFAULT = "APPLICATION_DEFAULT"


class ValidationStatus(StrEnum):
    PENDING = "PENDING"
    VALID = "VALID"
    INVALID = "INVALID"
    NEEDS_CONFIRMATION = "NEEDS_CONFIRMATION"


class TaskStatus(StrEnum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    WAITING_CLARIFICATION = "WAITING_CLARIFICATION"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


TERMINAL_STATUSES: frozenset[TaskStatus] = frozenset({TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED})

# 《02-系统总体架构设计文档》第 6 节：合法状态迁移
ALLOWED_TRANSITIONS: dict[TaskStatus, frozenset[TaskStatus]] = {
    TaskStatus.QUEUED: frozenset({TaskStatus.RUNNING, TaskStatus.CANCELLED, TaskStatus.FAILED}),
    TaskStatus.RUNNING: frozenset(
        {
            TaskStatus.WAITING_CLARIFICATION,
            TaskStatus.COMPLETED,
            TaskStatus.FAILED,
            TaskStatus.CANCELLED,
        }
    ),
    TaskStatus.WAITING_CLARIFICATION: frozenset({TaskStatus.QUEUED, TaskStatus.CANCELLED, TaskStatus.FAILED}),
    TaskStatus.COMPLETED: frozenset(),
    TaskStatus.FAILED: frozenset(),
    TaskStatus.CANCELLED: frozenset(),
}

TASK_STAGES: dict[str, str] = {
    "QUEUED": "排队中",
    "PARSING_INTENT": "解析需求",
    "RESOLVING_PARAMETERS": "参数治理",
    "WAITING_CLARIFICATION": "等待澄清",
    "PLANNING": "能力规划",
    "ACQUIRING_REGION": "解析区域",
    "ACQUIRING_DATA": "获取数据",
    "NORMALIZING_DATA": "空间数据标准化",
    "DETECTING_ENVIRONMENT": "环境感知",
    "SELECTING_ALGORITHM": "选择算法",
    "COVERAGE_ANALYSIS": "覆盖分析",
    "GENERATING_CANDIDATES": "候选点生成",
    "OPTIMIZING": "组合优化",
    "BUILDING_EVIDENCE": "构建证据",
    "GENERATING_EXPLANATION": "生成解释",
    "PERSISTING_RESULT": "保存结果",
    "COMPLETED": "已完成",
    "FAILED": "失败",
    "CANCELLED": "已取消",
}


def can_transition(current: TaskStatus, target: TaskStatus) -> bool:
    return target in ALLOWED_TRANSITIONS.get(current, frozenset())
