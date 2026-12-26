"""Agent 对话中的地图定位与待处理地点（pending location）多轮消歧逻辑（从 AgentChatService 按职责拆出）。"""

from __future__ import annotations

import logging
import re
import uuid
from typing import Any

from app.application.agent_chat_intents import (
    _MAP_LOCATION_FALLBACK_CUES,
    _MAP_LOCATION_FALLBACK_EXCLUDE,
    _MAP_LOCATION_GUIDANCE,
    _PENDING_CANCEL_RE,
    _extract_pending_correction,
    _looks_like_new_analysis,
    _looks_like_non_location_chat,
)
from app.application.agent_dto import AgentChatResponse
from app.application.location_context_service import browser_gps_from_state, requires_real_browser_gps
from app.application.map_location_service import (
    MapLocationCommand,
    build_map_location_command,
    looks_like_location_reassignment_cue,
    parse_map_location_command,
)
from app.application.pending_location import (
    PENDING,
    PENDING_MAP_LOCATION,
    build_target_location,
    clean_fragment,
    compact_place,
    merge_local_parts,
    pending_summary,
)

logger = logging.getLogger(__name__)


class AgentChatMapMixin:
    def _try_map_location_fallback(self, prepared: dict[str, Any]) -> dict[str, Any] | None:
        """确定性规则未命中时的受限补充；未确认/分析类消息不进入本分支。"""
        if prepared.get("confirmation_requested"):
            return None
        prompt = str(prepared.get("prompt") or "").strip()
        if not prompt:
            return None
        reassignment_like = looks_like_location_reassignment_cue(prompt)
        if any(marker in prompt for marker in _MAP_LOCATION_FALLBACK_EXCLUDE) and not reassignment_like:
            return None
        if not reassignment_like and not any(cue in prompt for cue in _MAP_LOCATION_FALLBACK_CUES):
            return None
        decision = None
        classifier = self.map_location_intent
        if classifier is not None and getattr(classifier, "available", False):
            try:
                decision = classifier.classify(prompt)
            except Exception as exc:  # noqa: BLE001
                logger.warning("map location intent fallback failed type=%s", type(exc).__name__)
        if decision is not None and getattr(decision, "intent", None) == "MAP_LOCATION":
            command = build_map_location_command(str(getattr(decision, "query", "") or ""))
            if command is not None:
                return self._map_location_response(prepared, command)
        if decision is not None and getattr(decision, "intent", None) == "BROWSER_GPS":
            return self._map_location_response(prepared, MapLocationCommand(query="我的真实位置", user_current=True))
        if decision is not None and getattr(decision, "intent", None) in (
            "SPATIAL_ANALYSIS", "FACILITY_SEARCH", "LOCATION_AND_ANALYSIS", "ANALYSIS",
        ):
            # 分析和设施搜索仍交给既有 ToolLoop/分析流程，不能被纯定位截获。
            return None
        # 未命中规则且模型无法可靠补判：不声称“没有地图定位能力”，也不进入区域/任务流程。
        return self._small_talk_response(prepared, reply=_MAP_LOCATION_GUIDANCE, parse_source="MAP_LOCATION_GUIDANCE")

    def _pending_ttl(self) -> float:
        return max(1.0, float(getattr(self.settings, "agent_map_pending_ttl_seconds", 600.0)))

    def _pending_claim_ttl(self) -> float:
        return max(1.0, float(getattr(self.settings, "agent_map_pending_claim_ttl_seconds", 30.0)))

    def _preflight_draft_update(self, prepared: dict[str, Any]) -> dict[str, Any] | None:
        """Handle cancel/value-required/guidance without saving or overwriting a draft."""
        update = prepared.get("draft_update")
        if not isinstance(update, dict):
            return None
        if update.get("cancel_draft"):
            self.sessions.cancel_draft(str(prepared["session_id"]))
            reply = "已取消当前未确认的分析草稿（包含此前尚未确认的修改），不会创建任务；已失效的确认凭据不能再次使用。"
            data = self._error_response(prepared, "DRAFT_CANCELLED", reply)
            data.update(
                {
                    "supported": True,
                    "parseSource": "DRAFT_CANCELLED",
                    "warning": None,
                    "warnings": [],
                    "uiEvents": [
                        {"type": "draft_cancelled", "data": {"sessionId": prepared["session_id"]}},
                        {"type": "agent_text", "data": {"text": reply}},
                    ],
                }
            )
            data["workflow"] = {
                **dict(data.get("workflow") or {}),
                "parseSource": "DRAFT_CANCELLED",
                "warnings": [],
            }
            if isinstance(data.get("budget"), dict):
                data["budget"]["errorCode"] = None
            return AgentChatResponse.model_validate(data).model_dump(mode="json")
        if update.get("missingValue"):
            return self._error_response(
                prepared,
                "DRAFT_UPDATE_VALUE_REQUIRED",
                "请补充要修改的具体数值，例如“分析范围改成 1km”/“服务半径改成 800 米”/“新增数量改成 2 家”。原草稿和确认凭据仍保留，本回合不会修改草稿或创建任务。",
            )
        if update.get("invalidRegionBuffer"):
            return self._error_response(
                prepared,
                "REGION_NOT_RESIZABLE",
                "当前区域不是以地点为中心构造的缓冲区，不能直接修改分析范围半径。请指定新的地点和范围，或使用已绘制区域；原草稿和确认凭据仍保留。",
            )
        return None

    def _pending_control_response(
        self,
        prepared: dict[str, Any],
        *,
        code: str,
        reply: str,
        pending: dict[str, Any] | None = None,
        event_type: str = "map_pending_control",
        event_data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """待处理定位的控制回合：不搜索、不更新 SelectedLocationContext、不创建任务。"""
        response = self._error_response(
            prepared,
            code,
            reply,
            pending_interaction=pending_summary(pending),
        )
        events = [
            {"type": event_type, "data": {"operation": "MAP_PENDING_CONTROL", "code": code, **(event_data or {}), "pendingInteraction": pending_summary(pending)}},
            {"type": "agent_text", "data": {"text": reply}},
        ]
        response.update(
            {
                "supported": True,
                "parseSource": "MAP_LOCATION",
                "warning": None,
                "warnings": [],
                "reply": reply,
                "uiEvents": events,
            }
        )
        if isinstance(response.get("budget"), dict):
            response["budget"]["errorCode"] = None
        return AgentChatResponse.model_validate(response).model_dump(mode="json")

    def _pending_followup_relation(self, prompt: str, pending: dict[str, Any]) -> tuple[str, str]:
        text = (prompt or "").strip()
        if _PENDING_CANCEL_RE.match(text):
            return "CANCEL", ""
        command = parse_map_location_command(text)
        if command is not None:
            return ("BROWSER_GPS" if command.user_current else "NEW_MAP_LOCATION"), ""
        if requires_real_browser_gps(text):
            return "BROWSER_GPS", ""
        if _looks_like_new_analysis(text):
            return "NEW_ANALYSIS", ""
        correction = _extract_pending_correction(text)
        if correction is not None:
            return "CORRECTION", correction
        classifier = self.map_location_intent
        if classifier is not None and getattr(classifier, "available", False):
            try:
                followup = getattr(classifier, "classify_followup", None)
                if callable(followup):
                    decision = followup(text, pending)
                    relation = str(getattr(decision, "relation", "") or "")
                    query = clean_fragment(str(getattr(decision, "query", "") or ""))
                    if relation in ("SUPPLEMENT", "CORRECTION") and query and compact_place(query) in compact_place(text):
                        return relation, query
                    if relation in ("CANCEL", "NEW_MAP_LOCATION", "NEW_ANALYSIS", "BROWSER_GPS", "OTHER"):
                        return relation, ""
                else:
                    # 兼容只实现 classify() 的既有端口/测试替身。
                    decision = classifier.classify(text)
                    intent = str(getattr(decision, "intent", "") or "")
                    if intent == "BROWSER_GPS":
                        return "BROWSER_GPS", ""
                    if intent == "MAP_LOCATION":
                        return "NEW_MAP_LOCATION", ""
                    if intent in ("ANALYSIS", "SPATIAL_ANALYSIS", "FACILITY_SEARCH", "LOCATION_AND_ANALYSIS"):
                        return "NEW_ANALYSIS", ""
                    if intent == "OTHER":
                        return "OTHER", ""
            except Exception as exc:  # noqa: BLE001 - 分类失败走保守短回复规则
                logger.warning("pending map followup classification failed type=%s", type(exc).__name__)
        if _looks_like_non_location_chat(text):
            return "OTHER", ""
        fragment = clean_fragment(text)
        if fragment and len(fragment) <= 120 and compact_place(fragment) in compact_place(text):
            return "SUPPLEMENT", fragment
        return "OTHER", ""

    @staticmethod
    def _match_pending_candidate(prompt: str, pending: dict[str, Any]) -> dict[str, Any] | None:
        candidates = [item for item in (pending.get("candidateResults") or []) if isinstance(item, dict)]
        if not candidates:
            return None
        text = clean_fragment(prompt)
        if not text:
            return None
        compact = compact_place(text)
        numeral = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
        ordinal = re.fullmatch(r"(?:选择|选|就选|就要|就|要)?(?:第)?([1-9]|[一二三四五六七八九])(?:个|号|项)?", compact)
        if ordinal:
            value = ordinal.group(1)
            index = int(value) if value.isdigit() else numeral.get(value, 0)
            if 1 <= index <= len(candidates):
                return candidates[index - 1]
        stripped = re.sub(r"^(?:选择|选|就选|就要|就|要|定位到|导航到|去|是)\s*", "", text).strip()
        for item in candidates:
            name = str(item.get("locationName") or "")
            if name and compact_place(stripped) == compact_place(name):
                return item
        return None

    def _selected_map_response(
        self,
        prepared: dict[str, Any],
        selected: Any,
        *,
        reply_prefix: str = "已定位到",
        pending: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if isinstance(selected, dict):
            data = dict(selected)
            location_name = str(data.get("locationName") or data.get("name") or "")
            formatted_address = str(data.get("formattedAddress") or "")
            provider = str(data.get("provider") or "")
        else:
            data = selected.ui_dump()
            location_name = str(selected.location_name or "")
            formatted_address = str(selected.formatted_address or "")
            provider = str(selected.provider or "")
        reply = (
            f"{reply_prefix}：{location_name}"
            + (f"（{formatted_address}）" if formatted_address and formatted_address != location_name else "")
            + "。已请求地图移动到该地点并添加定位标记；本次仅做地图定位，不会创建分析任务或修改当前分析区域。"
        )
        data.update(
            {
                "operation": "MAP_FLY_TO",
                "locationSource": "BROWSER_GPS" if provider == "BROWSER_GEOLOCATION" else "MAP_POI",
            }
        )
        events = [
            {"type": "map_fly_to", "data": data},
            {"type": "agent_text", "data": {"text": reply}},
        ]
        response = self._error_response(
            prepared,
            "MAP_LOCATION",
            reply,
            pending_interaction=pending_summary(pending),
        )
        response.update(
            {
                "supported": True,
                "parseSource": "MAP_LOCATION",
                "warning": None,
                "warnings": [],
                "reply": reply,
                "uiEvents": events,
                "pendingInteraction": pending_summary(pending),
            }
        )
        if isinstance(response.get("budget"), dict):
            response["budget"]["errorCode"] = None
        return AgentChatResponse.model_validate(response).model_dump(mode="json")

    def _resolve_pending_map_turn(self, prepared: dict[str, Any]) -> dict[str, Any] | None:
        """处理会话中待处理的地点消歧；返回 None 表示放行给本轮新请求/正常流程。"""
        pending = prepared.get("pending_map_interaction")
        if not isinstance(pending, dict) or pending.get("status") != PENDING:
            expired = prepared.get("expired_map_interaction")
            prompt = str(prepared.get("prompt") or "").strip()
            if (
                isinstance(expired, dict)
                and not prepared.get("confirmation_requested")
                and prompt
                and parse_map_location_command(prompt) is None
                and not requires_real_browser_gps(prompt)
                and not _looks_like_new_analysis(prompt)
                and (_PENDING_CANCEL_RE.match(prompt) or not _looks_like_non_location_chat(prompt))
            ):
                return self._pending_control_response(
                    prepared,
                    code="MAP_LOCATION_PENDING_EXPIRED",
                    reply="上一轮的地点补充请求已过期，未执行定位。请重新发起“定位到某地点”。",
                    pending=expired,
                    event_type="map_pending_expired",
                    event_data={"interactionId": expired.get("interactionId")},
                )
            return None
        if prepared.get("confirmation_requested"):
            self.sessions.cancel_map_pending(
                str(prepared["session_id"]),
                interaction_id=str(pending.get("interactionId") or ""),
                reason="SUPERSEDED_BY_CONFIRMED_ANALYSIS",
                allow_claimed=True,
            )
            return None
        if pending.get("interactionType") != PENDING_MAP_LOCATION:
            return None
        session_id = str(prepared["session_id"])
        interaction_id = str(pending.get("interactionId") or "")
        prompt = str(prepared.get("prompt") or "").strip()
        selected_candidate = self._match_pending_candidate(prompt, pending)
        if selected_candidate is not None:
            claim_id = f"claim_{uuid.uuid4().hex[:16]}"
            claim = self.sessions.claim_map_pending(
                session_id,
                interaction_id=interaction_id,
                claim_id=claim_id,
                claim_ttl_seconds=self._pending_claim_ttl(),
            )
            if not claim.ok:
                code = claim.code or "PENDING_NOT_ACTIVE"
                reply = (
                    "上一条地点补充正在查询中，请稍后重试；未重复消费同一待处理请求。"
                    if code == "PENDING_BUSY"
                    else "该地点补充请求已过期或结束，请重新发起“定位到某地点”。"
                )
                return self._pending_control_response(
                    prepared,
                    code="MAP_LOCATION_" + code,
                    reply=reply,
                    pending=claim.pending or pending,
                    event_type="map_pending_busy" if code == "PENDING_BUSY" else "map_pending_control",
                    event_data={"interactionId": interaction_id},
                )
            resolved = self.sessions.resolve_map_pending(
                session_id,
                interaction_id=interaction_id,
                claim_id=claim_id,
                selected_candidate=selected_candidate,
                relation="SELECT_CANDIDATE",
            )
            if resolved is None:
                return self._pending_control_response(
                    prepared,
                    code="MAP_LOCATION_PENDING_SUPERSEDED",
                    reply="该地点消歧已被取消或被新请求替换，本次不更新位置。",
                    pending=pending,
                    event_type="map_pending_control",
                    event_data={"interactionId": interaction_id},
                )
            return self._selected_map_response(
                prepared,
                resolved.get("resolvedCandidate") or selected_candidate,
                reply_prefix="已根据你选择的候选定位到",
                pending=resolved,
            )
        relation, fragment = self._pending_followup_relation(prompt, pending)
        if relation in ("NEW_ANALYSIS", "NEW_MAP_LOCATION", "BROWSER_GPS"):
            reason = {
                "NEW_ANALYSIS": "SUPERSEDED_BY_NEW_ANALYSIS",
                "NEW_MAP_LOCATION": "SUPERSEDED_BY_NEW_MAP_LOCATION",
                "BROWSER_GPS": "SUPERSEDED_BY_BROWSER_GPS",
            }[relation]
            self.sessions.cancel_map_pending(
                session_id,
                interaction_id=interaction_id,
                reason=reason,
                allow_claimed=True,
            )
            return None
        if relation == "OTHER":
            return None
        if relation == "CANCEL":
            cancelled = self.sessions.cancel_map_pending(
                session_id,
                interaction_id=interaction_id,
                reason="USER_CANCELLED",
                allow_claimed=True,
            )
            if cancelled.ok:
                reply = "已取消待处理的地点定位请求，当前已选定的位置不会修改。"
                return self._pending_control_response(
                    prepared,
                    code="MAP_LOCATION_CANCELLED",
                    reply=reply,
                    pending=cancelled.pending,
                    event_type="map_pending_cancelled",
                    event_data={"interactionId": interaction_id, "reason": "USER_CANCELLED"},
                )
            if cancelled.code in ("PENDING_EXPIRED", "PENDING_BUSY", "PENDING_NOT_FOUND", "PENDING_NOT_ACTIVE"):
                reply = (
                    "该地点补充请求已过期，未执行定位；请重新发起“定位到某地点”。"
                    if cancelled.code == "PENDING_EXPIRED"
                    else (cancelled.message or "待处理定位当前不可取消，请稍后重试。")
                )
                return self._pending_control_response(
                    prepared,
                    code="MAP_LOCATION_" + str(cancelled.code or "PENDING_NOT_ACTIVE"),
                    reply=reply,
                    pending=pending,
                    event_type="map_pending_expired" if cancelled.code == "PENDING_EXPIRED" else "map_pending_control",
                )
            return None
        # SUPPLEMENT / CORRECTION: 原子 claim 后搜索，禁止并发重复消费同一 pending。
        claim_id = f"claim_{uuid.uuid4().hex[:16]}"
        claim = self.sessions.claim_map_pending(
            session_id,
            interaction_id=interaction_id,
            claim_id=claim_id,
            claim_ttl_seconds=self._pending_claim_ttl(),
        )
        if not claim.ok or not isinstance(claim.pending, dict):
            code = claim.code or "PENDING_NOT_ACTIVE"
            if code == "PENDING_BUSY":
                reply = "上一条地点补充正在查询中，请稍后重试；未重复消费同一待处理请求。"
                event_type = "map_pending_busy"
            elif code == "PENDING_EXPIRED":
                reply = "地点补充请求已过期，请重新发起“定位到某地点”。"
                event_type = "map_pending_expired"
            elif code in ("PENDING_NOT_FOUND", "PENDING_NOT_ACTIVE"):
                reply = "待处理的地点消歧已结束，请重新说明要定位的地点。"
                event_type = "map_pending_control"
            else:
                reply = claim.message or "待处理地点请求当前不可用，请稍后重试。"
                event_type = "map_pending_control"
            return self._pending_control_response(
                prepared,
                code="MAP_LOCATION_" + code,
                reply=reply,
                pending=claim.pending or pending,
                event_type=event_type,
                event_data={"interactionId": interaction_id},
            )
        claimed = claim.pending
        correction = relation == "CORRECTION"
        merged_parts, parent = merge_local_parts(claimed, fragment, correction=correction, correction_message=prompt)
        target_query = build_target_location(parent, merged_parts) or clean_fragment(fragment)
        command = build_map_location_command(target_query)
        if command is None or not target_query:
            self.sessions.release_map_pending_claim(
                session_id,
                interaction_id=interaction_id,
                claim_id=claim_id,
                error="INVALID_FOLLOWUP_QUERY",
            )
            return self._error_response(
                prepared,
                "MAP_LOCATION_FOLLOWUP_INVALID",
                "没有从这条补充中构造出有效的地点搜索词，请直接回复更具体的区/镇/村、道路或建筑名称。",
                pending_interaction=pending_summary(claimed),
            )
        prepared["_pending_followup"] = {
            "pending": claimed,
            "claimId": claim_id,
            "interactionId": interaction_id,
            "fragment": fragment,
            "correction": correction,
            "relation": relation,
        }
        return self._map_location_response(
            prepared,
            command,
            pending_claim=claimed,
            claim_id=claim_id,
            fragment=fragment,
            correction=correction,
            relation=relation,
        )

    def _map_location_response(
        self,
        prepared: dict[str, Any],
        command: Any,
        *,
        pending_claim: dict[str, Any] | None = None,
        claim_id: str | None = None,
        fragment: str | None = None,
        correction: bool = False,
        relation: str = "SUPPLEMENT",
    ) -> dict[str, Any]:
        """纯地图定位：只返回地图操作 UI 事件，不创建区域/任务，不改写分析草稿与确认状态。"""
        session_id = str(prepared["session_id"])
        pending_for_event: dict[str, Any] | None = pending_claim

        def release_claim(error: str) -> dict[str, Any] | None:
            nonlocal pending_for_event
            if isinstance(pending_claim, dict) and claim_id:
                released = self.sessions.release_map_pending_claim(
                    session_id,
                    interaction_id=str(pending_claim.get("interactionId") or ""),
                    claim_id=claim_id,
                    error=error,
                )
                if released is not None:
                    pending_for_event = released
            return pending_for_event

        if self.map_location is None:
            release_claim("MAP_LOCATION_UNAVAILABLE")
            return self._error_response(
                prepared,
                "MAP_LOCATION_UNAVAILABLE",
                "地图定位服务未配置，请使用地图搜索框或稍后重试。",
                pending_interaction=pending_summary(pending_for_event),
            )
        try:
            result = self.map_location.locate(
                command,
                region_id=prepared.get("current_region_id"),
                user_location=browser_gps_from_state(prepared.get("initial_state") or {}),
            )
        except Exception as exc:  # noqa: BLE001 - 外部地点搜索失败不能伪造坐标
            logger.warning("map location lookup failed session=%s error=%s", prepared.get("session_id"), type(exc).__name__)
            release_claim(f"SEARCH_EXCEPTION:{type(exc).__name__}")
            return self._error_response(
                prepared,
                "MAP_LOCATION_UNAVAILABLE",
                "地图定位服务暂不可用，请稍后重试、使用地图搜索框，或直接输入行政区/地址进行区域分析。",
                pending_interaction=pending_summary(pending_for_event),
            )
        if result.status == "LOCATION_REQUIRED":
            release_claim("LOCATION_REQUIRED")
            return self._error_response(
                prepared,
                "LOCATION_REQUIRED",
                "还没有拿到本轮浏览器定位，无法返回当前位置。请在浏览器允许位置权限后重试，或直接输入地点。",
                pending_interaction=pending_summary(pending_for_event),
            )
        if result.status == "LOCATION_INVALID":
            release_claim("LOCATION_INVALID")
            return self._error_response(
                prepared,
                "LOCATION_INVALID",
                "本轮浏览器定位坐标无效，已拒绝使用。请允许位置权限后重试，或直接输入地点。",
                pending_interaction=pending_summary(pending_for_event),
            )
        if result.status == "LOCATION_ACCURACY_INSUFFICIENT":
            release_claim("LOCATION_ACCURACY_INSUFFICIENT")
            return self._error_response(
                prepared,
                "LOCATION_ACCURACY_INSUFFICIENT",
                "本轮浏览器定位精度不足，无法可靠返回当前位置。请开启设备定位后重试，或直接输入地点。",
                pending_interaction=pending_summary(pending_for_event),
            )
        if result.status == "NOT_FOUND":
            release_claim("NOT_FOUND")
            not_found_reply = (
                f"没有找到“{command.query}”。上一轮地点信息已保留，你可以继续补充更具体的区/镇/村、道路或建筑名称后重试。"
                if pending_claim
                else f"没有找到“{command.query}”。请补充更完整的省/市/区或地标名称后重试。"
            )
            return self._error_response(
                prepared,
                "MAP_LOCATION_NOT_FOUND",
                not_found_reply,
                pending_interaction=pending_summary(pending_for_event),
            )
        response = None
        if result.status == "AMBIGUOUS":
            search_note = getattr(result, "search_note", None)
            if isinstance(pending_claim, dict) and claim_id:
                updated = self.sessions.update_map_pending_from_search(
                    session_id,
                    interaction_id=str(pending_claim.get("interactionId") or ""),
                    claim_id=claim_id,
                    fragment=fragment or command.query,
                    candidates=list(result.candidates),
                    correction=bool(correction),
                    correction_message=str(prepared.get("prompt") or ""),
                    command_query=command.query,
                    relation=relation,
                    ttl_seconds=self._pending_ttl(),
                )
                if updated is None:
                    return self._pending_control_response(
                        prepared,
                        code="MAP_LOCATION_PENDING_SUPERSEDED",
                        reply="该地点消歧已被取消或被新请求替换，本次不更新位置。",
                        pending=pending_claim,
                        event_type="map_pending_control",
                        event_data={"interactionId": pending_claim.get("interactionId")},
                    )
                pending_for_event = updated
                if search_note:
                    lines = [str(search_note)]
                else:
                    lines = [f"结合上一轮地点上下文，补充“{fragment or command.query}”后仍有多个匹配地点，请选择更具体的地点："]
            else:
                pending_for_event = self.sessions.create_map_pending(
                    session_id,
                    original_query=command.query,
                    command_query=command.query,
                    candidates=list(result.candidates),
                    ttl_seconds=self._pending_ttl(),
                )
                if search_note:
                    lines = [str(search_note)]
                elif len(result.candidates) == 1:
                    lines = [f"“{command.query}”找到以下候选地点，请确认："]
                else:
                    lines = [f"“{command.query}”有多个匹配地点，请选择更具体的地点："]
            for index, candidate in enumerate(result.candidates, start=1):
                address = candidate.formatted_address if candidate.formatted_address and candidate.formatted_address != candidate.location_name else ""
                lines.append(f"{index}. {candidate.location_name}" + (f"（{address}）" if address else ""))
            examples = [candidate.location_name for candidate in result.candidates[:2]]
            if examples:
                advice = " 或 ".join(f"“定位到{name}”" for name in examples)
                lines.append(f"请回复更具体的名称，例如 {advice}。不会自动猜测并锁定其他城市。")
            else:
                lines.append("请回复更具体的名称。不会自动猜测并锁定其他城市。")
            reply = "\n".join(lines)
            events = [
                {
                    "type": "map_choice_required",
                    "data": {
                        "operation": "MAP_CHOOSE_LOCATION",
                        "query": command.query,
                        "searchQuery": getattr(result, "search_query", None) or command.query,
                        "fallback": bool(search_note),
                        "searchNote": search_note,
                        "candidates": [candidate.ui_dump() for candidate in result.candidates],
                        "interactionId": pending_for_event.get("interactionId") if pending_for_event else None,
                        "targetLocation": pending_for_event.get("targetLocation") if pending_for_event else None,
                        "parentLocation": pending_for_event.get("parentLocation") if pending_for_event else None,
                        "pendingInteraction": pending_summary(pending_for_event),
                    },
                },
                {"type": "agent_text", "data": {"text": reply}},
            ]
            response = self._error_response(
                prepared,
                "MAP_LOCATION_CHOICE_REQUIRED",
                reply,
                pending_interaction=pending_summary(pending_for_event),
            )
        else:
            selected = result.selected
            if selected is None:
                release_claim("NO_SELECTED_CANDIDATE")
                return self._error_response(
                    prepared,
                    "MAP_LOCATION_UNAVAILABLE",
                    "地图定位未返回可用地点，请重试。",
                    pending_interaction=pending_summary(pending_for_event),
                )
            if isinstance(pending_claim, dict) and claim_id:
                resolved = self.sessions.resolve_map_pending(
                    session_id,
                    interaction_id=str(pending_claim.get("interactionId") or ""),
                    claim_id=claim_id,
                    selected_candidate=selected,
                    fragment=fragment or command.query,
                    relation=relation,
                )
                if resolved is None:
                    return self._pending_control_response(
                        prepared,
                        code="MAP_LOCATION_PENDING_SUPERSEDED",
                        reply="该地点消歧已被取消或被新请求替换，本次不更新位置。",
                        pending=pending_claim,
                        event_type="map_pending_control",
                        event_data={"interactionId": pending_claim.get("interactionId")},
                    )
                pending_for_event = resolved
                reply = (
                    f"已结合上一轮地点上下文定位到：{selected.location_name}"
                    + (f"（{selected.formatted_address}）" if selected.formatted_address and selected.formatted_address != selected.location_name else "")
                    + "。已请求地图移动到该地点并添加定位标记；本次仅做地图定位，不会创建分析任务或修改当前分析区域。"
                )
            else:
                pending_for_event = None
                reply = (
                    f"已定位到：{selected.location_name}"
                    + (f"（{selected.formatted_address}）" if selected.formatted_address and selected.formatted_address != selected.location_name else "")
                    + "。已请求地图移动到该地点并添加定位标记；本次仅做地图定位，不会创建分析任务或修改当前分析区域。"
                )
            data = selected.ui_dump()
            data.update(
                {
                    "operation": "MAP_FLY_TO",
                    "locationSource": "BROWSER_GPS"
                    if selected.provider == "BROWSER_GEOLOCATION"
                    else "MAP_POI",
                }
            )
            events = [
                {"type": "map_fly_to", "data": data},
                {"type": "agent_text", "data": {"text": reply}},
            ]
            response = self._error_response(
                prepared,
                "MAP_LOCATION",
                reply,
                pending_interaction=pending_summary(pending_for_event),
            )
        # Convert the generic error envelope into a successful map-operation response.
        response.update(
            {
                "supported": True,
                "parseSource": "MAP_LOCATION",
                "warning": None,
                "warnings": [],
                "reply": reply,
                "uiEvents": events,
                "pendingInteraction": pending_summary(pending_for_event),
            }
        )
        if isinstance(response.get("budget"), dict):
            response["budget"]["errorCode"] = None
        return AgentChatResponse.model_validate(response).model_dump(mode="json")

    # ----------------------------------------------------------- chat streaming
