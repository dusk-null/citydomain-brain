"""会话历史恢复接口测试：刷新后回填对话记录与最近一回合审计（含 L4 计划）。"""

from __future__ import annotations

from tests.conftest import make_client, make_settings


def _chat(client, session_id: str, message: str, **extra):
    payload = {"sessionId": session_id, "message": message, "dataMode": "MOCK", **extra}
    resp = client.post("/api/v1/agent/chat", json=payload)
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def test_session_history_returns_recent_messages_and_latest_turn_audit(client):
    sid = "history_restore"
    first = _chat(client, sid, "分析深圳市南山区药店覆盖，推荐 2 家，服务半径 800 米")
    second = _chat(client, sid, "分析深圳市南山区药店覆盖，推荐 2 家，服务半径 1000 米")
    resp = client.get(f"/api/v1/agent/sessions/{sid}/history")
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["sessionId"] == sid and data["hasSession"] is True
    assert data["messageCount"] == len(data["messages"]) >= 4
    roles = [item["role"] for item in data["messages"]]
    assert roles[:4] == ["user", "assistant", "user", "assistant"]
    assert data["messages"][0]["content"] == "分析深圳市南山区药店覆盖，推荐 2 家，服务半径 800 米"
    assert data["messages"][2]["content"] == "分析深圳市南山区药店覆盖，推荐 2 家，服务半径 1000 米"
    assert data["messages"][1]["content"] == first["reply"]
    assert data["messages"][3]["content"] == second["reply"]
    assert data["latestTurnAudit"]["turnId"] == second["turnId"]
    assert data["latestTurnAudit"]["parseSource"] == second["parseSource"]
    assert data["turnCount"] == 2 and data["lastTaskId"] is None
    assert data["truncated"] is False


def test_session_history_supports_limit_and_unknown_session(client):
    sid = "history_limit"
    _chat(client, sid, "分析深圳市南山区药店覆盖，推荐 2 家，服务半径 800 米")
    _chat(client, sid, "分析深圳市南山区药店覆盖，推荐 2 家，服务半径 1000 米")
    limited = client.get(f"/api/v1/agent/sessions/{sid}/history?limit=2").json()["data"]
    assert limited["messageCount"] == 2 and limited["totalMessages"] >= 4 and limited["truncated"] is True
    assert limited["messages"][-1]["role"] == "assistant"

    missing = client.get("/api/v1/agent/sessions/no_such_session/history").json()["data"]
    assert missing == {
        "sessionId": "no_such_session",
        "hasSession": False,
        "messages": [],
        "messageCount": 0,
        "totalMessages": 0,
        "truncated": False,
        "latestTurnAudit": None,
        "turnCount": 0,
        "lastTaskId": None,
        "updatedAt": None,
        "chatSummary": None,
    }


def test_saved_turn_audit_merges_agent_loop_plan_for_restore():
    settings = make_settings()
    with make_client(settings) as c:
        container = c.app.state.container
        sessions = container.agent_session
        sid = "history_merge_loop"
        base_turn = {
            "turnId": "turn_loop_1",
            "at": "2026-12-26T00:00:00Z",
            "parseSource": "LLM_AGENT",
            "taskCreated": None,
        }
        sessions.save_session(sid, {}, [], "查看最近任务", turn_audit=base_turn)
        sessions.append_chat_history(sid, "查看最近任务", "当前没有可引用的任务记录。")
        loop_audit = {
            "turnId": "turn_loop_1",
            "agentLoop": {
                "traceVersion": "agent_loop_v3.2.0",
                "plan": {
                    "goal": "查看最近任务",
                    "steps": [{"step": 1, "tool": "list_recent_tasks", "purpose": "列出最近任务", "status": "done"}],
                    "fallbackStrategy": "若失败则说明原因",
                },
                "replans": [{"afterStep": 1, "failedTool": "get_task_status", "toStep": 2, "toTool": "list_recent_tasks"}],
                "replanCount": 1,
            },
        }
        sessions.save_turn_audit(sid, loop_audit)
        history = sessions.get_session_history(sid)
        latest = history["latestTurnAudit"]
        assert latest["turnId"] == "turn_loop_1" and latest["parseSource"] == "LLM_AGENT"
        assert latest["agentLoop"]["plan"]["goal"] == "查看最近任务"
        assert latest["agentLoop"]["replans"][0]["toTool"] == "list_recent_tasks"
        assert len(history["messages"]) == 2
