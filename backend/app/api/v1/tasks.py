"""任务查询、SSE 事件流、澄清、取消、结果/候选/图层接口。"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator

from fastapi import APIRouter, Query, Request
from fastapi.responses import Response, StreamingResponse

from app.api.deps import container_of
from app.core.exceptions import AppError
from app.core.responses import ok
from app.domain.enums import TERMINAL_STATUSES
from app.domain.events import TERMINAL_EVENTS
from app.schemas.task import ClarificationSubmitRequest

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/tasks", tags=["tasks"])


@router.get("")
def list_task_history(
    request: Request,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    sessionId: str | None = Query(None, max_length=100),
) -> dict:
    """Recent analysis history, newest first; lightweight summaries for reopening old results."""
    return ok(request, container_of(request).task_service.list_task_history(limit=limit, offset=offset, session_id=sessionId))


@router.get("/{task_id}")
def get_task(task_id: str, request: Request) -> dict:
    task = container_of(request).task_service.get_task(task_id)
    return ok(request, task.api_dump())


@router.get("/{task_id}/events")
async def task_events(task_id: str, request: Request) -> StreamingResponse:
    container = container_of(request)
    settings = container.settings
    # 先校验任务存在，再返回 SSE；不存在时返回 JSON 错误而非空流
    container.task_service.require_task(task_id)
    last_event_id = request.headers.get("Last-Event-ID") or request.query_params.get("lastEventId")
    start_index = container.task_service.event_index(task_id, last_event_id)

    async def event_stream() -> AsyncIterator[str]:
        index = start_index
        last_heartbeat = time.monotonic()
        try:
            while True:
                events = container.task_service.get_events(task_id)
                new_events = events[index:]
                terminal = False
                for event in new_events:
                    index += 1
                    data = json.dumps(event.model_dump(mode="json"), ensure_ascii=False)
                    yield f"id: {event.eventId}\nevent: {event.eventType}\ndata: {data}\n\n"
                    last_heartbeat = time.monotonic()
                    # clarification_required 表示本次执行暂停：关闭当前流，提交澄清后任务重新入队并产生新事件
                    if event.eventType in TERMINAL_EVENTS or event.eventType == "clarification_required":
                        terminal = True
                if terminal:
                    break
                task = container.task_service.get_task_if_exists(task_id)
                if task is None:
                    break
                if index >= len(events) and (task.status in TERMINAL_STATUSES or task.status.value == "WAITING_CLARIFICATION"):
                    # 终态且无更多事件（例如 Last-Event-ID 已是终态事件）：结束流
                    break
                if time.monotonic() - last_heartbeat >= settings.sse_heartbeat_seconds:
                    yield ": keepalive\n\n"
                    last_heartbeat = time.monotonic()
                await asyncio.sleep(max(0.02, settings.sse_poll_interval_seconds))
        except asyncio.CancelledError:
            # 客户端断开：仅结束本次推送；后台任务继续执行，不受影响
            logger.info("SSE client disconnected task=%s at index=%s", task_id, index)
            raise

    headers = {
        "Cache-Control": "no-cache, no-transform",
        "Connection": "keep-alive",
        "X-Accel-Buffering": "no",
    }
    return StreamingResponse(event_stream(), media_type="text/event-stream; charset=utf-8", headers=headers)


@router.post("/{task_id}/clarifications")
def submit_clarification(task_id: str, req: ClarificationSubmitRequest, request: Request) -> dict:
    task = container_of(request).task_service.submit_clarification(task_id, req.answers)
    return ok(request, task.api_dump())


@router.post("/{task_id}/cancel")
def cancel_task(task_id: str, request: Request) -> dict:
    result = container_of(request).task_service.cancel_task(task_id)
    return ok(request, result)


@router.post("/{task_id}/retry")
def retry_task(task_id: str, request: Request) -> dict:
    """阶段 24：重试 FAILED/CANCELLED 任务（保留 taskId/配置/审计，重跑任务图）。"""
    task = container_of(request).task_service.retry_task(task_id)
    return ok(request, task.api_dump())


@router.get("/{task_id}/result")
def get_result(task_id: str, request: Request) -> dict:
    return ok(request, container_of(request).task_service.get_result(task_id))


@router.get("/{task_id}/audit")
def get_audit_log(task_id: str, request: Request) -> dict:
    """任务审计日志：LLM 原始输出、模型名/温度/seed/Prompt 版本、token 用量、校验/回退结果（只追加）。"""
    return ok(request, container_of(request).task_service.get_audit_log(task_id))


@router.get("/{task_id}/export")
def export_task_report(task_id: str, request: Request, format: str = Query("md", description="md | docx | pdf | json")) -> Response:
    """下载任务分析报告（Markdown / Word / PDF / JSON）。结果未就绪返回 409 RESULT_NOT_READY。"""
    payload = container_of(request).task_service.export_report(task_id, format)
    filename = str(payload["filename"])
    return Response(
        content=payload["content"],
        media_type=payload["contentType"],
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Content-Length": str(payload["byteLength"]),
            "Cache-Control": "no-store",
        },
    )


@router.get("/{task_id}/candidates")
def get_candidates(task_id: str, request: Request) -> dict:
    return ok(request, container_of(request).task_service.get_candidates(task_id))


@router.get("/{task_id}/layers")
def list_layers(task_id: str, request: Request) -> dict:
    return ok(request, container_of(request).task_service.list_layers(task_id))


@router.get("/{task_id}/layers/{layer_id}")
def get_layer(task_id: str, layer_id: str, request: Request) -> dict:
    return ok(request, container_of(request).task_service.get_layer(task_id, layer_id))


__all__ = ["router", "AppError"]
