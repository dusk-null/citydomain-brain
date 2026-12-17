"""确定性中文规则解析器（LLM 不可用/未配置时的回退，也用于解析结果补全与离线测试）。"""

from __future__ import annotations

import re

from app.agent.region_parser import rule_parse_region
from app.agent.schemas import ParsedRequest

SUPPORTED_KEYWORDS = ("药店", "药房", "医药零售", "药店选址")
UNSUPPORTED_KEYWORDS = (
    "医院",
    "诊所",
    "卫生院",
    "学校",
    "小学",
    "中学",
    "大学",
    "幼儿园",
    "便利店",
    "超市",
    "充电桩",
    "充电站",
    "消防站",
    "公共厕所",
    "公厕",
    "社区服务中心",
    "公交站",
    "地铁站",
    "养老院",
    "加油站",
)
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


_NUM = r"(\d+|[一二两三四五六七八九十]{1,3})"
_TARGET = r"(?:药店|药房|候选点|候选位置|候选|新店|网点|门店|设施|位置)"
_COUNT_PATTERNS = [
    re.compile(rf"(?:新增|新设|新开|增加|增补|建设|规划|推荐|给出|选出|选择|安排|布局)\s*(?:约|不超过|最多|至少|大约|新增)?\s*{_NUM}\s*(?:家|个|处|座|所)?\s*(?:{_TARGET}|候选)"),
    re.compile(rf"{_NUM}\s*(?:家|个|处|座|所)\s*{_TARGET}"),
    re.compile(rf"(?:新增|新设|新开|增加|推荐|给出|安排)\s*(?:约|不超过|最多|至少)?\s*{_NUM}\s*(?:家|个|处|座|所)?\s*(?=的?(?:药店|药房|候选))"),
    # 对话口语：“推荐 3 家，服务半径 800 米” / “新增 2 个”等省略名词的表达；必须有量词避免把半径数字误当数量
    re.compile(
        rf"(?:新增|新设|新开|增加|增补|推荐|给出|安排|选择)\s*(?:约|不超过|最多|至少|大约)?\s*{_NUM}\s*(?:家|个|处|座|所)"
        r"(?!(?:医院|学校|便利店|充电桩|充电站|消防站|养老院|公交站|地铁站|公共厕所|公厕|诊所|幼儿园|小学|中学|大学|超市|加油站|卫生院|社区服务中心))"
    ),
]
_COUNT_CORRECTION_PATTERNS = [
    re.compile(rf"(?:数量|个数)\s*(?:改成|改为|调整为|调整成|设为|设置为|变成|变为|换成)\s*(?:只|仅)?\s*{_NUM}\s*(?:家|个|处|座|所)?"),
    re.compile(rf"(?:改成|改为|调整为|调整成|换成|调成|调为|变成|变为)\s*(?:只|仅)?\s*{_NUM}\s*(?:家|个|处|座|所)"),
]
_COVERAGE_ONLY_PHRASES = (
    "只分析现状",
    "只看现状",
    "只分析覆盖",
    "只分析现状覆盖",
    "仅分析现状",
    "只看覆盖",
    "只做覆盖",
    "只做现状分析",
    "不需要新增",
    "不推荐新增",
    "不用推荐",
    "不要推荐",
    "无需推荐",
    "不需要推荐",
    "只看服务质量",
    "只评估现状",
)
_THRESHOLD_PATTERNS = [
    re.compile(r"(?:服务半径|覆盖半径|服务阈值|覆盖阈值|服务范围|服务距离|半径|阈值)\s*(?:约|大约|为|是|设为|设定为|设置为|取|定为|改成|改为|调整为|调整成|换成|调成|调为|变成|变为|：|:)?\s*(\d+(?:\.\d+)?)\s*(公里|千米|km|KM|Km|米|m|M)?"),
    re.compile(r"(\d+(?:\.\d+)?)\s*(公里|千米|km|KM|Km|米|m|M)\s*(?:的)?\s*(?:服务半径|覆盖半径|半径|服务阈值|覆盖阈值|阈值|服务范围)"),
    re.compile(r"(\d+(?:\.\d+)?)\s*(公里|千米|km|KM|Km|米|m|M)\s*(?:半径|阈值)"),
]


_BARE_COUNT_RE = re.compile(
    r"^\s*(?:那就|那|就|要|选|推荐|新增|改成|改为|调整为|换成)?\s*(\d+|[一二两三四五六七八九十]{1,3})\s*"
    r"(?:家|个|处|座|所)?\s*(?:药店|药房|候选点|候选)?\s*(?:吧|好了)?\s*[。.!！]?\s*$"
)


def _extract_count(text: str) -> int | None:
    for pattern in (*_COUNT_CORRECTION_PATTERNS, *_COUNT_PATTERNS):
        match = pattern.search(text)
        if match:
            value = _to_int(match.group(1))
            if value is not None:
                return value
    return None


def parse_bare_count(text: str) -> int | None:
    """解析澄清追问的短回答（如“2”/“两家”/“就三家吧”）；只返回整数，不猜测其他参数。"""
    match = _BARE_COUNT_RE.match((text or "").strip())
    if not match:
        return None
    return _to_int(match.group(1))


def _extract_threshold(text: str) -> float | None:
    for pattern in _THRESHOLD_PATTERNS:
        match = pattern.search(text)
        if not match:
            continue
        number = float(match.group(1))
        # 明确写了单位才换算；无单位的阈值默认按米（例如“服务阈值设为800”）
        if match.lastindex and match.lastindex >= 2 and match.group(2):
            unit = match.group(2).lower()
            if unit in ("公里", "千米", "km"):
                number *= 1000.0
        if number > 0:
            return number
    return None


def _detect_industry(text: str) -> tuple[str, str | None]:
    has_pharmacy = any(k in text for k in SUPPORTED_KEYWORDS)
    mentioned_unsupported = [k for k in UNSUPPORTED_KEYWORDS if k in text]
    if has_pharmacy:
        return "PHARMACY", None
    if mentioned_unsupported:
        return "UNSUPPORTED", (f"当前版本仅支持药店（PHARMACY）场景，检测到其他设施关键词：{'、'.join(mentioned_unsupported)}")
    return "UNKNOWN", None


def _is_coverage_only_phrase(text: str) -> bool:
    compact = re.sub(r"\s+", "", text)
    return any(phrase in compact for phrase in _COVERAGE_ONLY_PHRASES)


def _detect_goal(text: str, count: int | None) -> str:
    if any(k in text for k in ("what-if", "whatif", "情景", "假设", "如果新增", "比较方案", "方案比较", "对比新增", "对比不同")):
        return "WHAT_IF"
    if _is_coverage_only_phrase(text):
        return "COVERAGE_ONLY"
    if count is not None or any(k in text for k in ("选址", "推荐", "候选", "新增", "布局")):
        return "COVERAGE_AND_SITING"
    if any(k in text for k in ("覆盖", "分析", "现状")):
        return "COVERAGE_ONLY"
    return "UNKNOWN"


def rule_parse(prompt: str) -> ParsedRequest:
    text = (prompt or "").strip()
    if not text:
        return ParsedRequest(applicationType="UNKNOWN", goal="UNKNOWN", confidence=0.0)
    application_type, unsupported_reason = _detect_industry(text)
    count = _extract_count(text)
    coverage_only = _is_coverage_only_phrase(text)
    if coverage_only and count is None:
        count = 0
    threshold = _extract_threshold(text)
    goal = _detect_goal(text, count)
    confidence = 0.55 if application_type == "UNKNOWN" else 0.7
    return ParsedRequest(
        applicationType=application_type,
        goal=goal,
        newFacilityCount=count,
        serviceThresholdMeters=threshold,
        regionIntent=rule_parse_region(text),
        unsupportedReason=unsupported_reason,
        confidence=confidence,
    )
