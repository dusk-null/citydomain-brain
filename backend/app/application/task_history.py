"""Read model for the ephemeral workspace history archive.

Keeps history projection (status/region/parameter/metric summary) out of TaskService,
which owns task lifecycle and execution-facing use cases.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from app.domain.enums import TaskStatus
from app.domain.task import TaskRecord


def _task_param(task: TaskRecord, name: str) -> tuple[Any, str | None]:
    raw = (task.parameters or {}).get(name)
    if isinstance(raw, dict):
        value = raw.get("effectiveValue", raw.get("value"))
        source = raw.get("source")
    elif raw is not None:
        value = getattr(raw, "effectiveValue", getattr(raw, "value", None))
        source = getattr(raw, "source", None)
    else:
        value = None
        source = None
    return value, (getattr(source, "value", source) if source is not None else None)


def _region_default_name(region_type: str) -> str:
    if region_type == "USER_DRAWING":
        return "地图绘制区域"
    return "所选分析区域"


def _error_details(task: TaskRecord) -> tuple[str | None, str | None]:
    if task.error is None:
        return None, None
    if isinstance(task.error, dict):
        return task.error.get("code"), task.error.get("message")
    return getattr(task.error, "code", None), getattr(task.error, "message", None)


def _summary_item(
    task: TaskRecord,
    *,
    region_lookup: Callable[[str], Any],
    result_lookup: Callable[[str], dict[str, Any] | None],
) -> dict[str, Any]:
    region = region_lookup(task.regionId)
    result = result_lookup(task.taskId) if task.status == TaskStatus.COMPLETED else None
    metrics = (result or {}).get("metrics") or {}
    coverage = metrics.get("coverage") or {}
    demand = metrics.get("demandProxy") or {}
    walking = metrics.get("walkingAccessibility") or {}
    region_type_raw = getattr(region, "regionType", "")
    region_type = str(getattr(region_type_raw, "value", region_type_raw) or "")
    region_name = (
        (getattr(region, "name", None) or getattr(region, "formattedAddress", None))
        if region is not None
        else None
    ) or _region_default_name(region_type)
    requested_count, count_source = _task_param(task, "newFacilityCount")
    threshold, _threshold_source = _task_param(task, "serviceThresholdMeters")
    prompt = (task.userPrompt or "").strip()
    internal_region_prompt = "使用当前选中的区域"
    display_prompt = prompt if prompt and prompt != internal_region_prompt else f"分析{region_name}的药店情况"
    error_code, error_message = _error_details(task)
    effective_mode = task.effectiveDataMode.value if task.effectiveDataMode is not None else None
    return {
        "taskId": task.taskId,
        "sessionId": task.sessionId,
        "status": task.status.value,
        "applicationType": task.applicationType,
        "createdAt": task.createdAt,
        "finishedAt": task.finishedAt,
        "requestedDataMode": task.requestedDataMode.value,
        "effectiveDataMode": effective_mode,
        "regionId": task.regionId,
        "regionName": region_name,
        "regionType": region_type,
        "regionGeometryType": getattr(region, "geometryType", None),
        "regionAreaSquareMeters": getattr(region, "areaSquareMeters", None),
        "regionVertexCount": getattr(region, "vertexCount", None),
        "userPrompt": prompt,
        "displayPrompt": display_prompt,
        "requestedNewFacilityCount": requested_count,
        "requestedNewFacilityCountSource": count_source,
        "serviceThresholdMeters": threshold,
        "suggestedFacilityCount": (result or {}).get("suggestedFacilityCount"),
        "suggestedFacilityCountSource": (result or {}).get("suggestedFacilityCountSource"),
        "candidateCount": (result or {}).get("candidateCount"),
        "selectedFacilityCount": (result or {}).get("selectedFacilityCount"),
        "areaCoverageRatio": coverage.get("areaCoverageRatio"),
        "demandBaselineCoverageRatio": demand.get("baselineCoverageRatio"),
        "walkingBaselineCoverageRatio": walking.get("baselineNetworkCoverageRatio"),
        "hasResult": result is not None,
        "errorCode": error_code,
        "errorMessage": error_message,
    }


def build_task_history(
    tasks: Sequence[TaskRecord],
    *,
    region_lookup: Callable[[str], Any],
    result_lookup: Callable[[str], dict[str, Any] | None],
    epoch: str,
    session_id: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> dict[str, Any]:
    """Filter ephemeral tasks and project page items; newest first."""
    eligible = [
        item
        for item in tasks
        if (item.createdAt or "") >= epoch and (not session_id or item.sessionId == session_id)
    ]
    eligible.sort(key=lambda item: item.createdAt or "", reverse=True)
    return {
        "items": [
            _summary_item(task, region_lookup=region_lookup, result_lookup=result_lookup)
            for task in eligible[offset : offset + limit]
        ],
        "total": len(eligible),
        "limit": limit,
        "offset": offset,
    }


__all__ = ["build_task_history"]
