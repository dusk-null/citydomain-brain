"""行业应用策略注册表（配置驱动，自动发现）。

新增行业只需新增 ``app/applications/<industry>/config.json``（无需写 Python 类），
注册表启动时自动加载 ``*/config.json``（忽略 ``_`` 开头的模板目录）；
也支持运行期 :meth:`register_config` / :meth:`register` 用于测试或插件式扩展。
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from app.applications.base import ApplicationConfigError, GenericApplicationStrategy, validate_application_config
from app.core.exceptions import AppError

logger = logging.getLogger(__name__)

APPLICATIONS_DIR = Path(__file__).resolve().parent


class ApplicationRegistry:
    def __init__(self, applications_dir: str | Path | None = None) -> None:
        self.applications_dir = Path(applications_dir) if applications_dir is not None else APPLICATIONS_DIR
        self._strategies: dict[str, GenericApplicationStrategy] = {}
        self._load_directory()

    def _load_directory(self) -> None:
        if not self.applications_dir.exists():
            return
        for config_path in sorted(self.applications_dir.glob("*/config.json")):
            if config_path.parent.name.startswith("_"):
                continue
            try:
                config = json.loads(config_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise ApplicationConfigError(f"{config_path}: 无法读取/解析行业配置：{exc}") from exc
            self.register_config(config, source=str(config_path), replace=False)

    def register_config(
        self,
        config: dict[str, Any],
        *,
        source: str | None = None,
        replace: bool = True,
    ) -> GenericApplicationStrategy:
        """注册一份行业配置（校验 → 构造通用策略 → 按 applicationType 注册）。"""
        normalized = validate_application_config(config, source=source or "<memory>")
        strategy = GenericApplicationStrategy(normalized, source=source or "<memory>", validate=False)
        self.register(strategy, replace=replace)
        return strategy

    def register(self, strategy: GenericApplicationStrategy, *, replace: bool = True) -> None:
        key = str(strategy.applicationType or "").strip().upper()
        if not key:
            raise ApplicationConfigError("策略缺少 applicationType")
        if key in self._strategies and not replace:
            raise ApplicationConfigError(f"行业类型重复注册：{key}")
        self._strategies[key] = strategy
        logger.debug("registered application strategy %s (%s)", key, strategy.displayName)

    def unregister(self, application_type: str) -> None:
        self._strategies.pop(str(application_type or "").strip().upper(), None)

    def get(self, application_type: str) -> GenericApplicationStrategy:
        key = (application_type or "").strip().upper()
        strategy = self._strategies.get(key)
        if strategy is None:
            raise AppError(
                "UNSUPPORTED_APPLICATION",
                f"不支持的行业应用类型: {application_type}；当前支持：{self.supported_summary()}",
                {"applicationType": application_type, "supported": sorted(self._strategies)},
                status_code=422,
            )
        return strategy

    def supported(self) -> list[str]:
        return sorted(self._strategies)

    def default_type(self) -> str:
        """默认行业：优先 PHARMACY（兼容既有默认），否则取注册表排序后的第一个。"""
        if "PHARMACY" in self._strategies:
            return "PHARMACY"
        supported = self.supported()
        if not supported:
            raise AppError("UNSUPPORTED_APPLICATION", "尚未注册任何行业应用策略", {"supported": []}, status_code=422)
        return supported[0]

    def default(self) -> GenericApplicationStrategy:
        return self.get(self.default_type())

    def aliases_map(self) -> dict[str, tuple[str, ...]]:
        """{applicationType: 别名元组}，供规则解析器动态识别行业。"""
        return {app_type: tuple(strategy.aliases) for app_type, strategy in sorted(self._strategies.items())}

    def supported_summary(self) -> str:
        """人类可读支持列表，如“药店（PHARMACY）”“药店（PHARMACY）、医院（HOSPITAL）”。"""
        return "、".join(
            f"{strategy.facilityLabel}（{app_type}）" for app_type, strategy in sorted(self._strategies.items())
        )

    def describe(self) -> list[dict[str, Any]]:
        return [strategy.describe() for _, strategy in sorted(self._strategies.items())]


__all__ = ["ApplicationRegistry", "APPLICATIONS_DIR"]
