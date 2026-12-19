"""阶段 18：LLM 对话入口——闲聊/身份问题自然回答；分析类仍走确定性工作流，不把“你是谁”当区域解析。"""

from __future__ import annotations

from app.agent.conversational_llm import ChatGateDecision
from tests.api.test_agent_chat import _fake_district, _fake_geocode
from tests.api.test_agent_chat_stream import _read_stream


def _chat(client, **body):
    resp = client.post("/api/v1/agent/chat", json=body)
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def _gate_reply(text: str) -> tuple[ChatGateDecision, dict]:
    return ChatGateDecision(kind="CHIT_CHAT", reply=text), {
        "source": "LLM_CHAT",
        "skipped": False,
        "model": "deepseek-chat",
        "temperature": 0.2,
        "seed": None,
        "promptVersion": "agent_chat_gate_v1.0.0",
        "rawOutput": "{}",
        "tokenUsage": {"input_tokens": 10, "output_tokens": 8, "total_tokens": 18},
        "attempts": 1,
        "fallbackReason": None,
        "validation": {"status": "PASSED", "errors": []},
    }


def test_identity_question_without_llm_falls_back_to_friendly_capability_reply(client):
    # 测试 settings 默认 agent_llm_enabled=False；不能把“你是谁”当成区域解析失败
    data = _chat(client, sessionId="meta_no_llm", message="你是谁？")
    assert data["supported"] is True and data["parseSource"] == "SMALL_TALK"
    assert "城域智脑" in data["reply"] and "药店" in data["reply"]
    assert data["regionIntent"] == {} and data["regionResolved"] is None
    assert data["regionError"] is None and data["needsRegion"] is False and data["needsClarification"] is False
    assert data["clarifications"] == [] and data["taskCreated"] is None and data["draft"] is None
    assert data["skillCalls"] == [] and data["plannedSkills"] == []
    assert [event["type"] for event in data["uiEvents"]] == ["agent_text"]
    assert data["turnAudit"]["llm"]["skipped"] is True


def test_llm_gate_answers_identity_and_keeps_conversation_history(client, monkeypatch):
    container = client.app.state.container
    calls: list[tuple[str, list[dict]]] = []

    def fake_decide(message, history=None):
        calls.append((message, list(history or [])))
        return _gate_reply(f"我是城域智脑，一个药店选址分析助手。你刚才说的是：{message}")

    monkeypatch.setattr(container.agent_chat.chat_gate, "llm_available", True)
    monkeypatch.setattr(container.agent_chat.chat_gate, "decide", fake_decide)

    first = _chat(client, sessionId="meta_llm", message="你是谁？")
    assert first["supported"] is True and first["parseSource"] == "LLM_CHAT"
    assert first["reply"].startswith("我是城域智脑") and "你是谁" in first["reply"]
    assert first["regionResolved"] is None and first["regionError"] is None
    assert first["needsRegion"] is False and first["needsClarification"] is False
    assert first["taskCreated"] is None and first["draft"] is None
    assert [event["type"] for event in first["uiEvents"]] == ["agent_text"]
    audit = first["turnAudit"]["llm"]
    assert audit["source"] == "LLM_CHAT" and audit["skipped"] is False and audit["attempts"] == 1
    assert first["budget"]["tokenUsage"]["total_tokens"] == 18
    assert calls[0][0] == "你是谁？" and calls[0][1] == []

    # 第二轮普通闲聊：带上一轮历史；不是区域解析、不改草稿、不创建任务
    second = _chat(client, sessionId="meta_llm", message="今天心情不错，随便聊聊")
    assert second["parseSource"] == "LLM_CHAT"
    assert calls[1][0] == "今天心情不错，随便聊聊"
    assert calls[1][1][0]["role"] == "user" and calls[1][1][0]["content"] == "你是谁？"
    assert calls[1][1][1]["role"] == "assistant" and "城域智脑" in calls[1][1][1]["content"]
    assert second["taskCreated"] is None and second["regionError"] is None

    # 之后的分析请求仍进入原分析流程（有 fake geocode），且不会被闲聊历史污染
    _fake_district(container)
    _fake_geocode(container)
    analysis = _chat(client, sessionId="meta_llm", message="分析深圳市南山区药店覆盖，推荐 2 家，服务半径 800 米", dataMode="MOCK")
    assert analysis["parseSource"] != "LLM_CHAT" and analysis["regionResolved"] is not None
    assert analysis["parameters"]["newFacilityCount"]["effectiveValue"] == 2 and analysis["canConfirm"] is True


def test_llm_identity_reply_preserves_existing_draft_and_can_still_confirm(client, monkeypatch):
    container = client.app.state.container
    _fake_district(container)
    monkeypatch.setattr(container.agent_chat.chat_gate, "llm_available", True)
    monkeypatch.setattr(container.agent_chat.chat_gate, "decide", lambda message, history=None: _gate_reply("我是城域智脑。"))
    sid = "meta_keep_draft"
    first = _chat(client, sessionId=sid, message="分析深圳市南山区药店覆盖，推荐 2 家，服务半径 800 米", dataMode="MOCK")
    assert first["canConfirm"] is True and first["draft"]["regionId"]
    meta = _chat(client, sessionId=sid, message="你是谁")
    assert meta["parseSource"] == "LLM_CHAT" and meta["draft"] is None and meta["taskCreated"] is None
    # 闲聊没有覆盖草稿：仍可确认创建任务
    confirmed = _chat(client, sessionId=sid, confirm=True, dataMode="MOCK", confirmationToken=first["confirmationToken"])
    assert confirmed["taskCreated"] is not None and confirmed["taskCreated"]["taskId"].startswith("task_")


def test_llm_gate_returns_analysis_classification_to_deterministic_workflow(client, monkeypatch):
    container = client.app.state.container
    calls: list[str] = []

    def fake_decide(message, history=None):
        calls.append(message)
        return ChatGateDecision(kind="ANALYSIS", reply=""), _gate_reply("")[1]

    monkeypatch.setattr(container.agent_chat.chat_gate, "llm_available", True)
    monkeypatch.setattr(container.agent_chat.chat_gate, "decide", fake_decide)
    data = _chat(client, sessionId="gate_analysis", message="帮我看看")
    assert calls == ["帮我看看"]
    # 分类 ANALYSIS → 继续走原工作流（这里没有提供区域，应显示区域缺失，而不是闲聊）
    assert data["parseSource"] != "LLM_CHAT"
    assert data["taskCreated"] is None


def test_llm_gate_uncertain_classification_with_reply_returns_chat(client, monkeypatch):
    container = client.app.state.container
    monkeypatch.setattr(container.agent_chat.chat_gate, "llm_available", True)
    monkeypatch.setattr(
        container.agent_chat.chat_gate,
        "decide",
        lambda message, history=None: (ChatGateDecision(kind="UNCLEAR", reply="我想先确认一下：你是想聊聊天，还是想做区域分析？"), _gate_reply("")[1]),
    )
    data = _chat(client, sessionId="gate_unclear", message="随便看看")
    assert data["parseSource"] == "LLM_CHAT" and "先确认" in data["reply"]
    assert data["regionResolved"] is None and data["taskCreated"] is None
    assert data["needsClarification"] is False and data["regionError"] is None


def test_llm_gate_failed_classification_for_identity_uses_builtin_reply(client, monkeypatch):
    container = client.app.state.container
    monkeypatch.setattr(container.agent_chat.chat_gate, "llm_available", True)
    monkeypatch.setattr(
        container.agent_chat.chat_gate,
        "decide",
        lambda message, history=None: (
            ChatGateDecision(kind="UNCLEAR", reply=""),
            {"source": "LLM_CHAT", "skipped": False, "tokenUsage": {}, "attempts": 1, "validation": {"status": "FALLBACK_TO_DETERMINISTIC", "errors": []}},
        ),
    )
    data = _chat(client, sessionId="gate_failed_identity", message="你是谁")
    assert data["parseSource"] == "SMALL_TALK" and "城域智脑" in data["reply"]
    assert data["regionError"] is None and data["taskCreated"] is None


def test_llm_gate_stream_emits_progress_and_result_without_error(client, monkeypatch):
    container = client.app.state.container
    monkeypatch.setattr(container.agent_chat.chat_gate, "llm_available", True)
    monkeypatch.setattr(container.agent_chat.chat_gate, "decide", lambda message, history=None: _gate_reply("我是城域智脑，很高兴和你聊天。"))
    events = _read_stream(client, {"sessionId": "gate_stream", "message": "你是谁"})
    names = [name for name, _ in events]
    assert names[0] == "agent_progress" and names[-1] == "agent_result" and "agent_error" not in names
    final = events[-1][1]
    assert final["parseSource"] == "LLM_CHAT" and final["supported"] is True
    assert "城域智脑" in final["reply"] and final["taskCreated"] is None and final["regionError"] is None
    assert [event["type"] for event in final["uiEvents"]] == ["agent_text"]


def test_non_analysis_smalltalk_without_llm_is_not_turned_into_region_error(client):
    data = _chat(client, sessionId="smalltalk_no_llm", message="今天天气不错，随便聊聊")
    assert data["parseSource"] == "SMALL_TALK" and data["supported"] is True
    assert "没能连接到对话模型" in data["reply"]
    assert data["regionResolved"] is None and data["regionError"] is None
    assert data["needsRegion"] is False and data["needsClarification"] is False
    assert data["taskCreated"] is None and data["draft"] is None


def test_gate_failure_for_plain_chitchat_does_not_fall_into_region_parsing(client, monkeypatch):
    container = client.app.state.container
    monkeypatch.setattr(container.agent_chat.chat_gate, "llm_available", True)
    monkeypatch.setattr(
        container.agent_chat.chat_gate,
        "decide",
        lambda message, history=None: (
            ChatGateDecision(kind="UNCLEAR", reply=""),
            {"source": "LLM_CHAT", "skipped": False, "tokenUsage": {}, "attempts": 1, "validation": {"status": "FALLBACK_TO_DETERMINISTIC", "errors": []}},
        ),
    )
    data = _chat(client, sessionId="gate_failed_chat", message="谢谢，今天天气不错")
    assert data["parseSource"] == "SMALL_TALK" and "没能连接到对话模型" in data["reply"]
    assert data["regionError"] is None and data["needsRegion"] is False and data["taskCreated"] is None


def test_plain_text_model_reply_is_used_as_chitchat_reply(monkeypatch):
    from langchain_core.messages import AIMessage

    from app.agent.conversational_llm import ConversationalGate
    from tests.conftest import make_settings

    gate = ConversationalGate(make_settings(agent_llm_enabled=True, deepseek_api_key="test-key"))

    class _FakeLLM:
        def invoke(self, messages):
            assert messages[-1].content == "那你能做什么"
            return AIMessage(content="我可以帮你做药店选址分析，你可以直接告诉我区域。")

    monkeypatch.setattr(gate, "_build_llm", lambda: _FakeLLM())
    decision, audit = gate.decide("那你能做什么", [])
    assert decision.kind == "CHIT_CHAT" and "药店选址" in decision.reply
    assert audit["validation"]["status"] == "PASSED" and audit["rawOutput"] == decision.reply
