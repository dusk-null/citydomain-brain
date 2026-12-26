"""阶段 21：LLM 自主多工具 Agent 循环（function calling / tool calling）。

与阶段 18 的 ConversationalGate 区别：
- ConversationalGate 只回答闲聊；本模块是 LLM 自主选择工具、观察工具结果、继续选择的循环；
- 工具来自现有白名单能力的 agent 适配层：analysis_run_workflow 调用确定性 LangGraph +
  SkillRegistry 工作流准备待确认草稿，任务查询/比较/长期记忆工具调用 Application 的
  AgentQueryService/TaskService，不直接读取 Store；
- 循环有最大步数/工具调用预算；工具失败作为 ToolMessage 回灌，不伪造成功；最终回答由 LLM
  基于工具结果生成。是否真正创建任务仍由 analysis_run_workflow 内的既有治理/确认规则决定。
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.agent.llm import _merge_token_usage, _message_text_and_usage
from app.agent.llm_resilience import LLMGuard, run_with_llm_fallback
from app.agent.sandbox import run_python_sandbox
from app.agent.security import is_write_authorized, screen_tool_output
from app.agent.short_term_memory import history_to_prompt_messages
from app.agent.skills.registry import SkillRegistry
from app.agent.tool_schemas import (
    AGENT_LOOP_PROMPT_VERSION,
    AGENT_LOOP_TEMPERATURE,
    AGENT_PLAN_PROMPT_VERSION,
    SYSTEM_PROMPT,
    AgentPlanOutput,
)
from app.agent.tools.builtin import build_default_tool_registry
from app.agent.tools.registry import ToolRuntime
from app.agent.verification import AnswerVerifier
from app.application.agent_budget import (
    AgentLoopStopped,
    check_cancel,
    check_time_budget,
    check_token_budget,
)
from app.application.agent_query_service import AgentQueryService, params_compact
from app.application.services import ApplicationServices
from app.application.task_service import TaskService
from app.core.config import Settings

logger = logging.getLogger(__name__)


@dataclass
class AgentLoopOutcome:
    final_text: str
    pipeline_response: dict[str, Any] | None
    tool_trace: list[dict[str, Any]]
    llm_audit: dict[str, Any]
    steps: int
    tool_calls: int
    token_usage: dict[str, Any] = field(default_factory=dict)
    reflections: int = 0
    verification: dict[str, Any] | None = None
    plan: dict[str, Any] | None = None
    replans: list[dict[str, Any]] = field(default_factory=list)


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


class AgentToolLoop:
    def __init__(
        self,
        settings: Settings,
        *,
        query_service: AgentQueryService,
        task_service: TaskService,
        skills: SkillRegistry,
        application: ApplicationServices,
    ) -> None:
        self.settings = settings
        self.query = query_service
        self.task_service = task_service
        self.skills = skills
        self.application = application
        self.available = bool(
            getattr(self.settings, "agent_loop_enabled", True)
            and getattr(self.settings, "agent_llm_enabled", False)
            and getattr(self.settings, "deepseek_api_key", "")
        )
        self._verifier = AnswerVerifier(self.settings)
        self.llm_guard = LLMGuard(self.settings)
        # 工具注册表（内置工具 + plugins 目录自动发现）；新增工具无需改本文件
        self.tool_registry = build_default_tool_registry(self.settings)

    def _build_llm(self, model: str | None = None):
        from langchain_openai import ChatOpenAI

        kwargs: dict[str, Any] = {
            "api_key": self.settings.deepseek_api_key,
            "base_url": self.settings.deepseek_base_url,
            "model": model or self.settings.deepseek_model,
            "temperature": AGENT_LOOP_TEMPERATURE,
            "timeout": min(float(getattr(self.settings, "deepseek_timeout_seconds", 45.0)), 25.0),
            "max_retries": 1,
        }
        seed = getattr(self.settings, "deepseek_seed", None)
        if seed is not None:
            kwargs["model_kwargs"] = {"seed": seed}
        return ChatOpenAI(**kwargs)

    def _audit(self, *, raw_output: str | None, token_usage: dict[str, Any] | None, steps: int, status: str = "PASSED", fallback_reason: str | None = None) -> dict[str, Any]:
        return {
            "source": "LLM_AGENT",
            "skipped": False,
            "model": self.settings.deepseek_model,
            "temperature": AGENT_LOOP_TEMPERATURE,
            "seed": getattr(self.settings, "deepseek_seed", None),
            "promptVersion": AGENT_LOOP_PROMPT_VERSION,
            "rawOutput": raw_output,
            "tokenUsage": token_usage or {},
            "attempts": steps,
            "fallbackReason": fallback_reason,
            "validation": {"status": status, "errors": []},
        }

    # ------------------------------------------------------------ read tools
    def _task_compact(self, task: Any) -> dict[str, Any]:
        return self.query.task_compact(task)

    def _list_recent_tasks(self, limit: int = 5) -> dict[str, Any]:
        return self.query.list_recent_tasks(limit)

    def _get_task_status(self, task_id: str) -> dict[str, Any]:
        return self.query.get_task_status(task_id)

    def _result_summary(self, task_id: str) -> dict[str, Any]:
        return self.query.result_summary(task_id)

    def _compare_tasks(self, task_ids: list[str]) -> dict[str, Any]:
        return self.query.compare_tasks(task_ids)

    def _compare_what_if(self, task_id: str) -> dict[str, Any]:
        return self.query.compare_what_if(task_id)

    def _diagnose_analysis_gap(
        self,
        *,
        region_id: str | None = None,
        task_id: str | None = None,
        search_radius_m: float = 3000.0,
    ) -> dict[str, Any]:
        """只读数据缺口诊断：按区域中心查询周边药店，给出扩大范围建议；不创建任务、不改区域。"""
        task_info: dict[str, Any] | None = None
        resolved_region_id = (region_id or "").strip() or None
        if task_id:
            task_info = self._get_task_status(task_id)
            if not task_info.get("ok"):
                return task_info
            resolved_region_id = resolved_region_id or task_info.get("regionId")
        if not resolved_region_id:
            return {"ok": False, "error": "REGION_ID_REQUIRED", "message": "需要 region_id 或 task_id 才能诊断周边药店"}
        try:
            region = self.application.region_service.get_region(str(resolved_region_id))
        except Exception as exc:  # noqa: BLE001 - 诊断错误如实返回
            return {
                "ok": False,
                "error": str(getattr(exc, "code", "REGION_NOT_FOUND")),
                "message": str(getattr(exc, "message", exc)),
                "regionId": resolved_region_id,
            }
        center: list[float] | None = None
        if isinstance(region.centroid, list) and len(region.centroid) >= 2:
            center = [float(region.centroid[0]), float(region.centroid[1])]
        elif isinstance(region.bbox, list) and len(region.bbox) == 4:
            center = [(float(region.bbox[0]) + float(region.bbox[2])) / 2.0, (float(region.bbox[1]) + float(region.bbox[3])) / 2.0]
        if center is None:
            return {"ok": False, "error": "REGION_CENTER_UNAVAILABLE", "message": "区域缺少中心点/bbox，无法诊断周边药店", "regionId": resolved_region_id}
        try:
            diagnostic = self.application.map_data.diagnose_nearby_pharmacies(
                (center[0], center[1]),
                search_radius_m=float(search_radius_m or 3000.0),
            )
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": "DIAGNOSTIC_FAILED", "message": f"{type(exc).__name__}: {exc}", "regionId": resolved_region_id}
        result: dict[str, Any] = {
            "ok": True,
            "regionId": resolved_region_id,
            "regionName": region.name or region.formattedAddress,
            "currentRegionRadiusMeters": region.radiusMeters,
            "taskId": task_id,
            "taskStatus": task_info.get("status") if task_info else None,
            "taskError": task_info.get("error") if task_info else None,
            **diagnostic,
        }
        nearest = diagnostic.get("nearest") if isinstance(diagnostic, dict) else None
        suggested = diagnostic.get("suggestedRadiusMeters") if isinstance(diagnostic, dict) else None
        if isinstance(nearest, dict) and suggested:
            result["recommendation"] = (
                f"最近药店“{nearest.get('name')}”距区域中心约 {float(nearest.get('distanceMeters') or 0):.0f} m（直线近似）；"
                f"建议将分析范围半径扩大到约 {int(suggested)} m 后重新分析"
                "（这是分析范围半径，不是药店服务半径；需用户确认，不会自动创建任务）"
            )
        else:
            result["recommendation"] = "周边检索范围内未找到药店；建议更换中心位置或扩大检索/分析范围后再试"
        return result

    def _create_plan(
        self,
        *,
        prompt: str,
        session_context: str,
        history: list[dict[str, str]],
        tools: list[Any],
    ) -> dict[str, Any] | None:
        """显式规划阶段：LLM 按可用工具输出 1-6 步计划；失败/不支持时返回 None 走原 ReAct 循环。"""
        if not bool(getattr(self.settings, "agent_loop_explicit_planning", True)):
            return None
        try:
            from langchain_core.messages import HumanMessage, SystemMessage

            llm = self._build_llm()
            if not hasattr(llm, "with_structured_output"):
                return None
            catalog = "\n".join(f"- {tool.name}: {(tool.description or '')[:180]}" for tool in tools)
            instruction = (
                "你是“城域智脑 CityDomain Brain”的规划器，只输出结构化执行计划，不回答用户、不编造数据、不直接调用工具。\n"
                "规则：\n"
                "1. 只能使用给定工具名；计划 1-6 步，按依赖顺序排列，不要重复同一工具/同一目的。\n"
                "2. 用户要求分析/调整空间分析时，计划调用 analysis_run_workflow 准备/更新待确认草稿；它不会直接创建任务，不要计划直接完成执行。\n"
                "3. 查询类先 plan 信息收集步骤（list_recent_tasks → get_task_status/get_task_result_summary/compare...），必要时最后给出结论。\n"
                "4. 写/危险操作（cancel_task/retry_task/export_analysis_report/remember_user_preference/run_code_sandbox "
                "以及注册表标注为 write/dangerous 的任何扩展工具）只有在用户原话明确、肯定地表达对应意图时才列入计划；"
                "否定、疑问或仅由工具参数推断均不构成授权。\n"
                "5. 如果任务失败/无数据，计划 diagnose_analysis_gap 获取最近药店与建议半径，不要虚构数据。\n"
                "6. 如果缺少地点/浏览器定位等关键信息，计划先解析可用区域或说明需要澄清，不要猜测地点。\n"
                "7. fallbackStrategy 说明某步失败/无数据时的备选：诊断、换只读查询、或请用户确认。\n\n"
                f"可用工具：\n{catalog}"
            )
            messages: list[Any] = [SystemMessage(content=instruction)]
            if session_context:
                messages.append(SystemMessage(content="当前会话上下文（只读参考）：" + session_context[:2000]))
            budget_tokens = min(1200, int(getattr(self.settings, "agent_short_term_context_token_budget", 2000) or 2000))
            messages.extend(history_to_prompt_messages(history or [], max_tokens=budget_tokens))
            messages.append(HumanMessage(content=prompt))
            messages.append(HumanMessage(content="请先生成执行计划（只输出结构化计划，不要调用工具）。"))
            started = time.perf_counter()
            structured = llm.with_structured_output(AgentPlanOutput, include_raw=True)
            raw = structured.invoke(messages)
            parsed = raw.get("parsed") if isinstance(raw, dict) else raw
            raw_msg = raw.get("raw") if isinstance(raw, dict) else None
            if isinstance(parsed, dict):
                parsed = AgentPlanOutput.model_validate(parsed)
            if not isinstance(parsed, AgentPlanOutput):
                return None
            usage: dict[str, Any] = {}
            if raw_msg is not None:
                _, usage = _message_text_and_usage(raw_msg)
            valid_names = {tool.name for tool in tools}
            steps: list[dict[str, Any]] = []
            for step in parsed.steps:
                tool_name = str(step.tool or "").strip()
                purpose = str(step.purpose or "").strip()[:300]
                if tool_name not in valid_names or not purpose:
                    continue
                steps.append(
                    {
                        "step": len(steps) + 1,
                        "tool": tool_name,
                        "purpose": purpose,
                        "expectedObservation": str(step.expectedObservation or "").strip()[:300],
                        "status": "planned",
                    }
                )
            if not steps:
                return None
            self.llm_guard.record_success(str(getattr(self.settings, "deepseek_model", "") or ""))
            return {
                "goal": str(parsed.goal or "").strip()[:500],
                "steps": steps[:6],
                "fallbackStrategy": str(parsed.fallbackStrategy or "").strip()[:500],
                "source": "LLM",
                "promptVersion": AGENT_PLAN_PROMPT_VERSION,
                "model": getattr(self.settings, "deepseek_model", None),
                "tokenUsage": usage or {},
                "elapsedMs": round((time.perf_counter() - started) * 1000.0, 1),
                "revisions": [],
            }
        except Exception as exc:  # noqa: BLE001 - 规划失败回退 ReAct，不阻断对话
            logger.warning("agent explicit planning failed; fallback to reactive loop: %s: %s", type(exc).__name__, exc)
            return None

    def _verify_final_text(self, text: str, trace: list[dict[str, Any]]) -> list[str]:
        """阶段 25：确定性自检（轻量 verifier）——发现明显编造/隐瞒工具错误时让 LLM 反思修正。"""
        issues: list[str] = []
        candidate = (text or "").strip()
        if not candidate:
            issues.append("最终回答为空；请基于工具结果给出简洁回答，或说明还缺什么信息")
        for task_id in sorted(set(re.findall(r"task_[0-9a-zA-Z]+", candidate))):
            if not self.query.task_exists(task_id):
                issues.append(f"回答引用了不存在的任务 ID {task_id}；只能引用工具结果中的真实 taskId")
        failed = [c for c in trace if c.get("status") == "FAILED" or c.get("toolOk") is False]
        if failed and not any(word in candidate for word in ("失败", "错误", "无法", "不允许", "未成功", "error", "未完成")):
            issues.append("有工具调用失败，但最终回答没有如实说明失败/未完成")
        denied = [c for c in trace if "CONFIRMATION_REQUIRED" in str(c.get("resultPreview") or "")]
        if denied and not any(word in candidate for word in ("确认", "允许", "权限", "不能", "需要")):
            issues.append("工具要求用户确认（CONFIRMATION_REQUIRED），但最终回答没有说明需要确认")
        return issues

    @staticmethod
    def _screen_tool_content(tool_name: str, content: str) -> tuple[str, list[str]]:
        screened, _suspicious, flags = screen_tool_output(tool_name, content)
        return screened, flags

    # ---------------------------------------------------- direct skill/action tools
    @staticmethod
    def _region_summary(region: dict[str, Any]) -> dict[str, Any]:
        area = region.get("areaSquareMeters")
        return {
            "regionId": region.get("regionId"),
            "name": region.get("name") or region.get("formattedAddress"),
            "formattedAddress": region.get("formattedAddress"),
            "regionType": region.get("regionType"),
            "city": region.get("city"),
            "district": region.get("district"),
            "areaSquareMeters": area,
            "areaSquareKilometers": round(float(area or 0.0) / 1_000_000.0, 4),
            "centroid": region.get("centroid"),
            "radiusMeters": region.get("radiusMeters"),
            "source": region.get("source"),
            "sourceProvider": region.get("sourceProvider"),
        }

    def _execute_region_skill(self, skill_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """直接调用白名单 Region Skill（真实写 Region Store；不绕过 Registry 校验）。"""
        result = self.skills.execute(
            skill_name,
            arguments,
            services=self.application,
            preconditions={"application_supported": True},
        )
        if not result.success or not isinstance(result.output, dict):
            error = result.error or {}
            return {
                "ok": False,
                "skill": skill_name,
                "error": error.get("code") or "SKILL_EXECUTION_FAILED",
                "message": error.get("message") or "区域解析工具执行失败",
                "details": error.get("details") or {},
            }
        region = result.output.get("region") or {}
        if not isinstance(region, dict) or not region.get("regionId"):
            return {"ok": False, "skill": skill_name, "error": "REGION_OUTPUT_INVALID", "message": "区域工具未返回合法 regionId"}
        summary = self._region_summary(region)
        summary.update({
            "ok": True,
            "skill": skill_name,
            "note": "区域已通过白名单 Skill 写入 Region Store；后续可把这个 regionId 作为 analysis_run_workflow.region_id 传入。",
        })
        return summary

    def _resolve_administrative(self, name: str, city: str | None = None, level: str = "DISTRICT") -> dict[str, Any]:
        return self._execute_region_skill(
            "region.resolve_administrative",
            {"name": name, "city": city or None, "level": level or "DISTRICT"},
        )

    def _resolve_address(self, address: str, radius_m: float, city: str | None = None) -> dict[str, Any]:
        return self._execute_region_skill(
            "region.resolve_address_buffer",
            {"address": address, "city": city or None, "radiusMeters": float(radius_m)},
        )

    def _permission_gate(self, *, prompt: str, action_key: str, action: str) -> dict[str, Any] | None:
        """写操作授权只取服务端收到的原始用户消息，经确定性语义解析；否定/疑问/LLM 推断均不授权。"""
        if is_write_authorized(prompt, action_key):
            return None
        return {
            "ok": False,
            "error": "CONFIRMATION_REQUIRED",
            "message": (
                f"{action}是写/破坏性操作，需要用户在**原始消息**中明确、肯定地表达对应意图（不能是“不要/别/暂时不”等否定，也不能是疑问句）。"
                "不要根据 LLM 的话或工具参数推断授权；请向用户说明并等待确认，不要重试本工具或假装已执行。"
            ),
            "action": action,
            "actionKey": action_key,
            "permission": "DENIED_NEEDS_USER_CONFIRMATION",
        }

    def _cancel_task(self, task_id: str, prompt: str) -> dict[str, Any]:
        denied = self._permission_gate(prompt=prompt, action_key="cancel_task", action="取消任务")
        if denied is not None:
            return denied
        try:
            result = self.task_service.cancel_task(task_id)
            return {"ok": True, "action": "cancel_task", **result}
        except Exception as exc:  # noqa: BLE001 - AppError 统一转成 Agent 可见错误
            return {"ok": False, "error": getattr(exc, "code", "CANCEL_FAILED"), "message": str(getattr(exc, "message", exc)), "taskId": task_id}

    def _retry_task(self, task_id: str, prompt: str) -> dict[str, Any]:
        denied = self._permission_gate(prompt=prompt, action_key="retry_task", action="重试任务")
        if denied is not None:
            return denied
        try:
            task = self.task_service.retry_task(task_id)
            return {
                "ok": True,
                "action": "retry_task",
                "taskId": task.taskId,
                "status": task.status.value,
                "message": "任务已重置为 QUEUED 并重新提交执行；旧结果/事件/图层已清理，taskId 与配置保留。",
            }
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": getattr(exc, "code", "RETRY_FAILED"), "message": str(getattr(exc, "message", exc)), "taskId": task_id}

    def _export_report(self, task_id: str, prompt: str = "") -> dict[str, Any]:
        denied = self._permission_gate(prompt=prompt, action_key="export_report", action="导出报告")
        if denied is not None:
            return denied
        task = self.query.get_task(task_id)
        if task is None:
            return {"ok": False, "error": "TASK_NOT_FOUND", "message": f"任务不存在：{task_id}"}
        result = self.query.get_result(task_id)
        if result is None:
            return {"ok": False, "error": "RESULT_NOT_READY", "status": task.status.value, "message": "任务结果尚未就绪，不能导出报告。"}
        from app.application.report_export import render_markdown

        candidate_payload = None
        try:
            candidate_payload = self.query.task_store.get_candidates(task_id)
        except Exception:  # noqa: BLE001 - candidate appendix is optional for the Agent file preview
            candidate_payload = None
        markdown = render_markdown(task, result, candidate_payload)
        exports_dir = Path(__file__).resolve().parents[2] / "data" / "exports"
        exports_dir.mkdir(parents=True, exist_ok=True)
        path = exports_dir / f"{task_id}.md"
        path.write_text(markdown, encoding="utf-8")
        return {
            "ok": True,
            "action": "export_analysis_report",
            "taskId": task_id,
            "format": "markdown",
            "filePath": str(path),
            "downloadUrl": f"/api/v1/tasks/{task_id}/export?format=md",
            "availableFormats": ["md", "docx", "pdf", "json"],
            "byteLength": len(markdown.encode("utf-8")),
            "contentPreview": markdown[:1200],
        }

    def _task_audit_summary(self, task_id: str) -> dict[str, Any]:
        return self.query.audit_summary(task_id)

    # ----------------------------------------------------- long-term user memory
    def _recall_preferences(self, memory_key: str) -> dict[str, Any]:
        return self.query.recall_preferences(memory_key)

    def _remember_preference(self, memory_key: str, key: str, value: str, note: str, prompt: str) -> dict[str, Any]:
        denied = self._permission_gate(prompt=prompt, action_key="remember_preference", action="保存长期用户偏好")
        if denied is not None:
            return denied
        return self.query.save_preference(memory_key, key, value, note)

    # ------------------------------------------------- in-turn tool handlers
    def _tool_analysis_run_workflow(self, runtime: ToolRuntime, *, reason: str = "", region_id: str | None = None) -> str:
        state = runtime.state
        run_workflow = runtime.run_workflow
        if state["pipeline_summary"] is not None:
            return _json({"ok": True, "alreadyRan": True, **state["pipeline_summary"]})
        resolved_region_id = str(state.get("resolved_region_id") or "").strip() or None
        requested_region_id = str(state.get("requested_current_region_id") or "").strip() or None
        effective_region = (region_id or resolved_region_id or "").strip() or None
        if (
            effective_region
            and requested_region_id
            and effective_region != requested_region_id
            and effective_region != resolved_region_id
        ):
            # LLMs sometimes copy draftRegionId from session context even when the
            # frontend supplied a newly drawn currentRegionId this turn. Only a regionId
            # actually produced by a region tool this turn may override the frontend
            # current selection; ignore stale/unsupported ids so the workflow uses the
            # exact region the user just drew.
            logger.warning(
                "ignoring unsupported analysis_run_workflow.region_id=%s (currentRegionId=%s)",
                effective_region,
                requested_region_id,
            )
            effective_region = resolved_region_id
        response = run_workflow(effective_region) if callable(run_workflow) else None
        if not isinstance(response, dict):
            return _json({"ok": False, "error": "WORKFLOW_FAILED", "message": "分析工作流未返回有效响应"})
        state["pipeline_response"] = response
        workflow_budget = response.get("budget") if isinstance(response.get("budget"), dict) else {}
        workflow_usage = workflow_budget.get("tokenUsage") if isinstance(workflow_budget.get("tokenUsage"), dict) else {}
        state["workflow_token_usage"] = dict(workflow_usage)
        task = response.get("taskCreated") or {}
        region = response.get("regionResolved") or {}
        summary = {
            "ok": bool(response.get("supported", True)),
            "parseSource": response.get("parseSource"),
            "reply": str(response.get("reply") or "")[:1600],
            "taskCreated": task,
            "taskId": task.get("taskId"),
            "canConfirm": bool(response.get("canConfirm")),
            "needsClarification": bool(response.get("needsClarification")),
            "needsRegion": bool(response.get("needsRegion")),
            "region": {
                "regionId": region.get("regionId"),
                "name": region.get("name") or region.get("formattedAddress"),
                "formattedAddress": region.get("formattedAddress"),
                "areaSquareMeters": region.get("areaSquareMeters"),
                "radiusMeters": region.get("radiusMeters"),
            }
            if region
            else None,
            "parameters": params_compact(response.get("parameters")),
            "hasDraft": bool(response.get("draft")),
            "draftRegionId": (response.get("draft") or {}).get("regionId") if isinstance(response.get("draft"), dict) else None,
            "error": response.get("turnAudit", {}).get("error"),
        }
        state["pipeline_summary"] = summary
        return _json(summary)

    def _tool_resolve_administrative(self, runtime: ToolRuntime, *, name: str, city: str | None = None, level: str = "DISTRICT") -> str:
        out = self._resolve_administrative(name, city, level)
        if out.get("ok"):
            runtime.state["resolved_region_id"] = out.get("regionId")
        return _json(out)

    def _tool_resolve_address(self, runtime: ToolRuntime, *, address: str, radius_m: float, city: str | None = None) -> str:
        out = self._resolve_address(address, radius_m, city)
        if out.get("ok"):
            runtime.state["resolved_region_id"] = out.get("regionId")
        return _json(out)

    def _tool_list_recent_tasks(self, runtime: ToolRuntime, *, limit: int = 5) -> str:
        return _json(self._list_recent_tasks(limit))

    def _tool_get_task_status(self, runtime: ToolRuntime, *, task_id: str) -> str:
        return _json(self._get_task_status(task_id))

    def _tool_get_task_result_summary(self, runtime: ToolRuntime, *, task_id: str) -> str:
        return _json(self._result_summary(task_id))

    def _tool_compare_tasks(self, runtime: ToolRuntime, *, task_ids: list[str]) -> str:
        return _json(self._compare_tasks(task_ids))

    def _tool_compare_what_if(self, runtime: ToolRuntime, *, task_id: str) -> str:
        return _json(self._compare_what_if(task_id))

    def _tool_diagnose_analysis_gap(
        self,
        runtime: ToolRuntime,
        *,
        region_id: str | None = None,
        task_id: str | None = None,
        search_radius_m: float = 3000.0,
    ) -> str:
        return _json(self._diagnose_analysis_gap(region_id=region_id, task_id=task_id, search_radius_m=search_radius_m))

    def _tool_cancel_task(self, runtime: ToolRuntime, *, task_id: str) -> str:
        return _json(self._cancel_task(task_id, runtime.prompt))

    def _tool_retry_task(self, runtime: ToolRuntime, *, task_id: str) -> str:
        return _json(self._retry_task(task_id, runtime.prompt))

    def _tool_export_report(self, runtime: ToolRuntime, *, task_id: str) -> str:
        return _json(self._export_report(task_id, runtime.prompt))

    def _tool_task_audit_summary(self, runtime: ToolRuntime, *, task_id: str) -> str:
        return _json(self._task_audit_summary(task_id))

    def _tool_remember_preference(self, runtime: ToolRuntime, *, key: str, value: str, note: str = "") -> str:
        return _json(self._remember_preference(runtime.memory_key, key, value, note, runtime.prompt))

    def _tool_recall_preferences(self, runtime: ToolRuntime) -> str:
        return _json(self._recall_preferences(runtime.memory_key))

    def _tool_run_code_sandbox(
        self,
        runtime: ToolRuntime,
        *,
        code: str,
        data: dict[str, Any] | None = None,
        timeout_seconds: float = 5.0,
    ) -> str:
        denied = self._permission_gate(prompt=runtime.prompt, action_key="sandbox_execute", action="运行隔离代码沙箱")
        if denied is not None:
            return _json(denied)
        result = run_python_sandbox(code, data=data, timeout_seconds=timeout_seconds)
        result["action"] = "run_code_sandbox"
        return _json(result)

    # ------------------------------------------------------------------ loop
    def run(
        self,
        *,
        prompt: str,
        history: list[dict[str, str]],
        session_context: str = "",
        run_workflow: Callable[[str | None], dict[str, Any]],
        memory_key: str = "",
        budget_state: dict[str, Any] | None = None,
        cancel_check: Callable[[], None] | None = None,
    ) -> AgentLoopOutcome | None:
        from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage

        state: dict[str, Any] = {"pipeline_response": None, "pipeline_summary": None, "resolved_region_id": None, "tool_evidence": [], "used_fallback": False}
        trace: list[dict[str, Any]] = []
        executed_tools = 0
        max_steps = max(1, int(getattr(self.settings, "agent_loop_max_steps", 6)))
        max_tool_calls = max(1, int(getattr(self.settings, "agent_max_tool_calls", 6)))
        max_replans = max(0, int(getattr(self.settings, "agent_loop_max_replans", 2)))
        timeout_seconds = max(0.05, float(getattr(self.settings, "agent_turn_timeout_seconds", 60.0)))
        max_tokens = max(0, int(getattr(self.settings, "agent_max_tokens_per_turn", 8000)))
        if budget_state is None:
            started_monotonic = time.monotonic()
            budget_state = {
                "turn_started_monotonic": started_monotonic,
                "deadline_monotonic": started_monotonic + timeout_seconds,
                "token_usage": {},
            }
        else:
            budget_state = dict(budget_state)
            if budget_state.get("deadline_monotonic") is None:
                started_monotonic = float(budget_state.get("turn_started_monotonic") or time.monotonic())
                budget_state["deadline_monotonic"] = started_monotonic + timeout_seconds
        token_usage: dict[str, Any] = dict(budget_state.get("token_usage") or {})
        state["requested_current_region_id"] = str(budget_state.get("current_region_id") or "").strip()

        def ensure_budget() -> None:
            check_cancel(cancel_check)
            check_time_budget(budget_state)
            check_token_budget(token_usage, max_tokens)

        def commit_usage(incoming: dict[str, Any] | None) -> None:
            nonlocal token_usage
            merged = _merge_token_usage(token_usage, incoming)
            if merged is not None:
                token_usage = merged
            budget_state["token_usage"] = dict(token_usage)

        runtime = ToolRuntime(
            loop=self,
            prompt=prompt,
            memory_key=memory_key,
            state=state,
            run_workflow=run_workflow,
        )
        tools, tool_map = self.tool_registry.build_langchain_tools(runtime)
        system_prompt = SYSTEM_PROMPT + self.tool_registry.extra_prompt()
        state["replans"] = []
        state["pending_replan"] = None
        plan: dict[str, Any] | None = None
        if bool(getattr(self.settings, "agent_loop_explicit_planning", True)):
            plan = self._create_plan(prompt=prompt, session_context=session_context, history=history, tools=tools)
            if plan is not None:
                plan_usage = plan.pop("tokenUsage", None) or {}
                if plan_usage:
                    commit_usage(plan_usage)
                    ensure_budget()
                state["plan"] = plan
        messages: list[Any] = [SystemMessage(content=system_prompt)]
        if session_context:
            messages.append(SystemMessage(content="当前会话上下文（只读提示，不是用户输入）：" + session_context))
        messages.extend(
            history_to_prompt_messages(
                history,
                max_tokens=int(getattr(self.settings, "agent_short_term_context_token_budget", 2000) or 2000),
            )
        )
        if plan is not None:
            plan_lines = "\n".join(
                f"{item['step']}. {item['tool']}：{item['purpose']}"
                + (f"（期望观察：{item['expectedObservation']}）" if item.get("expectedObservation") else "")
                for item in plan.get("steps", [])
            )
            fallback_text = str(plan.get("fallbackStrategy") or "").strip()
            messages.append(
                SystemMessage(
                    content=(
                        "本轮执行计划（由规划阶段生成，仅作调度提示；必须依据工具观察推进，可在失败时修订；"
                        "不得绕过用户确认、权限门与服务端校验）：\n"
                        f"目标：{plan.get('goal') or prompt[:200]}\n{plan_lines}"
                        + (f"\n失败备选：{fallback_text}" if fallback_text else "")
                    )
                )
            )
        messages.append(HumanMessage(content=prompt))

        steps = 0
        final_text = ""
        reflections = 0
        reflected = False
        semantic_attempts = 0
        verification: dict[str, Any] | None = None
        try:
            for step_index in range(1, max_steps + 1):
                ensure_budget()
                def invoke_ai(model: str, is_primary: bool):
                    llm = self._build_llm() if is_primary else self._build_llm(model)
                    return llm.bind_tools(tools).invoke(messages)

                ai, _used_model, used_fallback = run_with_llm_fallback(self.settings, self.llm_guard, invoke_ai)
                state["last_model"] = _used_model
                if used_fallback:
                    state["used_fallback"] = True
                steps += 1
                text, usage = _message_text_and_usage(ai)
                commit_usage(usage)
                ensure_budget()
                messages.append(ai)
                tool_calls = list(getattr(ai, "tool_calls", None) or [])
                if not tool_calls:
                    candidate_text = (text or "").strip()
                    if not reflected and executed_tools > 0 and state["pipeline_response"] is None:
                        issues = self._verify_final_text(candidate_text, trace)
                        if issues:
                            reflected = True
                            reflections += 1
                            messages.append(
                                SystemMessage(
                                    content=(
                                        "自检发现问题，请基于已返回的工具结果修正最终回答；不要编造 taskId/指标，"
                                        "如仍需信息可在预算内继续调用工具。问题：" + "；".join(issues)
                                    )
                                )
                            )
                            continue
                    if state["pipeline_response"] is None and executed_tools > 0 and self._verifier.available and semantic_attempts < 2:
                        semantic_attempts += 1
                        verdict = self._verifier.verify(user_prompt=prompt, final_answer=candidate_text, tool_evidence=state["tool_evidence"])
                        verification = verdict
                        commit_usage(verdict.get("tokenUsage"))
                        ensure_budget()
                        if verdict.get("status") == "REJECTED":
                            issues = verdict.get("issues") or ["最终回答未被工具证据支持"]
                            if semantic_attempts < 2:
                                reflections += 1
                                messages.append(
                                    SystemMessage(
                                        content=(
                                            "独立事实校验器发现问题，请严格只基于工具证据修正最终回答（不要编造 taskId/数字/状态/结果）；"
                                            "如证据不足请如实说明或继续调用允许的工具。问题：" + "；".join(str(i) for i in issues)
                                        )
                                    )
                                )
                                continue
                            candidate_text = "我无法确认刚才的回答与工具证据一致，因此暂不给出结论；请直接查看任务详情或重新提问。"
                    final_text = candidate_text
                    break
                for call in tool_calls:
                    ensure_budget()
                    name = str(call.get("name") or "")
                    args = call.get("args") if isinstance(call.get("args"), dict) else {}
                    call_id = str(call.get("id") or f"call_{step_index}_{len(trace) + 1}")
                    precheck: dict[str, str] | None = None
                    pending = state.get("pending_replan")
                    if isinstance(pending, dict):
                        same_call = pending.get("tool") == name and pending.get("arguments") == args
                        if same_call:
                            precheck = {
                                "error": "REPEATED_FAILED_CALL",
                                "message": f"工具 {name} 上一步已失败（{pending.get('error')}）；不要重复同一调用，请修订计划、换只读诊断/参数，或如实说明。",
                            }
                        elif len(state["replans"]) >= max_replans:
                            precheck = {
                                "error": "REPLAN_BUDGET_EXCEEDED",
                                "message": f"本轮重规划次数已达上限（{max_replans} 次）；请基于已有工具结果给出结论或说明还缺什么信息。",
                            }
                    replan_attempt: dict[str, Any] | None = None
                    if precheck is None and isinstance(pending, dict):
                        replan_attempt = {
                            "afterStep": pending.get("step"),
                            "failedTool": pending.get("tool"),
                            "failedError": pending.get("error"),
                            "toStep": step_index,
                            "toTool": name,
                            "arguments": args,
                        }
                    tool_started = time.perf_counter()
                    if precheck is not None:
                        content = _json({"ok": False, "error": precheck["error"], "message": precheck["message"]})
                        status, error, preview = "FAILED", precheck["error"], content[:500]
                        elapsed_ms = 0.0
                    elif name not in tool_map:
                        content = _json({"ok": False, "error": "TOOL_NOT_REGISTERED", "message": f"未知工具：{name}"})
                        status, error, preview = "FAILED", "TOOL_NOT_REGISTERED", content[:500]
                        elapsed_ms = 0.0
                    elif executed_tools >= max_tool_calls:
                        content = _json({"ok": False, "error": "TOOL_CALL_BUDGET_EXCEEDED", "message": f"已达到每轮最多 {max_tool_calls} 次工具调用限制，请基于已有信息回答或说明未完成。"})
                        status, error, preview = "FAILED", "TOOL_CALL_BUDGET_EXCEEDED", content[:500]
                        elapsed_ms = 0.0
                    else:
                        executed_tools += 1
                        if replan_attempt is not None:
                            replan_attempt["status"] = "ATTEMPTED"
                            state["replans"].append(replan_attempt)
                            plan_obj = state.get("plan")
                            if isinstance(plan_obj, dict):
                                plan_obj.setdefault("revisions", []).append(replan_attempt)
                            state["pending_replan"] = None
                        spec = self.tool_registry.get(name)
                        gate_action = spec.gate_action if spec is not None else None
                        denied = (
                            self._permission_gate(prompt=prompt, action_key=gate_action, action=f"工具 {name}")
                            if gate_action
                            else None
                        )
                        if denied is not None:
                            content = _json(denied)
                            status, error, preview = "SUCCESS", None, content[:800]
                            elapsed_ms = 0.0
                        else:
                            try:
                                output = tool_map[name].invoke(args)
                                content = output if isinstance(output, str) else _json(output)
                                status, error, preview = "SUCCESS", None, content[:800]
                            except Exception as exc:  # noqa: BLE001 - 工具异常必须回灌给 LLM，不伪造成功
                                content = _json({"ok": False, "error": "TOOL_EXECUTION_FAILED", "message": f"{type(exc).__name__}: {exc}"})
                                status, error, preview = "FAILED", "TOOL_EXECUTION_FAILED", content[:500]
                            elapsed_ms = round((time.perf_counter() - tool_started) * 1000.0, 2)
                    workflow_usage = state.pop("workflow_token_usage", None)
                    if isinstance(workflow_usage, dict) and workflow_usage:
                        commit_usage(workflow_usage)
                    ensure_budget()
                    raw_content = content
                    tool_ok = status == "SUCCESS"
                    tool_error = error
                    if tool_ok and isinstance(raw_content, str):
                        stripped = raw_content.strip()
                        if stripped.startswith("{"):
                            try:
                                parsed_content = json.loads(stripped)
                            except Exception:  # noqa: BLE001
                                parsed_content = None
                            if isinstance(parsed_content, dict) and parsed_content.get("ok") is False:
                                tool_ok = False
                                tool_error = str(parsed_content.get("error") or "TOOL_RETURNED_NOT_OK")
                    content, security_flags = self._screen_tool_content(name, raw_content)
                    state["tool_evidence"].append({"tool": name, "arguments": args, "result": content[:6000]})
                    plan_obj = state.get("plan") if isinstance(state.get("plan"), dict) else None
                    if plan_obj is not None and name in tool_map and precheck is None:
                        for pstep in plan_obj.get("steps") or []:
                            if pstep.get("tool") == name and pstep.get("status") == "planned":
                                pstep["status"] = "done" if tool_ok else "failed"
                                pstep["executedAtStep"] = step_index
                                break
                    trace_entry: dict[str, Any] = {
                        "step": step_index,
                        "tool": name,
                        "arguments": args,
                        "status": status,
                        "error": error,
                        "elapsedMs": elapsed_ms,
                        "resultPreview": preview,
                        "securityFlags": security_flags,
                        "toolOk": tool_ok,
                    }
                    if not tool_ok and tool_error:
                        trace_entry["toolError"] = tool_error
                    trace.append(trace_entry)
                    messages.append(ToolMessage(content=content, tool_call_id=call_id, name=name))
                    if not tool_ok:
                        state["pending_replan"] = {
                            "step": step_index,
                            "tool": name,
                            "arguments": args,
                            "error": tool_error,
                        }
                        plan_fallback = str(plan_obj.get("fallbackStrategy") or "").strip() if isinstance(plan_obj, dict) else ""
                        messages.append(
                            SystemMessage(
                                content=(
                                    f"上一步工具 {name} 失败或返回 ok=false（error={tool_error}）。请勿重复同一失败调用；"
                                    "先诊断原因：可改用只读查询（get_task_status/get_task_result_summary/diagnose_analysis_gap）或修正参数，"
                                    "必要时修订执行计划继续；若需要用户确认/补充信息或重规划预算已用尽，请如实说明原因与下一步。"
                                    + (f"原计划失败备选：{plan_fallback}" if plan_fallback else "")
                                )
                            )
                        )
            else:
                # 达到最大步数仍有工具调用：不再继续，最终文本按空处理
                final_text = final_text.strip()
        except AgentLoopStopped as exc:
            exc.token_usage = dict(token_usage)
            exc.tool_calls = executed_tools
            exc.steps = steps
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("agent tool loop aborted; returning partial outcome: %s: %s", type(exc).__name__, exc, exc_info=True)
            return AgentLoopOutcome(
                final_text="",
                pipeline_response=state["pipeline_response"],
                tool_trace=trace,
                llm_audit=self._audit(raw_output=None, token_usage=token_usage, steps=steps, status="FALLBACK_TO_DETERMINISTIC", fallback_reason=f"{type(exc).__name__}: {exc}"),
                steps=steps,
                tool_calls=executed_tools,
                token_usage=token_usage,
                reflections=reflections,
                verification=verification,
                plan=state.get("plan"),
                replans=list(state.get("replans") or []),
            )

        if not final_text and state["pipeline_response"] is not None:
            final_text = str(state["pipeline_response"].get("reply") or "")
        status = "PASSED" if final_text else "INCOMPLETE"
        audit = self._audit(raw_output=final_text or None, token_usage=token_usage, steps=steps, status=status, fallback_reason=None if final_text else "LOOP_MAX_STEPS_OR_EMPTY_FINAL")
        audit["fallbackUsed"] = bool(state.get("used_fallback"))
        if state.get("last_model"):
            audit["model"] = state["last_model"]
        return AgentLoopOutcome(
            final_text=final_text,
            pipeline_response=state["pipeline_response"],
            tool_trace=trace,
            llm_audit=audit,
            steps=steps,
            tool_calls=executed_tools,
            token_usage=token_usage,
            reflections=reflections,
            verification=verification,
            plan=state.get("plan"),
            replans=list(state.get("replans") or []),
        )


__all__ = ["AGENT_LOOP_PROMPT_VERSION", "AgentLoopOutcome", "AgentToolLoop"]
