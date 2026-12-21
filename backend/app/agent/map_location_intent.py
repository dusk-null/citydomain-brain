"""受限 LLM 地图定位意图补充分类器。

仅在确定性规则未命中、且消息含地图定位线索时调用；模型只能从固定枚举中选择意图，
并且返回的地点词必须是用户原消息中的连续片段，不能由模型补充坐标或地点。
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.core.config import Settings
from app.domain.map_location import MapLocationFollowupDecision, MapLocationIntentDecision

logger = logging.getLogger(__name__)

MAP_LOCATION_INTENT_PROMPT_VERSION = "map_location_intent_v1.1.0"


class MapLocationIntentOutput(BaseModel):
    intent: Literal[
        "MAP_LOCATION",
        "SPATIAL_ANALYSIS",
        "FACILITY_SEARCH",
        "LOCATION_AND_ANALYSIS",
        "ANALYSIS",
        "BROWSER_GPS",
        "OTHER",
    ] = Field(description="用户本轮意图；仅纯地图定位选择 MAP_LOCATION")
    locationQuery: str = Field(default="", max_length=100, description="仅 MAP_LOCATION 时的原消息地点片段；不得编造")


class PendingLocationFollowupOutput(BaseModel):
    relation: Literal[
        "SUPPLEMENT",
        "CORRECTION",
        "CANCEL",
        "NEW_MAP_LOCATION",
        "NEW_ANALYSIS",
        "BROWSER_GPS",
        "OTHER",
    ] = Field(description="当前消息与待处理地点消歧的关系")
    locationQuery: str = Field(default="", max_length=100, description="SUPPLEMENT/CORRECTION 时当前用户原话中的地点片段，不得编造")


_SYSTEM_PROMPT = """你是 CityDomain Brain 的受限意图分类器，只输出 JSON 结构化字段，不调用工具、不回答用户、不创建任务。
先判断操作意图，再抽取地点实体；可选意图仅限：
- MAP_LOCATION：用户明确要求【定位/移动/显示某个地点】或【改变/设置/切换当前选定位置、分析位置、分析中心、地图中心的目标地点】。
  典型语义包括：定位到某地、把当前位置改成某地、把分析位置切换到某地、当前分析中心改为某地、
  以后以某地为当前位置、地图中心设置到某地。必须是明确的纯位置操作，不含服务半径、覆盖/需求分析、推荐、设施搜索。
  只要句子表达“把当前/分析/地图的位置或中心换成某个明确地点”，就是 MAP_LOCATION，即使包含“分析位置/分析中心”字样。
- ANALYSIS：对某个区域或已选位置做覆盖、需求、统计、候选或优化分析（包括“分析当前位置附近的药店”“统计当前选定地点周边设施”）；不是重新指定地点。
- BROWSER_GPS：明确要求获取/刷新真实设备位置（真实当前位置、重新定位我、定位到我现在所在的位置），不是地点搜索或业务分析。
- SPATIAL_ANALYSIS：对明确区域做空间覆盖/选址/推荐/半径分析等。
- FACILITY_SEARCH：搜索某地点附近的药店等设施，不是纯位置设置。
- LOCATION_AND_ANALYSIS：先指定一个地点或位置，再对它做周边分析/覆盖/推荐等混合请求。
- OTHER：闲聊、能力询问、任务查询、无法判断等。

规则：
1. 不能仅因为消息中出现“地图”“当前位置”等字就选 MAP_LOCATION；必须同时存在位置变更/定位动作和明确地点目标。
2. 只是“分析当前位置2km内药店”或“统计当前选定地点周边设施”属于 ANALYSIS，使用已有选定位置，不是 MAP_LOCATION。
3. “重新定位我”“获取我真实的当前位置”属于 BROWSER_GPS，不是 MAP_LOCATION（除非用户明确把某个地点设为当前位置）。
4. 只有 MAP_LOCATION 才填写 locationQuery；locationQuery 必须是用户原消息中逐字出现的连续地点片段，不能补充、翻译、猜测或编造地点。
5. 地点坐标不从模型产生；Provider 会负责真实地点搜索。不要输出坐标。
6. 不确定时选 OTHER，不要自信地声称系统没有某个能力。"""


def _compact(value: str) -> str:
    return re.sub(r"[\s，。,.!！?？:：;；、\"'“”‘’]+", "", value or "")


def validate_map_intent_output(output: MapLocationIntentOutput, message: str) -> MapLocationIntentDecision:
    """校验模型输出：只接受固定意图；地点词必须出现在用户原消息中。"""
    intent = str(output.intent or "OTHER")
    if intent != "MAP_LOCATION":
        return MapLocationIntentDecision(intent=intent)
    query = (output.locationQuery or "").strip()
    if not query or len(query) > 100 or _compact(query) not in _compact(message):
        return MapLocationIntentDecision(intent="OTHER")
    return MapLocationIntentDecision(intent="MAP_LOCATION", query=query)


_FOLLOWUP_SYSTEM_PROMPT = """你是 CityDomain Brain 的受限多轮地点补充分类器，只输出 JSON，不调用工具、不创建任务、不提供坐标。
系统正在等待用户补充上一轮地图定位歧义。已有待处理上下文由服务端提供，包含原始定位词、已确认的父级行政区和候选地点名称。
请判断“当前用户消息”与该待处理请求的关系，只可选：
- SUPPLEMENT：用户在补充更具体的地点（如只补充行政区、镇/街道、村/社区、道路、建筑或 POI 名称），不是完整的新请求。
- CORRECTION：用户明确否定旧候选/旧目标，并给出修正后的地点片段。
- CANCEL：用户放弃、取消本次待处理定位。
- NEW_MAP_LOCATION：用户当前消息是一个明确的新地图定位/位置设置请求，而不是补充上一轮。
- NEW_ANALYSIS：用户发起新的空间分析请求（例如覆盖/需求/选址/半径/药店等）；不能用上一轮地点强制截获。
- BROWSER_GPS：用户明确要求真实设备当前位置/重新定位。
- OTHER：闲聊、元问题、与待处理地点无关的新请求或无法判断。
只有 SUPPLEMENT 或 CORRECTION 才填写 locationQuery，且必须是当前用户消息中逐字出现的连续地点片段；
不得把父级行政区或候选名称自行补进 locationQuery，不得编造地点、坐标或地址。
不要因为包含“镇/村/医院/学校”等字就忽略当前操作语义；优先看用户是在回答上一轮“请补充更具体地点”的问题，还是发起新任务。
不确定时选 OTHER。"""


class MapLocationIntentClassifier:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.available = bool(
            getattr(settings, "agent_llm_enabled", False) and getattr(settings, "deepseek_api_key", "")
        )

    def _build_llm(self) -> Any:
        from langchain_openai import ChatOpenAI

        return ChatOpenAI(
            api_key=self.settings.deepseek_api_key,
            base_url=self.settings.deepseek_base_url,
            model=self.settings.deepseek_model,
            temperature=0.0,
            timeout=min(float(getattr(self.settings, "deepseek_timeout_seconds", 45.0)), 20.0),
            max_retries=1,
        )

    def classify(self, message: str) -> MapLocationIntentDecision | None:
        if not self.available or not (message or "").strip():
            return None
        try:
            from langchain_core.messages import HumanMessage, SystemMessage

            structured = self._build_llm().with_structured_output(MapLocationIntentOutput)
            parsed = structured.invoke(
                [SystemMessage(content=_SYSTEM_PROMPT), HumanMessage(content=f"用户原消息：{message}")]
            )
            output = parsed if isinstance(parsed, MapLocationIntentOutput) else MapLocationIntentOutput.model_validate(parsed)
            return validate_map_intent_output(output, message)
        except Exception as exc:  # noqa: BLE001 - 分类失败回退到安全引导，不影响确定性流程
            logger.warning("map location intent classifier failed: %s", type(exc).__name__)
            return None

    def classify_followup(self, message: str, pending: dict[str, Any]) -> MapLocationFollowupDecision | None:
        if not self.available or not (message or "").strip() or not isinstance(pending, dict):
            return None
        try:
            from langchain_core.messages import HumanMessage, SystemMessage

            context = {
                "originalQuery": pending.get("originalQuery"),
                "parentLocation": pending.get("parentLocation") or {},
                "targetLocation": pending.get("targetLocation"),
                "candidateNames": [str(item.get("locationName") or "") for item in (pending.get("candidateResults") or [])[:5]],
            }
            structured = self._build_llm().with_structured_output(PendingLocationFollowupOutput)
            parsed = structured.invoke(
                [
                    SystemMessage(content=_FOLLOWUP_SYSTEM_PROMPT),
                    HumanMessage(content=f"待处理上下文：{json.dumps(context, ensure_ascii=False)}\n当前用户消息：{message}"),
                ]
            )
            output = parsed if isinstance(parsed, PendingLocationFollowupOutput) else PendingLocationFollowupOutput.model_validate(parsed)
            return validate_followup_output(output, message)
        except Exception as exc:  # noqa: BLE001
            logger.warning("pending map followup classifier failed: %s", type(exc).__name__)
            return None


def validate_followup_output(output: PendingLocationFollowupOutput, message: str) -> MapLocationFollowupDecision:
    relation = str(output.relation or "OTHER")
    query = (output.locationQuery or "").strip()
    if relation not in ("SUPPLEMENT", "CORRECTION"):
        return MapLocationFollowupDecision(relation=relation)
    if not query or len(query) > 100 or _compact(query) not in _compact(message):
        return MapLocationFollowupDecision(relation="OTHER")
    return MapLocationFollowupDecision(relation=relation, query=query)


__all__ = [
    "MAP_LOCATION_INTENT_PROMPT_VERSION",
    "MapLocationIntentClassifier",
    "MapLocationIntentOutput",
    "PendingLocationFollowupOutput",
    "validate_map_intent_output",
    "validate_followup_output",
]
