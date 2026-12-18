"""阶段 18：LLM 对话入口（非分析类闲聊/元问题的自然语言回答）。

重要边界：这是对“对话理解”的补充，不是通用 ReAct 多工具循环：
- LLM 判断用户是在闲聊/问身份能力，还是提出空间分析需求；
- 闲聊类由 LLM 直接回答（带会话历史），不触发区域解析/参数澄清/任务；
- 分析类仍交给确定性 LangGraph + 白名单 SkillRegistry（RequestParser 解析意图/参数、Planner 计划工具、TaskExecutor 执行）。
- 只有用户明确要求分析/含分析线索时不经过本入口，避免额外延迟/误路由。
"""

from __future__ import annotations

import logging
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.agent.llm_resilience import LLMGuard, run_with_llm_fallback

logger = logging.getLogger(__name__)

CHIT_CHAT_PROMPT_VERSION = "agent_chat_gate_v2.0.0"
CHIT_CHAT_TEMPERATURE = 0.2


class ChatGateDecision(BaseModel):
    kind: Literal["CHIT_CHAT", "ANALYSIS", "UNCLEAR"] = Field(
        description="CHIT_CHAT=普通闲聊/身份/能力/致谢等无需分析；ANALYSIS=要求对区域/药店做分析或修改分析；UNCLEAR=不确定或需要用户补充"
    )
    reply: str = Field(default="", max_length=4000, description="CHIT_CHAT/UNCLEAR 时给用户的中文回复；ANALYSIS 时留空")


_SYSTEM_PROMPT = """你是“城域智脑 CityDomain Brain”，一个面向药店选址与覆盖分析的 AI 工作台助手。
现在请根据对话历史，直接、自然地回复用户的这句话（这是普通对话，不需要输出 JSON、标签或工具调用计划）。
规则：
1. 身份/能力/怎么用/致谢/日常闲聊 → 用简洁、有帮助的中文自然回答；提到你能帮用户分析区域、看药店覆盖、做选址推荐或调整分析条件。
2. 如果用户似乎在问某个空间分析，但还没给出区域或需求 → 用一句话友好询问他想看哪个区域、服务半径或新增数量即可；不要输出经纬度、指标、数据来源结论或政策结论。
3. 不要编造任何数字、地图位置、人口、指标、任务进度或数据来源；不要声称已创建任务、已调用工具或已执行分析。
4. 回复保持简洁（一般 120 字以内），用用户的语言回答。"""


class ConversationalGate:
    """LLM 意图理解/闲聊回复器（ChatGate）。只读对话，不调用 GIS、不写任务/草稿。"""

    def __init__(self, settings: Any) -> None:
        self.settings = settings
        self.llm_guard = LLMGuard(settings)
        self.llm_available = bool(
            getattr(settings, "agent_llm_enabled", False) and getattr(settings, "deepseek_api_key", "")
        )

    def _build_llm(self, model: str | None = None):
        from langchain_openai import ChatOpenAI

        kwargs: dict[str, Any] = {
            "api_key": self.settings.deepseek_api_key,
            "base_url": self.settings.deepseek_base_url,
            "model": model or self.settings.deepseek_model,
            "temperature": CHIT_CHAT_TEMPERATURE,
            "timeout": min(float(getattr(self.settings, "deepseek_timeout_seconds", 45.0)), 25.0),
            "max_retries": 1,
        }
        seed = getattr(self.settings, "deepseek_seed", None)
        if seed is not None:
            kwargs["model_kwargs"] = {"seed": seed}
        return ChatOpenAI(**kwargs)

    def _audit(self, *, raw_output: str | None = None, token_usage: dict[str, Any] | None = None, status: str = "PASSED", fallback_reason: str | None = None) -> dict[str, Any]:
        return {
            "source": "LLM_CHAT",
            "skipped": False,
            "model": self.settings.deepseek_model,
            "temperature": CHIT_CHAT_TEMPERATURE,
            "seed": getattr(self.settings, "deepseek_seed", None),
            "promptVersion": CHIT_CHAT_PROMPT_VERSION,
            "rawOutput": raw_output,
            "tokenUsage": token_usage,
            "attempts": 1,
            "fallbackReason": fallback_reason,
            "validation": {"status": status, "errors": []},
        }

    def decide(self, message: str, history: list[dict[str, str]] | None = None) -> tuple[ChatGateDecision, dict[str, Any]]:
        """调用 LLM 直接生成对话回复（不要求 JSON/function call，避免闲聊时结构化输出失败）。"""
        from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

        from app.agent.llm import _message_text_and_usage

        raw_output: str | None = None
        token_usage: dict[str, Any] | None = None
        try:
            messages: list[Any] = [SystemMessage(content=_SYSTEM_PROMPT)]
            for item in (history or [])[-8:]:
                role = str(item.get("role") or "").lower()
                content = str(item.get("content") or "").strip()
                if not content:
                    continue
                if role == "user":
                    messages.append(HumanMessage(content=content))
                elif role == "assistant":
                    messages.append(AIMessage(content=content))
            messages.append(HumanMessage(content=message))
            def invoke(model: str, is_primary: bool):
                llm = self._build_llm() if is_primary else self._build_llm(model)
                return llm.invoke(messages)

            raw_message, used_model, used_fallback = run_with_llm_fallback(self.settings, self.llm_guard, invoke)
            raw_text, usage = _message_text_and_usage(raw_message)
            raw_output, token_usage = raw_text, usage
            text = (raw_text or "").strip()
            if not text:
                raise ValueError("LLM 返回了空回复")
            decision = ChatGateDecision(kind="CHIT_CHAT", reply=text[:4000])
            audit = self._audit(raw_output=text, token_usage=token_usage, status="PASSED")
            audit["model"] = used_model
            audit["fallbackUsed"] = used_fallback
            return decision, audit
        except Exception as exc:  # noqa: BLE001
            logger.warning("LLM 对话入口判断失败（回退确定性流程）：%s: %s", type(exc).__name__, exc)
            return ChatGateDecision(kind="UNCLEAR", reply=""), self._audit(
                raw_output=raw_output,
                token_usage=token_usage,
                status="FALLBACK_TO_DETERMINISTIC",
                fallback_reason=f"{type(exc).__name__}: {exc}",
            )


__all__ = ["CHIT_CHAT_PROMPT_VERSION", "ChatGateDecision", "ConversationalGate"]
