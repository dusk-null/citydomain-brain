"""Agent 会话持久化用例：草稿、待确认状态、对话历史、回合审计与长期记忆读取。"""

from __future__ import annotations

import copy
from typing import Any

from app.application.ports import AgentSessionStorePort
from app.domain.events import utc_now_iso


class AgentSessionService:
    def __init__(self, session_store: AgentSessionStorePort) -> None:
        self.session_store = session_store

    def get_session(self, session_id: str) -> dict[str, Any]:
        stored = self.session_store.get_agent_session(session_id)
        return copy.deepcopy(stored) if stored else {}

    def save_session(
        self,
        session_id: str,
        draft: dict[str, Any],
        clarification_fields: list[str],
        last_message: str,
        *,
        last_task_id: str | None = None,
        clarification_rounds: int = 0,
        turn_audit: dict[str, Any] | None = None,
        pending_confirmation: dict[str, Any] | None = None,
    ) -> None:
        def mutate(session: dict[str, Any]) -> None:
            previous = copy.deepcopy(session)
            previous_audit = previous.get("turnAuditLog") if isinstance(previous.get("turnAuditLog"), list) else []
            audit_log = [*previous_audit[-49:], copy.deepcopy(turn_audit)] if turn_audit else list(previous_audit)
            session.clear()
            session.update(
                {
                    "draft": copy.deepcopy(draft),
                    "clarificationFields": list(clarification_fields),
                    "lastMessage": last_message,
                    "lastTaskId": last_task_id or previous.get("lastTaskId"),
                    "updatedAt": draft.get("updatedAt") or utc_now_iso(),
                    "turnCount": int(previous.get("turnCount", 0)) + 1,
                    "clarificationRounds": max(0, int(clarification_rounds)),
                    # 会话回合审计（最近 50 轮；SQLite 持久化后重启保留）
                    "turnAuditLog": audit_log,
                    # 最近对话历史（只用于 LLM 对话入口理解上下文；不参与区域/参数真相）
                    "chatHistory": copy.deepcopy(previous.get("chatHistory") or []),
                    # 服务端签发的待确认状态：LLM 工具/历史上下文不可见，也不能写入此字段
                    "pendingConfirmation": copy.deepcopy(pending_confirmation) if pending_confirmation else None,
                }
            )

        self.session_store.mutate_agent_session(session_id, mutate)

    def append_chat_history(self, session_id: str, user_message: str, assistant_message: str) -> None:
        """记录最近 12 条闲聊/元问题消息；仅用于对话理解，不改变区域/参数/任务状态。"""

        def mutate(session: dict[str, Any]) -> None:
            history = list(session.get("chatHistory") or [])
            if (user_message or "").strip():
                history.append({"role": "user", "content": user_message.strip()[:4000]})
            if (assistant_message or "").strip():
                history.append({"role": "assistant", "content": assistant_message.strip()[:4000]})
            session["chatHistory"] = history[-12:]

        self.session_store.mutate_agent_session(session_id, mutate)

    def get_session_audit(self, session_id: str) -> dict[str, Any]:
        session = self.get_session(session_id)
        turns = list(session.get("turnAuditLog") or [])
        return {
            "sessionId": session_id,
            "count": len(turns),
            "turnCount": int(session.get("turnCount", 0)),
            "lastTaskId": session.get("lastTaskId"),
            "turns": turns,
        }

    def get_draft(self, session_id: str) -> dict[str, Any]:
        session = self.get_session(session_id)
        draft = session.get("draft")
        return copy.deepcopy(draft) if isinstance(draft, dict) else {}

    def save_draft(self, session_id: str, draft: dict[str, Any]) -> None:
        """Legacy /agent/parse 与 Conversation 主链路共用同一会话草稿字段，不再保留第二套内存草稿。"""

        def mutate(session: dict[str, Any]) -> None:
            session["draft"] = copy.deepcopy(draft)
            session["updatedAt"] = draft.get("updatedAt") or utc_now_iso()

        self.session_store.mutate_agent_session(session_id, mutate)

    def get_agent_memory(self, memory_key: str) -> dict[str, Any]:
        return self.session_store.get_agent_memory(memory_key)


__all__ = ["AgentSessionService"]
