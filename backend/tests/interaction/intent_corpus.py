"""Labeled Chinese intent corpus + deterministic production-branch predictor.

Context is explicit: the same short phrase can mean different intents with a pending
location, an existing draft, or no context. Labels are semantic categories from the
interaction quality specification, not just keyword buckets.
"""

from __future__ import annotations

import re
from typing import Any

from app.application.agent_chat_service import (
    _PENDING_CANCEL_RE,
    AgentChatService,
    _extract_pending_correction,
    _is_confirm_text,
    _looks_like_new_analysis,
    _looks_like_non_location_chat,
)
from app.application.agent_draft_updates import detect_draft_update
from app.application.location_context_service import requires_real_browser_gps
from app.application.map_location_service import looks_like_location_reassignment_cue, parse_map_location_command

MAP_LOCATION = "地图定位"
LOCATION_CHANGE = "地点修改"
LOCATION_SUPPLEMENT = "地点补充"
DISAMBIGUATION = "地点消歧"
ANALYSIS = "分析请求"
DRAFT_UPDATE = "参数修改"
CONFIRM = "任务确认"
CANCEL = "任务取消"
GPS = "GPS定位"
OTHER = "无关新请求"

LABELS = [MAP_LOCATION, LOCATION_CHANGE, LOCATION_SUPPLEMENT, DISAMBIGUATION, ANALYSIS, DRAFT_UPDATE, CONFIRM, CANCEL, GPS, OTHER]

BUFFER_DRAFT = {
    "regionId": "region_eval_buffer",
    "regionResolved": {"regionType": "ADDRESS_BUFFER", "radiusMeters": 2000, "regionId": "region_eval_buffer"},
    "regionIntent": {"type": "ADDRESS_BUFFER", "address": "某地点", "radiusMeters": 2000},
    "parameters": {"newFacilityCount": {"value": 3, "source": "AUTO_ESTIMATED"}},
}
PENDING_MAP = {
    "interactionId": "pi_eval",
    "interactionType": "MAP_LOCATION_DISAMBIGUATION",
    "status": "PENDING",
    "candidateResults": [
        {"locationName": "玄州县青石镇人民政府", "placeId": "poi_eval_1", "longitude": 113.8, "latitude": 35.2},
        {"locationName": "玄州县青石镇中心小学", "placeId": "poi_eval_2", "longitude": 113.81, "latitude": 35.21},
    ],
}


def predict_intent(message: str, context: dict[str, Any] | None = None) -> str:
    ctx = context or {}
    pending = ctx.get("pending_map")
    draft = ctx.get("draft")
    text = (message or "").strip()
    if pending:
        if AgentChatService._match_pending_candidate(text, pending) is not None:
            return DISAMBIGUATION
        if _PENDING_CANCEL_RE.match(text):
            return CANCEL
        command = parse_map_location_command(text)
        if command is not None:
            if command.user_current:
                return GPS
            return LOCATION_CHANGE if (looks_like_location_reassignment_cue(text) or "重新定位到" in text) else MAP_LOCATION
        if requires_real_browser_gps(text):
            return GPS
        if _looks_like_new_analysis(text):
            return ANALYSIS
        if _extract_pending_correction(text) is not None or not _looks_like_non_location_chat(text):
            return LOCATION_SUPPLEMENT
        return OTHER
    command = parse_map_location_command(text)
    if command is not None:
        if command.user_current:
            return GPS
        return LOCATION_CHANGE if (looks_like_location_reassignment_cue(text) or "重新定位到" in text) else MAP_LOCATION
    if requires_real_browser_gps(text):
        return GPS
    if draft:
        update = detect_draft_update(text, draft)
        if update is not None and update.has_update:
            if update.cancel_draft:
                return CANCEL
            return DRAFT_UPDATE
    if _is_confirm_text(text):
        return CONFIRM
    if re.fullmatch(r"(?:取消|停止|放弃|终止)(?:当前|本次|这个)?任务[。.!！]?", text):
        return CANCEL
    if _PENDING_CANCEL_RE.match(text):
        return CANCEL
    if _looks_like_new_analysis(text):
        return ANALYSIS
    if _looks_like_non_location_chat(text):
        return OTHER
    return OTHER


NO_CONTEXT = {"draft": None, "pending_map": None}
DRAFT_CONTEXT = {"draft": BUFFER_DRAFT, "pending_map": None}
PENDING_CONTEXT = {"draft": None, "pending_map": PENDING_MAP}

CASES: list[tuple[str, str, dict[str, Any]]] = [
    # MAP_LOCATION
    ("定位到青石镇", MAP_LOCATION, NO_CONTEXT),
    ("请帮我把地图移动到青石镇", MAP_LOCATION, NO_CONTEXT),
    ("导航到青石镇", MAP_LOCATION, NO_CONTEXT),
    ("查看青石镇在哪里", MAP_LOCATION, NO_CONTEXT),
    ("青石镇的位置", MAP_LOCATION, NO_CONTEXT),
    ("带我去看看白石村", MAP_LOCATION, NO_CONTEXT),
    # LOCATION_CHANGE
    ("将当前位置改成青石镇", LOCATION_CHANGE, NO_CONTEXT),
    ("把分析中心切换到青石镇", LOCATION_CHANGE, NO_CONTEXT),
    ("将地图中心设到青石镇", LOCATION_CHANGE, NO_CONTEXT),
    ("以后以青石镇作为分析中心", LOCATION_CHANGE, NO_CONTEXT),
    ("把青石镇设为当前位置", LOCATION_CHANGE, NO_CONTEXT),
    ("重新定位到青石镇", LOCATION_CHANGE, NO_CONTEXT),
    # LOCATION_SUPPLEMENT
    ("白石村", LOCATION_SUPPLEMENT, PENDING_CONTEXT),
    ("青石镇白石村", LOCATION_SUPPLEMENT, PENDING_CONTEXT),
    ("玄州县青石镇白石村", LOCATION_SUPPLEMENT, PENDING_CONTEXT),
    ("不是镇政府，是白石村", LOCATION_SUPPLEMENT, PENDING_CONTEXT),
    ("说错了，应该是白石村", LOCATION_SUPPLEMENT, PENDING_CONTEXT),
    ("更正为白石村", LOCATION_SUPPLEMENT, PENDING_CONTEXT),
    # DISAMBIGUATION
    ("1", DISAMBIGUATION, PENDING_CONTEXT),
    ("第二个", DISAMBIGUATION, PENDING_CONTEXT),
    ("选择第1个", DISAMBIGUATION, PENDING_CONTEXT),
    ("玄州县青石镇人民政府", DISAMBIGUATION, PENDING_CONTEXT),
    ("定位到玄州县青石镇中心小学", DISAMBIGUATION, PENDING_CONTEXT),
    # ANALYSIS
    ("分析深圳市南山区药店覆盖，推荐 2 家，服务半径 800 米", ANALYSIS, NO_CONTEXT),
    ("看看青石镇附近2km的药店", ANALYSIS, NO_CONTEXT),
    ("帮我在青石镇周边3公里做覆盖评估", ANALYSIS, NO_CONTEXT),
    ("分析当前位置2km内药店", ANALYSIS, NO_CONTEXT),
    ("只分析现状", ANALYSIS, NO_CONTEXT),
    ("在已选区域推荐几个候选点", ANALYSIS, NO_CONTEXT),
    ("分析青石镇药店覆盖", ANALYSIS, DRAFT_CONTEXT),
    ("分析1km以内的药店分布", ANALYSIS, NO_CONTEXT),
    ("分析1km以内的药店分布", ANALYSIS, DRAFT_CONTEXT),
    # DRAFT_UPDATE
    ("1km吧", DRAFT_UPDATE, DRAFT_CONTEXT),
    ("分析1公里吧", DRAFT_UPDATE, DRAFT_CONTEXT),
    ("分析一下3km吧", DRAFT_UPDATE, DRAFT_CONTEXT),
    ("帮我分析500米", DRAFT_UPDATE, DRAFT_CONTEXT),
    ("500米", DRAFT_UPDATE, DRAFT_CONTEXT),
    ("3000米", DRAFT_UPDATE, DRAFT_CONTEXT),
    ("那3000米吧", DRAFT_UPDATE, DRAFT_CONTEXT),
    ("服务半径改成1000米", DRAFT_UPDATE, DRAFT_CONTEXT),
    ("把半径改成1000米", DRAFT_UPDATE, DRAFT_CONTEXT),
    ("覆盖阈值调整为500米", DRAFT_UPDATE, DRAFT_CONTEXT),
    ("修改服务半径", DRAFT_UPDATE, DRAFT_CONTEXT),
    ("数量3", DRAFT_UPDATE, DRAFT_CONTEXT),
    ("数量0", DRAFT_UPDATE, DRAFT_CONTEXT),
    ("三家", DRAFT_UPDATE, DRAFT_CONTEXT),
    ("0", DRAFT_UPDATE, DRAFT_CONTEXT),
    ("只分析现状", DRAFT_UPDATE, DRAFT_CONTEXT),
    ("新增数量设为2", DRAFT_UPDATE, DRAFT_CONTEXT),
    ("推荐 2 家", DRAFT_UPDATE, DRAFT_CONTEXT),
    ("同时把半径和数量改成1000米和3家", DRAFT_UPDATE, DRAFT_CONTEXT),
    ("服务半径1000米，新增2家", DRAFT_UPDATE, DRAFT_CONTEXT),
    ("1km，3家吧", DRAFT_UPDATE, DRAFT_CONTEXT),
    ("把半径改成1000米并确认", DRAFT_UPDATE, DRAFT_CONTEXT),
    ("我说的不是1km吗", DRAFT_UPDATE, DRAFT_CONTEXT),
    ("服务半径不是1000吗", DRAFT_UPDATE, DRAFT_CONTEXT),
    # CONFIRM
    ("确认", CONFIRM, DRAFT_CONTEXT),
    ("开始分析", CONFIRM, DRAFT_CONTEXT),
    ("开始吧", CONFIRM, DRAFT_CONTEXT),
    ("确认并开始", CONFIRM, DRAFT_CONTEXT),
    ("可以开始", CONFIRM, DRAFT_CONTEXT),
    # CANCEL
    ("取消修改", CANCEL, DRAFT_CONTEXT),
    ("不用分析了", CANCEL, DRAFT_CONTEXT),
    ("清空草稿", CANCEL, DRAFT_CONTEXT),
    ("算了，取消", CANCEL, PENDING_CONTEXT),
    ("不找了", CANCEL, PENDING_CONTEXT),
    ("取消任务", CANCEL, NO_CONTEXT),
    # GPS
    ("重新定位我真实的当前位置", GPS, NO_CONTEXT),
    ("用我的真实位置", GPS, NO_CONTEXT),
    ("获取我的当前位置", GPS, NO_CONTEXT),
    ("重新获取当前定位", GPS, DRAFT_CONTEXT),
    ("分析我真实的位置附近1km药店", GPS, NO_CONTEXT),
    # OTHER
    ("你好", OTHER, NO_CONTEXT),
    ("你是谁", OTHER, NO_CONTEXT),
    ("今天天气怎么样", OTHER, NO_CONTEXT),
    ("帮我写一首诗", OTHER, NO_CONTEXT),
    ("谢谢", OTHER, NO_CONTEXT),
    ("今天天气怎么样", OTHER, DRAFT_CONTEXT),
]


def evaluate(cases: list[tuple[str, str, dict[str, Any]]] | None = None) -> dict[str, Any]:
    rows = cases or CASES
    matrix: dict[str, dict[str, int]] = {label: {other: 0 for other in LABELS} for label in LABELS}
    errors: list[dict[str, str]] = []
    for message, expected, context in rows:
        predicted = predict_intent(message, context)
        matrix[expected][predicted] += 1
        if predicted != expected:
            errors.append({"message": message, "expected": expected, "predicted": predicted})
    total = len(rows)
    correct = total - len(errors)
    risky_target = {ANALYSIS, CONFIRM, GPS, MAP_LOCATION, LOCATION_CHANGE, DRAFT_UPDATE, CANCEL}
    high_risk_errors = [error for error in errors if error["expected"] in risky_target or error["predicted"] in risky_target]
    return {
        "total": total,
        "correct": correct,
        "accuracy": correct / total if total else 0.0,
        "errors": errors,
        "highRiskErrors": high_risk_errors,
        "matrix": matrix,
    }


__all__ = ["CASES", "LABELS", "evaluate", "predict_intent"]
