"""FastAPI 应用入口。

启动（必须单 Worker，状态与任务执行器在进程内存）：
    uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1
"""

from __future__ import annotations

import platform
import sys
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from app import __version__
from app.api.v1.router import router as v1_router
from app.core.config import Settings, get_settings
from app.core.exceptions import register_exception_handlers
from app.core.logging import setup_logging
from app.core.request_id import RequestIdMiddleware
from app.infrastructure.container import build_container


def create_app(settings_override: Settings | None = None) -> FastAPI:
    settings = settings_override or get_settings()
    setup_logging(settings.log_level)
    container = build_container(settings)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        # 单进程内存状态：不支持 --workers > 1 / --reload 下的多进程共享
        yield
        container.shutdown()

    app = FastAPI(
        title="CityDomain Brain（城域智脑）",
        version=__version__,
        description=("通用 AI 城市空间智能决策平台。首期示范应用：药店选址与服务覆盖分析。MVP 使用进程内任务存储与内存 Checkpointer，只能单 Worker 运行，重启后任务状态丢失。"),
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.container = container
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Request-Id"],
    )
    app.add_middleware(RequestIdMiddleware)
    register_exception_handlers(app)
    app.include_router(v1_router, prefix="/api/v1")

    @app.get("/health", tags=["meta"])
    def health(request: Request) -> dict:
        return {
            "success": True,
            "data": {
                "status": "ok",
                "service": "citydomain-brain",
                "version": __version__,
                "appEnv": settings.app_env,
                "pythonVersion": platform.python_version(),
                "platform": sys.platform,
                "configuredDataMode": settings.data_mode,
                "autoMockFallbackAllowed": settings.allow_auto_mock_fallback,
                "capabilities": {
                    "agentLlmConfigured": bool(settings.agent_llm_enabled and settings.deepseek_api_key),
                    "amapConfigured": bool(settings.amap_web_service_key),
                    "amapJsKeyConfigured": bool(settings.amap_js_key),
                    "osmPbfConfigured": bool(settings.osm_enabled),
                },
                "runtimeLimits": {
                    "singleWorkerOnly": True,
                    "taskStore": "in-memory",
                    "restartLosesTasks": True,
                    "networkCoverageEnabled": False,
                },
            },
            "requestId": getattr(request.state, "request_id", ""),
        }

    return app


app = create_app()
