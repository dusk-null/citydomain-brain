"""通用待处理地点交互的纯规则/序列化辅助。

会话持久化仍由现有 AgentSessionStore / AgentSessionService 负责；本模块不保存第二套
状态，不访问 Provider，也不生成坐标。所有坐标候选只来自真实 PlaceSearchProvider。
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any

PENDING_MAP_LOCATION = "MAP_LOCATION_DISAMBIGUATION"
PENDING = "PENDING"
RESOLVED = "RESOLVED"
CANCELLED = "CANCELLED"
EXPIRED = "EXPIRED"

_ADMIN_SUFFIXES = ("特别行政区", "自治区", "自治州", "自治县", "自治旗", "省", "市", "县", "区", "旗")
_PUNCT_RE = re.compile(r"[\s\u3000,，。.!！?？;；:：、]+")


def compact_place(value: str | None) -> str:
    return _PUNCT_RE.sub("", str(value or "").strip()).lower()


def clean_fragment(value: str | None) -> str:
    text = (value or "").strip().strip("“”\"'‘’")
    text = re.sub(r"(?:吧|啊|呀|呢|了|哈)[。.!！?？\s]*$", "", text).strip()
    return text.strip(" ,，。.!！?？;；:：、")


def admin_variants(value: str | None) -> list[str]:
    raw = compact_place(value)
    if not raw:
        return []
    variants = [raw]
    for suffix in _ADMIN_SUFFIXES:
        if raw.endswith(suffix) and len(raw) > len(suffix) + 1:
            variants.append(raw[: -len(suffix)])
            break
    return sorted(set(variants), key=len, reverse=True)


def candidate_record(candidate: Any) -> dict[str, Any]:
    """Provider 返回的候选，转为待处理状态里的可信服务器快照；不是用户确认结果。"""
    if isinstance(candidate, dict):
        data = dict(candidate)
    else:
        dump = getattr(candidate, "ui_dump", None)
        data = dict(dump()) if callable(dump) else {}
    return {
        "locationName": data.get("locationName") or data.get("name") or "",
        "formattedAddress": data.get("formattedAddress") or "",
        "province": data.get("province"),
        "city": data.get("city"),
        "district": data.get("district"),
        "longitude": data.get("longitude"),
        "latitude": data.get("latitude"),
        "zoom": data.get("zoom", 16.0),
        "provider": data.get("provider", "AMAP"),
        "dataSource": data.get("dataSource", "AMAP_POI_TEXT"),
        "coordinateSystem": data.get("coordinateSystem", "WGS84"),
        "placeId": data.get("placeId"),
        "accuracy": data.get("accuracy"),
    }


def derive_parent_location(
    candidates: list[dict[str, Any]] | list[Any],
    previous: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """从服务器保存的真实候选里提取一致的行政区上下文；有冲突时不猜测。"""
    records = [candidate_record(c) for c in candidates]
    old = dict(previous or {})
    parent: dict[str, Any] = {}
    for level in ("province", "city", "district"):
        values = {
            str(rec.get(level)).strip()
            for rec in records
            if str(rec.get(level) or "").strip()
        }
        if len(values) == 1:
            parent[level] = next(iter(values))
        elif old.get(level):
            parent[level] = old.get(level)
    # 去重展示名：只由已确认的行政区字段组合。
    parent["displayName"] = "".join(str(parent.get(level) or "") for level in ("province", "city", "district"))
    return parent


def _normalized_admin_set(parent: dict[str, Any]) -> set[str]:
    result: set[str] = set()
    for level in ("province", "city", "district"):
        result.update(admin_variants(str(parent.get(level) or "")))
    return result


def normalize_local_parts(parts: list[str] | None, parent: dict[str, Any]) -> list[str]:
    """去掉仅等于行政区本身的片段；复合地点名（如“某县某镇”）保留原话。"""
    admin = _normalized_admin_set(parent)
    full_admin = sorted(
        {
            compact_place(str(parent.get(level) or ""))
            for level in ("province", "city", "district")
            if str(parent.get(level) or "").strip()
        },
        key=len,
        reverse=True,
    )
    out: list[str] = []
    for raw in parts or []:
        part = clean_fragment(raw)
        if not part:
            continue
        if compact_place(part) in admin:
            continue
        # 去掉完整官方行政区前缀（保留其后的原话），例如“某县某镇”→“某镇”；
        # 不以无后缀简称切割复合地名（“某州东站”仍保留原话连续性）。
        stripped_norm = compact_place(part)
        # “某县的某镇”只剔除行政区简称+所有格“的”，保留后面的原话地点。
        for token in sorted(admin, key=len, reverse=True):
            if stripped_norm.startswith(token + "的"):
                stripped_norm = stripped_norm[len(token) + 1 :]
                break
        for token in full_admin:
            if token and stripped_norm.startswith(token) and len(stripped_norm) > len(token):
                stripped_norm = stripped_norm[len(token):]
                if stripped_norm.startswith("的"):
                    stripped_norm = stripped_norm[1:]
                break
        stripped = clean_fragment(stripped_norm)
        if stripped and compact_place(stripped) not in admin:
            out.append(stripped)
    return out


def build_target_location(parent: dict[str, Any], local_parts: list[str]) -> str:
    """只用用户原话片段 + Provider 候选一致的行政区构造搜索词，不添加模型地点。"""
    local_text = "".join(local_parts)
    local_norm = compact_place(local_text)
    prefix: list[str] = []
    for level in ("province", "city", "district"):
        value = str(parent.get(level) or "").strip()
        if not value:
            continue
        variants = admin_variants(value)
        # 用户补充本身已经以该级行政区开头时，保留原话连续性，并不再重复更低的行政区。
        if any(local_norm.startswith(variant) for variant in variants):
            break
        if compact_place(value) in local_norm:
            continue
        prefix.append(value)
    return "".join(prefix) + local_text


def merge_local_parts(
    pending: dict[str, Any],
    fragment: str,
    *,
    correction: bool,
    correction_message: str | None = None,
) -> tuple[list[str], dict[str, Any]]:
    parent = dict(pending.get("parentLocation") or {})
    frag = clean_fragment(fragment)
    if not frag:
        return list(pending.get("localParts") or []), parent
    frag_norm = compact_place(frag)
    existing = list(pending.get("localParts") or [])
    if correction:
        # 用户只否定某个候选/片段时，保留上一级行政区/地名上下文；
        # 只有被否定的旧局部片段确实出现在修正原话且不在新片段里时才移除。
        message_norm = compact_place(correction_message or "")
        existing = [
            part for part in existing
            if not (compact_place(part) and compact_place(part) in message_norm and compact_place(part) not in frag_norm)
        ]
    if not existing:
        merged = [frag]
    elif any(compact_place(part) and compact_place(part) in frag_norm for part in existing):
        # 新输入包含已有局部上下文（例如已有“某镇”，新说“某镇某村”）：替换为更具体的原话。
        merged = [frag]
    elif any(frag_norm and frag_norm in compact_place(part) for part in existing):
        # 已包含该片段，不重复追加。
        merged = existing
    else:
        merged = [*existing, frag]
    return normalize_local_parts(merged, parent), parent


def make_pending_map_interaction(
    *,
    interaction_id: str,
    session_id: str,
    original_query: str,
    command_query: str,
    candidates: list[Any],
    now: datetime,
    ttl_seconds: float,
) -> dict[str, Any]:
    records = [candidate_record(c) for c in candidates]
    parent = derive_parent_location(records)
    local_parts = normalize_local_parts([command_query], parent)
    target = build_target_location(parent, local_parts) or command_query
    expires = now + timedelta(seconds=max(1.0, float(ttl_seconds)))
    return {
        "interactionId": interaction_id,
        "interactionType": PENDING_MAP_LOCATION,
        "sessionId": session_id,
        "originalQuery": original_query,
        "normalizedQuery": compact_place(original_query),
        "parentLocation": parent,
        "targetLocation": target,
        "localParts": local_parts,
        "supplements": [],
        "candidateResults": records,
        "status": PENDING,
        "createdAt": now.isoformat().replace("+00:00", "Z"),
        "createdAtEpoch": now.timestamp(),
        "updatedAt": now.isoformat().replace("+00:00", "Z"),
        "expiresAt": expires.isoformat().replace("+00:00", "Z"),
        "expiresAtEpoch": expires.timestamp(),
        "claimId": None,
        "claimExpiresAtEpoch": None,
        "attempts": 1,
        "version": 1,
        "lastError": None,
        "resolvedCandidate": None,
        "resolvedAt": None,
        "cancelledReason": None,
        "cancelledAt": None,
        "expiredAt": None,
    }


def update_pending_map_with_results(
    pending: dict[str, Any],
    *,
    fragment: str,
    candidates: list[Any],
    correction: bool,
    command_query: str,
    now: datetime,
    ttl_seconds: float,
    relation: str,
    correction_message: str | None = None,
) -> dict[str, Any]:
    updated = dict(pending)
    records = [candidate_record(c) for c in candidates]
    new_parent = derive_parent_location(records, pending.get("parentLocation") or {})
    merged_parts, _ = merge_local_parts(pending, fragment, correction=correction, correction_message=correction_message)
    local_parts = normalize_local_parts(merged_parts, new_parent)
    target = build_target_location(new_parent, local_parts) or command_query
    supplements = list(pending.get("supplements") or [])
    if clean_fragment(fragment):
        supplements.append(clean_fragment(fragment))
    expires = now + timedelta(seconds=max(1.0, float(ttl_seconds)))
    updated.update(
        {
            "parentLocation": new_parent,
            "targetLocation": target,
            "localParts": local_parts,
            "supplements": supplements[-20:],
            "candidateResults": records,
            "status": PENDING,
            "updatedAt": now.isoformat().replace("+00:00", "Z"),
            "expiresAt": expires.isoformat().replace("+00:00", "Z"),
            "expiresAtEpoch": expires.timestamp(),
            "claimId": None,
            "claimExpiresAtEpoch": None,
            "attempts": int(pending.get("attempts", 1)) + 1,
            "version": int(pending.get("version", 1)) + 1,
            "lastError": None,
            "lastRelation": relation,
            "resolvedCandidate": None,
        }
    )
    return updated


def pending_summary(pending: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(pending, dict):
        return None
    keys = (
        "interactionId", "interactionType", "sessionId", "originalQuery", "normalizedQuery",
        "parentLocation", "targetLocation", "status", "createdAt", "updatedAt", "expiresAt",
        "expiresAtEpoch", "attempts", "version", "lastError", "resolvedCandidate", "cancelledReason",
    )
    return {key: pending.get(key) for key in keys if key in pending}


__all__ = [
    "CANCELLED", "EXPIRED", "PENDING", "PENDING_MAP_LOCATION", "RESOLVED",
    "admin_variants", "build_target_location", "candidate_record", "clean_fragment",
    "compact_place", "derive_parent_location", "make_pending_map_interaction",
    "merge_local_parts", "normalize_local_parts", "pending_summary",
    "update_pending_map_with_results",
]
