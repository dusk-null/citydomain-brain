"""Agent 对话接口。

- POST /agent/parse：既有兼容入口（独立解析服务；前端当前使用）。
- POST /agent/chat：新 LangGraph 对话编排最小图（阶段 1：解析/区域 Skill/参数治理/澄清提示，不创建任务）。
"""

from __future__ import annotations

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse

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


@router.get("/skills")
def list_agent_skills(request: Request) -> dict:
    """阶段 8：白名单 SkillRegistry 自描述（名称/版本/输入输出 schema/前置条件/权限/超时；只读，不执行工具）。"""
    return ok(request, container_of(request).skills.describe_all())


@router.get("/sessions/{session_id}/audit")
def get_session_audit(session_id: str, request: Request) -> dict:
    """阶段 7：会话回合审计（内存 MVP）：最近 50 轮的 parseSource/LLM 元数据/预算/任务结果；不是任务审计日志。"""
    return ok(request, container_of(request).agent_chat.get_session_audit(session_id))


@router.get("/sessions/{session_id}/history")
def get_session_history(session_id: str, request: Request, limit: int = Query(20, ge=1, le=50)) -> dict:
    """工作台刷新恢复：最近对话消息 + 最近一回合审计（含 L4 plan/replans）；无会话返回空消息列表。"""
    return ok(request, container_of(request).agent_chat.get_session_history(session_id, limit=limit))


@router.post("/chat/stream")
def chat_with_agent_stream(req: AgentChatRequest, request: Request) -> StreamingResponse:
    """同一 Agent 对话的 SSE 流式版本。

    事件（本接口自有协议，**不是**任务事件注册表的一部分）：
    - `agent_progress`：每完成一个 LangGraph 节点/开始，data 为 AgentChatProgressEvent（轻量，不含 GeoJSON）
    - `agent_result`：流结束前的最终完整 AgentChatResponse（与同步 /agent/chat 的 data 相同）
    - `agent_error`：执行异常时替代 agent_result，data 为 AgentChatStreamError；不伪装成功
    身份/参数校验仍由 FastAPI 在建立流之前以普通 JSON envelope 返回。流结束即关闭，不重放、不落库。
    """
    container = container_of(request)
    headers = {"Cache-Control": "no-cache, no-transform", "Connection": "keep-alive", "X-Accel-Buffering": "no"}
    return StreamingResponse(
        container.agent_chat.chat_stream(req),
        media_type="text/event-stream; charset=utf-8",
        headers=headers,
    )
