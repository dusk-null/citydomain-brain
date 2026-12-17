"""对话式 Agent 解析接口：只解析并定位区域/参数草稿，不创建任务。"""

from __future__ import annotations

from fastapi import APIRouter, Request

from app.api.deps import container_of
from app.core.responses import ok
from app.schemas.agent import AgentParseRequest

router = APIRouter(prefix="/agent", tags=["agent"])


@router.post("/parse")
def parse_agent_message(req: AgentParseRequest, request: Request) -> dict:
    container = container_of(request)
    data = container.agent_parse.parse(req)
    return ok(request, data)
