"""Agent 会话用例（POST /api/v1/agent/chat，阶段 1）。

本阶段运行独立的 LangGraph ``agent_conversation`` 最小图：
parse_intent → extract_parameters → resolve_region_intent → resolve_parameters → validate_parameters。

- 多轮上下文：按 sessionId 保存上轮完整 draft（内存 MVP，单 Worker）；前端也可回传 context。
- 区域解析通过白名单 SkillRegistry（region.resolve_* 三个 Skill）执行；Skill 仅调用 RegionService。
- 参数沿用同一参数治理（USER_EXPLICIT > LLM_PARSED > APPLICATION_DEFAULT），非法值不静默默认。
- **阶段 1 只返回 reply + region + parameters + uiEvents，不创建任务**；后续阶段会把
  check_clarification / plan_capabilities / execute_tools / task.create_analysis 等接入本图。
"""

from __future__ import annotations

import copy
import threading
import uuid
from typing import Any

from app.agent.conversation.builder import CONVERSATION_NODE_NAMES, build_conversation_workflow
from app.domain.events import utc_now_iso
from app.schemas.agent import AgentChatRequest, AgentChatResponse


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

    def _save_session(self, session_id: str, draft: dict[str, Any], clarification_fields: list[str], prompt: str) -> None:
        with self._lock:
            previous = self._sessions.get(session_id) or {}
            self._sessions[session_id] = {
                "draft": copy.deepcopy(draft),
                "clarificationFields": list(clarification_fields),
                "lastMessage": prompt,
                "updatedAt": draft.get("updatedAt") or utc_now_iso(),
                "turnCount": int(previous.get("turnCount", 0)) + 1,
            }

    # ------------------------------------------------------------------ chat
    def chat(self, req: AgentChatRequest) -> dict[str, Any]:
        session_id = (req.session_id or "").strip() or f"session_{uuid.uuid4().hex[:12]}"
        turn_id = f"turn_{uuid.uuid4().hex[:12]}"
        updated_at = utc_now_iso()
        prompt = (req.message or "").strip()
        previous = self._get_session(session_id)
        previous_draft = previous.get("draft") if isinstance(previous.get("draft"), dict) else {}
        ctx = req.context
        if ctx is not None:
            context_parameters = {
                name: {"value": entry.value, "source": entry.source or "LLM_PARSED"}
                for name, entry in ctx.parameters.items()
                if entry.value is not None
            }
            context_region_id = ctx.regionId
            clarification_fields = list(ctx.clarificationFields)
            base_region_id = req.current_region_id or ctx.regionId or previous_draft.get("regionId")
        else:
            context_parameters = {
                name: dict(entry)
                for name, entry in ((previous_draft.get("parameters") or {}).items())
                if isinstance(entry, dict) and entry.get("value") is not None
            }
            context_region_id = previous_draft.get("regionId")
            clarification_fields = list(previous.get("clarificationFields") or [])
            base_region_id = req.current_region_id or previous_draft.get("regionId")

        initial_state = {
            "session_id": session_id,
            "turn_id": turn_id,
            "user_message": prompt,
            "current_region_id": req.current_region_id,
            "context_region_id": context_region_id,
            "base_region_id": base_region_id,
            "context_parameters": context_parameters,
            "context_clarification_fields": clarification_fields,
            "updated_at": updated_at,
        }
        final = self.graph.invoke(initial_state)
        supported = bool(final.get("supported", True))
        clarifications = list(final.get("clarifications") or [])
        if supported:
            draft = dict(final.get("draft") or {})
            draft["updatedAt"] = updated_at
            final["draft"] = draft
            self._save_session(
                session_id,
                draft,
                [str(field.get("parameterName")) for field in clarifications if field.get("parameterName")],
                prompt,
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
            "workflow": {
                "graph": "agent_conversation",
                "nodes": list(CONVERSATION_NODE_NAMES),
                "parseSource": final.get("parse_source"),
                "warnings": warnings,
            },
            "updatedAt": updated_at,
        }
        # 用公开 Pydantic schema 再校验一次返回结构（避免状态字段名/枚举序列化漂移）
        return AgentChatResponse.model_validate(data).model_dump(mode="json")


__all__ = ["AgentChatService"]
