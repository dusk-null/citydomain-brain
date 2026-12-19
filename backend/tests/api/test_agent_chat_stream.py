"""/agent/chat/stream 阶段 5：逐节点 SSE 进度 + 最终完整响应 + 与前端事件名契约。"""

from __future__ import annotations

import json
import re
from pathlib import Path

from app.application.agent_chat_service import AGENT_CHAT_STREAM_EVENTS
from app.schemas.agent import AgentChatProgressEvent, AgentChatResponse, AgentChatStreamError
from tests.api.test_agent_chat import _fake_district
from tests.conftest import wait_task


def _read_stream(client, body: dict) -> list[tuple[str, dict]]:
    with client.stream("POST", "/api/v1/agent/chat/stream", json=body) as response:
        assert response.status_code == 200, response.read()
        assert response.headers["content-type"].startswith("text/event-stream")
        raw = b"".join(response.iter_bytes()).decode("utf-8")
    events: list[tuple[str, dict]] = []
    for block in raw.split("\n\n"):
        if not block.strip():
            continue
        event_name: str | None = None
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("event:"):
                event_name = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].lstrip(" "))
        assert event_name is not None and data_lines, block
        events.append((event_name, json.loads("\n".join(data_lines))))
    return events


def test_chat_stream_normal_message_emits_light_progress_and_full_result(client):
    container = client.app.state.container
    _fake_district(container)
    events = _read_stream(
        client,
        {"sessionId": "stream_admin", "message": "分析深圳市南山区药店覆盖，推荐 2 家，服务半径 800 米"},
    )
    names = [name for name, _ in events]
    assert names[0] == "agent_progress" and names[-1] == "agent_result"
    assert "agent_error" not in names
    assert set(names) <= set(AGENT_CHAT_STREAM_EVENTS)

    progress = [data for name, data in events if name == "agent_progress"]
    AgentChatProgressEvent.model_validate(progress[0])
    assert progress[0]["node"] == "start" and progress[0]["status"] == "started"
    completed = progress[1:]
    nodes = [item["node"] for item in completed]
    assert nodes[:6] == [
        "parse_intent",
        "extract_parameters",
        "resolve_region_intent",
        "resolve_parameters",
        "validate_parameters",
        "check_clarification",
    ]
    assert "plan_capabilities" not in nodes and "execute_tools" not in nodes
    for item in progress:
        AgentChatProgressEvent.model_validate(item)
        # 进度事件必须轻量，不携带区域 GeoJSON/证据；不产生伪造的 task_created
        assert "geometry" not in json.dumps(item, ensure_ascii=False)

    final = events[-1][1]
    AgentChatResponse.model_validate(final)
    assert final["sessionId"] == "stream_admin" and final["turnId"].startswith("turn_")
    assert final["canConfirm"] is True and final["taskCreated"] is None
    assert final["parseSource"] in ("LLM", "RULE")
    assert final["regionResolved"]["regionId"]
    assert any(event["type"] == "confirmation_required" for event in final["uiEvents"])


def test_chat_stream_confirm_reuses_session_draft_and_emits_task_result(client):
    container = client.app.state.container
    _fake_district(container)
    first = _read_stream(
        client,
        {"sessionId": "stream_confirm", "message": "分析深圳市南山区药店覆盖，推荐 2 家，服务半径 800 米"},
    )
    assert first[-1][1]["canConfirm"] is True

    events = _read_stream(
        client,
        {
            "sessionId": "stream_confirm",
            "confirm": True,
            "dataMode": "MOCK",
            "confirmationToken": first[-1][1]["confirmationToken"],
        },
    )
    names = [name for name, _ in events]
    assert names[-1] == "agent_result" and "agent_error" not in names
    nodes = [data["node"] for name, data in events if name == "agent_progress"]
    assert "start" in nodes
    assert nodes.index("check_clarification") < nodes.index("plan_capabilities") < nodes.index("execute_tools")

    final = events[-1][1]
    AgentChatResponse.model_validate(final)
    task = final["taskCreated"]
    assert task and task["taskId"].startswith("task_")
    assert final["parseSource"] == "CONFIRMATION"
    assert final["plannedSkills"] == ["task.create_analysis"]
    assert any(event["type"] == "task_created" for event in final["uiEvents"])
    finished = wait_task(client, task["taskId"])
    assert finished["status"] == "COMPLETED", finished.get("error")


def test_agent_chat_stream_event_names_match_frontend_contract():
    root = Path(__file__).resolve().parents[3]
    source = (root / "frontend" / "src" / "api" / "agent.ts").read_text(encoding="utf-8")
    match = re.search(r"AGENT_CHAT_STREAM_EVENTS\s*=\s*\[([^\]]+)\]", source)
    assert match, "frontend AGENT_CHAT_STREAM_EVENTS not found"
    frontend_names = tuple(re.findall(r"['\"]([^'\"]+)['\"]", match.group(1)))
    assert frontend_names == AGENT_CHAT_STREAM_EVENTS == ("agent_progress", "agent_result", "agent_error")
    # 错误事件 data schema 也保持稳定
    assert AgentChatStreamError.model_validate({"code": "AGENT_EXECUTION_FAILED", "message": "x"}).code == "AGENT_EXECUTION_FAILED"
