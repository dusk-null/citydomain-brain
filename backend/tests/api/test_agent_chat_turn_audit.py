"""阶段 7：对话回合审计（响应 turnAudit + 会话内存审计接口）。"""

from __future__ import annotations

from app.agent.llm import EXPLANATION_PROMPT_VERSION, PARSE_PROMPT_VERSION
from app.schemas.agent import AgentChatResponse
from tests.api.test_agent_chat import _fake_district


def _chat(client, **body):
    resp = client.post("/api/v1/agent/chat", json=body)
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    AgentChatResponse.model_validate(data)
    return data


def test_turn_audit_is_returned_and_persisted_in_session_audit(client):
    container = client.app.state.container
    _fake_district(container)
    sid = "turn_audit_rule"
    data = _chat(client, sessionId=sid, message="分析深圳市南山区药店覆盖，推荐 2 家，服务半径 800 米")
    audit = data["turnAudit"]
    assert audit["turnId"] == data["turnId"] and audit["parseSource"] == data["parseSource"] == "RULE"
    assert audit["taskCreated"] is None
    llm = audit["llm"]
    assert llm["source"] == "RULE" and llm["skipped"] is False and llm["attempts"] == 0
    assert llm["promptVersion"] == PARSE_PROMPT_VERSION and llm["model"] is None
    assert llm["validation"]["status"] == "NOT_CALLED"
    assert llm["rawOutput"] is None and llm["tokenUsage"] == {}
    assert audit["budget"] == data["budget"]
    assert audit["needsClarification"] is False and audit["needsRegion"] is False

    resp = client.get(f"/api/v1/agent/sessions/{sid}/audit")
    assert resp.status_code == 200
    session_audit = resp.json()["data"]
    assert session_audit["sessionId"] == sid and session_audit["count"] == 1 and session_audit["turnCount"] == 1
    assert session_audit["turns"] == [audit]
    assert session_audit["turns"][0]["llm"]["promptVersion"] == PARSE_PROMPT_VERSION


def test_turn_audit_records_llm_metadata_tokens_and_validation(client, monkeypatch):
    container = client.app.state.container
    _fake_district(container)
    original = container.parser.parse

    def fake_parse(prompt: str, application_type: str = "PHARMACY"):
        outcome = original(prompt, application_type)
        outcome.source = "LLM"
        outcome.model = "fake-deepseek-chat"
        outcome.temperature = 0.0
        outcome.seed = 11
        outcome.prompt_version = PARSE_PROMPT_VERSION
        outcome.raw_output = '{"newFacilityCount":2,"serviceThresholdMeters":800}'
        outcome.token_usage = {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120}
        outcome.attempts = 1
        return outcome

    monkeypatch.setattr(container.parser, "parse", fake_parse)
    sid = "turn_audit_llm"
    data = _chat(client, sessionId=sid, message="分析深圳市南山区药店覆盖，推荐 2 家，服务半径 800 米")
    llm = data["turnAudit"]["llm"]
    assert data["parseSource"] == "LLM" and data["turnAudit"]["parseSource"] == "LLM"
    assert llm["model"] == "fake-deepseek-chat" and llm["seed"] == 11 and llm["temperature"] == 0.0
    assert llm["promptVersion"] == PARSE_PROMPT_VERSION
    assert llm["rawOutput"] == '{"newFacilityCount":2,"serviceThresholdMeters":800}'
    assert llm["tokenUsage"] == {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120}
    assert llm["attempts"] == 1 and llm["validation"]["status"] == "PASSED"
    assert data["budget"]["tokenUsage"] == llm["tokenUsage"]

    session_audit = client.get(f"/api/v1/agent/sessions/{sid}/audit").json()["data"]
    assert session_audit["count"] == 1 and session_audit["turns"][0]["llm"]["rawOutput"] == llm["rawOutput"]


def test_turn_audit_confirmation_marks_llm_skipped_and_records_task(client):
    container = client.app.state.container
    _fake_district(container)
    sid = "turn_audit_confirm"
    first = _chat(client, sessionId=sid, message="分析深圳市南山区药店覆盖，推荐 2 家，服务半径 800 米")
    assert first["canConfirm"] is True
    confirmed = _chat(client, sessionId=sid, confirm=True, dataMode="MOCK", confirmationToken=first["confirmationToken"])
    task = confirmed["taskCreated"]
    assert task is not None
    audit = confirmed["turnAudit"]
    assert audit["parseSource"] == "CONFIRMATION" and audit["taskCreated"] == task["taskId"]
    assert audit["llm"]["source"] == "CONFIRMATION" and audit["llm"]["skipped"] is True
    assert audit["llm"]["attempts"] == 0 and audit["llm"]["validation"]["status"] == "SKIPPED"
    assert audit["llm"]["model"] is None and audit["llm"]["rawOutput"] is None
    assert audit["budget"]["toolCallsUsed"] == 1

    session_audit = client.get(f"/api/v1/agent/sessions/{sid}/audit").json()["data"]
    assert session_audit["count"] == 2 and session_audit["turnCount"] == 2
    assert [turn["turnId"] for turn in session_audit["turns"]] == [first["turnId"], confirmed["turnId"]]
    assert session_audit["turns"][-1]["taskCreated"] == task["taskId"]
    assert session_audit["lastTaskId"] == task["taskId"]


def test_unknown_session_audit_is_empty_and_explanation_prompt_version_constant_stable(client):
    resp = client.get("/api/v1/agent/sessions/no_such_session/audit")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data == {"sessionId": "no_such_session", "count": 0, "turnCount": 0, "lastTaskId": None, "turns": []}
    assert EXPLANATION_PROMPT_VERSION == "explanation_v1.0.0"
