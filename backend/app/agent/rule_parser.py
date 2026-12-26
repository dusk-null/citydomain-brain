"""确定性中文规则解析器（LLM 不可用/未配置时的回退，也用于解析结果补全与离线测试）。"""

from __future__ import annotations

import re
from typing import Any

from app.agent.region_parser import rule_parse_region
from app.agent.schemas import ParsedRequest
from app.domain.parsing import _to_int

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


def _extract_count(text: str, aliases: tuple[str, ...] | None = None) -> int | None:
    if aliases and set(aliases) != set(SUPPORTED_KEYWORDS):
        patterns = _generic_count_patterns(aliases)
        for pattern in (*_COUNT_CORRECTION_PATTERNS, *patterns):
            match = pattern.search(text)
            if match:
                value = _to_int(match.group(1))
                if value is not None:
                    return value
        return None
    for pattern in (*_COUNT_CORRECTION_PATTERNS, *_COUNT_PATTERNS):
        match = pattern.search(text)
        if match:
            value = _to_int(match.group(1))
            if value is not None:
                return value
    return None


def _generic_count_patterns(aliases: tuple[str, ...]) -> list[re.Pattern[str]]:
    """为配置化新增行业生成数量抽取模式（别名动态合并进目标/排除词）。"""
    alias_alt = "|".join(re.escape(alias) for alias in aliases if alias)
    if not alias_alt:
        return list(_COUNT_PATTERNS)
    excluded = "|".join(re.escape(k) for k in UNSUPPORTED_KEYWORDS if k not in set(aliases))
    excluded_group = f"(?!(?:{excluded}))" if excluded else ""
    target = rf"(?:{alias_alt}|候选点|候选位置|候选|新店|网点|门店|设施|位置)"
    return [
        re.compile(rf"(?:新增|新设|新开|增加|增补|建设|规划|推荐|给出|选出|选择|安排|布局)\s*(?:约|不超过|最多|至少|大约|新增)?\s*{_NUM}\s*(?:家|个|处|座|所)?\s*(?:{target}|候选)"),
        re.compile(rf"{_NUM}\s*(?:家|个|处|座|所)\s*{target}"),
        re.compile(rf"(?:新增|新设|新开|增加|推荐|给出|安排)\s*(?:约|不超过|最多|至少)?\s*{_NUM}\s*(?:家|个|处|座|所)?\s*(?=的?(?:{alias_alt}|候选))"),
        re.compile(rf"(?:新增|新设|新开|增加|增补|推荐|给出|安排|选择)\s*(?:约|不超过|最多|至少|大约)?\s*{_NUM}\s*(?:家|个|处|座|所){excluded_group}"),
    ]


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


def _resolve_supported(applications: Any) -> dict[str, tuple[str, ...]]:
    """从 ApplicationRegistry 读取 {applicationType: aliases}；未提供时退回内置药店配置。"""
    if applications is None:
        return {"PHARMACY": SUPPORTED_KEYWORDS}
    aliases_map = getattr(applications, "aliases_map", None)
    if callable(aliases_map):
        data = aliases_map()
        if isinstance(data, dict) and data:
            return {str(key).upper(): tuple(str(a) for a in value) for key, value in data.items()}
    return {"PHARMACY": SUPPORTED_KEYWORDS}


def _detect_industry(
    text: str,
    supported: dict[str, tuple[str, ...]] | None = None,
    summary: str | None = None,
) -> tuple[str, str | None]:
    supported = supported or {"PHARMACY": SUPPORTED_KEYWORDS}
    matches: list[tuple[int, str]] = []
    for app_type, aliases in supported.items():
        for alias in aliases:
            if alias and alias in text:
                matches.append((len(alias), app_type))
    if matches:
        matches.sort(key=lambda item: (-item[0], item[1]))
        return matches[0][1], None
    all_aliases = {alias for aliases in supported.values() for alias in aliases}
    mentioned_unsupported = [k for k in UNSUPPORTED_KEYWORDS if k in text and k not in all_aliases]
    if mentioned_unsupported:
        supported_text = summary or ("药店（PHARMACY）" if "PHARMACY" in supported and len(supported) == 1 else "、".join(sorted(supported)))
        return "UNSUPPORTED", f"当前版本仅支持{supported_text}场景，检测到其他设施关键词：{'、'.join(mentioned_unsupported)}"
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


def rule_parse(prompt: str, applications: Any = None) -> ParsedRequest:
    text = (prompt or "").strip()
    if not text:
        return ParsedRequest(applicationType="UNKNOWN", goal="UNKNOWN", confidence=0.0)
    supported = _resolve_supported(applications)
    summary_fn = getattr(applications, "supported_summary", None) if applications is not None else None
    summary = summary_fn() if callable(summary_fn) else None
    aliases = tuple(dict.fromkeys(alias for values in supported.values() for alias in values))
    application_type, unsupported_reason = _detect_industry(text, supported, summary)
    count = _extract_count(text, aliases)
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
