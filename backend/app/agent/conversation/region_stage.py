"""对话工作流的区域意图解析阶段：意图/位置理解 + Region Skill 调用 + 区域回执。"""

from __future__ import annotations

from typing import Any

from app.agent.common import merge_warnings as _merge_warnings
from app.agent.conversation.state import AgentConversationState
from app.agent.region_parser import is_user_location_prompt, normalize_admin_intent, parse_user_location_intent
from app.agent.schemas import RegionIntent
from app.agent.skills.base import SkillResult
from app.agent.skills.registry import SkillRegistry
from app.application.agent_budget import check_time_budget
from app.application.location_context_service import (
    browser_gps_from_state,
    requires_real_browser_gps,
    validate_location_context,
)
from app.application.services import ApplicationServices


class ConversationRegionResolver:
    """只负责区域意图 -> 已解析区域（或澄清/错误）的对话阶段。"""

    def __init__(self, *, application: ApplicationServices, skills: SkillRegistry) -> None:
        self.application = application
        self.skills = skills

    def resolve(self, state: AgentConversationState) -> dict[str, Any]:
        check_time_budget(state)
        if state.get("supported") is False:
            return {}
        base_region_id = state.get("base_region_id")
        override_region_id = state.get("region_override_id")
        if override_region_id:
            # 阶段 24：LLM tool loop 已实际调用 Region Skill 并返回 regionId；
            # 本工作流强制用该区域走 region.use_current_drawing 校验，不重新地理编码/改用户参数解析结果。
            intent = RegionIntent(type="DRAWING_REFERENCE")
            base_region_id = override_region_id
        else:
            intent = RegionIntent.model_validate(state.get("region_intent") or {})
        prompt_text = state.get("user_message") or ""
        if is_user_location_prompt(prompt_text):
            # 明确说“我的位置/当前位置”时优先使用前端上送的浏览器定位，绝不复用旧会话草稿区域
            intent = parse_user_location_intent(prompt_text)
            override_region_id = None
        preconditions = {
            "application_supported": True,
            "current_region_available": bool(base_region_id),
        }
        skill_calls: list[dict[str, Any]] = list(state.get("skill_calls") or [])
        warnings: list[str] = list(state.get("warnings") or [])
        def call_skill(name: str, raw_input: dict[str, Any]) -> SkillResult:
            result = self.skills.execute(name, raw_input, services=self.application, preconditions=preconditions)
            skill_calls.append(result.to_dict())
            if result.error:
                warnings.append(f"Skill {name} 执行状态 {result.status}：{result.error.get('message')}")
            return result

        def finish(result: SkillResult | None, *, generated_skill: str | None = None) -> dict[str, Any]:
            if result is not None and result.success and result.output:
                region = result.output.get("region") or {}
                # “已沿用当前区域”仅用于用户未表达新区域、静默沿用会话区域的场景；
                # 明确指代/手动选择/当前区域 skill 复用不应改变回执措辞（与 /agent/parse 语义一致）。
                reused = bool(intent.type == "NONE" and base_region_id and region.get("regionId") == base_region_id)
                return {
                    "region_resolved": region,
                    "region_error": None,
                    "region_reused": reused,
                    "region_skill": result.name,
                    "skill_calls": skill_calls,
                    "warnings": _merge_warnings(warnings),
                }
            error = (result.error if result is not None else None) or {}
            code = str(error.get("code") or "REGION_RESOLUTION_FAILED")
            message = str(error.get("message") or "区域解析失败")
            return {
                "region_resolved": None,
                "region_error": {"code": code, "message": message},
                "region_reused": False,
                "region_skill": result.name if result is not None else generated_skill,
                "skill_calls": skill_calls,
                "warnings": _merge_warnings(warnings),
            }

        draft_update = state.get("draft_update_intent") or {}
        radius_update = draft_update.get("regionRadiusMeters") if isinstance(draft_update, dict) else None
        if radius_update is not None:
            if base_region_id:
                target_region_id = base_region_id or state.get("context_region_id") or ""
                result = call_skill(
                    "region.resize_buffer",
                    {"regionId": target_region_id, "radiusMeters": float(radius_update)},
                )
                output = finish(result)
                output["region_intent"] = intent.model_dump(mode="json")
                return output
            if intent.type == "ADDRESS_BUFFER" and intent.address:
                # First follow-up radius after “分析某地址” was waiting for its analysis
                # range: resolve that buffered address now (do not treat as service radius).
                result = call_skill(
                    "region.resolve_address_buffer",
                    {
                        "address": intent.address,
                        "city": intent.city or None,
                        "radiusMeters": float(radius_update),
                    },
                )
                output = finish(result)
                output["region_intent"] = intent.model_dump(mode="json")
                return output
            # USER_LOCATION without a prior regionId continues into its normal branch below,
            # using intent.radiusMeters filled by the contextual draft update.

        if intent.type == "USER_LOCATION":
            def location_error(code: str, message: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
                return {
                    "region_intent": intent.model_dump(mode="json"),
                    "region_resolved": None,
                    "region_error": {"code": code, "message": message},
                    "region_reused": False,
                    "region_skill": None,
                    "skill_calls": skill_calls,
                    "warnings": _merge_warnings(warnings),
                    "location_selection": data,
                }

            force_gps = bool(state.get("require_browser_gps")) or requires_real_browser_gps(prompt_text)
            selected_context = state.get("location_context")
            location_name = "我的真实位置"
            location_source = "BROWSER_GPS"
            place_id: str | None = None
            accuracy = 0.0
            if force_gps:
                browser = browser_gps_from_state(state)
                if browser is None:
                    return location_error(
                        "LOCATION_REQUIRED",
                        "你明确要求真实当前位置，但本轮还没有拿到浏览器定位（或尚未授权）。请在浏览器允许位置权限后重试；不会回退到之前选定的地点。",
                    )
                longitude, latitude = browser["longitude"], browser["latitude"]
                accuracy = float(browser.get("accuracy") or 0.0)
            elif selected_context is not None:
                valid_context, context_error = validate_location_context(selected_context)
                if context_error is not None or valid_context is None:
                    code = (context_error or {}).get("code", "LOCATION_CONTEXT_INVALID")
                    message = (context_error or {}).get("message", "当前选定位置无效，请重新定位地点。")
                    return location_error(code, message)
                coordinates = valid_context["coordinates"]
                longitude, latitude = coordinates["longitude"], coordinates["latitude"]
                location_source = str(valid_context["source"])
                location_name = str(valid_context["name"])
                place_id = valid_context.get("place_id")
                accuracy = float(valid_context.get("accuracy") or 0.0)
            else:
                legacy = state.get("user_location") or {}
                try:
                    longitude = float(legacy.get("longitude"))
                    latitude = float(legacy.get("latitude"))
                    accuracy = float(legacy.get("accuracy") or 0.0)
                except (TypeError, ValueError):
                    legacy = {}
                if not legacy:
                    return location_error(
                        "LOCATION_REQUIRED",
                        "本轮还没有可用的当前位置上下文。请先定位到具体地点，或在浏览器允许位置权限后重试；也可以直接告诉我地点和半径。",
                    )
                location_source = "BROWSER_GPS"
                location_name = "我的真实位置"
            if accuracy > 5000.0:
                return location_error(
                    "LOCATION_ACCURACY_INSUFFICIENT",
                    f"浏览器定位精度不足（约 ±{accuracy:g} 米，可能来自网络粗定位），无法可靠确认当前位置；请开启设备定位后重试，或直接输入地址。",
                )
            radius = intent.radiusMeters
            if radius is None:
                return {
                    "region_intent": intent.model_dump(mode="json"),
                    "region_resolved": None,
                    "region_error": {
                        "code": "REGION_RADIUS_REQUIRED",
                        "message": "已识别当前位置。请补充分析范围半径，直接回复“1公里”或“500米”即可。",
                    },
                    "region_reused": False,
                    "region_skill": None,
                    "skill_calls": skill_calls,
                    "warnings": _merge_warnings(warnings),
                }
            if radius <= 0 or radius > 50_000:
                return {
                    "region_intent": intent.model_dump(mode="json"),
                    "region_resolved": None,
                    "region_error": {
                        "code": "REGION_RADIUS_INVALID",
                        "message": "当前位置周边的分析范围必须在 0–50000 米之间，请重新告诉我一个合理半径。",
                    },
                    "region_reused": False,
                    "region_skill": None,
                    "skill_calls": skill_calls,
                    "warnings": _merge_warnings(warnings),
                }
            result = call_skill(
                "region.resolve_user_location",
                {
                    "longitude": longitude,
                    "latitude": latitude,
                    "radiusMeters": float(radius),
                    "accuracyMeters": max(0.0, accuracy) if location_source == "BROWSER_GPS" else 0.0,
                    "source": location_source,
                    "locationName": location_name,
                    "placeId": place_id,
                },
            )
            out = finish(result)
            out["region_intent"] = intent.model_dump(mode="json")
            out["location_selection"] = {
                "source": location_source,
                "name": location_name,
                "longitude": longitude,
                "latitude": latitude,
                "accuracy": accuracy if location_source == "BROWSER_GPS" else None,
                "placeId": place_id,
                "forcedBrowserGps": force_gps,
            }
            return out

        if intent.type == "ADMINISTRATIVE":
            normalized = normalize_admin_intent(intent)
            if not normalized.name:
                return {
                    "region_resolved": None,
                    "region_error": {
                        "code": "ADMIN_NAME_REQUIRED",
                        "message": "没有识别到具体的行政区名称，请补充完整名称，例如“深圳市南山区”或“广东省”。",
                    },
                    "region_reused": False,
                    "region_skill": None,
                    "skill_calls": skill_calls,
                    "warnings": _merge_warnings(warnings),
                }
            level = normalized.level if normalized.level in ("DISTRICT", "CITY", "PROVINCE") else "DISTRICT"
            result = call_skill(
                "region.resolve_administrative",
                {"name": normalized.name, "city": normalized.city, "level": level},
            )
            if not result.success and result.error and result.error.get("code") == "REGION_NOT_FOUND":
                # 不猜测默认城市：保留高德返回的歧义/未找到信息，并提示补充上级城市
                result.error["message"] = f"{result.error.get('message')}（请补充上级城市或使用完整名称，例如“深圳市南山区”；不会猜测默认城市）"
            return finish(result)

        if intent.type == "ADDRESS_BUFFER":
            address = (intent.address or "").strip()
            if not address:
                return {
                    "region_resolved": None,
                    "region_error": {"code": "ADDRESS_REQUIRED", "message": "请告诉我地址或地标名称，例如“河南师范大学平原湖校区附近 3 公里”。"},
                    "region_reused": False,
                    "region_skill": None,
                    "skill_calls": skill_calls,
                    "warnings": _merge_warnings(warnings),
                }
            radius = intent.radiusMeters
            if radius is None:
                return {
                    "region_resolved": None,
                "region_error": {
                    "code": "REGION_RADIUS_REQUIRED",
                    "message": f"已识别地址“{address}”。请补充分析范围半径，直接回复“3公里”或“500米”即可。",
                },
                    "region_reused": False,
                    "region_skill": None,
                    "skill_calls": skill_calls,
                    "warnings": _merge_warnings(warnings),
                }
            if radius <= 0 or radius > 50_000:
                return {
                    "region_resolved": None,
                    "region_error": {
                        "code": "REGION_RADIUS_INVALID",
                        "message": f"地址“{address}”周边的分析范围必须在 0–50000 米之间，请重新告诉我一个合理半径。",
                    },
                    "region_reused": False,
                    "region_skill": None,
                    "skill_calls": skill_calls,
                    "warnings": _merge_warnings(warnings),
                }
            result = call_skill(
                "region.resolve_address_buffer",
                {"address": address, "city": intent.city or None, "radiusMeters": float(radius)},
            )
            return finish(result)

        if intent.type == "DRAWING_REFERENCE":
            # 没有当前区域时仍调用白名单 Skill，由 Registry 的 current_region_available 前置条件拒绝（可审计）
            result = self.skills.execute(
                "region.use_current_drawing",
                {"regionId": base_region_id or ""},
                services=self.application,
                preconditions=preconditions,
            )
            skill_calls.append(result.to_dict())
            if result.error:
                warnings.append(f"Skill {result.name} 执行状态 {result.status}：{result.error.get('message')}")
            if not result.success:
                error_code = (result.error or {}).get("code")
                if error_code in ("SKILL_PRECONDITION_FAILED", "REGION_NOT_FOUND", "SKILL_INPUT_INVALID"):
                    return {
                        "region_resolved": None,
                        "region_error": {
                            "code": "DRAWING_REGION_MISSING",
                            "message": "当前还没有可指代的绘制/已选区域（或区域已过期）。请先在地图上绘制区域，或告诉我行政区、地址 + 半径。",
                        },
                        "region_reused": False,
                        "region_skill": result.name,
                        "skill_calls": skill_calls,
                        "warnings": _merge_warnings(warnings),
                    }
                    # 其他 Skill 失败保留原始错误码，由 finish 处理
            return finish(result)

        if intent.type == "NONE" and base_region_id:
            result = call_skill("region.use_current_drawing", {"regionId": base_region_id})
            return finish(result)

        return {
            "region_resolved": None,
            "region_error": {
                "code": "REGION_REQUIRED",
                "message": "还没有选择分析区域。请告诉我要分析的区域，例如“深圳市南山区”“河南师范大学平原湖校区附近 3 公里”，或先在地图上绘制区域后再告诉我。",
            },
            "region_reused": False,
            "region_skill": None,
            "skill_calls": skill_calls,
            "warnings": _merge_warnings(warnings),
        }


__all__ = ["ConversationRegionResolver"]
