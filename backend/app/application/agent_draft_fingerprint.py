"""Canonical draft fingerprint bound to server-issued confirmation tokens.

Only normalized effective parameter values/sources and the immutable regionId are bound;
display-only fields (timestamps, catalog text) never affect the digest.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any


def _normalize(value: Any) -> Any:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, dict):
        return {str(key): _normalize(item) for key, item in sorted(value.items())}
    if isinstance(value, (list, tuple)):
        return [_normalize(item) for item in value]
    return value


def canonical_parameters(parameters: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for name in sorted((parameters or {}).keys()):
        item = (parameters or {}).get(name)
        if not isinstance(item, dict):
            continue
        source = str(item.get("source") or "LLM_PARSED")
        if source == "APPLICATION_DEFAULT":
            continue
        if "effectiveValue" in item and item.get("validationStatus") == "VALID":
            value = item.get("effectiveValue")
        else:
            value = item.get("value")
        if value is None:
            continue
        result[name] = {"value": _normalize(value), "source": source}
    return result


def draft_fingerprint(parameters: dict[str, Any] | None, region_id: str | None) -> str:
    payload = {"regionId": str(region_id or ""), "parameters": canonical_parameters(parameters)}
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


__all__ = ["canonical_parameters", "draft_fingerprint"]
