"""Agent 对话的通用错误响应、寒暄与元问题快速回复（从 AgentChatService 按职责拆出）。"""

from __future__ import annotations

import logging
import time
from typing import Any

from app.application.agent_chat_intents import (
    _GREETING_REPLY,
    _LLM_UNAVAILABLE_CHAT_REPLY,
    _META_REPLY,
    _is_meta_question,
    _is_small_talk,
    _looks_like_draft_followup,
    _message_has_analysis_hint,
)
from app.application.agent_dto import AgentChatResponse
from app.application.agent_short_term import (
    DEFAULT_KEEP_RECENT_MESSAGES,
    DEFAULT_SUMMARY_MAX_CHARS,
    compose_short_term_history,
)

logger = logging.getLogger(__name__)


class AgentChatRepliesMixin:
    def _error_response(
        self,
        prepared: dict[str, Any],
        code: str,
        message: str,
        *,
        task_created: dict[str, Any] | None = None,
        token_usage: dict[str, Any] | None = None,
        tool_calls_used: int = 0,
        pending_interaction: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """构造可被 AgentChatResponse 校验的显式失败响应；仅在 task_created 确实存在时接受该任务（不伪造）。"""
        settings = self.settings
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
            "pendingInteraction": pending_interaction,
            "skillCalls": [],
            "taskCreated": task_created,
            "plannedSkills": [],
            "capabilityPlan": {},
            "workflow": {
                "graph": "agent_conversation",
                "nodes": list(self._conversation_node_names),
                "parseSource": "ERROR",
                "warnings": [message],
            },
            "updatedAt": prepared["updated_at"],
            "budget": {
                "elapsedMs": round(max(0.0, time.monotonic() - float(prepared.get("started_monotonic") or time.monotonic())) * 1000.0, 1),
                "maxElapsedSeconds": float(getattr(settings, "agent_turn_timeout_seconds", 60.0)),
                "tokenUsage": dict(token_usage or {}),
                "maxTokensPerTurn": int(getattr(settings, "agent_max_tokens_per_turn", 8000)),
                "toolCallsUsed": int(tool_calls_used),
                "maxToolCalls": int(getattr(settings, "agent_max_tool_calls", 4)),
                "clarificationRounds": int(prepared.get("previous_clarification_rounds") or 0),
                "maxClarificationRounds": int(getattr(settings, "agent_max_clarification_rounds", 6)),
                "errorCode": code,
            },
        }
        return AgentChatResponse.model_validate(data).model_dump(mode="json")

    def _small_talk_response(
        self,
        prepared: dict[str, Any],
        *,
        reply: str | None = None,
        parse_source: str = "SMALL_TALK",
        llm_audit: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """寒暄/元问题/LLM 闲聊回复：不进入分析图、不修改既有会话草稿、不创建任务。"""
        settings = self.settings
        text = (reply or "").strip() or _GREETING_REPLY
        elapsed_ms = round(max(0.0, time.monotonic() - float(prepared.get("started_monotonic") or time.monotonic())) * 1000.0, 1)
        budget = {
            "elapsedMs": elapsed_ms,
            "maxElapsedSeconds": float(getattr(settings, "agent_turn_timeout_seconds", 60.0)),
            "tokenUsage": dict((llm_audit or {}).get("tokenUsage") or {}),
            "maxTokensPerTurn": int(getattr(settings, "agent_max_tokens_per_turn", 8000)),
            "toolCallsUsed": 0,
            "maxToolCalls": int(getattr(settings, "agent_max_tool_calls", 4)),
            "clarificationRounds": int(prepared.get("previous_clarification_rounds") or 0),
            "maxClarificationRounds": int(getattr(settings, "agent_max_clarification_rounds", 6)),
        }
        default_llm_audit = {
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
            }
        turn_audit = {
            "turnId": prepared["turn_id"],
            "at": prepared["updated_at"],
            "parseSource": parse_source,
            "llm": dict(llm_audit or default_llm_audit),
            "budget": budget,
            "needsClarification": False,
            "needsRegion": False,
            "taskCreated": None,
        }
        data: dict[str, Any] = {
            "sessionId": prepared["session_id"],
            "turnId": prepared["turn_id"],
            "reply": text,
            "supported": True,
            "parseSource": parse_source,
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
            "uiEvents": [{"type": "agent_text", "data": {"text": text}}],
            "skillCalls": [],
            "taskCreated": None,
            "plannedSkills": [],
            "capabilityPlan": {},
            "workflow": {
                "graph": "agent_conversation",
                "nodes": list(self._conversation_node_names),
                "parseSource": parse_source,
                "warnings": [],
            },
            "updatedAt": prepared["updated_at"],
            "budget": budget,
            "turnAudit": turn_audit,
        }
        return AgentChatResponse.model_validate(data).model_dump(mode="json")

    def _try_conversational_reply(self, prepared: dict[str, Any]) -> dict[str, Any] | None:
        """阶段 18：让 LLM 先理解“这句话是不是闲聊/在问什么”；分析类仍交给确定性工作流。

        返回 None 表示继续走既有 parse→region→validate→(auto/confirm)→skill 分析流程。
        """
        if prepared.get("confirmation_requested"):
            return None
        prompt = str(prepared.get("prompt") or "").strip()
        if not prompt:
            return None

        if _is_small_talk(prompt):
            response = self._small_talk_response(prepared)
            self.sessions.append_chat_history(prepared["session_id"], prompt, response["reply"])
            return response

        meta_question = _is_meta_question(prompt)
        session = self.sessions.get_session(prepared["session_id"])
        has_draft = bool(session.get("draft"))
        # 带明确空间分析线索的消息不经过闲聊判断：避免拖慢分析请求或把“分析…”误判为聊天。
        # 元问题（你是谁/能做什么）单独识别并一定给自然回答，不落入区域解析。
        if not meta_question and (_message_has_analysis_hint(prompt) or (has_draft and _looks_like_draft_followup(prompt))):
            return None

        history = compose_short_term_history(
            session,
            keep_recent=int(getattr(self.settings, "agent_short_term_keep_recent_messages", DEFAULT_KEEP_RECENT_MESSAGES) or DEFAULT_KEEP_RECENT_MESSAGES),
            summary_max_chars=int(getattr(self.settings, "agent_short_term_summary_max_chars", DEFAULT_SUMMARY_MAX_CHARS) or DEFAULT_SUMMARY_MAX_CHARS),
        )
        if self.chat_gate.llm_available:
            decision, audit = self.chat_gate.decide(prompt, history)
            reply_text = (decision.reply or "").strip()
            if decision.kind in ("CHIT_CHAT", "UNCLEAR") and reply_text:
                response = self._small_talk_response(prepared, reply=reply_text, parse_source="LLM_CHAT", llm_audit=audit)
                self.sessions.append_chat_history(prepared["session_id"], prompt, response["reply"])
                return response
            if meta_question:
                # 已知元问题不允许因 LLM 分类失误掉进区域解析：回退内置能力说明
                response = self._small_talk_response(prepared, reply=_META_REPLY, parse_source="SMALL_TALK")
                self.sessions.append_chat_history(prepared["session_id"], prompt, response["reply"])
                return response
            if decision.kind != "ANALYSIS":
                # 无分析线索的普通闲聊：即使模型调用失败/没有文本回复，也不能落进区域解析；友好说明未连上模型
                response = self._small_talk_response(
                    prepared, reply=_LLM_UNAVAILABLE_CHAT_REPLY, parse_source="SMALL_TALK", llm_audit=audit
                )
                self.sessions.append_chat_history(prepared["session_id"], prompt, response["reply"])
                return response
        elif meta_question:
            response = self._small_talk_response(prepared, reply=_META_REPLY, parse_source="SMALL_TALK")
            self.sessions.append_chat_history(prepared["session_id"], prompt, response["reply"])
            return response
        elif not meta_question:
            # 没有分析线索、也没有可用 LLM：不把闲聊/疑问当区域解析失败
            response = self._small_talk_response(prepared, reply=_LLM_UNAVAILABLE_CHAT_REPLY, parse_source="SMALL_TALK")
            self.sessions.append_chat_history(prepared["session_id"], prompt, response["reply"])
            return response
        return None

    # ------------------------------------------------------------------ chat
    _LOOP_QUERY_HINTS = (
        "任务", "结果", "报告", "对比", "比较", "方案", "进度", "状态", "怎么样", "已创建", "刚刚", "what-if", "whatif",
        "记住", "偏好", "默认", "长期", "习惯", "下次", "remember",
    )
