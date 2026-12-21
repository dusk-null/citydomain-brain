"""Reusable scenario harness: real Agent chat -> graph -> session -> task -> SSE APIs.

Tests using this harness never call external LLM/AMap; providers are replaced with
deterministic fixtures, while the production intent/routing/state/token/GIS/task code runs.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.application.agent_dto import AgentChatResponse
from tests.api.test_agent_chat import _chat, _fake_district, _fake_geocode
from tests.api.test_selected_location_context import _context


def event_data(data: dict[str, Any], event_type: str) -> list[dict[str, Any]]:
    return [item.get("data") or {} for item in data.get("uiEvents", []) if item.get("type") == event_type]


def parameter_values(data: dict[str, Any]) -> dict[str, tuple[Any, str | None]]:
    return {
        name: (item.get("effectiveValue"), item.get("source"))
        for name, item in (data.get("parameters") or {}).items()
    }


def task_count(container: Any) -> int:
    return len(container.store.list_tasks())


@dataclass
class ConversationScenario:
    client: Any
    session_id: str
    data_mode: str = "MOCK"
    responses: list[dict[str, Any]] = field(default_factory=list)
    requests: list[dict[str, Any]] = field(default_factory=list)

    @property
    def container(self) -> Any:
        return self.client.app.state.container

    def chat(self, message: str | None = None, **kwargs: Any) -> dict[str, Any]:
        body: dict[str, Any] = {"sessionId": self.session_id, "dataMode": self.data_mode, **kwargs}
        if message is not None:
            body["message"] = message
        self.requests.append(dict(body))
        data = _chat(self.client, **body)
        self.responses.append(data)
        return data

    @property
    def last(self) -> dict[str, Any]:
        return self.responses[-1]

    def session(self) -> dict[str, Any]:
        return self.container.store.get_agent_session(self.session_id) or {}

    def draft(self) -> dict[str, Any]:
        draft = self.session().get("draft")
        return draft if isinstance(draft, dict) else {}

    def server_token(self) -> str | None:
        pending = self.session().get("pendingConfirmation") or {}
        return pending.get("token")

    def confirm(self, token: str | None = None, **kwargs: Any) -> dict[str, Any]:
        return self.chat(
            confirm=True,
            confirmationToken=token if token is not None else self.server_token(),
            **kwargs,
        )

    def tasks(self) -> list[Any]:
        return list(self.container.store.list_tasks())

    def prepare_region_buffer(self, radius_meters: float = 2000.0, *, context: dict[str, Any] | None = None) -> dict[str, Any]:
        """Create a USER_LOCATION buffer draft entirely offline (UTM/Shapely, no geocoder)."""
        return self.chat(
            f"分析当前位置{radius_meters:g}米内药店",
            locationContext=context or _context(),
        )

    def prepare_admin_district(self) -> list[tuple[Any, ...]]:
        calls = _fake_district(self.container)
        return calls

    def prepare_geocode(self) -> list[tuple[Any, ...]]:
        calls = _fake_geocode(self.container)
        return calls

    def assert_response_schema(self) -> None:
        for response in self.responses:
            AgentChatResponse.model_validate(response)


__all__ = [
    "AgentChatResponse",
    "ConversationScenario",
    "event_data",
    "parameter_values",
    "task_count",
]
