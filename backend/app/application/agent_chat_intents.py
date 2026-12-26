"""Agent 对话意图识别用到的常量、正则与纯函数（从 agent_chat_service.py 拆出；service 仍按原名重导出以兼容测试引用）。"""

from __future__ import annotations

import re

from app.application.pending_location import (
    clean_fragment,
    compact_place,
)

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
