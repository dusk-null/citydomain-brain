"""统一空间数据集模型。

Provider 的外部响应必须在适配器内转换为内部统一模型；Domain 不依赖任何供应商 SDK。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field


def now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def make_dataset_id(provider: str, dataset_type: str) -> str:
    return f"ds_{provider.lower()}_{dataset_type.lower()}_{uuid.uuid4().hex[:8]}"


class UnifiedDataset(BaseModel):
    dataset_id: str
    dataset_type: str
    provider: str
    fetched_at: str = Field(default_factory=now_iso)
    data_mode: str = "REAL"

    # 坐标与转换链路
    source_crs: str = "EPSG:4326"
    source_coordinate_system: str = "WGS84"
    internal_crs: str = "EPSG:4326"
    transformation_applied: list[str] = Field(default_factory=list)

    # 质量与许可
    feature_count: int = 0
    quality_status: str = "GOOD"
    warnings: list[str] = Field(default_factory=list)
    license_metadata: dict[str, Any] = Field(default_factory=dict)
    raw_reference: str | None = None
    clip_applied: bool = False
    meta: dict[str, Any] = Field(default_factory=dict)

    geojson: dict[str, Any] | None = None

    def metadata(self) -> dict[str, Any]:
        """不含大体积 GeoJSON 的审计元数据（用于结果、事件）。"""
        return {
            "datasetId": self.dataset_id,
            "datasetType": self.dataset_type,
            "provider": self.provider,
            "fetchedAt": self.fetched_at,
            "dataMode": self.data_mode,
            "sourceCrs": self.source_crs,
            "sourceCoordinateSystem": self.source_coordinate_system,
            "internalCrs": self.internal_crs,
            "transformationApplied": list(self.transformation_applied),
            "featureCount": self.feature_count,
            "qualityStatus": self.quality_status,
            "warnings": list(self.warnings),
            "licenseMetadata": dict(self.license_metadata),
            "rawReference": self.raw_reference,
            "clipApplied": self.clip_applied,
            **({"meta": dict(self.meta)} if self.meta else {}),
        }
