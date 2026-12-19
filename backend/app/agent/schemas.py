"""Agent 结构化输出模型。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class RegionIntent(BaseModel):
    """自然语言中表达的分析区域意图。"""

    type: Literal["ADMINISTRATIVE", "ADDRESS_BUFFER", "DRAWING_REFERENCE", "USER_LOCATION", "NONE"] = Field(
        default="NONE",
        description=(
            "区域表达类型：ADMINISTRATIVE=行政区（南山区/深圳市南山区/广东省）；"
            "ADDRESS_BUFFER=地址+半径（深圳大学附近3公里/南山医院周边1.5km）；"
            "USER_LOCATION=用户说“我的位置/当前位置/我现在的位置/我附近”等依赖浏览器定位的当前位置；"
            "DRAWING_REFERENCE=指代刚才绘制/当前区域/我框的区域；未提及区域填 NONE。"
        ),
    )
    name: str | None = Field(default=None, description="ADMINISTRATIVE：行政区名称，如 南山区、深圳市、广东省；其余类型为 null")
    city: str | None = Field(default=None, description="ADMINISTRATIVE/ADDRESS_BUFFER：用于消歧的上级城市，如 深圳市；未提及时为 null")
    level: Literal["DISTRICT", "CITY", "PROVINCE", "UNKNOWN"] = Field(
        default="UNKNOWN", description="ADMINISTRATIVE 的行政级别：区县=DISTRICT、地级市=CITY、省=PROVINCE；否则 UNKNOWN"
    )
    address: str | None = Field(default=None, description="ADDRESS_BUFFER：地址或地标名称，如 深圳大学、南山医院；不含“附近/周边”字样")
    radiusMeters: float | None = Field(
        default=None,
        description="ADDRESS_BUFFER：该地址周边用于确定分析区域的范围半径（米），如“附近3公里”=3000。不是药店服务半径，切勿与服务半径混淆。",
    )
    confidence: float = Field(default=0.0, ge=0.0, le=1.0, description="区域意图置信度 0-1")


class ParsedRequest(BaseModel):
    """LLM 结构化解析结果（所有字段都需经后端二次校验）。"""

    applicationType: Literal["PHARMACY", "UNSUPPORTED", "UNKNOWN"] = Field(description="仅药店场景受支持。用户明确要求医院、学校、便利店等其他设施时填 UNSUPPORTED；无法判断时填 UNKNOWN。")
    goal: Literal["COVERAGE_AND_SITING", "COVERAGE_ONLY", "WHAT_IF", "UNKNOWN"] = Field(default="UNKNOWN", description="用户的分析目标")
    newFacilityCount: int | None = Field(
        default=None,
        description="用户明确提出的新增/推荐设施数量；用户说只分析现状/只做覆盖/不推荐新增时填 0；未提及必须为 null，不得猜测",
    )
    serviceThresholdMeters: float | None = Field(default=None, description="用户明确提出的服务半径/覆盖阈值，单位米；未提及必须为 null，不得使用默认值填充")
    regionIntent: RegionIntent = Field(default_factory=RegionIntent, description="用户明确表达的区域意图；未提及区域时 type=NONE。")
    unsupportedReason: str | None = Field(default=None, description="当 applicationType=UNSUPPORTED 时说明原因")
    confidence: float = Field(default=0.0, ge=0.0, le=1.0, description="对解析结果的置信度 0-1")
