"""Agent 会话用例（POST /api/v1/agent/chat 与 /agent/chat/stream，阶段 5）。

LangGraph ``agent_conversation``：
parse_intent → extract_parameters → resolve_region_intent → resolve_parameters → validate_parameters
→ check_clarification →(仅确认且校验通过)→ plan_capabilities → execute_tools。

- 普通消息只解析/定位/回显参数，返回 confirmation_required，**不创建任务**。
- 用户确认（confirm=true 或“开始分析/确认/执行”消息）复用同一会话草稿，经 Planner 白名单选择
  task.create_analysis Skill，Skill 仅调用 TaskService.create_task；实际 GIS/候选/优化由既有
  任务执行图在后台执行，阶段进度走任务 SSE，结果通过既有 /tasks/:id/result 等接口提供。
- 多轮上下文：按 sessionId 保存上轮完整 draft（内存 MVP，单 Worker）；前端也可回传 context。
- 区域解析通过白名单 SkillRegistry（region.resolve_*）+ RegionService；参数沿用同一参数治理。
- **阶段 5 流式**：`chat_stream` 用 LangGraph `graph.stream(stream_mode="updates")` 逐节点产出
  ``agent_progress`` SSE，最终产出 ``agent_result``（与同步 /agent/chat 相同的完整响应体）；
  执行异常产出 ``agent_error``；一次响应结束后关闭流，不重放/不落库。旧 `/agent/chat` 同步接口保留。
"""

from __future__ import annotations

import copy
import json
import logging
import time
import uuid
from collections.abc import Iterator
from typing import Any

from app.application.agent_budget import AgentBudgetExceeded, AgentLoopStopped
from app.application.agent_chat_intents import (
    _PENDING_CANCEL_RE as _PENDING_CANCEL_RE,
)
from app.application.agent_chat_intents import (
    _extract_pending_correction as _extract_pending_correction,
)
from app.application.agent_chat_intents import (
    _is_confirm_text as _is_confirm_text,
)
from app.application.agent_chat_intents import (
    _is_meta_question,
    _is_small_talk,
    _looks_like_draft_followup,
    _message_has_analysis_hint,
)
from app.application.agent_chat_intents import (
    _looks_like_new_analysis as _looks_like_new_analysis,
)
from app.application.agent_chat_intents import (
    _looks_like_non_location_chat as _looks_like_non_location_chat,
)
from app.application.agent_chat_map import AgentChatMapMixin
from app.application.agent_chat_replies import AgentChatRepliesMixin
from app.application.agent_draft_fingerprint import draft_fingerprint
from app.application.agent_draft_updates import detect_draft_update
from app.application.agent_dto import AgentChatRequest, AgentChatResponse
from app.application.agent_session_service import AgentSessionService
from app.application.agent_short_term import (
    DEFAULT_KEEP_RECENT_MESSAGES,
    DEFAULT_SUMMARY_MAX_CHARS,
    compose_short_term_history,
)
from app.application.location_context_service import requires_real_browser_gps
from app.application.map_location_service import (
    MapLocationService,
    parse_map_location_command,
)
from app.application.ports import (
    AgentConversationWorkflowPort,
    AgentLoopOutcomePort,
    AgentToolLoopPort,
    ConversationalGatePort,
    MapLocationIntentClassifierPort,
)
from app.core.config import Settings
from app.domain.events import utc_now_iso
from app.domain.parsing import extract_implicit_location_range

logger = logging.getLogger(__name__)

AGENT_CHAT_STREAM_EVENTS: tuple[str, ...] = ("agent_progress", "agent_result", "agent_error")

class AgentChatService(AgentChatMapMixin, AgentChatRepliesMixin):
    def __init__(
        self,
        *,
        settings: Settings,
        session_service: AgentSessionService,
        conversation_workflow: AgentConversationWorkflowPort,
        conversation_node_names: tuple[str, ...],
        conversational_gate: ConversationalGatePort,
        tool_loop: AgentToolLoopPort,
        map_location: MapLocationService | None = None,
        map_location_intent: MapLocationIntentClassifierPort | None = None,
    ) -> None:
        self.settings = settings
        self.sessions = session_service
        self.graph = conversation_workflow
        self._conversation_node_names = conversation_node_names
        self.chat_gate = conversational_gate
        self.agent_loop = tool_loop
        self.map_location = map_location
        self.map_location_intent = map_location_intent

    def get_session_audit(self, session_id: str) -> dict[str, Any]:
        """会话回合审计（默认 SQLite 持久化）：返回最近 turns（含 rawOutput 等 LLM 元数据），无会话时 count=0。"""
        return self.sessions.get_session_audit(session_id)

    def get_session_history(self, session_id: str, *, limit: int = 20) -> dict[str, Any]:
        """工作台刷新恢复：最近对话消息 + 最近一回合审计（含 L4 plan/replans）。"""
        return self.sessions.get_session_history(session_id, limit=limit)

    # ---------------------------------------------------------- turn plumbing
    def _prepare_turn(self, req: AgentChatRequest) -> dict[str, Any]:
        session_id = (req.session_id or "").strip() or f"session_{uuid.uuid4().hex[:12]}"
        turn_id = f"turn_{uuid.uuid4().hex[:12]}"
        updated_at = utc_now_iso()
        prompt = (req.message or "").strip()
        previous = self.sessions.get_session(session_id)
        previous_draft = previous.get("draft") if isinstance(previous.get("draft"), dict) else {}
        previous_last_message = str(previous.get("lastMessage") or "").strip()
        ctx = req.context
        # 确认回合：HTTP 客户端 confirm=true/确认文本只是入口；最终是否接受由服务端待确认状态决定。
        requested_confirmation = bool(req.confirm) or _is_confirm_text(prompt)
        draft_update = detect_draft_update(prompt, previous_draft)
        draft_update_dict = draft_update.to_dict() if draft_update is not None else None
        implicit_location_range = extract_implicit_location_range(prompt) is not None
        map_location_command = None if (req.confirm or requested_confirmation) else parse_map_location_command(prompt)
        pending_map_interaction = self.sessions.get_active_map_pending(session_id)
        expired_map_interaction = None
        if pending_map_interaction is None:
            latest_map_pending = self.sessions.get_latest_map_pending(session_id)
            if (
                isinstance(latest_map_pending, dict)
                and latest_map_pending.get("status") == "EXPIRED"
                and not (previous_draft.get("regionId") or previous_draft.get("parameters"))
            ):
                expired_map_interaction = latest_map_pending
        manual_context_overrides = bool(ctx is not None and ctx.parameters)
        if ctx is not None:
            context_parameters = {
                name: {"value": entry.value, "source": entry.source or "LLM_PARSED"}
                for name, entry in ctx.parameters.items()
                if entry.value is not None
            }
            context_region_id = ctx.regionId
            clarification_fields = list(ctx.clarificationFields)
            if requested_confirmation:
                base_region_id = previous_draft.get("regionId") or req.current_region_id or ctx.regionId
            else:
                base_region_id = req.current_region_id or ctx.regionId or previous_draft.get("regionId")
        else:
            context_parameters = {
                name: dict(entry)
                for name, entry in ((previous_draft.get("parameters") or {}).items())
                if isinstance(entry, dict) and entry.get("value") is not None
            }
            context_region_id = previous_draft.get("regionId")
            clarification_fields = list(previous.get("clarificationFields") or [])
            if requested_confirmation:
                base_region_id = previous_draft.get("regionId") or req.current_region_id
            else:
                base_region_id = req.current_region_id or previous_draft.get("regionId")

        started_monotonic = time.monotonic()
        timeout_seconds = max(0.05, float(getattr(self.settings, "agent_turn_timeout_seconds", 60.0)))
        deadline_monotonic = started_monotonic + timeout_seconds
        previous_clarification_rounds = int(previous.get("clarificationRounds", 0))
        confirmation_requested = False
        confirmation_grant: dict[str, Any] | None = None
        confirmation_error: tuple[str, str] | None = None
        if requested_confirmation and draft_update is not None and draft_update.has_update:
            confirmation_error = (
                "CONFIRMATION_STALE",
                "确认请求不能同时修改草稿；请先单独发送参数/范围修改，核对新确认卡和新凭据后再确认。",
            )
        if requested_confirmation:
            if confirmation_error is None:
                consumed = self.sessions.consume_pending_confirmation(
                    session_id,
                    token=req.confirmation_token,
                    region_id=base_region_id,
                    request_fingerprint=draft_fingerprint(context_parameters, base_region_id),
                )
                if consumed.ok and consumed.grant is not None:
                    confirmation_requested = True
                    confirmation_grant = consumed.grant
                else:
                    confirmation_error = (
                        consumed.code or "CONFIRMATION_REQUIRED",
                        consumed.message or "确认失败，请重新提交需求生成新的确认卡后再确认。",
                    )
        if confirmation_error is not None:
            code, message = confirmation_error
            return {
                "session_id": session_id,
                "turn_id": turn_id,
                "updated_at": updated_at,
                "prompt": prompt,
                "memory_key": (getattr(req, "user_id", None) or "").strip() or session_id,
                "previous_last_message": previous_last_message,
                "confirmation_requested": False,
                "previous_clarification_rounds": previous_clarification_rounds,
                "started_monotonic": started_monotonic,
                "deadline_monotonic": deadline_monotonic,
                "confirmation_error": (code, message),
                "initial_state": {},
            }
        initial_state: dict[str, Any] = {
            "session_id": session_id,
            "turn_id": turn_id,
            "user_message": prompt,
            "current_region_id": req.current_region_id,
            "context_region_id": context_region_id,
            "base_region_id": base_region_id,
            "user_location": req.user_location.model_dump() if req.user_location else None,
            "location_context": req.location_context.model_dump() if req.location_context else None,
            "require_browser_gps": bool(req.require_browser_gps or requires_real_browser_gps(prompt)),
            "draft_update_intent": draft_update_dict,
            "context_region_intent": copy.deepcopy(previous_draft.get("regionIntent") or {}),
            "application_type": previous_draft.get("applicationType"),
            "context_parameters": context_parameters,
            "context_clarification_fields": clarification_fields,
            "updated_at": updated_at,
            "confirmation_requested": confirmation_requested,
            "auto_start_requested": False,
            "task_prompt": previous_last_message if confirmation_requested and previous_last_message else (prompt or previous_last_message or "分析当前区域药店覆盖情况"),
            "requested_data_mode": req.data_mode,
            # 阶段 6：耗时 / Token / 工具调用预算与每轮会话澄清轮次计数
            "turn_started_monotonic": started_monotonic,
            "deadline_monotonic": deadline_monotonic,
            "token_usage": {},
            "tool_calls_used": 0,
        }
        if confirmation_grant is not None:
            initial_state["confirmation_grant"] = confirmation_grant
        if confirmation_requested:
            # 已解析草稿直接复用当前 region（不再调用高德/llm）；未解析时沿用上次草稿里的区域意图（可能仍失败并澄清）
            if previous_draft.get("regionId"):
                initial_state["region_intent"] = {"type": "DRAWING_REFERENCE"}
            else:
                initial_state["region_intent"] = previous_draft.get("regionIntent") or {"type": "NONE"}
        return {
            "session_id": session_id,
            "turn_id": turn_id,
            "updated_at": updated_at,
            "prompt": prompt,
            "memory_key": (getattr(req, "user_id", None) or "").strip() or session_id,
            "previous_last_message": previous_last_message,
            "confirmation_requested": confirmation_requested,
            "previous_clarification_rounds": previous_clarification_rounds,
            "manual_context_overrides": manual_context_overrides,
            "map_location_command": map_location_command,
            "pending_map_interaction": pending_map_interaction,
            "expired_map_interaction": expired_map_interaction,
            "has_analysis_draft": bool(previous_draft.get("regionId") or previous_draft.get("parameters")),
            "draft_update": draft_update_dict,
            "has_implicit_location_range": implicit_location_range,
            "current_region_id": req.current_region_id,
            "started_monotonic": started_monotonic,
            "deadline_monotonic": deadline_monotonic,
            "initial_state": initial_state,
        }

    def _finalize_turn(self, final: dict[str, Any], prepared: dict[str, Any]) -> dict[str, Any]:
        session_id = prepared["session_id"]
        turn_id = prepared["turn_id"]
        updated_at = prepared["updated_at"]
        prompt = prepared["prompt"]
        previous_last_message = prepared["previous_last_message"]
        confirmation_requested = prepared["confirmation_requested"]
        supported = bool(final.get("supported", True))
        clarifications = list(final.get("clarifications") or [])
        task_created = final.get("task_created") if isinstance(final.get("task_created"), dict) else None
        settings = self.settings
        started = float(prepared.get("started_monotonic") or time.monotonic())
        awaiting_clarification = bool(final.get("awaiting_clarification", False))
        budget: dict[str, Any] = {
            "elapsedMs": round(max(0.0, time.monotonic() - started) * 1000.0, 1),
            "maxElapsedSeconds": float(getattr(settings, "agent_turn_timeout_seconds", 60.0)),
            "tokenUsage": dict(final.get("token_usage") or {}),
            "maxTokensPerTurn": int(getattr(settings, "agent_max_tokens_per_turn", 8000)),
            "toolCallsUsed": int(final.get("tool_calls_used") or 0),
            "maxToolCalls": int(getattr(settings, "agent_max_tool_calls", 4)),
            "clarificationRounds": int(prepared.get("previous_clarification_rounds") or 0) + (1 if awaiting_clarification else 0),
            "maxClarificationRounds": int(getattr(settings, "agent_max_clarification_rounds", 6)),
        }
        turn_audit: dict[str, Any] = {
            "turnId": turn_id,
            "at": updated_at,
            "parseSource": final.get("parse_source"),
            "llm": dict(final.get("llm_audit") or {}),
            "budget": budget,
            "needsClarification": awaiting_clarification,
            "needsRegion": bool(final.get("needs_region", False)),
            "taskCreated": task_created.get("taskId") if task_created else None,
        }
        confirmation_token: str | None = None
        if supported:
            draft = dict(final.get("draft") or {})
            draft["updatedAt"] = updated_at
            final["draft"] = draft
            pending_confirmation: dict[str, Any] | None = None
            if bool(final.get("can_confirm")) and draft.get("regionId"):
                confirmation_token = f"confirm_{uuid.uuid4().hex}"
                pending_confirmation = {
                    "token": confirmation_token,
                    "regionId": str(draft.get("regionId")),
                    "draftFingerprint": draft_fingerprint(
                        draft.get("parameters") if isinstance(draft.get("parameters"), dict) else {},
                        str(draft.get("regionId") or ""),
                    ),
                    "createdAt": updated_at,
                    "expiresAt": time.time() + max(30.0, float(getattr(settings, "agent_confirmation_ttl_seconds", 600.0))),
                }
            if confirmation_requested and previous_last_message:
                last_message = previous_last_message
            else:
                last_message = prompt or previous_last_message or "分析当前区域药店覆盖情况"
            previous_rounds = int(prepared.get("previous_clarification_rounds") or 0)
            new_rounds = previous_rounds + 1 if bool(final.get("awaiting_clarification", False)) else 0
            self.sessions.save_session(
                session_id,
                draft,
                [str(field.get("parameterName")) for field in clarifications if field.get("parameterName")],
                last_message,
                last_task_id=task_created.get("taskId") if task_created else None,
                clarification_rounds=new_rounds,
                turn_audit=turn_audit,
                pending_confirmation=pending_confirmation,
            )
        else:
            # 不支持/错误回合不覆盖会话里已有的有效草稿
            final["draft"] = None
        warnings = list(final.get("warnings") or [])
        data: dict[str, Any] = {
            "sessionId": session_id,
            "turnId": turn_id,
            "reply": str(final.get("reply") or ""),
            "supported": supported,
            "parseSource": final.get("parse_source"),
            "warning": final.get("parse_warning"),
            "warnings": warnings,
            "regionIntent": final.get("region_intent") or {},
            "regionResolved": final.get("region_resolved"),
            "regionError": final.get("region_error"),
            "needsRegion": bool(final.get("needs_region", False)),
            "parameters": final.get("parameter_values") or {},
            "parameterCatalog": final.get("parameter_catalog") or [],
            "clarifications": clarifications,
            "needsClarification": bool(final.get("awaiting_clarification", False)),
            "canConfirm": bool(final.get("can_confirm", False)),
            "confirmationToken": confirmation_token if supported else None,
            "draft": final.get("draft"),
            "uiEvents": list(final.get("ui_events") or []),
            "skillCalls": list(final.get("skill_calls") or []),
            "taskCreated": task_created,
            "plannedSkills": list(final.get("planned_skills") or []),
            "capabilityPlan": final.get("capability_plan") or {},
            "workflow": {
                "graph": "agent_conversation",
                "nodes": list(self._conversation_node_names),
                "parseSource": final.get("parse_source"),
                "warnings": warnings,
            },
            "updatedAt": updated_at,
            "budget": budget,
            "turnAudit": turn_audit,
        }
        # 用公开 Pydantic schema 再校验一次返回结构（避免状态字段名/枚举序列化漂移）
        response = AgentChatResponse.model_validate(data).model_dump(mode="json")
        # 分析/规划回合也写入短期对话历史（仅上下文；不影响草稿/确认等权威状态）
        if supported and prompt:
            self.sessions.append_chat_history(session_id, prompt, response.get("reply") or "")
        return response

    # ------------------------------------------------------- failure helpers
    def _precheck_budget(self, prepared: dict[str, Any]) -> tuple[str, str] | None:
        """每轮澄清轮次上限：确认动作不受限（用户可手动补齐后确认）；超限显式失败而非无限追问。"""
        if prepared.get("confirmation_requested") or prepared.get("manual_context_overrides"):
            return None
        limit = int(getattr(self.settings, "agent_max_clarification_rounds", 6))
        previous_rounds = int(prepared.get("previous_clarification_rounds") or 0)
        if limit > 0 and previous_rounds >= limit:
            return (
                "CLARIFICATION_LIMIT_EXCEEDED",
                f"澄清轮次已达上限（{limit} 轮），已停止继续自动解析；请手动在确认卡/参数设置中补充后点击开始分析，或新建会话重新描述需求。",
            )
        return None

    def _should_use_agent_loop(self, prepared: dict[str, Any]) -> bool:
        """分析/任务查询类请求交给 LLM 自主选工具；闲聊/元问题仍走对话入口。"""
        if not self.agent_loop.available or prepared.get("confirmation_requested"):
            return False
        prompt = str(prepared.get("prompt") or "").strip()
        if not prompt or _is_small_talk(prompt) or _is_meta_question(prompt):
            return False
        lowered = prompt.lower()
        if _message_has_analysis_hint(prompt) or any(hint in lowered for hint in self._LOOP_QUERY_HINTS):
            return True
        session = self.sessions.get_session(prepared["session_id"])
        return bool(session.get("draft") and _looks_like_draft_followup(prompt))

    def _loop_session_context(self, session: dict[str, Any]) -> str:
        draft = session.get("draft") if isinstance(session.get("draft"), dict) else {}
        region = (draft.get("regionResolved") or {}) if isinstance(draft.get("regionResolved"), dict) else {}
        parts = [
            f"lastTaskId={session.get('lastTaskId')}",
            f"hasDraft={bool(draft)}",
            f"lastMessage={str(session.get('lastMessage') or '')[:120]}",
        ]
        if region:
            parts.append(f"draftRegionId={region.get('regionId')}")
            parts.append(f"draftRegionName={region.get('name') or region.get('formattedAddress')}")
            parts.append(f"draftRegionType={region.get('regionType')}")
            if region.get("radiusMeters") is not None:
                parts.append(f"draftRegionRadiusMeters={region.get('radiusMeters')}")
            if region.get("areaSquareMeters") is not None:
                parts.append(f"draftRegionAreaSquareMeters={region.get('areaSquareMeters')}")
            if isinstance(region.get("centroid"), list) and len(region["centroid"]) >= 2:
                parts.append(f"draftRegionCentroidWGS84={region['centroid'][0]},{region['centroid'][1]}")
        if isinstance(draft.get("parameters"), dict):
            params = {
                k: v.get("value")
                for k, v in draft["parameters"].items()
                if isinstance(v, dict) and v.get("value") is not None
            }
            if params:
                parts.append("draftParameters=" + json.dumps(params, ensure_ascii=False))
        return "; ".join(parts)

    @staticmethod
    def _attach_agent_loop(response: dict[str, Any], outcome: AgentLoopOutcomePort) -> None:
        plan = copy.deepcopy(getattr(outcome, "plan", None))
        replans = copy.deepcopy(list(getattr(outcome, "replans", []) or []))
        trace = {
            "traceVersion": outcome.llm_audit.get("promptVersion") or "agent_loop_v3.2.0",
            "steps": outcome.steps,
            "toolCalls": outcome.tool_calls,
            "reflections": outcome.reflections,
            "status": outcome.llm_audit.get("validation", {}).get("status"),
            "fallbackReason": outcome.llm_audit.get("fallbackReason"),
            "calls": outcome.tool_trace,
            "llm": outcome.llm_audit,
            "verification": outcome.verification,
            "plan": plan,
            "replans": replans,
            "replanCount": len(replans),
        }
        turn_audit = response.setdefault("turnAudit", {})
        turn_audit["agentLoop"] = trace
        usage = dict(outcome.token_usage or {})
        for budget in (response.get("budget"), turn_audit.get("budget")):
            if isinstance(budget, dict):
                budget["loopToolCalls"] = outcome.tool_calls
                budget["loopSteps"] = outcome.steps
                # ToolLoop 的用量已包含 loop 内模型 + verifier + workflow 工具内模型；直接作为本轮实际用量。
                if usage:
                    budget["tokenUsage"] = dict(usage)

    def _try_agent_loop(self, prepared: dict[str, Any], *, cancel_check: Any | None = None) -> dict[str, Any] | None:
        """阶段 21：LLM 自主 tool-calling 多步循环；失败/无结果返回 None 交回确定性流程兜底。"""
        if not self.agent_loop.available:
            return None
        session = self.sessions.get_session(prepared["session_id"])
        history = compose_short_term_history(
            session,
            keep_recent=int(getattr(self.settings, "agent_short_term_keep_recent_messages", DEFAULT_KEEP_RECENT_MESSAGES) or DEFAULT_KEEP_RECENT_MESSAGES),
            summary_max_chars=int(getattr(self.settings, "agent_short_term_summary_max_chars", DEFAULT_SUMMARY_MAX_CHARS) or DEFAULT_SUMMARY_MAX_CHARS),
        )
        memory_key = str(prepared.get("memory_key") or prepared["session_id"])
        memory = self.sessions.get_agent_memory(memory_key)
        loop_context = self._loop_session_context(session)
        requested_region_id = str((prepared.get("initial_state") or {}).get("current_region_id") or "").strip()
        if requested_region_id:
            loop_context += (
                f"; currentTurnSelectedRegionId={requested_region_id}"
                "（本回合前端地图最新选中的区域，优先于旧 draftRegionId；"
                "该场景直接调用 analysis_run_workflow 且不要传 region_id）"
            )
        if memory.get("preferences"):
            loop_context += "; longTermPreferences=" + json.dumps(memory["preferences"], ensure_ascii=False)

        def run_workflow(region_id: str | None = None) -> dict[str, Any]:
            if region_id:
                # 阶段 24：LLM 直接调用 Region Skill 后，把 regionId 作为后续分析工作流的区域覆盖，
                # 走既有 region.use_current_drawing Skill 校验存在性；不重复地理编码、不绕过 SkillRegistry。
                override = copy.deepcopy(prepared)
                state_override = override["initial_state"]
                state_override["base_region_id"] = region_id
                state_override["context_region_id"] = region_id
                state_override["current_region_id"] = region_id
                state_override["region_intent"] = {"type": "DRAWING_REFERENCE"}
                state_override["region_override_id"] = region_id
                return self._run_deterministic_chat(override)
            return self._run_deterministic_chat(prepared)

        try:
            outcome = self.agent_loop.run(
                prompt=str(prepared.get("prompt") or ""),
                history=history,
                session_context=loop_context,
                run_workflow=run_workflow,
                memory_key=memory_key,
                budget_state=prepared.get("initial_state"),
                cancel_check=cancel_check,
            )
        except AgentLoopStopped:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("LLM agent tool loop failed; falling back to deterministic workflow")
            return None
        if outcome is None:
            return None
        if outcome.pipeline_response is not None:
            response = copy.deepcopy(outcome.pipeline_response)
            self._attach_agent_loop(response, outcome)
            self.sessions.save_turn_audit(prepared["session_id"], response.get("turnAudit"))
            return response
        final_text = (outcome.final_text or "").strip()
        if not final_text:
            if not outcome.tool_trace:
                return None
            final_text = "我已经调用了任务工具，但本轮没有拿到模型生成的最终回复；请稍后重试，或直接告诉我任务 ID 再查一次。"
        response = self._small_talk_response(
            prepared, reply=final_text, parse_source="LLM_AGENT", llm_audit=outcome.llm_audit
        )
        self.sessions.append_chat_history(prepared["session_id"], prepared.get("prompt") or "", response["reply"])
        self._attach_agent_loop(response, outcome)
        self.sessions.save_turn_audit(prepared["session_id"], response.get("turnAudit"))
        return response

    def _run_deterministic_chat(self, prepared: dict[str, Any]) -> dict[str, Any]:
        """原确定性 LangGraph 工作流（也是 LLM tool loop 的 analysis_run_workflow 工具）。"""
        blocked = self._precheck_budget(prepared)
        if blocked:
            return self._error_response(prepared, blocked[0], blocked[1])
        final: dict[str, Any] | None = None
        try:
            final = self.graph.invoke(prepared["initial_state"])
        except AgentBudgetExceeded as exc:
            logger.warning("Agent chat budget exceeded session=%s code=%s", prepared["session_id"], exc.code)
            return self._error_response(prepared, exc.code, exc.message)
        except Exception:  # noqa: BLE001
            logger.exception("Agent chat execution failed session=%s", prepared["session_id"])
            return self._error_response(
                prepared,
                "AGENT_EXECUTION_FAILED",
                "Agent 对话执行失败，未完成解析/确认；未确认前不会创建任务，请稍后重试。",
            )
        try:
            # 非法 State（不可 JSON 序列化）/ 最终响应 schema 校验失败：不伪装成功，返回显式 error_card
            json.dumps(final, ensure_ascii=False)
            return self._finalize_turn(final, prepared)
        except Exception:  # noqa: BLE001
            logger.exception("Agent chat state invalid/unserializable session=%s", prepared["session_id"])
            task_created = final.get("task_created") if isinstance(final, dict) and isinstance(final.get("task_created"), dict) else None
            return self._error_response(
                prepared,
                "AGENT_STATE_INVALID",
                "Agent 对话状态校验失败，未能返回完整结果；请重试。" + (f"任务 {task_created.get('taskId')} 已创建，请前往任务页查看。" if task_created else ""),
                task_created=task_created,
            )

    def chat(self, req: AgentChatRequest) -> dict[str, Any]:
        prepared = self._prepare_turn(req)
        confirmation_error = prepared.get("confirmation_error")
        if confirmation_error:
            return self._error_response(prepared, confirmation_error[0], confirmation_error[1])
        pending_response = self._resolve_pending_map_turn(prepared)
        if pending_response is not None:
            return pending_response
        if prepared.get("map_location_command"):
            return self._map_location_response(prepared, prepared["map_location_command"])
        fallback = self._try_map_location_fallback(prepared)
        if fallback is not None:
            return fallback
        draft_update = prepared.get("draft_update")
        draft_preflight = self._preflight_draft_update(prepared)
        if draft_preflight is not None:
            return draft_preflight
        deterministic_draft_turn = draft_update is not None or bool(prepared.get("has_implicit_location_range"))
        if not deterministic_draft_turn and self._should_use_agent_loop(prepared):
            try:
                loop_response = self._try_agent_loop(prepared)
            except AgentLoopStopped as exc:
                return self._error_response(
                    prepared,
                    exc.code,
                    exc.message,
                    token_usage=getattr(exc, "token_usage", None),
                    tool_calls_used=int(getattr(exc, "tool_calls", 0) or 0),
                )
            if loop_response is not None:
                return loop_response
        conversational = None if deterministic_draft_turn else self._try_conversational_reply(prepared)
        if conversational is not None:
            return conversational
        return self._run_deterministic_chat(prepared)

    @staticmethod
    def _sse(event_type: str, data: dict[str, Any]) -> str:
        return f"event: {event_type}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"

    def chat_stream(self, req: AgentChatRequest) -> Iterator[str]:
        """同步生成器交给 FastAPI StreamingResponse（在线程池迭代）：逐节点 agent_progress + 最终 agent_result。

        预算超限/执行异常/状态校验失败 -> `agent_error` 失败事件（不发送 agent_result，不伪装成功）。
        """
        try:
            prepared = self._prepare_turn(req)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Agent chat stream preparation failed")
            yield self._sse("agent_error", {"code": "AGENT_EXECUTION_FAILED", "message": f"Agent 对话初始化失败：{type(exc).__name__}"})
            return
        session_id = prepared["session_id"]
        turn_id = prepared["turn_id"]
        confirmation_error = prepared.get("confirmation_error")
        if confirmation_error:
            yield self._sse("agent_error", {"sessionId": session_id, "turnId": turn_id, "code": confirmation_error[0], "message": confirmation_error[1]})
            return
        pending_response = self._resolve_pending_map_turn(prepared)
        if pending_response is not None:
            yield self._sse("agent_progress", {"sessionId": session_id, "turnId": turn_id, "node": "map_location_pending", "status": "started"})
            yield self._sse("agent_result", pending_response)
            return
        if prepared.get("map_location_command"):
            yield self._sse("agent_progress", {"sessionId": session_id, "turnId": turn_id, "node": "map_location", "status": "started"})
            yield self._sse("agent_result", self._map_location_response(prepared, prepared["map_location_command"]))
            return
        fallback = self._try_map_location_fallback(prepared)
        if fallback is not None:
            yield self._sse("agent_progress", {"sessionId": session_id, "turnId": turn_id, "node": "map_location", "status": "started"})
            yield self._sse("agent_result", fallback)
            return
        draft_update = prepared.get("draft_update")
        draft_preflight = self._preflight_draft_update(prepared)
        if draft_preflight is not None:
            yield self._sse("agent_progress", {"sessionId": session_id, "turnId": turn_id, "node": "draft_update", "status": "started"})
            yield self._sse("agent_result", draft_preflight)
            return
        deterministic_draft_turn = draft_update is not None or bool(prepared.get("has_implicit_location_range"))
        if not deterministic_draft_turn and self._should_use_agent_loop(prepared):
            try:
                loop_response = self._try_agent_loop(prepared)
            except AgentLoopStopped as exc:
                logger.warning("Agent chat stream loop stopped session=%s code=%s tokenUsage=%s", session_id, exc.code, getattr(exc, "token_usage", {}))
                yield self._sse("agent_error", {"sessionId": session_id, "turnId": turn_id, "code": exc.code, "message": exc.message})
                return
            if loop_response is not None:
                yield self._sse("agent_progress", {"sessionId": session_id, "turnId": turn_id, "node": "start", "status": "started"})
                yield self._sse("agent_result", loop_response)
                return
        conversational = None if deterministic_draft_turn else self._try_conversational_reply(prepared)
        if conversational is not None:
            yield self._sse("agent_progress", {"sessionId": session_id, "turnId": turn_id, "node": "start", "status": "started"})
            yield self._sse("agent_result", conversational)
            return
        blocked = self._precheck_budget(prepared)
        if blocked:
            yield self._sse("agent_error", {"sessionId": session_id, "turnId": turn_id, "code": blocked[0], "message": blocked[1]})
            return
        yield self._sse("agent_progress", {"sessionId": session_id, "turnId": turn_id, "node": "start", "status": "started"})
        final_state = dict(prepared["initial_state"])
        try:
            for chunk in self.graph.stream(prepared["initial_state"], stream_mode="updates"):
                for node, update in (chunk or {}).items():
                    if node.startswith("__"):
                        continue
                    if isinstance(update, dict):
                        final_state.update(update)
                    yield self._sse("agent_progress", {"sessionId": session_id, "turnId": turn_id, "node": node, "status": "completed"})
        except AgentBudgetExceeded as exc:
            logger.warning("Agent chat stream budget exceeded session=%s code=%s", session_id, exc.code)
            yield self._sse("agent_error", {"sessionId": session_id, "turnId": turn_id, "code": exc.code, "message": exc.message})
            return
        except Exception:  # noqa: BLE001
            logger.exception("Agent chat stream failed session=%s", session_id)
            yield self._sse("agent_error", {"sessionId": session_id, "turnId": turn_id, "code": "AGENT_EXECUTION_FAILED", "message": "Agent 对话流执行失败，请重试或查看后端日志"})
            return
        try:
            json.dumps(final_state, ensure_ascii=False)
            response = self._finalize_turn(final_state, prepared)
        except Exception:  # noqa: BLE001
            logger.exception("Agent chat stream state invalid/unserializable session=%s", session_id)
            yield self._sse("agent_error", {"sessionId": session_id, "turnId": turn_id, "code": "AGENT_STATE_INVALID", "message": "Agent 对话状态校验失败，未能返回最终结果；请重试。"})
            return
        yield self._sse("agent_result", response)


__all__ = ["AgentChatService"]
