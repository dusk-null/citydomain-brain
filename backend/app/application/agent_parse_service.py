"""对话式需求解析用例（/agent/parse）。

把自然语言解析为「区域意图 + 参数草稿」并立即解析/定位区域，但**不创建任务**。
用户确认后前端才调用 /analyses，并携带：
- analysisConfig（USER_EXPLICIT）：用户在对话/精确设置中显式修改的参数；
- parsedParameters（LLM_PARSED）：本轮对话解析并已确认的参数值。

会话草稿仅存在内存（MVP 单 Worker），可用 sessionId 上下文继续追问/修改。
"""

from __future__ import annotations

import re
import threading
import uuid
from typing import Any

from app.agent.rule_parser import _to_int
from app.agent.schemas import ParsedRequest, RegionIntent
from app.core.exceptions import AppError
from app.domain.events import utc_now_iso
from app.domain.parameter import ParameterSpec, ResolutionResult
from app.domain.region import RegionRecord
from app.schemas.agent import AgentParseRequest

_SOURCE_LABELS = {
    "USER_EXPLICIT": "用户显式输入",
    "LLM_PARSED": "LLM 解析·待确认",
    "APPLICATION_DEFAULT": "行业默认值",
}
_LEVEL_LABELS = {"DISTRICT": "区/县", "CITY": "地级市", "PROVINCE": "省/自治区"}
# 示范场景默认城市为深圳市；同名行政区（如“南山区”在多地存在）未给上级城市时优先尝试深圳市，仍失败则请用户消歧
_SHENZHEN_DISTRICTS = {"南山区", "福田区", "罗湖区", "宝安区", "龙岗区", "盐田区", "龙华区", "坪山区", "光明区", "大鹏新区"}
_BARE_COUNT_RE = re.compile(
    r"^\s*(?:那就|那|就|要|选|推荐|新增|改成|改为|调整为|换成)?\s*(\d+|[一二两三四五六七八九十]{1,3})\s*"
    r"(?:家|个|处|座|所)?\s*(?:药店|药房|候选点|候选)?\s*(?:吧|好了)?\s*[。.!！]?\s*$"
)


def _fmt(value: Any) -> str:
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


def _area_km2(region: RegionRecord) -> str:
    return f"{region.areaSquareMeters / 1_000_000.0:.2f}"


class AgentParseService:
    def __init__(self, container: Any) -> None:
        self.container = container
        self._drafts: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ helpers
    def _get_draft(self, session_id: str) -> dict[str, Any]:
        with self._lock:
            return dict(self._drafts.get(session_id) or {})

    def _save_draft(self, session_id: str, draft: dict[str, Any]) -> None:
        with self._lock:
            self._drafts[session_id] = draft

    @staticmethod
    def _normalize_admin_intent(intent: RegionIntent) -> RegionIntent:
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

    @staticmethod
    def _region_error(code: str, message: str) -> dict[str, str]:
        return {"code": code, "message": message}

    def _resolve_region(
        self,
        intent: RegionIntent,
        base_region_id: str | None,
        previous_intent: dict[str, Any] | None,
    ) -> tuple[RegionRecord | None, dict[str, str] | None]:
        store = self.container.store
        region_service = self.container.region_service
        if intent.type == "ADMINISTRATIVE":
            normalized = self._normalize_admin_intent(intent)
            if not normalized.name:
                return None, self._region_error(
                    "ADMIN_NAME_REQUIRED",
                    "没有识别到具体的行政区名称，请补充完整名称，例如“深圳市南山区”或“广东省”。",
                )
            # 同一会话中重复表达同一行政区时复用上次解析结果，避免重复请求高德与产生重复 region
            if previous_intent and previous_intent.get("type") == "ADMINISTRATIVE" and base_region_id:
                same = (
                    previous_intent.get("name") == normalized.name
                    and (previous_intent.get("city") or None) == (normalized.city or None)
                    and previous_intent.get("level") == normalized.level
                )
                if same:
                    reused = store.get_region(base_region_id)
                    if reused is not None:
                        return reused, None
            try:
                region = region_service.create_administrative(
                    normalized.name or "", normalized.city, normalized.level if normalized.level != "UNKNOWN" else "DISTRICT"
                )
                return region, None
            except AppError as exc:
                # 深圳示范场景：区名未配上级城市且高德报同名歧义时，优先按“深圳市”再解析一次；
                # 仍失败则按原文返回对话式消歧提示，绝不猜测其他城市。
                if (
                    normalized.city is None
                    and normalized.level == "DISTRICT"
                    and normalized.name in _SHENZHEN_DISTRICTS
                    and exc.code == "REGION_NOT_FOUND"
                ):
                    try:
                        region = region_service.create_administrative(normalized.name or "", "深圳市", "DISTRICT")
                        return region, None
                    except AppError:
                        pass
                return None, self._region_error(exc.code, exc.message)
            except Exception as exc:  # noqa: BLE001 - 区域解析失败以对话方式告知，不抛 500
                return None, self._region_error("REGION_RESOLUTION_FAILED", f"行政区解析失败：{type(exc).__name__}")

        if intent.type == "ADDRESS_BUFFER":
            address = (intent.address or "").strip()
            if not address:
                return None, self._region_error(
                    "ADDRESS_REQUIRED", "请告诉我地址或地标名称，例如“深圳大学附近 3 公里”或“南山医院周边 1.5 公里”。"
                )
            radius = intent.radiusMeters
            if radius is None:
                return None, self._region_error(
                    "REGION_RADIUS_REQUIRED",
                    f"已识别地址“{address}”，还需要分析范围半径。请补充，例如“{address}附近 3 公里”。",
                )
            if radius <= 0 or radius > 50_000:
                return None, self._region_error(
                    "REGION_RADIUS_INVALID", f"地址“{address}”周边的分析范围必须在 0–50000 米之间，请重新告诉我一个合理半径。"
                )
            if previous_intent and previous_intent.get("type") == "ADDRESS_BUFFER" and base_region_id:
                same = (
                    previous_intent.get("address") == address
                    and previous_intent.get("radiusMeters") == radius
                    and (previous_intent.get("city") or None) == (intent.city or None)
                )
                if same:
                    reused = store.get_region(base_region_id)
                    if reused is not None:
                        return reused, None
            try:
                region = region_service.create_address_buffer(address, intent.city or None, float(radius))
                return region, None
            except AppError as exc:
                return None, self._region_error(exc.code, exc.message)
            except Exception as exc:  # noqa: BLE001
                return None, self._region_error("REGION_RESOLUTION_FAILED", f"地址区域解析失败：{type(exc).__name__}")

        if intent.type == "DRAWING_REFERENCE":
            if base_region_id:
                region = store.get_region(base_region_id)
                if region is not None:
                    return region, None
            return None, self._region_error(
                "DRAWING_REGION_MISSING",
                "当前还没有可指代的绘制/已选区域。请先在地图上绘制区域，或告诉我行政区、地址 + 半径。",
            )

        # NONE：沿用当前/会话已有区域
        if base_region_id:
            region = store.get_region(base_region_id)
            if region is not None:
                return region, None
        return None, self._region_error(
            "REGION_REQUIRED",
            "还没有选择分析区域。请告诉我要分析的区域，例如“南山区”“深圳市南山区”“深圳大学附近 3 公里”，或先在地图上绘制区域后再告诉我。",
        )

    # ----------------------------------------------------------------- replies
    def _region_reply(self, region: RegionRecord | None, *, reused: bool) -> str:
        if region is None:
            return ""
        region_type = region.regionType.value if hasattr(region.regionType, "value") else str(region.regionType)
        prefix = "已沿用当前区域" if reused else "已解析区域"
        if region_type == "USER_DRAWING":
            src = region.sourceCoordinateSystem or "WGS84"
            return (
                f"已锁定你绘制的区域：{region.geometryType}，面积约 {_area_km2(region)} km²，顶点 {region.vertexCount} 个"
                f"（源坐标 {src} → 内部 WGS84）。已在地图上定位该区域。"
            )
        if region_type == "ADMINISTRATIVE":
            name = region.name or "行政区"
            display = f"{region.city}{name}" if region.city and not name.startswith(region.city) else name
            level_label = _LEVEL_LABELS.get("DISTRICT", "行政区")
            # 区域记录不直接保存 level；按名称后缀近似展示
            if name.endswith(("省", "自治区", "特别行政区")):
                level_label = "省/自治区"
            elif name.endswith("市"):
                level_label = "地级市"
            else:
                level_label = "区/县"
            return (
                f"{prefix}：{display}（行政区·{level_label}；高德 GCJ-02 → 内部 WGS84；"
                f"{region.geometryType}，面积约 {_area_km2(region)} km²）。已在地图上定位该区域。"
            )
        if region_type == "ADDRESS_BUFFER":
            radius = _fmt(region.radiusMeters) if region.radiusMeters is not None else "?"
            return (
                f"{prefix}：{region.name or region.formattedAddress or '地址'}（地址 + 半径 {radius} 米；"
                f"服务端米制缓冲区 {region.geometryType}，面积约 {_area_km2(region)} km²；高德 GCJ-02 → 内部 WGS84）。"
                "已在地图上定位该区域。"
            )
        return f"{prefix}：{region.name or region.regionId}（{region.geometryType}，约 {_area_km2(region)} km²）。已在地图上定位该区域。"

    def _params_sentence(self, resolution: ResolutionResult) -> str:
        parts: list[str] = []
        for name, item in resolution.parameters.items():
            source_label = _SOURCE_LABELS.get(item.source.value, item.source.value)
            if item.validationStatus.value != "VALID" or item.effectiveValue is None:
                continue
            if name == "serviceThresholdMeters":
                parts.append(f"服务半径 {_fmt(item.effectiveValue)} 米（{source_label}）")
            elif name == "newFacilityCount":
                if int(item.effectiveValue) == 0:
                    parts.append(f"仅分析现状，不推荐新增药店（{source_label}）")
                else:
                    parts.append(f"推荐新增药店 {int(item.effectiveValue)} 家（{source_label}）")
            else:
                parts.append(f"{name} = {_fmt(item.effectiveValue)}（{source_label}）")
        if not parts:
            return ""
        return "参数：" + "；".join(parts) + "。"

    def _clarification_sentence(self, clarifications: list[dict[str, Any]]) -> str:
        asks: list[str] = []
        for field in clarifications:
            name = field.get("parameterName")
            if name == "newFacilityCount":
                asks.append(
                    "请补充推荐新增的药店数量（0–12 家；0 表示只分析现状、不推荐新增），可直接回复“只分析现状”或“推荐 2 家”"
                )
            elif name == "serviceThresholdMeters":
                unit = field.get("unit") or "米"
                asks.append(f"请补充药店服务半径（{field.get('minimum') or 100}–{field.get('maximum') or 5000} {unit}），例如“服务半径 800 米”")
            else:
                asks.append(str(field.get("question") or f"请补充 {name}"))
        return "还需要补充：" + "；".join(asks) + "。"

    # -------------------------------------------------------------------- parse
    def parse(self, req: AgentParseRequest) -> dict[str, Any]:
        session_id = (req.session_id or "").strip() or f"session_{uuid.uuid4().hex[:12]}"
        prompt = (req.user_prompt or "").strip()
        previous = self._get_draft(session_id)
        ctx = req.context
        if ctx is not None:
            base_entries = {
                name: {"value": entry.value, "source": entry.source or "LLM_PARSED"}
                for name, entry in ctx.parameters.items()
                if entry.value is not None
            }
            base_region_id = req.current_region_id or ctx.regionId or previous.get("regionId")
        else:
            base_entries = {
                name: dict(entry)
                for name, entry in (previous.get("parameters") or {}).items()
                if isinstance(entry, dict) and entry.get("value") is not None
            }
            base_region_id = req.current_region_id or previous.get("regionId")

        outcome = self.container.parser.parse(prompt, "PHARMACY")
        parsed: ParsedRequest = outcome.parsed
        base_response: dict[str, Any] = {
            "sessionId": session_id,
            "parseSource": outcome.source,
            "warning": outcome.warning,
            "updatedAt": utc_now_iso(),
        }
        if parsed.applicationType == "UNSUPPORTED":
            reason = parsed.unsupportedReason or "当前版本仅支持药店（PHARMACY）场景。"
            base_response.update(
                {
                    "supported": False,
                    "unsupportedReason": reason,
                    "reply": f"暂时无法分析该需求：{reason} 你可以改为描述药店（PHARMACY）的覆盖或选址需求。",
                    "regionResolved": None,
                    "parameters": {},
                    "clarifications": [],
                    "needsClarification": False,
                    "needsRegion": False,
                    "canConfirm": False,
                    "regionIntent": parsed.regionIntent.model_dump(mode="json"),
                }
            )
            return base_response

        strategy = self.container.applications.get("PHARMACY")
        specs: list[ParameterSpec] = strategy.parameter_specs()
        known_names = {spec.name for spec in specs}
        new_parsed: dict[str, Any] = {}
        if parsed.newFacilityCount is not None:
            new_parsed["newFacilityCount"] = parsed.newFacilityCount
        if parsed.serviceThresholdMeters is not None:
            new_parsed["serviceThresholdMeters"] = parsed.serviceThresholdMeters

        # 澄清追问的短回答（例如只发“2”/“两家”）：结合上下文补齐 newFacilityCount
        if "newFacilityCount" not in new_parsed:
            count_spec = next((spec for spec in specs if spec.name == "newFacilityCount"), None)
            base_count = base_entries.get("newFacilityCount", {}).get("value")
            base_count_ok = False
            if base_count is not None and count_spec is not None:
                base_count_ok = count_spec.validate(base_count)[0]
            if count_spec is not None and not base_count_ok:
                bare = _BARE_COUNT_RE.match(prompt)
                if bare:
                    value = _to_int(bare.group(1))
                    if value is not None:
                        new_parsed["newFacilityCount"] = value

        intent = parsed.regionIntent or RegionIntent()
        previous_intent = previous.get("regionIntent") if isinstance(previous.get("regionIntent"), dict) else None
        region, region_error = self._resolve_region(intent, base_region_id, previous_intent)
        reused_region = bool(
            region is not None
            and intent.type == "NONE"
            and base_region_id is not None
            and region.regionId == base_region_id
        )
        if region is None and intent.type != "NONE":
            # 明确表达了新区域但解析失败：不保留旧区域，避免用户误以为新区域已锁定
            draft_region_id = None
        else:
            draft_region_id = region.regionId if region is not None else None

        # ---------------------------------------------------- parameter resolution
        explicit_inputs: dict[str, Any] = {}
        parsed_inputs: dict[str, Any] = {}
        for name, entry in base_entries.items():
            if name not in known_names or name in new_parsed:
                continue
            value = entry.get("value")
            if value is None:
                continue
            source = entry.get("source")
            if source == "USER_EXPLICIT":
                explicit_inputs[name] = value
            elif source == "LLM_PARSED":
                parsed_inputs[name] = value
            # APPLICATION_DEFAULT：丢弃，由 resolve_parameters 按最新 spec 重新填默认值
        for name, value in new_parsed.items():
            if name in known_names and value is not None:
                parsed_inputs[name] = value
                explicit_inputs.pop(name, None)
        resolution = strategy.resolve(explicit_inputs, parsed_inputs)
        clarifications: list[dict[str, Any]] = [c.to_dict() for c in resolution.clarifications]
        spec_map = {spec.name: spec for spec in specs}
        for name, message in resolution.explicit_errors.items():
            spec = spec_map.get(name)
            clarifications.append(
                {
                    "parameterName": name,
                    "question": f"参数 {name} 的显式输入不合法（{message}）。请重新提供{('：' + spec.description) if spec else '合法值'}。",
                    "reason": f"用户显式参数未通过校验：{message}",
                    "suggestedValue": spec.default if spec else None,
                    "minimum": spec.minimum if spec else None,
                    "maximum": spec.maximum if spec else None,
                    "unit": spec.unit if spec else None,
                    "allowedValues": None,
                }
            )
        needs_clarification = bool(clarifications)
        params_api = resolution.to_api()
        can_confirm = bool(
            region is not None
            and not needs_clarification
            and all(item.validationStatus.value == "VALID" and item.effectiveValue is not None for item in resolution.parameters.values())
        )

        # ---------------------------------------------------------- draft & reply
        saved_params: dict[str, dict[str, Any]] = {}
        for name, item in resolution.parameters.items():
            if item.source.value == "APPLICATION_DEFAULT":
                continue
            saved_params[name] = {"value": item.value, "source": item.source.value}
        region_intent_dump = intent.model_dump(mode="json")
        draft = {
            "regionId": draft_region_id,
            "regionIntent": region_intent_dump,
            "parameters": saved_params,
            "updatedAt": base_response["updatedAt"],
        }
        self._save_draft(session_id, draft)

        reply_parts: list[str] = []
        if region is not None:
            reply_parts.append(self._region_reply(region, reused=reused_region))
        elif region_error is not None:
            message = region_error["message"].rstrip("。；; ")
            reply_parts.append(f"区域解析未完成：{message}。")
        params_sentence = self._params_sentence(resolution)
        if params_sentence:
            reply_parts.append(params_sentence)
        if needs_clarification:
            reply_parts.append(self._clarification_sentence(clarifications))
        elif can_confirm:
            reply_parts.append("回复“开始分析”或点击「开始分析」确认后，才会创建并执行分析任务。")
        reply = "".join(reply_parts)

        base_response.update(
            {
                "supported": True,
                "regionIntent": region_intent_dump,
                "regionResolved": region.model_dump(mode="json") if region is not None else None,
                "regionError": region_error,
                "needsRegion": region is None,
                "parameters": params_api,
                "parameterCatalog": strategy.parameter_schema(),
                "clarifications": clarifications,
                "needsClarification": needs_clarification,
                "canConfirm": can_confirm,
                "reply": reply,
                "draft": draft,
            }
        )
        return base_response


__all__ = ["AgentParseService"]
