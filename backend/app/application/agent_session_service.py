"""Agent 会话持久化用例：草稿、待确认状态、对话历史、回合审计与长期记忆读取。"""

from __future__ import annotations

import copy
import logging
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from app.application.agent_draft_fingerprint import draft_fingerprint
from app.application.agent_short_term import (
    DEFAULT_KEEP_RECENT_MESSAGES,
    DEFAULT_SUMMARY_MAX_CHARS,
    DEFAULT_TRIGGER_MESSAGES,
    MAX_STORED_HISTORY_MESSAGES,
    clean_message_content,
    deterministic_summary,
)
from app.application.pending_location import (
    CANCELLED,
    EXPIRED,
    PENDING,
    PENDING_MAP_LOCATION,
    RESOLVED,
    candidate_record,
    clean_fragment,
    make_pending_map_interaction,
    pending_summary,
    update_pending_map_with_results,
)
from app.application.ports import AgentSessionStorePort
from app.domain.events import utc_now_iso

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ConfirmationConsumption:
    ok: bool
    code: str | None = None
    message: str | None = None
    grant: dict[str, Any] | None = None


@dataclass(frozen=True)
class PendingMapClaim:
    ok: bool
    code: str | None = None
    message: str | None = None
    pending: dict[str, Any] | None = None


class AgentSessionService:
    def __init__(
        self,
        session_store: AgentSessionStorePort,
        *,
        settings: Any = None,
        summarizer: Any = None,
    ) -> None:
        self.session_store = session_store
        self.settings = settings
        self.summarizer = summarizer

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
                    # 短期记忆滚动摘要（由会话历史压缩而来；只读上下文，不是权威状态）
                    "chatSummary": copy.deepcopy(previous.get("chatSummary")),
                    # 服务端签发的待确认状态：LLM 工具/历史上下文不可见，也不能写入此字段
                    "pendingConfirmation": copy.deepcopy(pending_confirmation) if pending_confirmation else None,
                    # 通用待用户补充的交互（目前为 MAP_LOCATION_DISAMBIGUATION）。
                    # 只由服务端地图定位流程写入，LLM/前端候选不能成为可信状态。
                    "pendingInteractions": copy.deepcopy(previous.get("pendingInteractions") or {}),
                }
            )

        self.session_store.mutate_agent_session(session_id, mutate)

    # ------------------------------------------------------------ short-term memory
    def _short_term_enabled(self) -> bool:
        return bool(getattr(self.settings, "agent_short_term_enabled", True))

    def _setting_int(self, name: str, default: int, *, minimum: int = 1) -> int:
        raw = getattr(self.settings, name, default) if self.settings is not None else default
        try:
            return max(minimum, int(raw))
        except (TypeError, ValueError):
            return max(minimum, int(default))

    def _summarize_history(self, previous_summary: str, messages: list[dict[str, Any]]) -> dict[str, Any]:
        """LLM 摘要优先，失败/不可用回退确定性摘要；返回可作为 chatSummary 的元数据。"""
        limit = self._setting_int("agent_short_term_summary_max_chars", DEFAULT_SUMMARY_MAX_CHARS, minimum=80)
        summarizer = self.summarizer
        if summarizer is not None and bool(getattr(summarizer, "available", False)):
            try:
                result = summarizer.summarize(previous_summary=previous_summary, messages=messages, max_chars=limit)
                text = clean_message_content((result or {}).get("text"), max_chars=limit)
                if text:
                    return {
                        "text": text,
                        "source": str((result or {}).get("source") or "LLM"),
                        "model": (result or {}).get("model"),
                        "tokenUsage": dict((result or {}).get("tokenUsage") or {}),
                        "fallbackUsed": bool((result or {}).get("fallbackUsed")),
                        "promptVersion": (result or {}).get("promptVersion"),
                    }
                raise ValueError("摘要器返回空摘要")
            except Exception as exc:  # noqa: BLE001 - 摘要失败不能阻断对话
                logger.warning("short-term summary LLM failed; using deterministic fallback: %s: %s", type(exc).__name__, exc)
                return {
                    "text": deterministic_summary(previous_summary, messages, max_chars=limit),
                    "source": "DETERMINISTIC_FALLBACK",
                    "model": None,
                    "tokenUsage": {},
                    "fallbackReason": f"{type(exc).__name__}: {str(exc)[:160]}",
                }
        return {
            "text": deterministic_summary(previous_summary, messages, max_chars=limit),
            "source": "DETERMINISTIC",
            "model": None,
            "tokenUsage": {},
        }

    def _maybe_compact_chat_history(self, session_id: str) -> None:
        """历史达到阈值时：滚动摘要旧消息，只保留最近原文；LLM 调用发生在存储锁之外。"""
        if not self._short_term_enabled():
            return
        session = self.get_session(session_id)
        history = session.get("chatHistory")
        if not isinstance(history, list) or not history:
            return
        trigger = self._setting_int("agent_short_term_trigger_messages", DEFAULT_TRIGGER_MESSAGES, minimum=4)
        keep = self._setting_int("agent_short_term_keep_recent_messages", DEFAULT_KEEP_RECENT_MESSAGES, minimum=1)
        if len(history) < trigger:
            return
        keep = min(keep, max(1, len(history) - 1))
        to_summarize = copy.deepcopy(history[:-keep])
        if not to_summarize:
            return
        previous = session.get("chatSummary") if isinstance(session.get("chatSummary"), dict) else {}
        previous_text = str(previous.get("text") or "")
        summary = self._summarize_history(previous_text, to_summarize)
        summary["summarizedMessageCount"] = int(previous.get("summarizedMessageCount") or 0) + len(to_summarize)
        summary["updatedAt"] = utc_now_iso()

        def mutate(current: dict[str, Any]) -> None:
            current_history = list(current.get("chatHistory") or [])
            # 只在历史前缀未被并发改动时压缩；否则留给下一次追加重试，避免丢消息
            if len(current_history) < len(history) or current_history[: len(history)] != history:
                return
            current["chatSummary"] = copy.deepcopy(summary)
            current["chatHistory"] = current_history[len(to_summarize) :]

        self.session_store.mutate_agent_session(session_id, mutate)

    def append_chat_history(self, session_id: str, user_message: str, assistant_message: str) -> None:
        """追加对话历史并在达到阈值时滚动摘要；仅用于对话理解，不改变区域/参数/任务状态。"""
        user_text = clean_message_content(user_message)
        assistant_text = clean_message_content(assistant_message)
        if not user_text and not assistant_text:
            return
        enabled = self._short_term_enabled()

        def mutate(session: dict[str, Any]) -> None:
            history = list(session.get("chatHistory") or [])
            if user_text:
                history.append({"role": "user", "content": user_text})
            if assistant_text:
                history.append({"role": "assistant", "content": assistant_text})
            if enabled:
                session["chatHistory"] = history[-MAX_STORED_HISTORY_MESSAGES:]
            else:
                session["chatHistory"] = history[-12:]

        self.session_store.mutate_agent_session(session_id, mutate)
        if enabled:
            self._maybe_compact_chat_history(session_id)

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

    def save_turn_audit(self, session_id: str, turn_audit: dict[str, Any] | None) -> None:
        """补充/合并某一回合审计（例如 Agent 工具循环的 plan/replans 附加到已保存的 turnAudit）。"""
        if not isinstance(turn_audit, dict) or not turn_audit.get("turnId"):
            return
        turn_id = str(turn_audit.get("turnId"))

        def mutate(session: dict[str, Any]) -> None:
            log = list(session.get("turnAuditLog") or [])
            replaced = False
            for index in range(len(log) - 1, -1, -1):
                item = log[index]
                if isinstance(item, dict) and str(item.get("turnId") or "") == turn_id:
                    merged = dict(item)
                    merged.update(copy.deepcopy(turn_audit))
                    log[index] = merged
                    replaced = True
                    break
            if not replaced:
                log = [*log[-49:], copy.deepcopy(turn_audit)]
            session["turnAuditLog"] = log

        self.session_store.mutate_agent_session(session_id, mutate)

    def get_session_history(self, session_id: str, *, limit: int = 20) -> dict[str, Any]:
        """按 sessionId 返回最近对话记录与最近一回合审计（用于工作台刷新后回填对话与 L4 计划卡）。"""
        session = self.get_session(session_id)
        raw_history = session.get("chatHistory") if isinstance(session.get("chatHistory"), list) else []
        messages: list[dict[str, str]] = []
        for item in raw_history:
            if not isinstance(item, dict):
                continue
            role = str(item.get("role") or "")
            content = str(item.get("content") or "")
            if role not in ("user", "assistant", "system") or not content.strip():
                continue
            messages.append({"role": role, "content": content})
        capped = max(1, min(int(limit), 50))
        total = len(messages)
        messages = messages[-capped:]
        turns = session.get("turnAuditLog") if isinstance(session.get("turnAuditLog"), list) else []
        latest_turn_audit = turns[-1] if turns and isinstance(turns[-1], dict) else None
        return {
            "sessionId": session_id,
            "hasSession": bool(session),
            "messages": messages,
            "messageCount": len(messages),
            "totalMessages": total,
            "truncated": total > len(messages),
            "latestTurnAudit": copy.deepcopy(latest_turn_audit),
            "turnCount": int(session.get("turnCount", 0)),
            "lastTaskId": session.get("lastTaskId"),
            "updatedAt": session.get("updatedAt"),
            "chatSummary": session.get("chatSummary"),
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
            # Legacy /agent/parse is another draft writer: an old confirmation token
            # must never remain valid for a changed draft preview.
            session["pendingConfirmation"] = None

        self.session_store.mutate_agent_session(session_id, mutate)

    def get_agent_memory(self, memory_key: str) -> dict[str, Any]:
        return self.session_store.get_agent_memory(memory_key)

    def consume_pending_confirmation(
        self,
        session_id: str,
        *,
        token: str | None,
        region_id: str | None,
        request_fingerprint: str | None = None,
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
            bound_fingerprint = pending.get("draftFingerprint")
            if bound_fingerprint:
                if not request_fingerprint or str(bound_fingerprint) != str(request_fingerprint):
                    result = ConfirmationConsumption(
                        ok=False,
                        code="CONFIRMATION_STALE",
                        message="待确认草稿的参数或区域已变化，请重新生成确认卡后再确认。",
                    )
                    return
            elif request_fingerprint is not None:
                # Legacy pending records issued before draft binding existed: compare
                # against the actual persisted draft snapshot.
                actual = draft_fingerprint(draft.get("parameters") or {}, draft.get("regionId"))
                if actual != request_fingerprint:
                    result = ConfirmationConsumption(
                        ok=False,
                        code="CONFIRMATION_STALE",
                        message="待确认草稿的参数或区域已变化，请重新生成确认卡后再确认。",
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

    def cancel_draft(self, session_id: str) -> None:
        """Atomically clear the unconfirmed draft and revoke its confirmation token."""

        def mutate(session: dict[str, Any]) -> None:
            session["draft"] = {}
            session["clarificationFields"] = []
            session["pendingConfirmation"] = None
            session["clarificationRounds"] = 0
            session["updatedAt"] = utc_now_iso()

        self.session_store.mutate_agent_session(session_id, mutate)

    # ------------------------------------------------- pending interactions
    @staticmethod
    def _now(now: datetime | None = None) -> datetime:
        return now or datetime.now(UTC)

    @staticmethod
    def _iso(now: datetime) -> str:
        return now.isoformat().replace("+00:00", "Z")

    @staticmethod
    def _expire_stale_in_session(session: dict[str, Any], now: datetime, preserve_claim_id: str | None = None) -> None:
        interactions = session.get("pendingInteractions")
        if not isinstance(interactions, dict):
            return
        changed = False
        now_epoch = now.timestamp()
        for rec in interactions.values():
            if not isinstance(rec, dict):
                continue
            if rec.get("status") == PENDING:
                try:
                    expires = float(rec.get("expiresAtEpoch") or 0.0)
                except (TypeError, ValueError):
                    expires = 0.0
                if expires <= now_epoch:
                    rec["status"] = EXPIRED
                    rec["expiredAt"] = AgentSessionService._iso(now)
                    rec["updatedAt"] = AgentSessionService._iso(now)
                    rec["claimId"] = None
                    rec["claimExpiresAtEpoch"] = None
                    changed = True
                    continue
                try:
                    claim_expires = rec.get("claimExpiresAtEpoch")
                    if (
                        claim_expires is not None
                        and float(claim_expires) <= now_epoch
                        and (not preserve_claim_id or rec.get("claimId") != preserve_claim_id)
                    ):
                        rec["claimId"] = None
                        rec["claimExpiresAtEpoch"] = None
                        changed = True
                except (TypeError, ValueError):
                    rec["claimId"] = None
                    rec["claimExpiresAtEpoch"] = None
                    changed = True
        if changed:
            session["pendingInteractions"] = interactions

    @staticmethod
    def _prune_interactions(interactions: dict[str, Any]) -> dict[str, Any]:
        # 保留最近 20 条已结束记录用于审计/幂等判断；活动记录不裁剪。
        finished = sorted(
            ((k, v) for k, v in interactions.items() if isinstance(v, dict) and v.get("status") != PENDING),
            key=lambda pair: float(pair[1].get("updatedAtEpoch") or pair[1].get("createdAtEpoch") or 0.0),
        )
        for key, _ in finished[:-20]:
            interactions.pop(key, None)
        return interactions

    def get_active_map_pending(
        self,
        session_id: str,
        *,
        now: datetime | None = None,
    ) -> dict[str, Any] | None:
        """读取会话当前 PENDING 地图消歧；过期在事务内标记 EXPIRED，不跨会话共享。"""
        current = self.get_session(session_id)
        interactions = current.get("pendingInteractions")
        if not isinstance(interactions, dict) or not interactions:
            return None
        active: dict[str, Any] | None = None
        current_now = self._now(now)

        def mutate(session: dict[str, Any]) -> None:
            nonlocal active
            self._expire_stale_in_session(session, current_now)
            values = [
                rec for rec in (session.get("pendingInteractions") or {}).values()
                if isinstance(rec, dict)
                and rec.get("interactionType") == PENDING_MAP_LOCATION
                and rec.get("sessionId") == session_id
                and rec.get("status") == PENDING
            ]
            if values:
                values.sort(key=lambda rec: float(rec.get("createdAtEpoch") or 0.0), reverse=True)
                active = copy.deepcopy(values[0])

        self.session_store.mutate_agent_session(session_id, mutate)
        return active

    def get_latest_map_pending(self, session_id: str) -> dict[str, Any] | None:
        current = self.get_session(session_id)
        interactions = current.get("pendingInteractions")
        if not isinstance(interactions, dict):
            return None
        values = [
            rec for rec in interactions.values()
            if isinstance(rec, dict) and rec.get("interactionType") == PENDING_MAP_LOCATION
        ]
        if not values:
            return None
        values.sort(key=lambda rec: float(rec.get("createdAtEpoch") or 0.0), reverse=True)
        return copy.deepcopy(values[0])

    def create_map_pending(
        self,
        session_id: str,
        *,
        original_query: str,
        command_query: str,
        candidates: list[Any],
        ttl_seconds: float = 600.0,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        current_now = self._now(now)
        created: dict[str, Any] = {}
        interaction_id = f"pi_{uuid.uuid4().hex[:16]}"

        def mutate(session: dict[str, Any]) -> None:
            nonlocal created
            self._expire_stale_in_session(session, current_now)
            interactions = dict(session.get("pendingInteractions") or {})
            for rec in interactions.values():
                if (
                    isinstance(rec, dict)
                    and rec.get("interactionType") == PENDING_MAP_LOCATION
                    and rec.get("status") == PENDING
                ):
                    rec["status"] = CANCELLED
                    rec["cancelledReason"] = "SUPERSEDED_BY_NEW_MAP_LOCATION"
                    rec["cancelledAt"] = self._iso(current_now)
                    rec["updatedAt"] = self._iso(current_now)
                    rec["updatedAtEpoch"] = current_now.timestamp()
                    rec["claimId"] = None
                    rec["claimExpiresAtEpoch"] = None
            created = make_pending_map_interaction(
                interaction_id=interaction_id,
                session_id=session_id,
                original_query=original_query,
                command_query=command_query,
                candidates=candidates,
                now=current_now,
                ttl_seconds=ttl_seconds,
            )
            interactions[interaction_id] = created
            session["pendingInteractions"] = self._prune_interactions(interactions)

        self.session_store.mutate_agent_session(session_id, mutate)
        return copy.deepcopy(created)

    def claim_map_pending(
        self,
        session_id: str,
        *,
        interaction_id: str,
        claim_id: str | None = None,
        claim_ttl_seconds: float = 30.0,
        now: datetime | None = None,
    ) -> PendingMapClaim:
        """在会话存储锁/事务内原子 claim；同一 PENDING 最多一个活动查询者。"""
        current_now = self._now(now)
        claim = claim_id or f"claim_{uuid.uuid4().hex[:16]}"
        result = PendingMapClaim(ok=False, code="PENDING_NOT_FOUND", message="没有待处理的地点消歧请求。")

        def mutate(session: dict[str, Any]) -> None:
            nonlocal result
            self._expire_stale_in_session(session, current_now)
            interactions = session.get("pendingInteractions") or {}
            rec = interactions.get(interaction_id) if isinstance(interactions, dict) else None
            if not isinstance(rec, dict):
                result = PendingMapClaim(ok=False, code="PENDING_NOT_FOUND", message="待处理地点消歧不存在或已清理。")
                return
            if rec.get("sessionId") != session_id:
                result = PendingMapClaim(ok=False, code="PENDING_SESSION_MISMATCH", message="待处理地点不属于当前会话。")
                return
            if rec.get("interactionType") != PENDING_MAP_LOCATION:
                result = PendingMapClaim(ok=False, code="PENDING_TYPE_MISMATCH", message="待处理交互类型不匹配。")
                return
            if rec.get("status") == EXPIRED:
                result = PendingMapClaim(ok=False, code="PENDING_EXPIRED", message="地点补充请求已过期，请重新发起定位。")
                return
            if rec.get("status") != PENDING:
                result = PendingMapClaim(ok=False, code="PENDING_NOT_ACTIVE", message="待处理地点已结束，请发起新的定位请求。")
                return
            existing_claim = rec.get("claimId")
            claim_expires = rec.get("claimExpiresAtEpoch")
            if existing_claim and claim_expires is not None and float(claim_expires) > current_now.timestamp():
                result = PendingMapClaim(ok=False, code="PENDING_BUSY", message="上一条地点补充正在处理中，请稍后重试。")
                return
            rec["claimId"] = claim
            rec["claimExpiresAtEpoch"] = current_now.timestamp() + max(1.0, float(claim_ttl_seconds))
            rec["updatedAt"] = self._iso(current_now)
            rec["updatedAtEpoch"] = current_now.timestamp()
            result = PendingMapClaim(ok=True, pending=copy.deepcopy(rec), code=None, message=None)

        self.session_store.mutate_agent_session(session_id, mutate)
        # caller needs the generated claim id even on success; expose via pending.claimId
        return result if result.ok else PendingMapClaim(ok=False, code=result.code, message=result.message, pending=None)

    def update_map_pending_from_search(
        self,
        session_id: str,
        *,
        interaction_id: str,
        claim_id: str,
        fragment: str,
        candidates: list[Any],
        correction: bool,
        correction_message: str | None = None,
        command_query: str,
        relation: str,
        ttl_seconds: float = 600.0,
        now: datetime | None = None,
    ) -> dict[str, Any] | None:
        current_now = self._now(now)
        updated: dict[str, Any] | None = None

        def mutate(session: dict[str, Any]) -> None:
            nonlocal updated
            self._expire_stale_in_session(session, current_now, preserve_claim_id=claim_id)
            rec = (session.get("pendingInteractions") or {}).get(interaction_id)
            if not isinstance(rec, dict) or rec.get("sessionId") != session_id or rec.get("status") != PENDING:
                return
            if rec.get("claimId") != claim_id:
                return
            new_record = update_pending_map_with_results(
                rec,
                fragment=fragment,
                candidates=candidates,
                correction=correction,
                command_query=command_query,
                now=current_now,
                ttl_seconds=ttl_seconds,
                relation=relation,
                correction_message=correction_message,
            )
            new_record["updatedAtEpoch"] = current_now.timestamp()
            session["pendingInteractions"][interaction_id] = new_record
            updated = copy.deepcopy(new_record)

        self.session_store.mutate_agent_session(session_id, mutate)
        return updated

    def resolve_map_pending(
        self,
        session_id: str,
        *,
        interaction_id: str,
        claim_id: str,
        selected_candidate: Any,
        fragment: str | None = None,
        relation: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any] | None:
        current_now = self._now(now)
        resolved: dict[str, Any] | None = None
        selected = candidate_record(selected_candidate)

        def mutate(session: dict[str, Any]) -> None:
            nonlocal resolved
            self._expire_stale_in_session(session, current_now, preserve_claim_id=claim_id)
            rec = (session.get("pendingInteractions") or {}).get(interaction_id)
            if not isinstance(rec, dict) or rec.get("sessionId") != session_id:
                return
            if rec.get("status") != PENDING or rec.get("claimId") != claim_id:
                return
            rec["status"] = RESOLVED
            rec["resolvedCandidate"] = selected
            if clean_fragment(fragment):
                supplements = list(rec.get("supplements") or [])
                supplements.append(clean_fragment(fragment))
                rec["supplements"] = supplements[-20:]
            if relation:
                rec["lastRelation"] = relation
            rec["resolvedAt"] = self._iso(current_now)
            rec["updatedAt"] = self._iso(current_now)
            rec["updatedAtEpoch"] = current_now.timestamp()
            rec["claimId"] = None
            rec["claimExpiresAtEpoch"] = None
            resolved = copy.deepcopy(rec)

        self.session_store.mutate_agent_session(session_id, mutate)
        return resolved

    def release_map_pending_claim(
        self,
        session_id: str,
        *,
        interaction_id: str,
        claim_id: str,
        error: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any] | None:
        current_now = self._now(now)
        released: dict[str, Any] | None = None

        def mutate(session: dict[str, Any]) -> None:
            nonlocal released
            self._expire_stale_in_session(session, current_now, preserve_claim_id=claim_id)
            rec = (session.get("pendingInteractions") or {}).get(interaction_id)
            if not isinstance(rec, dict) or rec.get("sessionId") != session_id:
                return
            if rec.get("claimId") != claim_id:
                return
            rec["claimId"] = None
            rec["claimExpiresAtEpoch"] = None
            rec["lastError"] = error
            rec["updatedAt"] = self._iso(current_now)
            rec["updatedAtEpoch"] = current_now.timestamp()
            released = copy.deepcopy(rec)

        self.session_store.mutate_agent_session(session_id, mutate)
        return released

    def cancel_map_pending(
        self,
        session_id: str,
        *,
        interaction_id: str | None = None,
        reason: str = "USER_CANCELLED",
        allow_claimed: bool = False,
        now: datetime | None = None,
    ) -> PendingMapClaim:
        current_now = self._now(now)
        result = PendingMapClaim(ok=False, code="PENDING_NOT_FOUND", message="没有待处理的地点消歧请求。")

        def mutate(session: dict[str, Any]) -> None:
            nonlocal result
            self._expire_stale_in_session(session, current_now)
            interactions = session.get("pendingInteractions") or {}
            rec = interactions.get(interaction_id) if interaction_id and isinstance(interactions, dict) else None
            if rec is None and isinstance(interactions, dict):
                candidates = [
                    value for value in interactions.values()
                    if isinstance(value, dict)
                    and value.get("interactionType") == PENDING_MAP_LOCATION
                    and value.get("status") == PENDING
                ]
                candidates.sort(key=lambda value: float(value.get("createdAtEpoch") or 0.0), reverse=True)
                rec = candidates[0] if candidates else None
            if not isinstance(rec, dict):
                return
            if rec.get("sessionId") != session_id:
                result = PendingMapClaim(ok=False, code="PENDING_SESSION_MISMATCH", message="待处理地点不属于当前会话。")
                return
            if rec.get("status") == EXPIRED:
                result = PendingMapClaim(ok=False, code="PENDING_EXPIRED", message="地点补充请求已过期，请重新发起定位。")
                return
            if rec.get("status") != PENDING:
                result = PendingMapClaim(ok=False, code="PENDING_NOT_ACTIVE", message="待处理地点已结束，无需取消。")
                return
            if rec.get("claimId") and not allow_claimed:
                result = PendingMapClaim(ok=False, code="PENDING_BUSY", message="上一条地点补充正在处理中，请稍后重试。")
                return
            rec["status"] = CANCELLED
            rec["cancelledReason"] = reason
            rec["cancelledAt"] = self._iso(current_now)
            rec["updatedAt"] = self._iso(current_now)
            rec["updatedAtEpoch"] = current_now.timestamp()
            rec["claimId"] = None
            rec["claimExpiresAtEpoch"] = None
            result = PendingMapClaim(ok=True, pending=copy.deepcopy(rec))

        self.session_store.mutate_agent_session(session_id, mutate)
        return result

    def get_pending_map_summary(self, pending: dict[str, Any] | None) -> dict[str, Any] | None:
        return pending_summary(pending)


__all__ = ["AgentSessionService", "ConfirmationConsumption"]
