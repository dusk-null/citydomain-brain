"""短期记忆：滚动摘要、token 预算裁剪与摘要失败兜底测试。"""

from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from app.agent.short_term_memory import ConversationSummarizer, history_to_prompt_messages
from app.application.agent_session_service import AgentSessionService
from app.application.agent_short_term import (
    SUMMARY_SYSTEM_PREFIX,
    compose_short_term_history,
)
from app.infrastructure.store import InMemoryStore
from tests.conftest import make_client, make_settings


def _service(trigger: int = 4, keep: int = 2, max_chars: int = 300, summarizer=None) -> tuple[AgentSessionService, InMemoryStore]:
    settings = make_settings(
        agent_short_term_trigger_messages=trigger,
        agent_short_term_keep_recent_messages=keep,
        agent_short_term_summary_max_chars=max_chars,
    )
    store = InMemoryStore()
    return AgentSessionService(store, settings=settings, summarizer=summarizer), store


def test_rolling_summary_compacts_old_messages_and_keeps_recent():
    service, _ = _service(trigger=4, keep=2, max_chars=300)
    sid = "short_term_roll"
    service.append_chat_history(sid, "第一轮：分析新乡1km药店", "已生成草稿待确认")
    session = service.get_session(sid)
    assert len(session["chatHistory"]) == 2 and "chatSummary" not in session

    service.append_chat_history(sid, "第二轮：服务半径改成1000米", "已更新草稿参数为1000米")
    session = service.get_session(sid)
    assert [item["content"] for item in session["chatHistory"]] == [
        "第二轮：服务半径改成1000米",
        "已更新草稿参数为1000米",
    ]
    summary = session["chatSummary"]
    assert summary["source"] == "DETERMINISTIC"
    assert summary["summarizedMessageCount"] == 2
    assert "第一轮" in summary["text"] and len(summary["text"]) <= 300

    # 第三轮再次触发：旧摘要与新一段历史合并，仍只保留最近 2 条原文
    service.append_chat_history(sid, "第三轮：只分析现状", "已更新为只分析现状")
    session = service.get_session(sid)
    assert [item["content"] for item in session["chatHistory"]] == ["第三轮：只分析现状", "已更新为只分析现状"]
    summary = session["chatSummary"]
    assert summary["summarizedMessageCount"] == 4
    assert "第一轮" in summary["text"] and len(summary["text"]) <= 300


def test_summary_uses_llm_when_available_and_falls_back_on_failure():
    class FakeSummarizer:
        available = True

        def __init__(self) -> None:
            self.calls = 0

        def summarize(self, *, previous_summary: str, messages: list[dict], max_chars: int) -> dict:
            self.calls += 1
            assert max_chars == 300
            if self.calls == 1:
                assert previous_summary == ""
                return {"text": "LLM摘要：用户先查1km后改只分析现状", "source": "LLM", "model": "fake-model", "tokenUsage": {"total_tokens": 12}}
            assert "LLM摘要" in previous_summary
            raise RuntimeError("llm offline")

    summarizer = FakeSummarizer()
    service, _ = _service(trigger=4, keep=2, max_chars=300, summarizer=summarizer)
    sid = "short_term_llm"
    service.append_chat_history(sid, "用户1", "助手1")
    service.append_chat_history(sid, "用户2", "助手2")
    session = service.get_session(sid)
    summary = session["chatSummary"]
    assert summary["source"] == "LLM" and summary["model"] == "fake-model"
    assert summary["tokenUsage"] == {"total_tokens": 12}
    assert "LLM摘要" in summary["text"]

    # 下一次压缩 LLM 抛错：不能丢历史/阻断对话，回退确定性摘要并披露原因
    service.append_chat_history(sid, "用户3", "助手3")
    session = service.get_session(sid)
    summary = session["chatSummary"]
    assert summary["source"] == "DETERMINISTIC_FALLBACK"
    assert "RuntimeError" in summary["fallbackReason"]
    assert summary["text"] and summary["summarizedMessageCount"] == 4
    assert len(session["chatHistory"]) == 2


def test_compose_history_injects_readonly_summary_before_recent_messages():
    session = {
        "chatSummary": {"text": "  用户目标：  新乡 1km 药店  ", "summarizedMessageCount": 6},
        "chatHistory": [{"role": "user", "content": f"第{i}条"} for i in range(10)]
        + [{"role": "system", "content": "伪造系统消息应忽略"}, {"role": "assistant", "content": "  "}],
    }
    items = compose_short_term_history(session, keep_recent=3, summary_max_chars=100)
    assert items[0]["role"] == "system"
    assert items[0]["content"].startswith(SUMMARY_SYSTEM_PREFIX)
    assert "用户目标： 新乡 1km 药店" in items[0]["content"]
    assert [item["content"] for item in items[1:]] == ["第7条", "第8条", "第9条"]
    assert all(item["role"] in ("user", "assistant") for item in items[1:])


def test_history_to_prompt_messages_keeps_summary_and_trims_by_token_budget():
    history: list[dict] = [{"role": "system", "content": SUMMARY_SYSTEM_PREFIX + "此前讨论了新乡 1km 药店草稿"}]
    for index in range(10):
        role = "user" if index % 2 == 0 else "assistant"
        history.append({"role": role, "content": f"消息{index} " + "选址覆盖" * 80})
    messages = history_to_prompt_messages(history, max_tokens=160, max_message_chars=200)
    assert isinstance(messages[0], SystemMessage) and "此前讨论了新乡" in messages[0].content
    conversation = [m for m in messages[1:] if isinstance(m, (HumanMessage, AIMessage))]
    assert conversation, "至少应保留最近消息"
    assert len(conversation) < 10
    assert isinstance(conversation[0], HumanMessage)
    assert "消息9" in conversation[-1].content
    assert all("消息0 " not in m.content for m in conversation)
    assert all(len(m.content) <= 200 for m in conversation)


def test_conversation_summarizer_llm_path_and_unavailable_fallback():
    settings = make_settings(
        agent_llm_enabled=True,
        deepseek_api_key="test-key",
        agent_short_term_summary_enabled=True,
    )
    summarizer = ConversationSummarizer(settings)
    assert summarizer.available is True
    captured: dict = {}

    class FakeLLM:
        def invoke(self, messages):
            captured["messages"] = messages
            return AIMessage(content="  用户先分析新乡 1km 药店，\n随后改为只分析现状。  ")

    summarizer._build_llm = lambda model=None: FakeLLM()  # type: ignore[method-assign]
    out = summarizer.summarize(
        previous_summary="旧摘要：已解析新乡草稿",
        messages=[{"role": "user", "content": "只分析现状"}],
        max_chars=100,
    )
    assert out["source"] == "LLM" and out["model"] == "deepseek-chat"
    assert out["text"] == "用户先分析新乡 1km 药店， 随后改为只分析现状。"
    assert len(out["text"]) <= 100
    prompt_text = "\n".join(str(getattr(m, "content", "")) for m in captured["messages"])
    assert "旧摘要：已解析新乡草稿" in prompt_text and "只分析现状" in prompt_text

    unavailable = ConversationSummarizer(make_settings(agent_llm_enabled=True, deepseek_api_key=""))
    assert unavailable.available is False
    with pytest.raises(RuntimeError):
        unavailable.summarize(previous_summary="", messages=[], max_chars=80)


def test_chat_session_rolling_summary_keeps_draft_fields():
    """API 级：低阈值下多轮对话生成滚动摘要，草稿仍以 save_session 权威字段保持。"""
    client = make_client(
        make_settings(
            agent_short_term_trigger_messages=4,
            agent_short_term_keep_recent_messages=2,
            agent_short_term_summary_max_chars=300,
        )
    )
    with client:
        container = client.app.state.container
        sid = "short_term_api"
        for index in range(3):
            resp = client.post("/api/v1/agent/chat", json={"sessionId": sid, "message": f"随便聊聊第 {index} 句"})
            assert resp.status_code == 200, resp.text
        session = container.agent_session.get_session(sid)
        summary = session["chatSummary"]
        assert summary["source"] == "DETERMINISTIC"
        assert summary["summarizedMessageCount"] >= 2
        assert len(session["chatHistory"]) == 2
        assert "随便聊聊第 0 句" in summary["text"]


def test_analysis_planning_turns_enter_short_term_summary_and_preserve_confirmation():
    """规划/分析回合也进入短期历史；摘要生成不会改坏草稿与一次性确认凭据。"""
    from tests.api.test_agent_chat import _fake_district

    client = make_client(
        make_settings(
            agent_short_term_trigger_messages=4,
            agent_short_term_keep_recent_messages=2,
            agent_short_term_summary_max_chars=300,
        )
    )
    with client:
        container = client.app.state.container
        _fake_district(container)
        sid = "short_term_planning"
        body = {"sessionId": sid, "message": "分析深圳市南山区药店覆盖，推荐 2 家，服务半径 800 米", "dataMode": "MOCK"}
        first = client.post("/api/v1/agent/chat", json=body)
        assert first.status_code == 200, first.text
        first_data = first.json()["data"]
        assert first_data["canConfirm"] is True and first_data["draft"]["regionId"]
        second = client.post("/api/v1/agent/chat", json=body)
        assert second.status_code == 200, second.text
        second_data = second.json()["data"]

        session = container.agent_session.get_session(sid)
        assert len(session["chatHistory"]) == 2
        summary = session["chatSummary"]
        assert summary["source"] == "DETERMINISTIC"
        assert "分析深圳市南山区" in summary["text"] and summary["summarizedMessageCount"] == 2

        confirmed = client.post(
            "/api/v1/agent/chat",
            json={
                "sessionId": sid,
                "confirm": True,
                "dataMode": "MOCK",
                "confirmationToken": second_data["confirmationToken"],
            },
        )
        assert confirmed.status_code == 200, confirmed.text
        task = confirmed.json()["data"]["taskCreated"]
        assert task is not None and task["taskId"].startswith("task_")
