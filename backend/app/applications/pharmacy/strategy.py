"""药店行业策略。药店专属规则只存在于本模块与 config.json，不写入通用 spatial/。"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.domain.parameter import (
    ParameterSpec,
    ResolutionResult,
    resolve_parameters,
    validate_explicit_config,
)

CONFIG_PATH = Path(__file__).resolve().parent / "config.json"


class PharmacyStrategy:
    applicationType = "PHARMACY"

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        self._config = config if config is not None else json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        self.displayName: str = self._config["displayName"]
        self.facilityLabel: str = self._config["facilityLabel"]
        self.version: str = self._config["version"]
        self.configVersion: str = self._config["configVersion"]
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


@lru_cache
def get_pharmacy_strategy() -> PharmacyStrategy:
    return PharmacyStrategy()
