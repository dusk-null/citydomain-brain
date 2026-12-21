"""首期区域 Skills：只做输入 schema 校验并调用 RegionService；不在这里写 GIS 算法/坐标转换。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from app.agent.skills.base import SkillDefinition, SkillInput
from app.agent.skills.registry import SkillRegistry
from app.domain.region import RegionRecord


class RegionSkillOutput(SkillInput):
    """区域 Skill 的统一输出：完整区域记录（Geometry 为 GeoJSON dict，可 JSON 序列化）。"""

    region: RegionRecord
    reused: bool = False


class ResolveAdministrativeInput(SkillInput):
    name: str = Field(..., min_length=1, max_length=100, description="行政区名称，如 南山区 / 深圳市 / 广东省")
    city: str | None = Field(default=None, max_length=100, description="用于消歧的上级城市；未知时不得猜测")
    level: Literal["DISTRICT", "CITY", "PROVINCE"] = Field(default="DISTRICT", description="行政区级别")


class ResolveAddressBufferInput(SkillInput):
    address: str = Field(..., min_length=1, max_length=500, description="地址或地标名称，如 河南师范大学平原湖校区")
    city: str | None = Field(default=None, max_length=100, description="用于地理编码消歧的上级城市")
    radiusMeters: float = Field(..., gt=0, le=50_000, description="地址周边用于构造分析区域的半径（米），不是药店服务半径")


class UseCurrentDrawingInput(SkillInput):
    regionId: str = Field(..., min_length=1, max_length=100, description="当前 regionStore / 会话草稿里的区域 ID")


class ResizeBufferRegionInput(SkillInput):
    regionId: str = Field(..., min_length=1, max_length=100, description="既有缓冲区区域 ID")
    radiusMeters: float = Field(..., gt=0, le=50_000, description="新的分析范围半径（米），不是药店服务半径")


class ResolveUserLocationInput(SkillInput):
    longitude: float = Field(..., ge=-180.0, le=180.0, description="当前位置经度（WGS84）")
    latitude: float = Field(..., ge=-90.0, le=90.0, description="当前位置纬度（WGS84）")
    radiusMeters: float = Field(..., gt=0, le=50_000, description="当前位置周边用于构造分析区域的半径（米）")
    accuracyMeters: float = Field(default=0.0, ge=0.0, le=1_000_000.0, description="浏览器上报的定位精度（米，可选）")
    source: Literal["BROWSER_GPS", "MAP_POI", "ADDRESS"] = Field(default="BROWSER_GPS", description="位置来源")
    locationName: str | None = Field(default=None, max_length=200, description="选定地点名称")
    placeId: str | None = Field(default=None, max_length=200, description="可选地点标识")


def _resolve_administrative(payload: ResolveAdministrativeInput, services: Any) -> RegionSkillOutput:
    region = services.region_service.create_administrative(payload.name, payload.city, payload.level)
    return RegionSkillOutput(region=region, reused=False)


def _resolve_address_buffer(payload: ResolveAddressBufferInput, services: Any) -> RegionSkillOutput:
    region = services.region_service.create_address_buffer(payload.address, payload.city, payload.radiusMeters)
    return RegionSkillOutput(region=region, reused=False)


def _use_current_drawing(payload: UseCurrentDrawingInput, services: Any) -> RegionSkillOutput:
    # RegionService.get_region 不存在时抛 AppError(REGION_NOT_FOUND)，由 SkillRegistry 记录为 FAILED，不伪装成功
    region = services.region_service.get_region(payload.regionId)
    return RegionSkillOutput(region=region, reused=True)


def _resolve_user_location(payload: ResolveUserLocationInput, services: Any) -> RegionSkillOutput:
    region = services.region_service.create_user_location_buffer(
        payload.longitude,
        payload.latitude,
        payload.radiusMeters,
        payload.accuracyMeters,
        location_source=payload.source,
        location_name=payload.locationName,
        place_id=payload.placeId,
    )
    return RegionSkillOutput(region=region, reused=False)


def _resize_buffer_region(payload: ResizeBufferRegionInput, services: Any) -> RegionSkillOutput:
    region = services.region_service.resize_buffer_region(payload.regionId, payload.radiusMeters)
    return RegionSkillOutput(region=region, reused=False)


def build_default_skill_registry() -> SkillRegistry:
    registry = SkillRegistry(registry_version="1.0.0")
    registry.register(
        SkillDefinition(
            name="region.resolve_administrative",
            version="1.0.0",
            title="解析行政区边界",
            description="按行政区名称/上级城市/级别调用高德行政区边界并做 GCJ-02→WGS84 专用纠偏、标准化为 Polygon/MultiPolygon",
            input_model=ResolveAdministrativeInput,
            output_model=RegionSkillOutput,
            handler=_resolve_administrative,
            preconditions=("application_supported",),
            data_dependencies=("AMap Web Service district boundary",),
            timeout_seconds=30.0,
            max_retries=0,
            retry_policy="NONE（Provider 内已有有限退避重试）",
            effect="prepare",
            risk_level="MEDIUM",
            permissions=("read:amap_regions", "write:region_store"),
        )
    )
    registry.register(
        SkillDefinition(
            name="region.resize_buffer",
            version="1.0.0",
            title="调整地点缓冲区分析半径",
            description="按既有区域的 WGS84 中心和新的半径重新构造欧氏圆缓冲区；创建新区域记录，不改旧记录、不调用地理编码",
            input_model=ResizeBufferRegionInput,
            output_model=RegionSkillOutput,
            handler=_resize_buffer_region,
            preconditions=("application_supported",),
            data_dependencies=("RegionService existing buffer region",),
            timeout_seconds=10.0,
            max_retries=0,
            retry_policy="NONE",
            effect="prepare",
            risk_level="LOW",
            permissions=("read:region_store", "write:region_store"),
        )
    )
    registry.register(
        SkillDefinition(
            name="region.resolve_address_buffer",
            version="1.0.0",
            title="解析地址+半径缓冲区",
            description="地理编码（GCJ-02→WGS84）后在适用 UTM 米制 CRS 构造欧氏圆缓冲区并返回标准化 Polygon",
            input_model=ResolveAddressBufferInput,
            output_model=RegionSkillOutput,
            handler=_resolve_address_buffer,
            preconditions=("application_supported",),
            data_dependencies=("AMap Web Service geocode",),
            timeout_seconds=30.0,
            max_retries=0,
            retry_policy="NONE（Provider 内已有有限退避重试）",
            effect="prepare",
            risk_level="MEDIUM",
            permissions=("read:amap_regions", "write:region_store"),
        )
    )
    registry.register(
        SkillDefinition(
            name="region.use_current_drawing",
            version="1.0.0",
            title="使用当前已绘制/已选区域",
            description="按 regionId 读取用户已经绘制/确认并写入 RegionService 的区域；不重新计算几何",
            input_model=UseCurrentDrawingInput,
            output_model=RegionSkillOutput,
            handler=_use_current_drawing,
            preconditions=("application_supported", "current_region_available"),
            data_dependencies=("session.currentRegionId / user drawing region",),
            timeout_seconds=5.0,
            max_retries=0,
            retry_policy="NONE",
            effect="prepare",
            risk_level="LOW",
            permissions=("read:region_store",),
        )
    )
    registry.register(
        SkillDefinition(
            name="region.resolve_user_location",
            version="1.0.0",
            title="解析浏览器当前位置缓冲区",
            description="使用前端上送的浏览器 WGS84 当前位置与半径，在 UTM 米制投影构造欧氏圆缓冲区并返回标准化 Polygon；不调用高德地理编码、不猜测城市",
            input_model=ResolveUserLocationInput,
            output_model=RegionSkillOutput,
            handler=_resolve_user_location,
            preconditions=("application_supported",),
            data_dependencies=("browser geolocation (userLocation)",),
            timeout_seconds=10.0,
            max_retries=0,
            retry_policy="NONE",
            effect="prepare",
            risk_level="MEDIUM",
            permissions=("read:browser_location", "write:region_store"),
        )
    )
    # 阶段 2：确认后的任务创建 Skill（与区域 Skill 一样只调用 Application Service）
    from app.agent.skills.task_skills import register_task_skills

    register_task_skills(registry)
    # 阶段 8：GIS/数据/解释工具（map.locate_region、data.fetch_*、spatial.normalize、environment.detect、explanation.compose）
    from app.agent.skills.analysis_skills import register_analysis_skills

    register_analysis_skills(registry)
    return registry


__all__ = [
    "RegionSkillOutput",
    "ResolveAdministrativeInput",
    "ResolveAddressBufferInput",
    "UseCurrentDrawingInput",
    "ResizeBufferRegionInput",
    "ResolveUserLocationInput",
    "build_default_skill_registry",
]
