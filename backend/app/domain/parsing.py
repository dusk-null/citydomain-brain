"""共享的请求解析模型与确定性短回答规则（Domain 可被 Agent/Application 共同引用）。"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field


class RegionIntent(BaseModel):
    """自然语言中表达的分析区域意图。"""

    type: Literal["ADMINISTRATIVE", "ADDRESS_BUFFER", "DRAWING_REFERENCE", "USER_LOCATION", "NONE"] = Field(
        default="NONE",
        description=(
            "区域表达类型：ADMINISTRATIVE=行政区（南山区/深圳市南山区/广东省）；"
            "ADDRESS_BUFFER=地址+半径（深圳大学附近3公里/南山医院周边1.5km）；"
            "USER_LOCATION=用户说“我的位置/当前位置/我现在的位置/我附近”等依赖浏览器定位的当前位置；"
            "DRAWING_REFERENCE=指代刚才绘制/当前区域/我框的区域；未提及区域填 NONE。"
        ),
    )
    name: str | None = Field(default=None, description="ADMINISTRATIVE：行政区名称，如 南山区、深圳市、广东省；其余类型为 null")
    city: str | None = Field(default=None, description="ADMINISTRATIVE/ADDRESS_BUFFER：用于消歧的上级城市，如 深圳市；未提及时为 null")
    level: Literal["DISTRICT", "CITY", "PROVINCE", "UNKNOWN"] = Field(
        default="UNKNOWN", description="ADMINISTRATIVE 的行政级别：区县=DISTRICT、地级市=CITY、省=PROVINCE；否则 UNKNOWN"
    )
    address: str | None = Field(default=None, description="ADDRESS_BUFFER：地址或地标名称，如 深圳大学、南山医院；不含“附近/周边”字样")
    radiusMeters: float | None = Field(
        default=None,
        description="ADDRESS_BUFFER：该地址周边用于确定分析区域的范围半径（米），如“附近3公里”=3000。不是药店服务半径，切勿与服务半径混淆。",
    )
    confidence: float = Field(default=0.0, ge=0.0, le=1.0, description="区域意图置信度 0-1")


class ParsedRequest(BaseModel):
    """LLM/规则结构化解析结果（所有字段仍需经后端二次校验）。"""

    applicationType: Literal["PHARMACY", "UNSUPPORTED", "UNKNOWN"] = Field(description="仅药店场景受支持。用户明确要求医院、学校、便利店等其他设施时填 UNSUPPORTED；无法判断时填 UNKNOWN。")
    goal: Literal["COVERAGE_AND_SITING", "COVERAGE_ONLY", "WHAT_IF", "UNKNOWN"] = Field(default="UNKNOWN", description="用户的分析目标")
    newFacilityCount: int | None = Field(
        default=None,
        description="用户明确提出的新增/推荐设施数量；用户说只分析现状/只做覆盖/不推荐新增时填 0；未提及必须为 null，不得猜测",
    )
    serviceThresholdMeters: float | None = Field(default=None, description="用户明确提出的服务半径/覆盖阈值，单位米；未提及必须为 null，不得使用默认值填充")
    regionIntent: RegionIntent = Field(default_factory=RegionIntent, description="用户明确表达的区域意图；未提及区域时 type=NONE。")
    unsupportedReason: str | None = Field(default=None, description="当 applicationType=UNSUPPORTED 时说明原因")
    confidence: float = Field(default=0.0, ge=0.0, le=1.0, description="对解析结果的置信度 0-1")


_CN_NUM = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def _to_int(token: str) -> int | None:
    token = token.strip()
    if token.isdigit():
        return int(token)
    if token in _CN_NUM:
        return _CN_NUM[token]
    if token.startswith("十") and len(token) == 2 and token[1] in _CN_NUM:
        return 10 + _CN_NUM[token[1]]
    if len(token) == 2 and token.endswith("十") and token[0] in _CN_NUM:
        return _CN_NUM[token[0]] * 10
    if len(token) == 3 and token[1] == "十" and token[0] in _CN_NUM and token[2] in _CN_NUM:
        return _CN_NUM[token[0]] * 10 + _CN_NUM[token[2]]
    return None


_BARE_COUNT_RE = re.compile(
    r"^\s*(?:那就|那|就|要|选|推荐|新增|改成|改为|调整为|换成)?\s*(\d+|[一二两三四五六七八九十]{1,3})\s*"
    r"(?:家|个|处|座|所)?\s*(?:药店|药房|候选点|候选)?\s*(?:吧|好了)?\s*[。.!！]?\s*$"
)


def parse_bare_count(text: str) -> int | None:
    """解析澄清追问的短回答（如“2”/“两家”/“就三家吧”）；只返回整数，不猜测其他参数。"""
    match = _BARE_COUNT_RE.match((text or "").strip())
    if not match:
        return None
    return _to_int(match.group(1))


_IMPLICIT_RANGE_PATTERN = re.compile(
    r"(\d+(?:\.\d+)?)\s*(公里|千米|km|KM|Km|米|m|M)\s*(?:范围)?(?:以内|内|范围)"
)


def extract_implicit_location_range(prompt: str) -> float | None:
    """Extract a bare analysis-range (“1km以内”) when no place name is supplied.

    This is never a service-threshold value. Coordinates still must come from the
    validated selected-location context/browser location, never from text.
    """
    text = prompt or ""
    for match in _IMPLICIT_RANGE_PATTERN.finditer(text):
        prefix = text[max(0, match.start() - 8) : match.start()]
        if any(token in prefix for token in ("服务半径", "覆盖半径", "服务阈值", "覆盖阈值", "服务距离", "服务范围", "半径", "阈值")):
            continue
        value = float(match.group(1))
        if match.group(2).lower() in ("公里", "千米", "km"):
            value *= 1000.0
        if value > 0:
            return value
    return None


_SERVICE_RADIUS_KEYWORDS = ("服务半径", "覆盖半径", "服务阈值", "覆盖阈值", "服务距离", "服务范围", "半径", "阈值")


def has_explicit_service_radius(prompt: str) -> bool:
    """Whether the user explicitly referenced the pharmacy service radius/threshold."""
    text = prompt or ""
    return any(keyword in text for keyword in _SERVICE_RADIUS_KEYWORDS)


__all__ = [
    "ParsedRequest",
    "RegionIntent",
    "parse_bare_count",
    "extract_implicit_location_range",
    "has_explicit_service_radius",
]
