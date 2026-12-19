"""统一请求解析入口：调用 RequestParserPort，输出结构化 ParsedRequest + 审计/预算元数据。

ConversationNodes、WorkflowNodes、AgentParseService 共享此实现，规则/LLM 优先级由 RequestParser 决定
（LLM 失败时回退规则），不重复实现解析或 token/预算逻辑。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.application.ports import RequestParserPort
from app.domain.parsing import ParsedRequest


@dataclass(frozen=True)
class RequestParseResult:
    parsed: ParsedRequest
    parsed_intent: dict[str, Any]
    parse_source: str
    parse_warning: str | None
    token_usage: dict[str, Any] = field(default_factory=dict)
    llm_audit: dict[str, Any] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()
    supported: bool = True
    unsupported_reason: str | None = None


class RequestParsingService:
    def __init__(self, parser: RequestParserPort) -> None:
        self.parser = parser

    def parse(self, prompt: str, application_type: str = "PHARMACY") -> RequestParseResult:
        outcome = self.parser.parse((prompt or "").strip(), application_type)
        parsed: ParsedRequest = outcome.parsed
        usage = dict(outcome.token_usage or {})
        source = str(outcome.source)
        warning = outcome.warning
        parsed_dump = parsed.model_dump(mode="json")
        llm_audit: dict[str, Any] = {
            "source": source,
            "skipped": False,
            "model": outcome.model,
            "temperature": outcome.temperature,
            "seed": outcome.seed,
            "promptVersion": outcome.prompt_version,
            "rawOutput": outcome.raw_output,
            "tokenUsage": usage,
            "attempts": outcome.attempts,
            "fallbackReason": outcome.fallback_reason or warning,
            "fallbackUsed": source != "LLM",
            "validation": {
                "status": "PASSED" if source == "LLM" else ("NOT_CALLED" if source == "RULE" else "FALLBACK_TO_RULE"),
                "errors": [],
            },
            "parsedOutput": parsed_dump,
        }
        supported = parsed.applicationType != "UNSUPPORTED"
        return RequestParseResult(
            parsed=parsed,
            parsed_intent=parsed_dump,
            parse_source=source,
            parse_warning=warning,
            token_usage=usage,
            llm_audit=llm_audit,
            warnings=(warning,) if warning else (),
            supported=supported,
            unsupported_reason=(parsed.unsupportedReason or None) if not supported else None,
        )


__all__ = ["RequestParseResult", "RequestParsingService"]
