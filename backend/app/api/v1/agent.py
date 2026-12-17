"""Agent 对话接口。

- POST /agent/parse：既有兼容入口（独立解析服务；前端当前使用）。
- POST /agent/chat：新 LangGraph 对话编排最小图（阶段 1：解析/区域 Skill/参数治理/澄清提示，不创建任务）。
"""

from __future__ import annotations

from fastapi import APIRouter, Request

from app.api.deps import container_of
from app.core.responses import ok
from app.schemas.agent import AgentChatRequest, AgentParseRequest

router = APIRouter(prefix="/agent", tags=["agent"])


@router.post("/parse")
def parse_agent_message(req: AgentParseRequest, request: Request) -> dict:
    container = container_of(request)
    data = container.agent_parse.parse(req)
    return ok(request, data)


@router.post("/chat")
def chat_with_agent(req: AgentChatRequest, request: Request) -> dict:
    """返回 data 为 AgentChatResponse（见 app/schemas/agent.py 与 docs/agent-chat-phase1.md）。"""
    container = container_of(request)
    data = container.agent_chat.chat(req)
    return ok(request, data)
