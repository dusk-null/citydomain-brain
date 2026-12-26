"""Context-aware deterministic updates for an existing analysis draft.

Only interprets the current message **relative to an already persisted draft**. It never
parses an initial request, never calls an LLM/Provider, never computes GIS geometry and
never edits a task. The Conversation Graph remains the single place that validates and
persists the resulting draft / confirmation token.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from app.domain.parsing import _to_int

_CANCEL_DRAFT_RE = re.compile(
    r"^\s*(?:取消(?:当前|本次|这个|刚才的)?(?:分析|草稿|修改|编辑)?(?:吧)?|"
    r"算了[，,\s]*(?:不分析了|取消分析|取消当前分析|取消草稿|不用分析了|取消修改)?|"
    r"不用分析了|不分析了|放弃(?:当前|本次)?(?:分析|草稿)|不要分析了|清空草稿|"
    r"撤销(?:修改|上次修改|刚才的修改))\s*[。.!！?？]*$"
)
_SERVICE_KEYWORD_RE = re.compile(r"服务半径|覆盖半径|服务阈值|覆盖阈值|服务范围|覆盖范围|服务距离|半径|阈值")
_REGION_KEYWORD_RE = re.compile(r"分析半径|区域半径|范围半径|分析范围|区域范围|范围")
_DISTANCE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(公里|千米|km|KM|Km|米|m|M)")
_NUMBER_TOKEN = r"(?:\d+|[一二两三四五六七八九十]{1,3})"
_BARE_COUNT_RE = re.compile(
    rf"^\s*(?:那|那就|就|要|选|推荐|新增|改成|改为|调整为|调整成|换成|设为|设置为|到|变成|变为)?\s*({_NUMBER_TOKEN})\s*"
    r"(?:家|个|处|座|所)?\s*(?:吧|啊|呀|了|好了)?\s*[。.!！?？]*\s*$"
)
_EXPLICIT_COUNT_UNIT_RE = re.compile(rf"({_NUMBER_TOKEN})\s*(?:家|个|处|座|所)")
_EXPLICIT_COUNT_RE = re.compile(
    rf"(?:新增(?:设施)?数量|推荐(?:设施)?数量|设施数量|数量)\s*(?:改成|改为|调整为|调整成|设为|设置为|是|为|到|变成|变为|:|=)?\s*({_NUMBER_TOKEN})(?!\s*(?:米|m|M|公里|千米|km))"
)
_COVERAGE_ONLY_RE = re.compile(r"只分析现状|只看现状|只分析覆盖|只分析现状覆盖|仅分析现状|只看覆盖|只做覆盖|只做现状分析")
_TRAILING_CONFIRM_RE = re.compile(r"(?:[，,\s]*(?:然后|再|之后)?(?:确认|开始分析|开始执行|开始))+\s*[。.!！?？]*\s*$")
_CORRECTIVE_DISTANCE_PREFIX_RE = re.compile(
    r"^(?:我)?(?:(?:说的|说过|说的是|的意思)?(?:不是|并非)|(?:是)?说(?:的|了)?(?:是)?|指的是|要的是|明明|本来就是|应该是|是)\s*"
)
_CORRECTIVE_DISTANCE_SUFFIX_RE = re.compile(
    r"\s*(?:范围)?(?:以内|内)?\s*(?:吗|嘛|啊|呀|吧|呢|了)?\s*[。.!！?？]*\s*$"
)


@dataclass(frozen=True)
class DraftUpdateIntent:
    cancel_draft: bool = False
    region_radius_meters: float | None = None
    service_threshold_meters: float | None = None
    new_facility_count: int | None = None
    missing_value: bool = False
    invalid_region_buffer: bool = False
    ignored_confirm_suffix: bool = False
    has_update: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "cancel_draft": self.cancel_draft,
            "regionRadiusMeters": self.region_radius_meters,
            "serviceThresholdMeters": self.service_threshold_meters,
            "newFacilityCount": self.new_facility_count,
            "missingValue": self.missing_value,
            "invalidRegionBuffer": self.invalid_region_buffer,
            "ignoredConfirmSuffix": self.ignored_confirm_suffix,
        }


def _distance_meters(clause: str) -> float | None:
    match = _DISTANCE_RE.search(clause)
    if not match:
        return None
    value = float(match.group(1))
    if match.group(2).lower() in ("公里", "千米", "km"):
        value *= 1000.0
    return value if value > 0 else None


def _corrective_distance(clause: str) -> float | None:
    """Parse “我说的不是1km吗 / 我是说1km / 不是1km吗” as a distance correction."""
    cleaned = _CORRECTIVE_DISTANCE_PREFIX_RE.sub("", clause, count=1).strip()
    cleaned = _CORRECTIVE_DISTANCE_SUFFIX_RE.sub("", cleaned).strip()
    match = re.fullmatch(
        r"(?:那|那就|就|改成|改为|换成|换为|调成|调为|调整为|调整成|设置成|设为|到|变成|变为)?\s*"
        r"(\d+(?:\.\d+)?)\s*(公里|千米|km|KM|Km|米|m|M)",
        cleaned,
    )
    if not match:
        return None
    value = float(match.group(1))
    if match.group(2).lower() in ("公里", "千米", "km"):
        value *= 1000.0
    return value if value > 0 else None


def _split_clauses(message: str) -> list[str]:
    # Multi-parameter updates can be separated by punctuation or conjunctions. Do not
    # split phrases like “半径和数量” (the conjunction is not followed by a value).
    text = re.sub(r"\s*(?:同时|并且|以及)\s*", "，", message)
    text = re.sub(r"[，,；;]\s*", "，", text)
    text = re.sub(r"和(?=\s*(?:\d|[一二两三四五六七八九十]))", "，", text)
    text = re.sub(r"并(?=\s*(?:新增|推荐|数量|服务|覆盖|半径|阈值|范围))", "，", text)
    return [part.strip() for part in text.split("，") if part.strip()]


def _buffer_region(draft: dict[str, Any]) -> bool:
    intent = draft.get("regionIntent") if isinstance(draft.get("regionIntent"), dict) else {}
    resolved_region = draft.get("regionResolved") if isinstance(draft.get("regionResolved"), dict) else {}
    return bool(
        draft.get("regionId")
        and (
            (
                intent.get("type") in ("ADDRESS_BUFFER", "USER_LOCATION")
                and intent.get("radiusMeters") is not None
            )
            or (
                resolved_region.get("regionType") == "ADDRESS_BUFFER"
                and resolved_region.get("radiusMeters") is not None
            )
        )
    )


def _awaiting_region_radius(draft: dict[str, Any]) -> bool:
    """An address/current-location draft exists but is waiting for its range radius."""
    intent = draft.get("regionIntent") if isinstance(draft.get("regionIntent"), dict) else {}
    return bool(
        not draft.get("regionId")
        and intent.get("type") in ("ADDRESS_BUFFER", "USER_LOCATION")
        and intent.get("radiusMeters") is None
    )


def detect_draft_update(message: str, previous_draft: dict[str, Any] | None) -> DraftUpdateIntent | None:
    """Return a structured edit only when there is an existing draft and the whole message
    is a draft edit/cancellation (plus optional trailing “并确认”, which is deliberately
    NOT executed in the same turn). Otherwise return None to let normal parsing proceed."""
    if not isinstance(previous_draft, dict) or not previous_draft:
        return None
    has_draft_identity = bool(previous_draft.get("regionId") or previous_draft.get("parameters") or previous_draft.get("regionIntent"))
    if not has_draft_identity:
        return None
    raw = (message or "").strip()
    if not raw:
        return None
    if _CANCEL_DRAFT_RE.match(raw):
        return DraftUpdateIntent(cancel_draft=True, has_update=True)
    trailing_confirm = bool(_TRAILING_CONFIRM_RE.search(raw))
    text = _TRAILING_CONFIRM_RE.sub("", raw).strip()
    if not text:
        return None
    buffer = _buffer_region(previous_draft)
    awaiting_radius = _awaiting_region_radius(previous_draft)
    range_context = buffer or awaiting_radius
    clauses = _split_clauses(text)
    if not clauses:
        return None
    region_radius: float | None = None
    service_threshold: float | None = None
    facility_count: int | None = None
    missing_value = False
    invalid_region_buffer = False
    for clause in clauses:
        clean = clause.strip()
        if not clean:
            continue
        if _COVERAGE_ONLY_RE.search(clean):
            facility_count = 0
            continue
        distance = _distance_meters(clean)
        if _SERVICE_KEYWORD_RE.search(clean):
            if distance is None:
                missing_value = True
            elif awaiting_radius:
                # The active blocking question is “what is the analysis range radius?”.
                # A direct reply such as “服务半径1km” answers that pending question; it
                # must not only set the pharmacy threshold and leave the region unresolved.
                region_radius = distance
            else:
                service_threshold = distance
            continue
        corrective_distance = _corrective_distance(clean)
        if corrective_distance is not None:
            if range_context:
                region_radius = corrective_distance
            else:
                service_threshold = corrective_distance
            continue
        if _REGION_KEYWORD_RE.search(clean):
            if distance is None:
                missing_value = True
            elif range_context:
                region_radius = distance
            else:
                invalid_region_buffer = True
            continue
        # Bare distance only (e.g. “1km吧”, “500米”, “改成3000米”, “分析1公里吧”) — in an
        # existing draft this is a draft edit, not a stateless initial request. Context
        # decides whether it resizes the buffer region or the service threshold parameter.
        # The optional leading verb covers “分析1公里吧/看看2km/帮我分析500米” yet never
        # swallows a full prompt like “分析1km以内的药店分布” (the trailing text fails the end anchor).
        bare_distance = re.fullmatch(
            r"\s*(?:(?:那|那就|就|帮我|请|附近|周边|周围|按|分析|分析一下|分析下|看看|看一下|"
            r"改成|改为|换成|换为|调成|调为|调整为|调整成|设置成|设为|到|变成|变为|取)\s*)*"
            r"(\d+(?:\.\d+)?)\s*(公里|千米|km|KM|Km|米|m|M)\s*(?:范围)?(?:以内|内)?\s*(?:吧|啊|呀|了)?\s*[。.!！?？]*",
            clean,
        )
        if bare_distance:
            value = float(bare_distance.group(1))
            if bare_distance.group(2).lower() in ("公里", "千米", "km"):
                value *= 1000.0
            if value <= 0:
                missing_value = True
            elif range_context:
                region_radius = value
            else:
                service_threshold = value
            continue
        bare_count = _BARE_COUNT_RE.match(clean)
        if bare_count:
            value = _to_int(bare_count.group(1))
            if value is not None:
                facility_count = value
            continue
        count_match = _EXPLICIT_COUNT_RE.search(clean)
        if count_match:
            value = _to_int(count_match.group(1))
            if value is not None:
                facility_count = value
                continue
        unit_count = _EXPLICIT_COUNT_UNIT_RE.search(clean)
        if unit_count and re.search(r"数量|新增|推荐|改成|改为|调整|设为|设置|到|变成|变为|^", clean):
            value = _to_int(unit_count.group(1))
            if value is not None:
                facility_count = value
                continue
        # A clause that is neither a value edit nor a narrow modifier: not a draft edit.
        # Do not hijack new analysis / new location / arbitrary chat.
        return None
    if region_radius is None and service_threshold is None and facility_count is None and not missing_value and not invalid_region_buffer:
        return None
    return DraftUpdateIntent(
        region_radius_meters=region_radius,
        service_threshold_meters=service_threshold,
        new_facility_count=facility_count,
        missing_value=missing_value,
        invalid_region_buffer=invalid_region_buffer,
        ignored_confirm_suffix=trailing_confirm,
        has_update=True,
    )


__all__ = ["DraftUpdateIntent", "detect_draft_update"]
