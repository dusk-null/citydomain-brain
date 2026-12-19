"""Skill 定义与通用类型（只负责契约/Schema/错误模型，不含 GIS 算法）。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict

from app.application.services import ApplicationServices


class SkillInput(BaseModel):
    """所有 Skill 输入的基类：默认禁止未声明字段，保证工具输入 schema 有界。"""

    model_config = ConfigDict(extra="forbid")


class SkillHandlerError(Exception):
    """Skill 实现抛出的可序列化业务/运行时错误。"""

    def __init__(self, code: str, message: str, *, retryable: bool = False, details: dict[str, Any] | None = None) -> None:
        self.code = code
        self.message = message
        self.retryable = retryable
        self.details = details or {}
        super().__init__(message)


@dataclass(frozen=True)
class SkillDefinition:
    """Skill/Tool 注册定义。

    handler 的签名固定为 ``(validated_input, services) -> BaseModel | dict``：
    只允许做 schema 校验和调用 Application/Domain Service，不实现 GIS 算法。
    """

    name: str
    version: str
    title: str
    description: str
    input_model: type[BaseModel]
    output_model: type[BaseModel]
    handler: Callable[[Any, ApplicationServices], Any]
    preconditions: tuple[str, ...] = ()
    data_dependencies: tuple[str, ...] = ()
    timeout_seconds: float = 15.0
    max_retries: int = 0
    retry_policy: str = "NONE"
    effect: str = "read"  # read | prepare | write；write 必须由调用方经过确定性授权
    risk_level: str = "LOW"
    permissions: tuple[str, ...] = ()
    enabled: bool = True
    disabled_reason: str | None = None

    def describe(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "title": self.title,
            "description": self.description,
            "inputSchema": self.input_model.model_json_schema(),
            "outputSchema": self.output_model.model_json_schema(),
            "preconditions": list(self.preconditions),
            "dataDependencies": list(self.data_dependencies),
            "timeoutSeconds": self.timeout_seconds,
            "maxRetries": self.max_retries,
            "retryPolicy": self.retry_policy,
            "effect": self.effect,
            "riskLevel": self.risk_level,
            "permissions": list(self.permissions),
            "enabled": self.enabled,
            "disabledReason": self.disabled_reason,
        }


@dataclass
class SkillResult:
    """一次 Skill 执行的审计结果，完全可 JSON 序列化。"""

    name: str
    version: str
    status: str  # SUCCESS | FAILED
    attempts: int
    elapsed_ms: float
    output: dict[str, Any] | None = None
    error: dict[str, Any] | None = None

    @property
    def success(self) -> bool:
        return self.status == "SUCCESS"

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "status": self.status,
            "attempts": self.attempts,
            "elapsedMs": round(self.elapsed_ms, 3),
            "output": self.output,
            "error": self.error,
        }
