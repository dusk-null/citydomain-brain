"""行业应用策略注册表。新增行业需新增策略与配置，不得复制药店规则。"""

from __future__ import annotations

from typing import Any

from app.applications.pharmacy.strategy import PharmacyStrategy, get_pharmacy_strategy
from app.core.exceptions import AppError


class ApplicationRegistry:
    def __init__(self) -> None:
        self._strategies: dict[str, Any] = {"PHARMACY": get_pharmacy_strategy()}

    def get(self, application_type: str) -> PharmacyStrategy:
        key = (application_type or "").strip().upper()
        strategy = self._strategies.get(key)
        if strategy is None:
            raise AppError(
                "UNSUPPORTED_APPLICATION",
                f"不支持的行业应用类型: {application_type}；当前仅支持 PHARMACY（药店）",
                {"applicationType": application_type, "supported": sorted(self._strategies)},
                status_code=422,
            )
        return strategy

    def supported(self) -> list[str]:
        return sorted(self._strategies)
