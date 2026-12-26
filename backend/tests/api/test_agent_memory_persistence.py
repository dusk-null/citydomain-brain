"""长期记忆（agent_memories）SQLite 持久化 + 跨实例/跨会话端到端验证。

此前真实库中 agent_memories 为 0 行：既有测试只在内存 store 上验证了工具写入。
本测试用 SQLite 文件库：应用实例一写入偏好 → 关闭 → 新应用实例（全新容器/内存）在新会话中读出。
"""

from __future__ import annotations

import json
import sqlite3

from langchain_core.messages import AIMessage

from app.infrastructure.sqlite_store import sqlite_path_from_url
from tests.api.test_agent_tool_loop import _BoundBase, _chat, _install_fake_loop, _tool_messages
from tests.conftest import make_client, make_settings

USER_ID = "anon_memory_persist_user"


class _RememberBound(_BoundBase):
    def _next(self, messages):
        tools = _tool_messages(messages)
        if len(tools) == 0:
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "remember_user_preference",
                        "args": {"key": "serviceThresholdMeters", "value": "1000", "note": "跨实例持久化偏好"},
                        "id": "call_remember",
                        "type": "tool_call",
                    }
                ],
            )
        payload = json.loads(tools[-1].content)
        assert payload["ok"] is True and payload["memoryKey"] == USER_ID
        return AIMessage(content="已记住：以后默认服务半径 1000 米。")


class _RecallBound(_BoundBase):
    def _next(self, messages):
        system_text = " ".join(str(getattr(m, "content", "")) for m in messages if getattr(m, "type", "") == "system")
        assert "longTermPreferences" in system_text and "1000" in system_text
        tools = _tool_messages(messages)
        if len(tools) == 0:
            return AIMessage(content="", tool_calls=[{"name": "recall_user_preferences", "args": {}, "id": "call_recall", "type": "tool_call"}])
        payload = json.loads(tools[-1].content)
        assert payload["ok"] is True and payload["preferences"]["serviceThresholdMeters"]["value"] == "1000"
        assert payload["preferences"]["serviceThresholdMeters"]["note"] == "跨实例持久化偏好"
        return AIMessage(content="你的长期偏好是服务半径 1000 米。")


def test_long_term_memory_persists_in_sqlite_and_is_visible_after_restart(tmp_path):
    settings = make_settings(database_url=f"sqlite:///{(tmp_path / 'memory.sqlite3').as_posix()}")

    with make_client(settings) as first_client:
        container = first_client.app.state.container
        _install_fake_loop(container, _RememberBound())
        written = _chat(
            first_client,
            sessionId="memory_persist_session_1",
            userId=USER_ID,
            message="记住我以后默认服务半径1000米",
            dataMode="MOCK",
        )
        assert written["reply"].startswith("已记住")
        stored = container.store.get_agent_memory(USER_ID)
        assert stored["preferences"]["serviceThresholdMeters"]["value"] == "1000"

        # 直接查 SQLite：确认真的落库（而非只存在于内存 store）
        db_path = sqlite_path_from_url(settings.database_url)
        with sqlite3.connect(str(db_path)) as conn:
            rows = conn.execute("SELECT memory_key, payload FROM agent_memories").fetchall()
        assert len(rows) == 1 and rows[0][0] == USER_ID
        assert json.loads(rows[0][1])["preferences"]["serviceThresholdMeters"]["value"] == "1000"

    # 新应用实例（全新容器/内存缓存），同一 SQLite 文件、不同会话、同一 userId
    with make_client(settings) as second_client:
        container = second_client.app.state.container
        assert container.store.get_agent_memory(USER_ID)["preferences"]["serviceThresholdMeters"]["value"] == "1000"
        _install_fake_loop(container, _RecallBound())
        recalled = _chat(
            second_client,
            sessionId="memory_persist_session_2",
            userId=USER_ID,
            message="我的长期偏好是什么",
            dataMode="MOCK",
        )
        assert "1000" in recalled["reply"]
        trace = recalled["turnAudit"]["agentLoop"]
        assert trace["calls"][0]["tool"] == "recall_user_preferences"

        # 不同 userId 看不到该记忆
        assert container.store.get_agent_memory("anon_other_user") == {}
        assert container.store.get_agent_memory("memory_persist_session_2") == {}
