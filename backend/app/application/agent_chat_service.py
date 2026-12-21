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
import time
import uuid
from collections.abc import Iterator
from typing import Any

from app.application.agent_budget import AgentBudgetExceeded, AgentLoopStopped
from app.application.agent_draft_fingerprint import draft_fingerprint
from app.application.agent_draft_updates import detect_draft_update
from app.application.agent_dto import AgentChatRequest, AgentChatResponse
from app.application.agent_session_service import AgentSessionService
from app.application.location_context_service import browser_gps_from_state, requires_real_browser_gps
from app.application.map_location_service import (
    MapLocationCommand,
    MapLocationService,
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
    "直接告诉我：分析哪个区域（例如“深圳市南山区”“深圳大学附近 3 公里”，或先在地图绘制区域）、"
    "想看覆盖现状还是推荐选址、服务半径多少（默认 800 米）；新增数量可以不说，系统会按区域面积自动评估。"
    "例如：“分析深圳市南山区药店覆盖，推荐 3 家，服务半径 800 米”。"
    "涉及空间分析时，我会解析区域并调用分析工具；未指定新增数量时会自动评估并直接开始分析。"
)


def _is_small_talk(text: str) -> bool:
    compact = re.sub(r"[\s,，。.!！?？~～、]+", "", (text or "").strip().lower())
    # 统一去掉标点后再比较，兼容 “Hello!” “你好呀？” 等简单变体
    compact = compact.replace("呀", "").replace("啊", "") if compact in {"你好呀", "你好啊", "hello啊"} else compact
    for item in _GREETINGS:
        if compact == re.sub(r"[\s,，。.!！?？~～、]+", "", item.lower()):
            return True
    return False


_META_QUESTIONS = {
    "你是谁", "你是什么", "你叫什么", "你叫什么名字", "介绍一下你", "介绍下你自己", "介绍一下你自己",
    "自我介绍", "你能做什么", "你会什么", "你可以干什么", "你能帮我什么", "你能干什么", "你可以做什么",
    "你有什么功能", "你有哪些功能", "那你能做什么", "那你能干什么", "你能帮我做什么", "你可以帮我做什么",
    "你是做什么的", "你是干什么的", "你会做什么", "你能做啥", "who are you", "what are you", "what can you do",
}
_META_REPLY = (
    "我是城域智脑 CityDomain Brain，一个面向药店选址与覆盖分析的 AI 工作台助手。"
    "你可以直接和我聊需求，例如“分析河南师范大学附近 2 公里的药店”；"
    "我会先理解你的意思：如果涉及某个区域的空间分析，就解析区域/参数并定位到地图上，"
    "再用真实数据做覆盖、候选评分和 MCLP 选址优化。也可以先在地图绘制区域，或问我怎么用、数据来源与限制。"
)
_LLM_UNAVAILABLE_CHAT_REPLY = (
    "我暂时没能连接到对话模型，所以这句闲聊没有正常回复，也不会把它当成区域解析。"
    "你可以稍后再说一次；如果要分析区域，直接告诉我“分析哪个区域、多远的药店”，例如“分析河南师范大学附近2km的药店”。"
)
_ANALYSIS_HINTS = (
    "分析", "评估", "覆盖", "选址", "推荐", "药店", "服务半径", "半径", "地图", "区域", "附近",
    "公里", "km", "新增", "候选", "坐标", "空间", "数据", "任务",
    "区", "县", "市", "省", "镇", "街道", "大学", "学院", "校区",
)

_MAP_LOCATION_GUIDANCE = (
    "我可以进行地图定位。请补充明确的地点，例如“定位到某地点”或“把当前位置改成某地点”；"
    "如果要做药店分析，请说明区域、半径和分析目标。"
)
_MAP_LOCATION_FALLBACK_CUES = (
    "地图", "定位", "导航", "带我", "跳转", "跳到", "移动到", "移到", "中心移动",
    "在哪里", "在哪儿", "在哪", "的位置",
)
_MAP_LOCATION_FALLBACK_EXCLUDE = (
    "分析", "评估", "覆盖", "选址", "推荐", "药店", "药房", "服务半径", "半径", "候选",
    "优化", "需求", "设施", "多少家", "几家", "任务", "报告", "导出", "取消", "重试", "确认", "开始",
)


def _is_meta_question(text: str) -> bool:
    compact = re.sub(r"[\s,，。.!！?？~～、]+", "", (text or "").strip().lower())
    return compact in _META_QUESTIONS


def _message_has_analysis_hint(text: str) -> bool:
    lowered = (text or "").strip().lower()
    return any(hint in lowered for hint in _ANALYSIS_HINTS)


def _looks_like_draft_followup(text: str) -> bool:
    """有草稿时，短回答/参数修改（“三家”“2”“改成1000米”“只分析现状”）应进入分析流程，不当作闲聊。"""
    lowered = (text or "").strip().lower()
    if not lowered:
        return False
    if re.search(r"\d", lowered):
        return True
    followup_words = ("家", "米", "半径", "数量", "服务", "现状", "只分析", "改成", "换成", "改为", "设为", "调成", "开始", "确认")
    return any(word in lowered for word in followup_words)


_PENDING_CANCEL_TOKEN = r"(?:算了|取消(?:这个|定位|请求)?|不找了|不用了|不要了|放弃|停止(?:定位|查找)?|不定位了|不了|暂时不|先不)"
_PENDING_CANCEL_RE = re.compile(
    rf"^\s*(?:{_PENDING_CANCEL_TOKEN}[\s,，。.!！?？、]*(?:吧|啊|呀|了|算了)?[\s,，。,!！?？、]*)+$"
)
_PENDING_CORRECTION_PATTERNS = (
    re.compile(r"^(?:不是|并不是|不是要|不要|别选|不是那个)[^，,。；;]*?[，,。；;\s]+(?:而是|应该是去|应该是|我要的是|我要|是|要|改成|改为|换成|换为|选择)\s*(?P<q>.+?)\s*$"),
    re.compile(r"^(?:更正|纠正|修正|我改一下|说错了)[，,:：\s]*(?:为|成|到)?\s*(?P<q>.+?)\s*$"),
    re.compile(r"^(?:而是|应该是去|应该是|我要的是|我说的是|准确地说?是|具体是)\s*(?P<q>.+?)\s*$"),
)
_PENDING_ANALYSIS_RE = re.compile(
    r"(?:分析|评估|统计|计算|覆盖|选址|推荐|服务半径|半径|多少家|候选|优化|新增|生成|报告|空间分析|距离分析|任务)"
)
_PENDING_RADIUS_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:公里|千米|km|KM|Km|米|m)")
_PENDING_FACILITY_NEARBY_RE = re.compile(r"(?:附近|周边).{0,16}(?:药店|药房|医院|学校|超市|设施)")
_PENDING_QUESTION_RE = re.compile(r"^(?:为什么|怎么|如何|什么|哪些|哪个|哪|谁|能不能|可以吗|是不是|真的吗|你好|谢谢|请问你|介绍一下|你能|告诉我为什么)")


def _extract_pending_correction(message: str) -> str | None:
    text = (message or "").strip()
    for pattern in _PENDING_CORRECTION_PATTERNS:
        match = pattern.match(text)
        if match is None:
            continue
        fragment = clean_fragment(match.group("q"))
        fragment = re.sub(r"^(?:应该是去|应该是|而是|我要的是|我说的是|准确地说?是|具体是|改成|改为|换成|换为|是|要|到|去)\s*", "", fragment).strip()
        if fragment and compact_place(fragment) in compact_place(text):
            return fragment
    return None


def _looks_like_new_analysis(text: str) -> bool:
    value = (text or "").strip()
    return bool(
        _PENDING_ANALYSIS_RE.search(value)
        or _PENDING_RADIUS_RE.search(value)
        or _PENDING_FACILITY_NEARBY_RE.search(value)
    )


def _looks_like_non_location_chat(text: str) -> bool:
    value = (text or "").strip()
    if not value:
        return True
    if _is_small_talk(value) or _is_meta_question(value):
        return True
    if _PENDING_QUESTION_RE.match(value):
        return True
    return False


class AgentChatService:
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
        return AgentChatResponse.model_validate(data).model_dump(mode="json")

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

        history = list(session.get("chatHistory") or [])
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
        trace = {
            "traceVersion": outcome.llm_audit.get("promptVersion") or "agent_loop_v3.0.0",
            "steps": outcome.steps,
            "toolCalls": outcome.tool_calls,
            "reflections": outcome.reflections,
            "status": outcome.llm_audit.get("validation", {}).get("status"),
            "fallbackReason": outcome.llm_audit.get("fallbackReason"),
            "calls": outcome.tool_trace,
            "llm": outcome.llm_audit,
            "verification": outcome.verification,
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
        history = list(session.get("chatHistory") or [])
        memory_key = str(prepared.get("memory_key") or prepared["session_id"])
        memory = self.sessions.get_agent_memory(memory_key)
        loop_context = self._loop_session_context(session)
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


__all__ = ["AGENT_CHAT_STREAM_EVENTS", "AgentChatService"]
