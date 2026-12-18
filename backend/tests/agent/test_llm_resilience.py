"""阶段 30：LLM 熔断/重试退避/fallback 模型路由。"""

from __future__ import annotations

from types import SimpleNamespace

from langchain_core.messages import AIMessage

from app.agent.conversational_llm import ConversationalGate
from app.agent.llm_resilience import LLMGuard, is_transient_llm_error, run_with_llm_fallback
from tests.conftest import make_settings


def test_llm_guard_opens_on_failures_then_half_open_success_closes():
    now = [100.0]
    guard = LLMGuard(SimpleNamespace(llm_circuit_fail_threshold=2, llm_circuit_reset_seconds=10), clock=lambda: now[0])
    assert guard.allow("m1") is True
    guard.record_failure("m1")
    assert guard.allow("m1") is True
    guard.record_failure("m1")
    assert guard.allow("m1") is False
    snap = guard.snapshot()["models"]["m1"]
    assert snap["state"] == "open" and snap["openCount"] == 1 and snap["failureCount"] == 2
    now[0] += 11.0
    assert guard.allow("m1") is True  # half-open 试探
    guard.record_success("m1")
    assert guard.allow("m1") is True
    snap2 = guard.snapshot()["models"]["m1"]
    assert snap2["state"] == "closed" and snap2["consecutiveFailures"] == 0 and snap2["successCount"] == 1
    assert is_transient_llm_error(ConnectionError("down")) is True
    assert is_transient_llm_error(ValueError("bad json")) is False


def test_run_with_fallback_retries_primary_then_uses_fallback_model():
    settings = SimpleNamespace(
        deepseek_model="primary-model", deepseek_fallback_model="fallback-model", llm_max_attempts=2, llm_retry_backoff_seconds=0.0,
        llm_circuit_fail_threshold=3, llm_circuit_reset_seconds=30.0,
    )
    guard = LLMGuard(settings)
    calls: list[tuple[str, bool]] = []

    def invoke(model: str, primary: bool):
        calls.append((model, primary))
        if primary:
            raise ConnectionError("primary connection down")
        return "fallback-ok"

    result, used_model, used_fallback = run_with_llm_fallback(settings, guard, invoke)
    assert result == "fallback-ok" and used_model == "fallback-model" and used_fallback is True
    assert calls == [("primary-model", True), ("primary-model", True), ("fallback-model", False)]
    snap = guard.snapshot()["models"]
    assert snap["primary-model"]["failureCount"] == 2 and snap["fallback-model"]["successCount"] == 1
    assert snap["primary-model"]["fallbackUsed"] == 1


def test_conversational_gate_uses_fallback_model_when_primary_fails_and_opens_circuit():
    settings = make_settings(
        agent_llm_enabled=True,
        deepseek_api_key="test-key",
        deepseek_model="primary-test-model",
        deepseek_fallback_model="fallback-test-model",
        llm_max_attempts=1,
        llm_retry_backoff_seconds=0.0,
        llm_circuit_fail_threshold=1,
        llm_circuit_reset_seconds=30.0,
    )
    gate = ConversationalGate(settings)
    calls: list[str] = []

    class _Primary:
        def invoke(self, messages):
            calls.append("primary-invoke")
            raise ConnectionError("primary down")

    class _Fallback:
        def invoke(self, messages):
            calls.append("fallback-invoke")
            return AIMessage(content="备用模型回复：我是城域智脑。")

    def fake_build(model=None):
        m = model or settings.deepseek_model
        calls.append("build:" + m)
        return _Primary() if m == settings.deepseek_model else _Fallback()

    gate._build_llm = fake_build  # type: ignore[method-assign]
    decision, audit = gate.decide("你是谁", [])
    assert decision.kind == "CHIT_CHAT" and "备用模型回复" in decision.reply
    assert audit["model"] == "fallback-test-model" and audit["fallbackUsed"] is True
    snap = gate.llm_guard.snapshot()["models"]
    assert snap["primary-test-model"]["failureCount"] == 1 and snap["primary-test-model"]["state"] == "open"
    assert snap["fallback-test-model"]["successCount"] == 1 and snap["primary-test-model"]["fallbackUsed"] == 1
    # 第二次调用：primary 在熔断 open 中，不再尝试 primary，直接 fallback
    calls.clear()
    decision2, audit2 = gate.decide("你还有什么功能", [])
    assert decision2.kind == "CHIT_CHAT" and audit2["fallbackUsed"] is True
    assert "build:primary-test-model" not in calls and "fallback-invoke" in calls
    assert gate.llm_guard.snapshot()["models"]["primary-test-model"]["fallbackUsed"] == 2
