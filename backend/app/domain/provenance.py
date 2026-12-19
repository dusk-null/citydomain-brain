"""数据集来源/获取状态的统一元数据构造（不依赖 FastAPI/Agent/SDK）。"""

from __future__ import annotations

from typing import Any

from app.domain.events import utc_now_iso

OSM_OVERPASS_LIVE = "OSM_OVERPASS_LIVE"
OSM_API_MAP_FALLBACK = "OSM_API_MAP_FALLBACK"
OSM_LIVE_UNAVAILABLE = "OSM_LIVE_UNAVAILABLE"


def build_provenance(
    *,
    data_source: str,
    retrieval_method: str,
    retrieval_status: str = "SUCCESS",
    fetched_at: str | None = None,
    completeness: str = "COMPLETE",
    degradation_reason: str | None = None,
    approximate: bool = False,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """返回可序列化 provenance；unknown/missing 字段只留空，不虚构已验证事实。"""
    out: dict[str, Any] = {
        "dataSource": data_source,
        "retrievalMethod": retrieval_method,
        "retrievalStatus": retrieval_status,
        "fetchedAt": fetched_at or utc_now_iso(),
        "completeness": completeness,
        "degradationReason": degradation_reason,
        "approximate": bool(approximate),
    }
    if extra:
        out.update(extra)
    return out


def provenance_from_meta(meta: Any, *, default_source: str = "UNKNOWN") -> dict[str, Any]:
    """从 UnifiedDataset.meta 读取 provenance；旧数据无 provenance 时按 retrievalMethod 派生，不臆造时间。"""
    meta = meta if isinstance(meta, dict) else {}
    raw = meta.get("provenance")
    if isinstance(raw, dict) and raw:
        out = dict(raw)
        out.setdefault("retrievalMethod", meta.get("retrievalMethod") or "UNKNOWN")
        out.setdefault("dataSource", default_source)
        out.setdefault("retrievalStatus", "UNKNOWN")
        out.setdefault("fetchedAt", None)
        out.setdefault("completeness", "UNKNOWN")
        out.setdefault("degradationReason", None)
        out.setdefault("approximate", bool(meta.get("approximate", False)))
        return out
    method = str(meta.get("retrievalMethod") or "UNKNOWN")
    return {
        "dataSource": default_source,
        "retrievalMethod": method,
        "retrievalStatus": "UNAVAILABLE" if method == OSM_LIVE_UNAVAILABLE else "UNKNOWN",
        "fetchedAt": None,
        "completeness": str(meta.get("completeness") or "UNKNOWN"),
        "degradationReason": meta.get("degradationReason"),
        "approximate": bool(meta.get("approximate", False)),
    }


__all__ = ["OSM_OVERPASS_LIVE", "OSM_API_MAP_FALLBACK", "OSM_LIVE_UNAVAILABLE", "build_provenance", "provenance_from_meta"]
