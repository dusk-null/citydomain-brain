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

        if intent.type == "USER_LOCATION":
            location = state.get("user_location") or {}
            try:
                longitude = float(location.get("longitude"))
                latitude = float(location.get("latitude"))
                accuracy = float(location.get("accuracy") or 0.0)
            except (TypeError, ValueError):
                location = {}
            if not location:
                return {
                    "region_intent": intent.model_dump(mode="json"),
                    "region_resolved": None,
                    "region_error": {
                        "code": "LOCATION_REQUIRED",
                        "message": "你提到了当前位置，但本轮还没有拿到浏览器定位（或尚未授权）。请在浏览器允许位置权限后重试，或直接告诉我地点（例如“新乡市牧野区…”）",
                    },
                    "region_reused": False,
                    "region_skill": None,
                    "skill_calls": skill_calls,
                    "warnings": _merge_warnings(warnings),
                }
            if accuracy > 5000.0:
                return {
                    "region_intent": intent.model_dump(mode="json"),
                    "region_resolved": None,
                    "region_error": {
                        "code": "LOCATION_ACCURACY_INSUFFICIENT",
                        "message": f"浏览器定位精度不足（约 ±{accuracy:g} 米，可能来自网络粗定位），无法可靠确认当前位置；请开启设备定位后重试，或直接输入地址。",
                    },
                    "region_reused": False,
                    "region_skill": None,
                    "skill_calls": skill_calls,
                    "warnings": _merge_warnings(warnings),
                }
            radius = intent.radiusMeters
            if radius is None:
                return {
                    "region_intent": intent.model_dump(mode="json"),
                    "region_resolved": None,
                    "region_error": {
                        "code": "REGION_RADIUS_REQUIRED",
                        "message": "已识别你的当前位置，还需要分析范围半径，例如“我当前位置附近 1 公里”或“离我 500 米内的药店”。",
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
                {"longitude": longitude, "latitude": latitude, "radiusMeters": float(radius), "accuracyMeters": max(0.0, accuracy)},
            )
            out = finish(result)
            out["region_intent"] = intent.model_dump(mode="json")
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
                        "message": f"已识别地址“{address}”，还需要分析范围半径。请补充，例如“{address}附近 3 公里”。",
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
