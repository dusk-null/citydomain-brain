"""后端事件注册表与前端 parser 事件清单一致性契约测试。"""

from __future__ import annotations

import re
from pathlib import Path

from app.domain.events import EVENT_TYPES

FRONTEND_EVENTS = Path(__file__).resolve().parents[3] / "frontend" / "src" / "api" / "events.ts"


def _frontend_event_types() -> list[str]:
    text = FRONTEND_EVENTS.read_text(encoding="utf-8")
    match = re.search(r"export const EVENT_TYPES = \[(.*?)\] as const", text, re.S)
    assert match, "frontend EVENT_TYPES declaration not found"
    return re.findall(r"'([a-z_]+)'", match.group(1))


def test_frontend_parser_registry_matches_backend_publisher_registry():
    assert FRONTEND_EVENTS.exists(), "frontend events.ts must exist (前后端共用事件清单)"
    frontend = _frontend_event_types()
    assert frontend == list(EVENT_TYPES), "后端发布事件与前端解析注册表不一致；新增事件必须同步 backend/app/domain/events.py、frontend/src/api/events.ts 与契约测试"


def test_frontend_event_labels_cover_every_registered_event():
    text = FRONTEND_EVENTS.read_text(encoding="utf-8")
    labels_block = re.search(r"export const EVENT_LABELS: Record<KnownEventType, string> = \{(.*?)\n\}", text, re.S)
    assert labels_block
    keys = re.findall(r"^\s*([a-z_]+):", labels_block.group(1), re.M)
    assert set(keys) == set(EVENT_TYPES)
