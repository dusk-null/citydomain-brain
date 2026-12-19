"""Agent 会话持久化用例：草稿、待确认状态、对话历史、回合审计与长期记忆读取。"""

from __future__ import annotations

import copy
import time
from dataclasses import dataclass
from typing import Any

from app.application.ports import AgentSessionStorePort
from app.domain.events import utc_now_iso


@dataclass(frozen=True)
class ConfirmationConsumption:
    ok: bool
    code: str | None = None
    message: str | None = None
    grant: dict[str, Any] | None = None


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

    def consume_pending_confirmation(
        self,
        session_id: str,
        *,
        token: str | None,
        region_id: str | None,
    ) -> ConfirmationConsumption:
        """原子校验并消费一次性 confirmationToken。

        整个校验/删除在 session_store.mutate_agent_session 的锁/事务中执行：
        - InMemoryStore：RLock 内读改写；
        - SqliteStore：BEGIN IMMEDIATE 事务内读改写。
        多个并发确认中最多一个可以看到并删除 pending；校验失败（缺 token/错 token/过期/区域过期）
        不修改 pending，用户仍可用正确 token 重试。成功时立即清空 pending，旧 token 永不复用。
        """
        now = time.time()
        result = ConfirmationConsumption(
            ok=False,
            code="CONFIRMATION_REQUIRED",
            message="当前会话没有待确认的分析草稿，无法创建任务；请先提交需求并核对区域/参数预览，再点击「开始分析」。",
        )

        def mutate(session: dict[str, Any]) -> None:
            nonlocal result
            pending = session.get("pendingConfirmation")
            draft = session.get("draft") if isinstance(session.get("draft"), dict) else {}
            if not draft or not isinstance(pending, dict) or not pending.get("token") or not draft.get("regionId"):
                result = ConfirmationConsumption(ok=False, code="CONFIRMATION_REQUIRED", message=result.message)
                return
            try:
                expires_at = float(pending.get("expiresAt") or 0.0)
            except (TypeError, ValueError):
                expires_at = 0.0
            if expires_at <= now:
                result = ConfirmationConsumption(
                    ok=False,
                    code="CONFIRMATION_EXPIRED",
                    message="确认已过期，请重新提交需求生成新的确认卡后再确认。",
                )
                return
            if not isinstance(token, str) or not token.strip():
                result = ConfirmationConsumption(
                    ok=False,
                    code="CONFIRMATION_REQUIRED",
                    message="缺少服务端签发的确认凭据（confirmationToken），请刷新确认卡后重试。",
                )
                return
            if token != pending.get("token"):
                result = ConfirmationConsumption(
                    ok=False,
                    code="CONFIRMATION_INVALID",
                    message="确认凭据与服务端待确认草稿不匹配，请刷新确认卡后重试。",
                )
                return
            if str(pending.get("regionId") or "") != str(region_id or ""):
                result = ConfirmationConsumption(
                    ok=False,
                    code="CONFIRMATION_STALE",
                    message="待确认草稿的区域已变化，请重新生成确认卡后再确认。",
                )
                return
            # 一次性消费：在事务锁内立即移除 pending，随后才把 grant 交给会话工作流。
            session["pendingConfirmation"] = None
            result = ConfirmationConsumption(
                ok=True,
                grant={
                    "token": str(token),
                    "regionId": str(region_id or ""),
                    "confirmedAt": utc_now_iso(),
                },
            )

        self.session_store.mutate_agent_session(session_id, mutate)
        return result


__all__ = ["AgentSessionService", "ConfirmationConsumption"]
