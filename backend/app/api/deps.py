from __future__ import annotations

from fastapi import Request

from app.infrastructure.container import Container, get_container


def container_of(request: Request) -> Container:
    return get_container(request.app)
