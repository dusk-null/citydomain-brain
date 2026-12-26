"""配置驱动的通用行业应用策略与校验。

新增行业只需在 ``backend/app/applications/<industry>/config.json`` 放一份配置
（可参考 ``_template/config.example.json``），无需复制 GIS/Agent 代码：
- ``ApplicationRegistry`` 启动时自动发现 ``*/config.json``（忽略 ``_`` 开头的模板/临时目录）；
- 解析器、参数治理、任务图与图层/报告文案都从策略读取 ``applicationType/facilityLabel/aliases/
  facilityPoiKeywords/parameterSpecs/internal/scoring/disclaimers`` 等配置。

药店专属规则仍保留在 ``app/applications/pharmacy/config.json``，不写入通用 spatial/。
"""

from __future__ import annotations

import copy
import re
from typing import Any

from app.domain.parameter import (
    ParameterSpec,
    ResolutionResult,
    resolve_parameters,
    validate_explicit_config,
)

REQUIRED_CONFIG_KEYS: tuple[str, ...] = (
    "applicationType",
    "displayName",
    "facilityLabel",
    "version",
    "configVersion",
    "parameterSpecs",
    "internal",
    "scoring",
)
_APP_TYPE_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,47}$")


class ApplicationConfigError(ValueError):
    """行业策略配置非法（缺字段/类型不对/参数规格重复）。"""


def validate_application_config(config: Any, *, source: str = "<memory>") -> dict[str, Any]:
    """校验并规范化行业配置（不修改传入对象、不读磁盘）。"""
    if not isinstance(config, dict):
        raise ApplicationConfigError(f"{source}: 行业配置必须是 JSON 对象")
    missing = [key for key in REQUIRED_CONFIG_KEYS if key not in config]
    if missing:
        raise ApplicationConfigError(f"{source}: 缺少必填配置项：{', '.join(missing)}")
    normalized = copy.deepcopy(config)
    app_type = str(normalized.get("applicationType") or "").strip().upper()
    if not _APP_TYPE_RE.match(app_type):
        raise ApplicationConfigError(f"{source}: applicationType 非法（需大写字母/数字/下划线，如 HOSPITAL）：{config.get('applicationType')!r}")
    normalized["applicationType"] = app_type
    for key in ("displayName", "facilityLabel", "version", "configVersion"):
        value = str(normalized.get(key) or "").strip()
        if not value:
            raise ApplicationConfigError(f"{source}: {key} 不能为空")
        normalized[key] = value
    specs = normalized.get("parameterSpecs")
    if not isinstance(specs, list) or not specs:
        raise ApplicationConfigError(f"{source}: parameterSpecs 必须是非空数组")
    seen: set[str] = set()
    normalized_specs: list[dict[str, Any]] = []
    for index, item in enumerate(specs):
        if not isinstance(item, dict):
            raise ApplicationConfigError(f"{source}: parameterSpecs[{index}] 必须是对象")
        name = str(item.get("name") or "").strip()
        value_type = str(item.get("valueType") or "").strip()
        if not name or not value_type or not str(item.get("description") or "").strip():
            raise ApplicationConfigError(f"{source}: parameterSpecs[{index}] 需包含 name/valueType/description")
        if name in seen:
            raise ApplicationConfigError(f"{source}: parameterSpecs 参数名重复：{name}")
        seen.add(name)
        normalized_specs.append(item)
    normalized["parameterSpecs"] = normalized_specs
    internal = normalized.get("internal")
    if not isinstance(internal, dict):
        raise ApplicationConfigError(f"{source}: internal 必须是对象")
    scoring = normalized.get("scoring")
    if not isinstance(scoring, dict) or not isinstance(scoring.get("weights"), dict) or not scoring.get("version"):
        raise ApplicationConfigError(f"{source}: scoring 需包含 version 与 weights 对象")
    for name, weight in scoring["weights"].items():
        try:
            float(weight)
        except (TypeError, ValueError) as exc:
            raise ApplicationConfigError(f"{source}: scoring.weights.{name} 必须是数字") from exc
    for key in ("facilityPoiKeywords", "aliases", "diagnosticKeywords"):
        if key in normalized and not isinstance(normalized[key], list):
            raise ApplicationConfigError(f"{source}: {key} 必须是字符串数组")
    disclaimers = normalized.get("disclaimers", [])
    if not isinstance(disclaimers, list):
        raise ApplicationConfigError(f"{source}: disclaimers 必须是字符串数组")
    normalized["disclaimers"] = [str(item) for item in disclaimers]
    return normalized


class GenericApplicationStrategy:
    """由配置驱动的通用行业策略（药店、医院、学校、便利店等共用同一实现）。"""

    def __init__(self, config: dict[str, Any], *, source: str | None = None, validate: bool = True) -> None:
        self.source = source
        self._config = (
            validate_application_config(config, source=source or "<memory>")
            if validate
            else copy.deepcopy(config)
        )
        self.applicationType: str = str(self._config["applicationType"])
        self.displayName: str = str(self._config["displayName"])
        self.facilityLabel: str = str(self._config["facilityLabel"])
        self.version: str = str(self._config["version"])
        self.configVersion: str = str(self._config["configVersion"])
        self._specs: list[ParameterSpec] = [
            ParameterSpec(
                item["name"],
                item["valueType"],
                item["description"],
                required=item.get("required", False),
                default=item.get("default"),
                minimum=item.get("minimum"),
                maximum=item.get("maximum"),
                unit=item.get("unit"),
            )
            for item in self._config["parameterSpecs"]
        ]

    @property
    def config(self) -> dict[str, Any]:
        return self._config

    @property
    def internal(self) -> dict[str, Any]:
        return self._config["internal"]

    @property
    def weights(self) -> dict[str, float]:
        return {k: float(v) for k, v in self._config["scoring"]["weights"].items()}

    @property
    def scoring_version(self) -> str:
        return str(self._config["scoring"]["version"])

    @property
    def disclaimers(self) -> list[str]:
        return list(self._config.get("disclaimers", []))

    @property
    def poi_keywords(self) -> list[str]:
        """用于高德 POI 检索设施点的关键词（缺省用 facilityLabel / 别名）。"""
        configured = self._config.get("facilityPoiKeywords")
        if isinstance(configured, list) and configured:
            return [str(item) for item in configured]
        return [self.facilityLabel]

    @property
    def aliases(self) -> list[str]:
        """自然语言中可识别出该行业的关键词（缺省为 facilityLabel + POI 关键词）。"""
        configured = self._config.get("aliases")
        values: list[str] = []
        for item in [*(configured if isinstance(configured, list) else []), self.facilityLabel, *self.poi_keywords]:
            text = str(item).strip()
            if text and text not in values:
                values.append(text)
        return values

    @property
    def diagnostic_keywords(self) -> list[str]:
        """缺数据时周边设施诊断的 POI 检索关键词（缺省取别名前两项）。"""
        configured = self._config.get("diagnosticKeywords")
        if isinstance(configured, list) and configured:
            return [str(item) for item in configured if str(item).strip()] or self.aliases[:2]
        return self.aliases[:2]

    @property
    def osm_fallback(self) -> dict[str, str] | None:
        """OSM Overpass 备用真实源标签配置（如 {"key":"amenity","value":"pharmacy"}）；未配置则无备用源。"""
        raw = self._config.get("osmFallback")
        if not isinstance(raw, dict) or not raw.get("key") or not raw.get("value"):
            return None
        return {
            "key": str(raw["key"]).strip(),
            "value": str(raw["value"]).strip(),
            "datasetType": str(raw.get("datasetType") or "FACILITY_POI"),
        }

    def parameter_specs(self) -> list[ParameterSpec]:
        return list(self._specs)

    def defaults(self) -> dict[str, Any]:
        return {s.name: s.default for s in self._specs if s.default is not None}

    def validate_explicit(self, explicit: dict[str, Any]) -> dict[str, str]:
        return validate_explicit_config(self._specs, explicit)

    def resolve(self, explicit: dict[str, Any], parsed: dict[str, Any], auto: dict[str, Any] | None = None) -> ResolutionResult:
        return resolve_parameters(self._specs, explicit, parsed, self.defaults(), auto=auto)

    def parameter_schema(self) -> list[dict[str, Any]]:
        return [s.describe() for s in self._specs]

    def describe(self) -> dict[str, Any]:
        return {
            "applicationType": self.applicationType,
            "displayName": self.displayName,
            "facilityLabel": self.facilityLabel,
            "aliases": self.aliases,
            "version": self.version,
            "configVersion": self.configVersion,
            "parameterSpecs": self.parameter_schema(),
            "dataSources": {
                "poiKeywords": self.poi_keywords,
                "osmFallback": self.osm_fallback,
            },
            "source": self.source,
        }


__all__ = [
    "ApplicationConfigError",
    "GenericApplicationStrategy",
    "REQUIRED_CONFIG_KEYS",
    "validate_application_config",
]
