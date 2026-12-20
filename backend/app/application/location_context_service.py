"""Selected Location Context validation and real-GPS intent detection.

The LLM never supplies coordinates; coordinates only arrive from the browser GPS
(userLocation) or a validated selected location context produced by map location events.
"""

from __future__ import annotations

import math
import re
import time
from typing import Any

MAX_LOCATION_CONTEXT_AGE_MS = 24 * 60 * 60 * 1000
MAX_FUTURE_CLOCK_SKEW_MS = 5 * 60 * 1000
MAX_BROWSER_GPS_ACCURACY_METERS = 5_000.0
_VALID_SOURCES = ("BROWSER_GPS", "MAP_POI", "ADDRESS")
_REAL_GPS_PATTERN = re.compile(
    r"(?:真实(?:的)?(?:当前位置|位置|定位)|重新定位|重新获取(?:当前)?(?:位置|定位)"
    r"|我现在所在的位置|我现在所在位置|我所在的位置|我所在位置|我的真实位置|我真实的位置)"
)


def requires_real_browser_gps(prompt: str) -> bool:
    return bool(_REAL_GPS_PATTERN.search(prompt or ""))


def _failure(code: str, message: str) -> tuple[None, dict[str, str]]:
    return None, {"code": code, "message": message}


def validate_location_context(
    raw: Any, *, now_ms: int | None = None
) -> tuple[dict[str, Any] | None, dict[str, str] | None]:
    """Validate source/coords/timestamp; return normalized snake_case dict or explicit error."""
    if raw is None:
        return None, None
    if hasattr(raw, "model_dump"):
        raw = raw.model_dump()
    if not isinstance(raw, dict):
        return _failure("LOCATION_CONTEXT_INVALID", "位置上下文格式无效")
    source = str(raw.get("source") or "")
    if source not in _VALID_SOURCES:
        return _failure("LOCATION_CONTEXT_INVALID", "未知的位置来源，已拒绝使用该位置。")
    if str(raw.get("coordinateSystem") or raw.get("coordinate_system") or "") != "WGS84":
        return _failure("LOCATION_CONTEXT_INVALID", "位置上下文坐标系无效，必须是 WGS84。")
    coords = raw.get("coordinates")
    if not isinstance(coords, dict):
        return _failure("LOCATION_CONTEXT_INVALID", "位置上下文缺少有效坐标。")
    try:
        longitude = float(coords.get("longitude"))
        latitude = float(coords.get("latitude"))
    except (TypeError, ValueError):
        return _failure("LOCATION_CONTEXT_INVALID", "位置上下文经纬度无效。")
    if not (math.isfinite(longitude) and math.isfinite(latitude)):
        return _failure("LOCATION_CONTEXT_INVALID", "位置上下文经纬度无效。")
    if not (-180.0 <= longitude <= 180.0 and -90.0 <= latitude <= 90.0):
        return _failure("LOCATION_CONTEXT_INVALID", "位置上下文经纬度超出范围。")
    name = str(raw.get("name") or "").strip()
    if not name or len(name) > 200:
        return _failure("LOCATION_CONTEXT_INVALID", "位置上下文缺少有效地点名称。")
    try:
        timestamp = int(float(raw.get("timestamp")))
    except (TypeError, ValueError):
        return _failure("LOCATION_CONTEXT_INVALID", "位置上下文缺少有效时间戳。")
    now = int(time.time() * 1000) if now_ms is None else int(now_ms)
    if timestamp <= 0 or timestamp > now + MAX_FUTURE_CLOCK_SKEW_MS:
        return _failure("LOCATION_CONTEXT_INVALID", "位置上下文时间戳无效，已拒绝使用。")
    if now - timestamp > MAX_LOCATION_CONTEXT_AGE_MS:
        return _failure("LOCATION_CONTEXT_EXPIRED", "当前选定位置已过期，请重新定位地点或重新获取真实当前位置。")
    accuracy_raw = raw.get("accuracy")
    accuracy: float | None = None
    if accuracy_raw is not None and accuracy_raw != "":
        try:
            accuracy = float(accuracy_raw)
        except (TypeError, ValueError):
            return _failure("LOCATION_CONTEXT_INVALID", "位置精度格式无效。")
        if not math.isfinite(accuracy) or accuracy < 0:
            return _failure("LOCATION_CONTEXT_INVALID", "位置精度格式无效。")
    if source != "BROWSER_GPS":
        if accuracy is not None and accuracy > 0:
            return _failure("LOCATION_CONTEXT_INVALID", "非浏览器定位来源不应携带 GPS 精度。")
        accuracy = None
    elif accuracy is not None and accuracy > MAX_BROWSER_GPS_ACCURACY_METERS:
        return _failure(
            "LOCATION_ACCURACY_INSUFFICIENT",
            "浏览器定位精度不足，无法可靠确认当前位置；请开启设备定位后重试，或直接输入地点。",
        )
    return {
        "coordinates": {"longitude": round(longitude, 8), "latitude": round(latitude, 8)},
        "coordinate_system": "WGS84",
        "source": source,
        "name": name,
        "timestamp": timestamp,
        "accuracy": accuracy,
        "place_id": raw.get("placeId") or raw.get("place_id"),
        "request_id": raw.get("requestId") if raw.get("requestId") is not None else raw.get("request_id"),
    }, None


def browser_gps_from_state(state: dict[str, Any]) -> dict[str, Any] | None:
    """Legacy userLocation and BROWSER_GPS locationContext both represent browser GPS only."""
    raw = state.get("user_location")
    if isinstance(raw, dict) and raw.get("longitude") is not None and raw.get("latitude") is not None:
        return {
            "longitude": float(raw.get("longitude")),
            "latitude": float(raw.get("latitude")),
            "accuracy": float(raw.get("accuracy") or 0.0),
        }
    context = state.get("location_context")
    if isinstance(context, dict) and context.get("source") == "BROWSER_GPS":
        valid, error = validate_location_context(context)
        if valid is not None and error is None:
            return {
                "longitude": valid["coordinates"]["longitude"],
                "latitude": valid["coordinates"]["latitude"],
                "accuracy": valid.get("accuracy") or 0.0,
            }
    return None


__all__ = [
    "MAX_LOCATION_CONTEXT_AGE_MS",
    "MAX_BROWSER_GPS_ACCURACY_METERS",
    "browser_gps_from_state",
    "requires_real_browser_gps",
    "validate_location_context",
]
