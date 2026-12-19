"""对话回合的耗时/Token 预算异常与检查（阶段 6）。

预算在对话图节点边界与 execute_tools 调用白名单 Skill 之前检查：
- 耗时预算超限：本轮终止，不进入后续节点；若尚未 execute_tools 则不会创建任务。
- Token 预算超限：parse_intent 的 LLM 返回后立即校验；超限则不采用该结果/不创建任务。
- 同步 `/agent/chat` 捕获后返回 supported=false + error_card；流式 `/agent/chat/stream` 输出 agent_error 失败事件。
"""

from __future__ import annotations

import time
from typing import Any


class AgentLoopStopped(RuntimeError):
    """本轮对话被预算或取消信号终止（可由同步响应/流式错误事件显式披露）。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        self.token_usage: dict[str, Any] = {}
        self.tool_calls: int = 0
        self.steps: int = 0
        super().__init__(message)


class AgentBudgetExceeded(AgentLoopStopped):
    pass


class AgentTurnCancelled(AgentLoopStopped):
    def __init__(self, message: str = "本轮对话已收到取消信号，已停止后续模型/工具调用；未完成的操作不会继续执行。") -> None:
        super().__init__("AGENT_CANCELLED", message)


def elapsed_seconds(state: dict[str, Any]) -> float | None:
    started = state.get("turn_started_monotonic")
    if started is None:
        return None
    return max(0.0, time.monotonic() - float(started))


def check_time_budget(state: dict[str, Any]) -> None:
    deadline = state.get("deadline_monotonic")
    if deadline is not None and time.monotonic() >= float(deadline):
        raise AgentBudgetExceeded(
            "AGENT_TIME_BUDGET_EXCEEDED",
            "本轮对话已超过耗时预算，已在后续工具/任务创建前停止；请拆分需求后重试。",
        )


def token_total(usage: dict[str, Any] | None) -> int:
    if not isinstance(usage, dict):
        return 0
    total = usage.get("total_tokens")
    if isinstance(total, (int, float)) and not isinstance(total, bool):
        return int(total)
    input_tokens = usage.get("input_tokens") or usage.get("prompt_tokens") or 0
    output_tokens = usage.get("output_tokens") or usage.get("completion_tokens") or 0
    try:
        return int(input_tokens) + int(output_tokens)
    except (TypeError, ValueError):
        return 0


def check_token_budget(usage: dict[str, Any] | None, limit: int) -> None:
    total = token_total(usage)
    if limit > 0 and total > limit:
        raise AgentBudgetExceeded(
            "AGENT_TOKEN_BUDGET_EXCEEDED",
            f"本轮 LLM token 用量（{total}）超过预算上限（{limit}），已停止后续处理；请缩小需求范围或重试。",
        )


def check_cancel(cancel_check: Any | None) -> None:
    """调用方注入的协作式取消信号；信号抛出的异常按取消错误显式上抛。"""
    if cancel_check is None:
        return
    try:
        cancel_check()
    except AgentLoopStopped:
        raise
    except Exception as exc:  # noqa: BLE001
        raise AgentTurnCancelled(f"本轮对话已收到取消信号（{type(exc).__name__}），已停止后续模型/工具调用。") from exc


__all__ = [
    "AgentBudgetExceeded",
    "AgentLoopStopped",
    "AgentTurnCancelled",
    "check_cancel",
    "check_time_budget",
    "check_token_budget",
    "elapsed_seconds",
    "token_total",
]
