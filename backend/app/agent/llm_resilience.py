"""阶段 30：LLM 韧性——每模型熔断（closed/open/half-open）+ 有限重试退避 + 可选 fallback 模型。

- 每个 LLM 调用组件（对话门面 ConversationalGate、AgentToolLoop）持有自己的 LLMGuard，测试隔离；
- 仅连接/超时/服务/限流类异常被视为 transient；参数/校验类 ValueError/TypeError 不重试；
- 主模型重试耗尽后可切换 `DEEPSEEK_FALLBACK_MODEL`（同一 base_url/key）；fallback 成功增加 fallbackUsed；
- `/metrics` 可读取各组件的 LLMGuard.snapshot()（状态/失败/成功/熔断次数/回退次数）。
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)


class LLMCircuitOpenError(RuntimeError):
    """所有候选模型当前都处于 open 熔断状态（或没有可用结果）。"""


def is_transient_llm_error(exc: BaseException) -> bool:
    if isinstance(exc, (ValueError, TypeError)):
        return False
    name = type(exc).__name__.lower()
    if "validation" in name or "parsing" in name:
        return False
    return True


@dataclass
class _ModelState:
    model: str
    failures: int = 0
    success_count: int = 0
    failure_count: int = 0
    opened_until: float = 0.0
    open_count: int = 0
    fallback_used: int = 0

    def is_open(self, now: float) -> bool:
        return self.opened_until > now


class LLMGuard:
    def __init__(self, settings: Any, *, clock: Callable[[], float] | None = None) -> None:
        self.settings = settings
        self.clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._states: dict[str, _ModelState] = {}
        self.fail_threshold = max(1, int(getattr(settings, "llm_circuit_fail_threshold", 3) or 3))
        self.reset_seconds = max(0.0, float(getattr(settings, "llm_circuit_reset_seconds", 30.0) or 30.0))

    def _state(self, model: str) -> _ModelState:
        state = self._states.get(model)
        if state is None:
            state = _ModelState(model=model)
            self._states[model] = state
        return state

    def allow(self, model: str) -> bool:
        with self._lock:
            state = self._state(model)
            now = self.clock()
            if state.opened_until > now:
                return False
            if state.opened_until:
                # half-open：冷却结束，允许一次试探；失败会重新 open，成功恢复 closed
                state.opened_until = 0.0
            return True

    def record_success(self, model: str) -> None:
        with self._lock:
            state = self._state(model)
            state.success_count += 1
            state.failures = 0
            state.opened_until = 0.0

    def record_failure(self, model: str) -> None:
        with self._lock:
            state = self._state(model)
            state.failure_count += 1
            state.failures += 1
            now = self.clock()
            was_open = state.opened_until > 0
            if state.failures >= self.fail_threshold or was_open:
                state.opened_until = now + self.reset_seconds
                if not was_open:
                    state.open_count += 1

    def record_fallback(self, primary_model: str, used_model: str) -> None:
        with self._lock:
            state = self._state(primary_model)
            state.fallback_used += 1

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            now = self.clock()
            return {
                "failThreshold": self.fail_threshold,
                "resetSeconds": self.reset_seconds,
                "models": {
                    model: {
                        "state": "open" if state.opened_until > now else ("closed" if state.failures == 0 else "attempting"),
                        "consecutiveFailures": state.failures,
                        "successCount": state.success_count,
                        "failureCount": state.failure_count,
                        "openCount": state.open_count,
                        "fallbackUsed": state.fallback_used,
                        "openedForSeconds": max(0.0, round(state.opened_until - now, 3)),
                    }
                    for model, state in self._states.items()
                },
            }


def candidate_models(settings: Any) -> list[str]:
    primary = str(getattr(settings, "deepseek_model", "") or "")
    fallback = str(getattr(settings, "deepseek_fallback_model", "") or "").strip()
    models = [primary] if primary else []
    if fallback and fallback != primary:
        models.append(fallback)
    return models


def run_with_llm_fallback(settings: Any, guard: LLMGuard, invoke: Callable[[str, bool], Any]) -> tuple[Any, str, bool]:
    """按模型顺序进行有限重试/退避/熔断/fallback。invoke(model, is_primary) 返回结果。

    返回 (result, used_model, used_fallback)。所有候选都失败/熔断时抛 LLMCircuitOpenError（保留 last error 文本）。
    """
    models = candidate_models(settings)
    if not models:
        raise LLMCircuitOpenError("未配置 LLM 模型")
    attempts = max(1, int(getattr(settings, "llm_max_attempts", 2) or 2))
    backoff = max(0.0, float(getattr(settings, "llm_retry_backoff_seconds", 0.5) or 0.0))
    primary = models[0]
    last_error: BaseException | None = None
    for index, model in enumerate(models):
        for attempt in range(attempts):
            if not guard.allow(model):
                last_error = LLMCircuitOpenError(f"model {model} circuit open")
                break
            try:
                result = invoke(model, index == 0)
                guard.record_success(model)
                if index > 0:
                    guard.record_fallback(primary, model)
                return result, model, index > 0
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                guard.record_failure(model)
                logger.warning("LLM call failed model=%s attempt=%s/%s: %s", model, attempt + 1, attempts, type(exc).__name__)
                if not is_transient_llm_error(exc):
                    raise
                if attempt + 1 < attempts and backoff > 0:
                    time.sleep(backoff * (2**attempt))
    detail = f"{type(last_error).__name__}: {last_error}" if last_error is not None else "unknown"
    raise LLMCircuitOpenError(f"所有 LLM 候选均失败或熔断（{detail}）")


__all__ = ["LLMCircuitOpenError", "LLMGuard", "candidate_models", "is_transient_llm_error", "run_with_llm_fallback"]
