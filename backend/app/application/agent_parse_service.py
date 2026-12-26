"""对话式需求解析用例（/agent/parse）。

把自然语言解析为「区域意图 + 参数草稿」并立即解析/定位区域，但**不创建任务**。
用户确认后前端才调用 /analyses，并携带：
- analysisConfig（USER_EXPLICIT）：用户在对话/精确设置中显式修改的参数；
- parsedParameters（LLM_PARSED）：本轮对话解析并已确认的参数值。

会话草稿仅存在内存（MVP 单 Worker），可用 sessionId 上下文继续追问/修改。
"""

from __future__ import annotations

import re
import uuid
from typing import Any

from app.application.agent_dto import AgentParseRequest
from app.application.agent_formatting import format_clarification_sentence, format_params_sentence, format_region_reply
from app.application.agent_parameter_governance import ParameterGovernanceService
from app.application.agent_request_parsing import RequestParsingService
from app.application.agent_session_service import AgentSessionService
from app.application.ports import RegionStorePort
from app.core.exceptions import AppError
from app.domain.events import utc_now_iso
from app.domain.parsing import RegionIntent
from app.domain.region import RegionRecord

# 行政区重名且没有上级城市时必须澄清，绝不按“默认城市”猜测（需求硬约束）。


class AgentParseService:
    def __init__(
        self,
        *,
        region_store: RegionStorePort,
        region_service: Any,
        request_parsing_service: RequestParsingService,
        parameter_governance: ParameterGovernanceService,
        session_service: AgentSessionService,
        applications: Any,
    ) -> None:
        self.region_store = region_store
        self.region_service = region_service
        self.request_parsing = request_parsing_service
        self.parameter_governance = parameter_governance
        self.sessions = session_service
        # 兼容既有测试/诊断访问：解析能力由统一 RequestParsingService 持有
        self.parser = request_parsing_service.parser
        self.applications = applications

    # ------------------------------------------------------------------ helpers
    def _get_draft(self, session_id: str) -> dict[str, Any]:
        return self.sessions.get_draft(session_id)

    def _save_draft(self, session_id: str, draft: dict[str, Any]) -> None:
        self.sessions.save_draft(session_id, draft)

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
        store = self.region_store
        region_service = self.region_service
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
                # 行政区重名且未提供上级城市：返回对话式消歧提示，绝不猜测默认城市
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
            f"已识别地址“{address}”，还需要分析范围半径（决定地图分析边界）。请补充，例如“{address}附近 3 公里”。",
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

        default_type = self.applications.default_type()
        parse_result = self.request_parsing.parse(prompt, default_type)
        parsed = parse_result.parsed
        base_response: dict[str, Any] = {
            "sessionId": session_id,
            "parseSource": parse_result.parse_source,
            "warning": parse_result.parse_warning,
            "updatedAt": utc_now_iso(),
        }
        if not parse_result.supported:
            default_strategy = self.applications.get(default_type)
            reason = parse_result.unsupported_reason or parsed.unsupportedReason or f"当前版本仅支持{self.applications.supported_summary()}场景。"
            base_response.update(
                {
                    "supported": False,
                    "unsupportedReason": reason,
                    "reply": (
                        f"暂时无法分析该需求：{reason} "
                        f"你可以改为描述{default_strategy.facilityLabel}（{default_strategy.applicationType}）的覆盖或选址需求。"
                    ),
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

        resolved_type = parsed.applicationType if parsed.applicationType in set(self.applications.supported()) else default_type
        strategy = self.applications.get(resolved_type)
        facility_label = strategy.facilityLabel
        new_parsed = self.parameter_governance.extract_new_parameters(
            strategy,
            parsed,
            prompt=prompt,
            base_parameters=base_entries,
            allow_bare_count=True,
        )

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
        explicit_inputs, parsed_inputs, auto_inputs = self.parameter_governance.build_inputs(
            strategy,
            context_parameters=base_entries,
            new_parsed=new_parsed,
        )
        governed = self.parameter_governance.resolve_parameters(
            strategy,
            explicit=explicit_inputs,
            parsed=parsed_inputs,
            auto=auto_inputs,
            auto_estimate_count=False,
            explicit_errors_as_clarifications=True,
        )
        clarifications = governed.clarifications
        needs_clarification = governed.awaiting_clarification
        params_api = governed.parameters
        can_confirm = bool(
            region is not None
            and not needs_clarification
            and all(item.get("validationStatus") == "VALID" and item.get("effectiveValue") is not None for item in params_api.values())
        )

        # ---------------------------------------------------------- draft & reply
        saved_params: dict[str, dict[str, Any]] = {}
        for name, item in governed.parameters.items():
            if item.get("source") == "APPLICATION_DEFAULT":
                continue
            saved_params[name] = {"value": item.get("value"), "source": item.get("source")}
        region_intent_dump = intent.model_dump(mode="json")
        draft = {
            "applicationType": strategy.applicationType,
            "regionId": draft_region_id,
            "regionIntent": region_intent_dump,
            "parameters": saved_params,
            "updatedAt": base_response["updatedAt"],
        }
        self._save_draft(session_id, draft)

        reply_parts: list[str] = []
        if region is not None:
            reply_parts.append(
                format_region_reply(
                    region.model_dump(mode="json"),
                    reused=reused_region,
                    user_location_phrase=False,
                    facility_label=facility_label,
                )
            )
        elif region_error is not None:
            message = region_error["message"].rstrip("。；; ")
            reply_parts.append(f"区域解析未完成：{message}。")
        params_sentence = format_params_sentence(params_api, facility_label=facility_label)
        if params_sentence:
            reply_parts.append(params_sentence)
        if needs_clarification:
            reply_parts.append(format_clarification_sentence(clarifications, facility_label=facility_label))
        elif can_confirm:
            reply_parts.append("回复“开始分析”或点击「开始分析」确认后，才会创建并执行分析任务。")
        reply = "".join(reply_parts)

        base_response.update(
            {
                "supported": True,
                "applicationType": strategy.applicationType,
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
