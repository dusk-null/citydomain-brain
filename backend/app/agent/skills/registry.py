"""SkillRegistry：白名单注册、schema 校验、前置条件二次检查、执行审计。

后续 Planner 只能从本注册表选择能力；执行前再次检查 enabled + preconditions。
GIS 计算不在本模块内，Skill handler 只调用 Application/Domain Service。
"""

from __future__ import annotations

import time
from typing import Any

from pydantic import ValidationError

from app.agent.skills.base import SkillDefinition, SkillHandlerError, SkillResult
from app.application.services import ApplicationServices
from app.core.exceptions import AppError


def _validation_error_details(exc: ValidationError) -> list[dict[str, Any]]:
    return [{"loc": [str(part) for part in item.get("loc", [])], "msg": str(item.get("msg", "")), "type": str(item.get("type", ""))} for item in exc.errors()]


class SkillRegistry:
    def __init__(self, registry_version: str = "1.0.0") -> None:
        self.registry_version = registry_version
        self._skills: dict[str, SkillDefinition] = {}

    # ------------------------------------------------------------- registry
    def register(self, skill: SkillDefinition) -> None:
        if skill.name in self._skills:
            raise ValueError(f"skill already registered: {skill.name}")
        self._skills[skill.name] = skill

    def names(self) -> list[str]:
        return list(self._skills)

    def get(self, name: str) -> SkillDefinition:
        return self._skills[name]

    def describe_all(self) -> dict[str, Any]:
        return {"registryVersion": self.registry_version, "skills": [skill.describe() for skill in self._skills.values()]}

    def check(self, name: str, preconditions: dict[str, bool] | None = None) -> dict[str, Any]:
        """Plan 阶段与执行前复用的前置条件检查；不执行 handler。"""
        skill = self._skills.get(name)
        if skill is None:
            return {"name": name, "registered": False, "enabled": False, "satisfied": False, "missing": [], "disabledReason": "SKILL_NOT_REGISTERED"}
        context = preconditions or {}
        missing = [item for item in skill.preconditions if not context.get(item)]
        return {
            "name": name,
            "registered": True,
            "version": skill.version,
            "enabled": skill.enabled,
            "satisfied": skill.enabled and not missing,
            "missing": missing,
            "disabledReason": skill.disabled_reason,
        }

    # -------------------------------------------------------------- execute
    def execute(
        self,
        name: str,
        raw_input: dict[str, Any] | None,
        *,
        services: ApplicationServices,
        preconditions: dict[str, bool] | None = None,
    ) -> SkillResult:
        started_all = time.perf_counter()
        skill = self._skills.get(name)
        if skill is None:
            return self._failure(name, "unregistered", 0, started_all, "SKILL_NOT_REGISTERED", "该工具未在 Capability Registry 白名单中注册")
        if not skill.enabled:
            return self._failure(name, skill.version, 0, started_all, "SKILL_DISABLED", skill.disabled_reason or "该工具当前未启用")
        # 执行前再次检查前置条件（不只信任规划结果）
        missing = [item for item in skill.preconditions if not (preconditions or {}).get(item)]
        if missing:
            return self._failure(
                name,
                skill.version,
                0,
                started_all,
                "SKILL_PRECONDITION_FAILED",
                "工具前置条件未满足：" + "、".join(missing),
                {"missing": missing},
            )
        try:
            payload = skill.input_model.model_validate(raw_input or {})
        except ValidationError as exc:
            return self._failure(
                name,
                skill.version,
                0,
                started_all,
                "SKILL_INPUT_INVALID",
                "工具输入未通过 schema 校验",
                {"errors": _validation_error_details(exc)},
            )

        attempts = 0
        last_error: tuple[str, str, dict[str, Any]] = ("SKILL_EXECUTION_FAILED", "工具执行失败", {})
        for attempt in range(skill.max_retries + 1):
            attempts = attempt + 1
            try:
                raw_output = skill.handler(payload, services)
                try:
                    output = skill.output_model.model_validate(raw_output)
                    output_dict = output.model_dump(mode="json")
                except ValidationError as exc:
                    return self._failure(
                        name,
                        skill.version,
                        attempts,
                        started_all,
                        "SKILL_OUTPUT_INVALID",
                        "工具输出未通过 schema 校验",
                        {"errors": _validation_error_details(exc)},
                    )
                return SkillResult(
                    name=name,
                    version=skill.version,
                    status="SUCCESS",
                    attempts=attempts,
                    elapsed_ms=(time.perf_counter() - started_all) * 1000.0,
                    output=output_dict,
                )
            except AppError as exc:
                last_error = (exc.code, exc.message, dict(exc.details))
                if attempt >= skill.max_retries:
                    break
            except SkillHandlerError as exc:
                last_error = (exc.code, exc.message, exc.details)
                if not exc.retryable or attempt >= skill.max_retries:
                    break
            except TimeoutError:
                last_error = ("SKILL_TIMEOUT", "工具执行超时", {})
                if attempt >= skill.max_retries:
                    break
            except Exception as exc:  # noqa: BLE001 - 工具失败必须显式记录，不得伪装成功
                last_error = ("SKILL_EXECUTION_FAILED", f"工具执行异常：{type(exc).__name__}", {})
                break
        code, message, details = last_error
        return self._failure(name, skill.version, attempts, started_all, code, message, details)

    @staticmethod
    def _failure(
        name: str,
        version: str,
        attempts: int,
        started: float,
        code: str,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> SkillResult:
        return SkillResult(
            name=name,
            version=version,
            status="FAILED",
            attempts=attempts,
            elapsed_ms=(time.perf_counter() - started) * 1000.0,
            error={"code": code, "message": message, "details": details or {}},
        )
