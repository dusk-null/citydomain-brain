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
import re
import threading
import time
import uuid
from collections.abc import Iterator
from typing import Any

from app.agent.conversation.budget import AgentBudgetExceeded
from app.agent.conversation.builder import CONVERSATION_NODE_NAMES, build_conversation_workflow
from app.domain.events import utc_now_iso
from app.schemas.agent import AgentChatRequest, AgentChatResponse

logger = logging.getLogger(__name__)

# 与 frontend/src/api/agent.ts 的 AGENT_CHAT_STREAM_EVENTS 由契约测试逐项比对（本流不是任务 SSE）
AGENT_CHAT_STREAM_EVENTS: tuple[str, ...] = ("agent_progress", "agent_result", "agent_error")

_CONFIRM_COMMANDS = {
    "开始分析",
    "开始",
    "开始执行",
    "开始吧",
    "确认",
    "确认分析",
    "确认并开始",
    "可以开始",
    "执行",
    "运行",
    "start",
    "run",
}


def _is_confirm_text(text: str) -> bool:
    compact = (text or "").strip().lower().replace(" ", "").replace("\u3000", "")
    for char in (",", "，", "。", ".", "!", "！", "?", "？"):
        compact = compact.replace(char, "")
    return compact in _CONFIRM_COMMANDS


# 轻量寒暄：不走 LLM/高德/对话图，不改变会话草稿，给用户一个可操作的开场回复
_GREETINGS = {
    "hello", "hi", "hey", "hiya", "yo", "hello there", "hi there", "hey there", "greetings",
    "你好", "您好", "嗨", "哈喽", "嗨喽", "在吗", "在不在", "早上好", "下午好", "晚上好", "早安", "午安", "晚安",
    "hello你好", "你好hello", "hello你好！", "你好hello！",
}
_GREETING_REPLY = (
    "你好！我是城域智脑 CityDomain Brain，可以帮你做药店选址与覆盖分析。"
    "请告诉我：分析哪个区域（例如“深圳市南山区”“深圳大学附近 3 公里”，或先在地图绘制区域）、"
    "是否推荐新增药店（0–12 家，0 表示只分析现状）以及服务半径（默认 800 米）。"
    "例如：“分析深圳市南山区药店覆盖，推荐 3 家，服务半径 800 米”。"
    "我只会先解析并在地图上定位、回显参数；你点击「开始分析」或回复“开始分析”确认后，才会创建分析任务。"
)


def _is_small_talk(text: str) -> bool:
    compact = re.sub(r"[\s,，。.!！?？~～、]+", "", (text or "").strip().lower())
    # 统一去掉标点后再比较，兼容 “Hello!” “你好呀？” 等简单变体
    compact = compact.replace("呀", "").replace("啊", "") if compact in {"你好呀", "你好啊", "hello啊"} else compact
    for item in _GREETINGS:
        if compact == re.sub(r"[\s,，。.!！?？~～、]+", "", item.lower()):
            return True
    return False


class AgentChatService:
    def __init__(self, container: Any) -> None:
        self.container = container
        self._sessions: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()
        self.graph, self.nodes = build_conversation_workflow(container)

    # ---------------------------------------------------------------- session
    def _get_session(self, session_id: str) -> dict[str, Any]:
        with self._lock:
            stored = self._sessions.get(session_id)
            return copy.deepcopy(stored) if stored else {}

    def _save_session(
        self,
        session_id: str,
        draft: dict[str, Any],
        clarification_fields: list[str],
        last_message: str,
        *,
        last_task_id: str | None = None,
        clarification_rounds: int = 0,
        turn_audit: dict[str, Any] | None = None,
    ) -> None:
        with self._lock:
            previous = self._sessions.get(session_id) or {}
            previous_audit = previous.get("turnAuditLog") if isinstance(previous.get("turnAuditLog"), list) else []
            audit_log = [*previous_audit[-49:], copy.deepcopy(turn_audit)] if turn_audit else list(previous_audit)
            self._sessions[session_id] = {
                "draft": copy.deepcopy(draft),
                "clarificationFields": list(clarification_fields),
                "lastMessage": last_message,
                "lastTaskId": last_task_id or previous.get("lastTaskId"),
                "updatedAt": draft.get("updatedAt") or utc_now_iso(),
                "turnCount": int(previous.get("turnCount", 0)) + 1,
                "clarificationRounds": max(0, int(clarification_rounds)),
                # 阶段 7：会话内存对话回合审计（保留最近 50 轮；重启丢失；含 LLM 元数据/预算/任务结果）
                "turnAuditLog": audit_log,
            }

    def get_session_audit(self, session_id: str) -> dict[str, Any]:
        """会话回合审计（内存 MVP）：返回最近 turns（含 rawOutput 等 LLM 元数据），无会话时 count=0。"""
        with self._lock:
            session = copy.deepcopy(self._sessions.get(session_id) or {})
        turns = list(session.get("turnAuditLog") or [])
        return {
            "sessionId": session_id,
            "count": len(turns),
            "turnCount": int(session.get("turnCount", 0)),
            "lastTaskId": session.get("lastTaskId"),
            "turns": turns,
        }

    # ---------------------------------------------------------- turn plumbing
    def _prepare_turn(self, req: AgentChatRequest) -> dict[str, Any]:
        session_id = (req.session_id or "").strip() or f"session_{uuid.uuid4().hex[:12]}"
        turn_id = f"turn_{uuid.uuid4().hex[:12]}"
        updated_at = utc_now_iso()
        prompt = (req.message or "").strip()
        previous = self._get_session(session_id)
        previous_draft = previous.get("draft") if isinstance(previous.get("draft"), dict) else {}
        previous_last_message = str(previous.get("lastMessage") or "").strip()
        ctx = req.context
        # 阶段 2：确认回合（按钮 confirm=true 或“开始分析/确认/执行”文本）不重新调用 LLM
        confirmation_requested = bool(req.confirm) or (_is_confirm_text(prompt) and bool(previous_draft))
        if ctx is not None:
            context_parameters = {
                name: {"value": entry.value, "source": entry.source or "LLM_PARSED"}
                for name, entry in ctx.parameters.items()
                if entry.value is not None
            }
            context_region_id = ctx.regionId
            clarification_fields = list(ctx.clarificationFields)
            if confirmation_requested:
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
            if confirmation_requested:
                base_region_id = previous_draft.get("regionId") or req.current_region_id
            else:
                base_region_id = req.current_region_id or previous_draft.get("regionId")

        started_monotonic = time.monotonic()
        timeout_seconds = max(0.05, float(getattr(self.container.settings, "agent_turn_timeout_seconds", 60.0)))
        deadline_monotonic = started_monotonic + timeout_seconds
        initial_state: dict[str, Any] = {
            "session_id": session_id,
            "turn_id": turn_id,
            "user_message": prompt,
            "current_region_id": req.current_region_id,
            "context_region_id": context_region_id,
            "base_region_id": base_region_id,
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
            "previous_last_message": previous_last_message,
            "confirmation_requested": confirmation_requested,
            "previous_clarification_rounds": int(previous.get("clarificationRounds", 0)),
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
        settings = self.container.settings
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
        if supported:
            draft = dict(final.get("draft") or {})
            draft["updatedAt"] = updated_at
            final["draft"] = draft
            if confirmation_requested and previous_last_message:
                last_message = previous_last_message
            else:
                last_message = prompt or previous_last_message or "分析当前区域药店覆盖情况"
            previous_rounds = int(prepared.get("previous_clarification_rounds") or 0)
            new_rounds = previous_rounds + 1 if bool(final.get("awaiting_clarification", False)) else 0
            self._save_session(
                session_id,
                draft,
                [str(field.get("parameterName")) for field in clarifications if field.get("parameterName")],
                last_message,
                last_task_id=task_created.get("taskId") if task_created else None,
                clarification_rounds=new_rounds,
                turn_audit=turn_audit,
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
            "draft": final.get("draft"),
            "uiEvents": list(final.get("ui_events") or []),
            "skillCalls": list(final.get("skill_calls") or []),
            "taskCreated": task_created,
            "plannedSkills": list(final.get("planned_skills") or []),
            "capabilityPlan": final.get("capability_plan") or {},
            "workflow": {
                "graph": "agent_conversation",
                "nodes": list(CONVERSATION_NODE_NAMES),
                "parseSource": final.get("parse_source"),
                "warnings": warnings,
            },
            "updatedAt": updated_at,
            "budget": budget,
            "turnAudit": turn_audit,
        }
        # 用公开 Pydantic schema 再校验一次返回结构（避免状态字段名/枚举序列化漂移）
        return AgentChatResponse.model_validate(data).model_dump(mode="json")

    # ------------------------------------------------------- failure helpers
    def _precheck_budget(self, prepared: dict[str, Any]) -> tuple[str, str] | None:
        """每轮澄清轮次上限：确认动作不受限（用户可手动补齐后确认）；超限显式失败而非无限追问。"""
        if prepared.get("confirmation_requested"):
            return None
        limit = int(getattr(self.container.settings, "agent_max_clarification_rounds", 6))
        previous_rounds = int(prepared.get("previous_clarification_rounds") or 0)
        if limit > 0 and previous_rounds >= limit:
            return (
                "CLARIFICATION_LIMIT_EXCEEDED",
                f"澄清轮次已达上限（{limit} 轮），已停止继续自动解析；请手动在确认卡/参数设置中补充后点击开始分析，或新建会话重新描述需求。",
            )
        return None

    def _error_response(
        self,
        prepared: dict[str, Any],
        code: str,
        message: str,
        *,
        task_created: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """构造可被 AgentChatResponse 校验的显式失败响应；仅在 task_created 确实存在时接受该任务（不伪造）。"""
        settings = self.container.settings
        supported = bool(task_created)
        events: list[dict[str, Any]] = []
        if task_created:
            events.append({"type": "task_created", "data": task_created})
        events.extend(
            [
                {"type": "error_card", "data": {"code": code, "message": message}},
                {"type": "agent_text", "data": {"text": message}},
            ]
        )
        data: dict[str, Any] = {
            "sessionId": prepared["session_id"],
            "turnId": prepared["turn_id"],
            "reply": message,
            "supported": supported,
            "parseSource": "ERROR",
            "warning": message,
            "warnings": [message],
            "regionIntent": {},
            "regionResolved": None,
            "regionError": None,
            "needsRegion": False,
            "parameters": {},
            "parameterCatalog": [],
            "clarifications": [],
            "needsClarification": False,
            "canConfirm": False,
            "draft": None,
            "uiEvents": events,
            "skillCalls": [],
            "taskCreated": task_created,
            "plannedSkills": [],
            "capabilityPlan": {},
            "workflow": {
                "graph": "agent_conversation",
                "nodes": list(CONVERSATION_NODE_NAMES),
                "parseSource": "ERROR",
                "warnings": [message],
            },
            "updatedAt": prepared["updated_at"],
            "budget": {
                "elapsedMs": round(max(0.0, time.monotonic() - float(prepared.get("started_monotonic") or time.monotonic())) * 1000.0, 1),
                "maxElapsedSeconds": float(getattr(settings, "agent_turn_timeout_seconds", 60.0)),
                "tokenUsage": {},
                "maxTokensPerTurn": int(getattr(settings, "agent_max_tokens_per_turn", 8000)),
                "toolCallsUsed": 0,
                "maxToolCalls": int(getattr(settings, "agent_max_tool_calls", 4)),
                "clarificationRounds": int(prepared.get("previous_clarification_rounds") or 0),
                "maxClarificationRounds": int(getattr(settings, "agent_max_clarification_rounds", 6)),
                "errorCode": code,
            },
        }
        return AgentChatResponse.model_validate(data).model_dump(mode="json")

    def _small_talk_response(self, prepared: dict[str, Any]) -> dict[str, Any]:
        """寒暄/问候：直接友好回应，不调用 LLM/高德、不进入对话图、不修改既有会话草稿、不创建任务。"""
        settings = self.container.settings
        elapsed_ms = round(max(0.0, time.monotonic() - float(prepared.get("started_monotonic") or time.monotonic())) * 1000.0, 1)
        budget = {
            "elapsedMs": elapsed_ms,
            "maxElapsedSeconds": float(getattr(settings, "agent_turn_timeout_seconds", 60.0)),
            "tokenUsage": {},
            "maxTokensPerTurn": int(getattr(settings, "agent_max_tokens_per_turn", 8000)),
            "toolCallsUsed": 0,
            "maxToolCalls": int(getattr(settings, "agent_max_tool_calls", 4)),
            "clarificationRounds": int(prepared.get("previous_clarification_rounds") or 0),
            "maxClarificationRounds": int(getattr(settings, "agent_max_clarification_rounds", 6)),
        }
        turn_audit = {
            "turnId": prepared["turn_id"],
            "at": prepared["updated_at"],
            "parseSource": "SMALL_TALK",
            "llm": {
                "source": "SMALL_TALK",
                "skipped": True,
                "model": None,
                "temperature": None,
                "seed": None,
                "promptVersion": None,
                "rawOutput": None,
                "tokenUsage": {},
                "attempts": 0,
                "fallbackReason": None,
                "validation": {"status": "SKIPPED", "errors": []},
            },
            "budget": budget,
            "needsClarification": False,
            "needsRegion": False,
            "taskCreated": None,
        }
        data: dict[str, Any] = {
            "sessionId": prepared["session_id"],
            "turnId": prepared["turn_id"],
            "reply": _GREETING_REPLY,
            "supported": True,
            "parseSource": "SMALL_TALK",
            "warning": None,
            "warnings": [],
            "regionIntent": {},
            "regionResolved": None,
            "regionError": None,
            "needsRegion": False,
            "parameters": {},
            "parameterCatalog": [],
            "clarifications": [],
            "needsClarification": False,
            "canConfirm": False,
            "draft": None,
            "uiEvents": [{"type": "agent_text", "data": {"text": _GREETING_REPLY}}],
            "skillCalls": [],
            "taskCreated": None,
            "plannedSkills": [],
            "capabilityPlan": {},
            "workflow": {
                "graph": "agent_conversation",
                "nodes": list(CONVERSATION_NODE_NAMES),
                "parseSource": "SMALL_TALK",
                "warnings": [],
            },
            "updatedAt": prepared["updated_at"],
            "budget": budget,
            "turnAudit": turn_audit,
        }
        return AgentChatResponse.model_validate(data).model_dump(mode="json")

    # ------------------------------------------------------------------ chat
    def chat(self, req: AgentChatRequest) -> dict[str, Any]:
        prepared = self._prepare_turn(req)
        if not prepared["confirmation_requested"] and _is_small_talk(prepared["prompt"]):
            return self._small_talk_response(prepared)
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

    # ----------------------------------------------------------- chat streaming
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
        if not prepared["confirmation_requested"] and _is_small_talk(prepared["prompt"]):
            yield self._sse("agent_progress", {"sessionId": session_id, "turnId": turn_id, "node": "start", "status": "started"})
            yield self._sse("agent_result", self._small_talk_response(prepared))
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


__all__ = ["AGENT_CHAT_STREAM_EVENTS", "AgentChatService"]
