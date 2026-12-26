"""药店行业策略（向后兼容入口；通用实现见 app.applications.base.GenericApplicationStrategy）。"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.applications.base import GenericApplicationStrategy

CONFIG_PATH = Path(__file__).resolve().parent / "config.json"


class PharmacyStrategy(GenericApplicationStrategy):
    """药店策略：读取 pharmacy/config.json，通过通用配置基类提供参数规格/权重/披露。"""

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        if config is None:
            config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        super().__init__(config, source=str(CONFIG_PATH))
        if self.applicationType != "PHARMACY":
            raise ValueError(f"PharmacyStrategy 配置 applicationType 必须为 PHARMACY，实际为 {self.applicationType}")


@lru_cache
def get_pharmacy_strategy() -> PharmacyStrategy:
    return PharmacyStrategy()


__all__ = ["CONFIG_PATH", "PharmacyStrategy", "get_pharmacy_strategy"]
