"""受限 LLM 地图定位意图补充分类器。

仅在确定性规则未命中、且消息含地图定位线索时调用；模型只能从固定枚举中选择意图，
并且返回的地点词必须是用户原消息中的连续片段，不能由模型补充坐标或地点。
"""

from __future__ import annotations

import logging
import re
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.core.config import Settings
from app.domain.map_location import MapLocationIntentDecision

logger = logging.getLogger(__name__)

MAP_LOCATION_INTENT_PROMPT_VERSION = "map_location_intent_v1.0.0"


class MapLocationIntentOutput(BaseModel):
    intent: Literal[
        "MAP_LOCATION",
        "SPATIAL_ANALYSIS",
        "FACILITY_SEARCH",
        "LOCATION_AND_ANALYSIS",
        "OTHER",
    ] = Field(description="用户本轮意图；仅纯地图定位选择 MAP_LOCATION")
    locationQuery: str = Field(default="", max_length=100, description="仅 MAP_LOCATION 时的原消息地点片段；不得编造")


_SYSTEM_PROMPT = """你是 CityDomain Brain 的意图分类器，只输出 JSON 结构化字段，不调用工具、不回答用户、不创建任务。
可选意图仅限：
- MAP_LOCATION：用户明确要求移动/显示/居中/定位地图到某个地点；纯地图定位，不含分析半径、药店覆盖、设施搜索。
- SPATIAL_ANALYSIS：要求对区域做空间分析、覆盖面、选址、推荐、半径分析等。
- FACILITY_SEARCH：搜索某地点附近的药店等设施，不是纯地图定位。
- LOCATION_AND_ANALYSIS：先定位某地，再分析周边/覆盖/推荐等。
- OTHER：闲聊、能力询问、任务查询、无法判断等。

规则：
1. 不要因为消息中出现“地图”两个字就选 MAP_LOCATION；必须同时有定位/移动/跳转/显示等动作和地点目标。
2. 分析和设施搜索意图不能选 MAP_LOCATION。
3. 只有 MAP_LOCATION 才填写 locationQuery；它必须逐字来自用户消息中的地点词，不能补充、猜测或编造地点/坐标。
4. 不确定时选 OTHER，不要自信地声称系统没有某个能力。"""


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


__all__ = [
    "MAP_LOCATION_INTENT_PROMPT_VERSION",
    "MapLocationIntentClassifier",
    "MapLocationIntentOutput",
    "validate_map_intent_output",
]
