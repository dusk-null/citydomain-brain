"""中文规则解析器：从自然语言中识别分析区域意图（LLM 不可用/未配置时的确定性回退）。

支持三类区域表达：
- ADMINISTRATIVE：南山区 / 深圳市南山区 / 广东省
- ADDRESS_BUFFER：深圳大学附近 3 公里 / 南山医院周边 1.5km / 以深圳大学为中心 3000 米范围
- USER_LOCATION：我的位置 / 当前位置 / 我现在的位置 + 范围半径（依赖前端上送的浏览器定位）
- DRAWING_REFERENCE：刚才画的 / 当前区域 / 我框的区域

只负责解析「意图」，不调用地图服务；真正的区域解析由 AgentApplicationService 调用 RegionService 完成。
"""

from __future__ import annotations

import re

from app.agent.schemas import RegionIntent
from app.domain.parsing import extract_implicit_location_range

_DRAWING_PHRASES = (
    "刚才画的",
    "刚才绘制的",
    "刚刚画的",
    "刚刚绘制的",
    "刚画的",
    "我画的",
    "我框的",
    "我圈的",
    "我刚才画",
    "刚才框的",
    "刚才圈的",
    "画的区域",
    "框的区域",
    "绘制的区域",
    "地图上画的",
    "地图上框的",
    "地图上圈的",
    "地图上绘制的",
)
_GENERIC_CURRENT_REFERENCES = ("当前区域", "当前已选", "当前所选", "这个区域", "该区域", "此区域", "当前范围", "已选区域", "刚才那个区域", "刚才的区域")

_USER_LOCATION_PHRASES = (
    "我当前位置",
    "我的当前位置",
    "当前位置",
    "我的位置",
    "我现在的位置",
    "我现在位置",
    "我当前的位置",
    "我当前所在的位置",
    "我所在的位置",
    "我所在位置",
    "我现在所在的位置",
    "我现在所在位置",
    "我的真实位置",
    "我真实的位置",
    "真实当前位置",
    "真实位置",
    "重新定位我",
    "当前定位",
    "我的定位",
    "我这里",
    "我附近",
    "离我最近",
    "离我近的",
    "离我",
    "距我",
    "距离我",
    "我周围",
    "我周边",
    "以我为中心",
    "以我的位置为中心",
    "以我当前位置为中心",
    "以我当前的位置为中心",
    "以我现在的位置为中心",
    "我为中心",
)

_USER_LOCATION_RADIUS_PATTERNS = (
    re.compile(r"(?:当前位置|我的位置|我现在的位置|我当前的位置|我所在的位置|我所在位置|我现在所在的位置|我现在所在位置|我的真实位置|我真实的位置|真实当前位置|真实位置|我这里|当前定位|我的定位|我附近|离我最近)[^。；;，,]{0,24}?(\d+(?:\.\d+)?)\s*(公里|千米|km|KM|Km|米|m|M)"),
    re.compile(r"(\d+(?:\.\d+)?)\s*(公里|千米|km|KM|Km|米|m|M)\s*(?:范围内|范围|以内|内)?\s*(?:的)?\s*(?:当前位置|我的位置|我现在的位置|我所在的位置|我这里|当前定位|我的定位)"),
    re.compile(r"(?:离我|距我|距离我|离当前位置)[^。；;，,的]{0,12}?(\d+(?:\.\d+)?)\s*(公里|千米|km|KM|Km|米|m|M)"),
    re.compile(r"(?:附近|周边|周围)\s*(\d+(?:\.\d+)?)\s*(公里|千米|km|KM|Km|米|m|M)"),
)

_POI_KEYWORDS = (
    "大学",
    "学院",
    "学校",
    "中学",
    "小学",
    "幼儿园",
    "医院",
    "卫生院",
    "诊所",
    "公园",
    "广场",
    "大厦",
    "大楼",
    "中心",
    "小区",
    "花园",
    "公寓",
    "科技园",
    "产业园",
    "工业园",
    "市场",
    "商场",
    "超市",
    "地铁站",
    "公交站",
    "车站",
    "机场",
    "码头",
    "酒店",
    "宾馆",
    "图书馆",
    "体育馆",
    "博物馆",
    "基地",
    "门口",
    "路口",
    "地铁",
    "大学城",
    "火车站",
    "汽车站",
)

_GENERIC_AREA_WORDS = (
    "小区",
    "片区",
    "景区",
    "园区",
    "社区",
    "街区",
    "示范区",
    "服务区",
    "覆盖区",
    "薄弱区",
    "区域",
    "选区",
    "辖区",
    "地区",
    "市区",
    "城区",
    "郊区",
    "郊区",
    "校区",
    "住宅区",
    "商业区",
    "工业区",
    "开发区",
    "这个区",
    "该区",
    "此区",
    "本区",
    "全区",
    "各区",
    "某区",
    "一个区",
    "哪个区",
    "那个区",
    "这边",
)

# 预处理时把常见动作/介词短语替换为空格，避免被误并入地名 token
_ACTION_PHRASES = sorted(
    {
        "请帮我分析一下",
        "请帮我分析",
        "请帮我看看",
        "请帮我查一下",
        "请帮我",
        "帮我分析一下",
        "帮我分析",
        "帮我看看",
        "帮我查一下",
        "帮我",
        "帮忙",
        "请给出",
        "请分析",
        "请查看",
        "请评估",
        "请了解",
        "请推荐",
        "请",
        "给出",
        "分析一下",
        "分析",
        "查看一下",
        "查看",
        "评估一下",
        "评估",
        "研究一下",
        "研究",
        "调查一下",
        "调查",
        "了解",
        "看看",
        "看一下",
        "我想分析",
        "我想看看",
        "我想",
        "我要分析",
        "我要",
        "关于",
        "针对",
        "对于",
        "位于",
        "在",
        "从",
        "以",
        "对",
        "把",
        "推荐",
        "新增",
        "服务半径",
        "覆盖半径",
        "覆盖阈值",
        "服务阈值",
        "服务范围",
        "服务距离",
    },
    key=len,
    reverse=True,
)

_PLACE_PREFIXES = (
    "请帮我分析一下",
    "请帮我分析",
    "请帮我",
    "帮我分析",
    "帮我",
    "请分析",
    "请",
    "分析一下",
    "分析",
    "查看一下",
    "查看",
    "评估一下",
    "评估",
    "看看",
    "看一下",
    "了解",
    "我想",
    "我要",
    "关于",
    "针对",
    "对于",
    "位于",
    "在",
    "从",
    "以",
    "对",
    "的",
)

_PROVINCE_RE = re.compile(r"[\u4e00-\u9fa5]{2,8}(?:特别行政区|自治区|省)")
_CITY_RE = re.compile(r"[\u4e00-\u9fa5]{2,6}市")
_DISTRICT_RE = re.compile(r"[\u4e00-\u9fa5]{2,6}(?:自治区|区|县|旗)")
_VICINITY_RE = re.compile(r"([\u4e00-\u9fa5A-Za-z0-9·\-]{2,30}?)(?:附近|周边|周围|旁边|一带)")
_CENTER_RE = re.compile(r"([\u4e00-\u9fa5A-Za-z0-9·\-]{2,24}?)(?:为中心点|为中心|为圆心)")
_ADDRESS_RANGE_SUFFIX_RE = re.compile(
    r"(?P<address>[\u4e00-\u9fa5A-Za-z0-9·\-]{2,40}?)\s*(\d+(?:\.\d+)?)\s*"
    r"(公里|千米|km|KM|Km|米|m|M)\s*(?:范围内|范围|以内|内)?\s*(?:的)?\s*(?:药店|药房|医院|诊所|学校|商超|超市|设施|选址|覆盖|分析)?"
)
_LOCATION_REFERENCE_WORDS_RE = re.compile(
    r"当前(?:选定)?位置|选定位置|我的位置|真实位置|当前位置|这里|当前区域|这个区域|该区域"
)

_NEAR_RADIUS_PATTERNS = (
    re.compile(r"(?:附近|周边|周围|旁边|一带)[^。；;，,]{0,16}?(\d+(?:\.\d+)?)\s*(公里|千米|km|KM|Km|米|m|M)"),
    re.compile(r"(?:为中心点|为中心|为圆心)[^。；;]{0,24}?(\d+(?:\.\d+)?)\s*(公里|千米|km|KM|Km|米|m|M)"),
    re.compile(r"(\d+(?:\.\d+)?)\s*(公里|千米|km|KM|Km|米|m|M)\s*(?:范围内|范围|以内|内)\s*(?:的)?\s*(?:附近|周边|周围|旁边)"),
)


def _normalize(text: str) -> str:
    normalized = text
    for phrase in _ACTION_PHRASES:
        normalized = normalized.replace(phrase, " ")
    return re.sub(r"\s+", " ", normalized).strip()


def _to_meters(text: str, unit: str) -> float:
    value = float(text)
    if unit.lower() in ("公里", "千米", "km"):
        value *= 1000.0
    return round(value, 2)


def _strip_place_prefix(value: str) -> str:
    cleaned = value.strip(" ，,。:：;；、\"'“”")
    changed = True
    while changed and cleaned:
        changed = False
        for prefix in _PLACE_PREFIXES:
            if cleaned.startswith(prefix) and len(cleaned) > len(prefix):
                cleaned = cleaned[len(prefix) :].strip()
                changed = True
                break
    for suffix in ("地址", "的位置", "位置", "这个地方", "那里", "这边", "的"):
        if len(cleaned) > len(suffix) + 1 and cleaned.endswith(suffix):
            cleaned = cleaned[: -len(suffix)]
    return cleaned.strip()


def _looks_like_admin(value: str) -> bool:
    if not value:
        return False
    if any(keyword in value for keyword in _POI_KEYWORDS):
        return False
    return bool(re.search(r"(?:特别行政区|自治区|省|市|区|县|旗)$", value))


def _clean_city_token(token: str) -> str | None:
    cleaned = _strip_place_prefix(token)
    for sep in ("特别行政区", "自治区", "省"):
        idx = cleaned.rfind(sep)
        if idx != -1 and idx + len(sep) < len(cleaned):
            cleaned = cleaned[idx + len(sep) :]
    cleaned = cleaned.strip()
    if len(cleaned) < 2 or not cleaned.endswith("市"):
        return None
    if cleaned in ("城市", "全市", "本市", "该市", "超市", "菜市", "市场", "门市"):
        return None
    return cleaned


def _clean_district_token(token: str) -> str | None:
    cleaned = _strip_place_prefix(token)
    for sep in ("特别行政区", "自治区", "省", "市"):
        idx = cleaned.rfind(sep)
        if idx != -1 and idx + len(sep) < len(cleaned):
            cleaned = cleaned[idx + len(sep) :]
    cleaned = _strip_place_prefix(cleaned.strip())
    if len(cleaned) < 3:
        return None
    if not re.search(r"(?:自治区|区|县|旗)$", cleaned):
        return None
    if any(word in cleaned for word in _GENERIC_AREA_WORDS):
        return None
    return cleaned


def _clean_province_token(token: str) -> str | None:
    cleaned = _strip_place_prefix(token)
    if len(cleaned) < 3 or not re.search(r"(?:特别行政区|自治区|省)$", cleaned):
        return None
    return cleaned


def _find_admin(normalized: str) -> RegionIntent | None:
    province: str | None = None
    for match in _PROVINCE_RE.finditer(normalized):
        token = _clean_province_token(match.group(0))
        if token:
            province = token
            break
    city: str | None = None
    for match in _CITY_RE.finditer(normalized):
        token = _clean_city_token(match.group(0))
        if token and token != province:
            city = token
            break
    district: str | None = None
    for match in _DISTRICT_RE.finditer(normalized):
        # “区域/地区的区”不是行政区名：后面紧跟“域”等字时跳过
        tail = normalized[match.end() : match.end() + 2]
        if tail.startswith("域"):
            continue
        token = _clean_district_token(match.group(0))
        if token and token not in (province, city):
            district = token
            break
    if district:
        return RegionIntent(
            type="ADMINISTRATIVE",
            name=district,
            city=city,
            level="DISTRICT",
            confidence=0.75 if city else 0.62,
        )
    if city:
        return RegionIntent(type="ADMINISTRATIVE", name=city, city=city, level="CITY", confidence=0.68)
    if province:
        return RegionIntent(type="ADMINISTRATIVE", name=province, city=None, level="PROVINCE", confidence=0.68)
    return None


def _extract_near_radius(text: str) -> float | None:
    for pattern in _NEAR_RADIUS_PATTERNS:
        match = pattern.search(text)
        if match:
            value = _to_meters(match.group(1), match.group(2))
            if value > 0:
                return value
    return None


def is_user_location_prompt(prompt: str) -> bool:
    text = prompt or ""
    return any(phrase in text for phrase in _USER_LOCATION_PHRASES)


def _extract_user_location_radius(text: str) -> float | None:
    for pattern in _USER_LOCATION_RADIUS_PATTERNS:
        match = pattern.search(text)
        if match:
            value = _to_meters(match.group(1), match.group(2))
            if value > 0:
                return value
    return None


def parse_user_location_intent(prompt: str) -> RegionIntent:
    radius = _extract_user_location_radius(prompt or "")
    if radius is None:
        # “当前位置的500米以内” has a possessive “的” between the location phrase
        # and the range; the shared implicit-range extractor handles it.
        radius = extract_implicit_location_range(prompt or "")
    return RegionIntent(type="USER_LOCATION", radiusMeters=radius, confidence=0.9 if radius is not None else 0.72)


def _find_address(normalized: str) -> tuple[str | None, float | None]:
    candidate: str | None = None
    match = _VICINITY_RE.search(normalized)
    if match:
        raw = match.group(1)
        # 兼容“在/以……为圆心”等结构：只取 vicinity 前的有效地名，去掉尾部残留
        cleaned = _strip_place_prefix(raw)
        if cleaned:
            candidate = cleaned
    if not candidate:
        match = _CENTER_RE.search(normalized)
        if match:
            cleaned = _strip_place_prefix(match.group(1))
            if cleaned:
                candidate = cleaned
    if not candidate:
        return None, None
    if _looks_like_admin(candidate):
        # 如“南山区附近”应走行政区意图，而非地址缓冲
        return None, None
    return candidate, _extract_near_radius(normalized)


def normalize_admin_intent(intent: RegionIntent) -> RegionIntent:
    """规范化行政区意图：拆出“市+区县”、按后缀推断行政级别；不猜测未给出的上级城市。"""
    name = (intent.name or "").strip()
    city = (intent.city or "").strip() or None
    level = intent.level
    match = re.match(r"^(.+?市)(.+?(?:区|县|旗))$", name)
    if match and level in ("DISTRICT", "UNKNOWN"):
        city = city or match.group(1)
        name = match.group(2)
    if not name:
        return intent
    if name.endswith(("省", "自治区", "特别行政区")):
        level = "PROVINCE"
    elif name.endswith("市"):
        level = "CITY"
        city = city or name
    elif name.endswith(("区", "县", "旗")):
        level = "DISTRICT"
    elif level == "UNKNOWN":
        level = "DISTRICT"
    if level == "PROVINCE":
        city = None
    return intent.model_copy(update={"name": name, "city": city, "level": level})


def rule_parse_region(prompt: str) -> RegionIntent:
    text = (prompt or "").strip()
    if not text:
        return RegionIntent()
    if any(phrase in text for phrase in _DRAWING_PHRASES):
        return RegionIntent(type="DRAWING_REFERENCE", confidence=0.85)
    if is_user_location_prompt(text):
        return parse_user_location_intent(text)
    normalized = _normalize(text)
    address, radius = _find_address(normalized)
    if address:
        city: str | None = None
        for match in _CITY_RE.finditer(normalized):
            token = _clean_city_token(match.group(0))
            if token:
                city = token
                break
        return RegionIntent(
            type="ADDRESS_BUFFER",
            address=address,
            city=city,
            radiusMeters=radius,
            confidence=0.72 if radius is not None else 0.5,
        )
    admin = _find_admin(normalized)
    if admin is not None:
        return admin
    # “地址/地标 + 1km + 的药店”这种无“附近/以内”的简写，明确是地址缓冲区。
    suffix_match = _ADDRESS_RANGE_SUFFIX_RE.search(normalized)
    if suffix_match:
        address = _strip_place_prefix(suffix_match.group("address"))
        radius_value = _to_meters(suffix_match.group(2), suffix_match.group(3))
        if (
            address
            and not _looks_like_admin(address)
            and not any(word in address for word in ("半径", "阈值", "服务", "覆盖"))
            and not _LOCATION_REFERENCE_WORDS_RE.search(address)
            and not any(word in address for word in ("当前", "选定", "我的", "这里"))
            and radius_value > 0
        ):
            city: str | None = None
            for match in _CITY_RE.finditer(normalized):
                token = _clean_city_token(match.group(0))
                if token:
                    city = token
                    break
            return RegionIntent(
                type="ADDRESS_BUFFER",
                address=address,
                city=city,
                radiusMeters=radius_value,
                confidence=0.7,
            )
    implicit_range = extract_implicit_location_range(text)
    if implicit_range is not None:
        return RegionIntent(type="USER_LOCATION", radiusMeters=implicit_range, confidence=0.78)
    if any(phrase in text for phrase in _GENERIC_CURRENT_REFERENCES):
        return RegionIntent(type="DRAWING_REFERENCE", confidence=0.65)
    return RegionIntent()
