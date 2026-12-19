"""P1-4：默认 SQLite、空值不切内存、显式 memory、非法 URL 显式报错、模板加载不误切存储。"""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from app.core.config import BACKEND_DIR, DEFAULT_DATABASE_URL, MEMORY_DATABASE_URL, Settings
from app.infrastructure.container import Container
from tests.conftest import make_client, make_settings


def test_no_database_url_uses_sqlite_default(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    settings = Settings(_env_file=None)
    assert settings.database_url == DEFAULT_DATABASE_URL
    assert settings.database_url.startswith("sqlite:///")


def test_empty_database_url_keeps_explicit_sqlite_default(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    settings = Settings(_env_file=None, database_url="")
    assert settings.database_url == DEFAULT_DATABASE_URL
    container = Container(settings)
    try:
        assert container.persistent_store is True and container.store.__class__.__name__ == "SqliteStore"
    finally:
        container.shutdown()


def test_explicit_sqlite_path_loads_and_auto_creates_parent_directories(tmp_path):
    db_file = tmp_path / "nested" / "dir" / "citydomain.sqlite3"
    settings = make_settings(database_url=f"sqlite:///{db_file.as_posix()}")
    with make_client(settings) as c:
        assert c.get("/health").json()["data"]["runtimeLimits"]["taskStore"] == "sqlite"
    assert db_file.exists() and db_file.stat().st_size > 0


def test_explicit_memory_mode_is_the_only_way_to_use_in_memory_store():
    settings = make_settings(database_url="memory")
    assert settings.database_url == MEMORY_DATABASE_URL
    container = Container(settings)
    try:
        assert container.persistent_store is False and container.store.__class__.__name__ == "InMemoryStore"
    finally:
        container.shutdown()


@pytest.mark.parametrize(
    "bad_url",
    ["postgresql://user:pass@localhost/db", "redis://localhost:6379/0", "/tmp/not-a-url", "sqlite:///", "sqlite://"],
)
def test_invalid_database_url_fails_with_clear_error(bad_url):
    with pytest.raises(ValidationError) as info:
        Settings(_env_file=None, database_url=bad_url)
    message = str(info.value)
    assert "DATABASE_URL" in message and "memory" in message


def test_loading_env_template_does_not_switch_to_memory(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    template = Path(BACKEND_DIR) / ".env.example"
    settings = Settings(_env_file=str(template))
    assert settings.database_url == DEFAULT_DATABASE_URL
    assert "sqlite:///" in settings.database_url
    container = Container(settings)
    try:
        assert container.persistent_store is True
    finally:
        container.shutdown()


def test_container_refuses_empty_or_unknown_store_url_instead_of_silent_fallback():
    settings = make_settings(database_url="memory")
    settings.database_url = ""  # 模拟绕过校验器的手工篡改：Container 仍必须拒绝，不得静默 InMemory
    with pytest.raises(ValueError, match="DATABASE_URL"):
        Container(settings)
