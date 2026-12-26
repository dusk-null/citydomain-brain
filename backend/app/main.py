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
from fastapi.responses import PlainTextResponse
from starlette.middleware.gzip import GZipMiddleware

from app import __version__
from app.api.security import ApiSecurityMiddleware, MetricsRegistry, render_prometheus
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
    metrics = MetricsRegistry()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        # 单进程内存状态：不支持 --workers > 1 / --reload 下的多进程共享
        yield
        container.shutdown()

    app = FastAPI(
        title="CityDomain Brain（城域智脑）",
        version=__version__,
        description=("通用 AI 城市空间智能决策平台。首期示范应用：药店选址与服务覆盖分析。默认 SQLite 持久化任务/会话/事件/审计，支持重启恢复；可多实例共享存储并以原子 claim 避免重复执行。"),
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.container = container
    app.state.metrics = metrics
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Request-Id"],
    )
    # 响应压缩：图层 JSON 单行可达数 MB；Starlette 默认排除 text/event-stream，SSE 流式不受影响
    app.add_middleware(GZipMiddleware, minimum_size=1024)
    app.add_middleware(RequestIdMiddleware)
    app.add_middleware(ApiSecurityMiddleware, settings=settings, metrics=metrics)
    register_exception_handlers(app)
    app.include_router(v1_router, prefix="/api/v1")

    @app.get("/health", tags=["meta"])
    def health(request: Request) -> dict:
        persistent = bool(getattr(container, "persistent_store", False))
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
                "capabilities": {
                    "agentLlmConfigured": bool(settings.agent_llm_enabled and settings.deepseek_api_key),
                    "amapConfigured": bool(settings.amap_web_service_key),
                    "amapJsKeyConfigured": bool(settings.amap_js_key),
                    "osmRealtimeConfigured": bool(settings.osm_enabled and settings.osm_online_fallback_enabled),
                },
                "runtimeLimits": {
                    "singleWorkerOnly": not persistent,
                    "taskStore": "sqlite" if persistent else "in-memory",
                    "restartLosesTasks": not persistent,
                    "persistentSessions": persistent,
                    "multiInstanceSafeClaim": persistent,
                    "networkCoverageEnabled": False,
                    "legacyAuxiliaryNetworkCoverageEnabled": False,
                    "walkingNetworkOptimizationEnabled": True,
                },
                "security": {
                    "apiAuthEnabled": bool(settings.api_auth_enabled),
                    "rateLimitPerMinute": int(settings.rate_limit_per_minute),
                    "readRoleConfigured": bool(settings.api_read_token),
                    "writeRoleConfigured": bool(settings.api_write_token),
                    "adminRoleConfigured": bool(settings.api_admin_token),
                },
            },
            "requestId": getattr(request.state, "request_id", ""),
        }

    def _metrics_snapshot() -> dict:
        llm_circuit: dict[str, dict | None] = {}
        for name, component in (
            ("chatGate", getattr(container.agent_chat, "chat_gate", None)),
            ("agentLoop", getattr(container.agent_chat, "agent_loop", None)),
        ):
            guard = getattr(component, "llm_guard", None)
            llm_circuit[name] = guard.snapshot() if guard is not None else None
        return metrics.snapshot(
            {
                "service": "citydomain-brain",
                "version": __version__,
                "store": container.store.stats(),
                "recovery": getattr(container, "recovery", {}),
                "llmCircuit": llm_circuit,
            }
        )

    @app.get("/metrics", tags=["meta"])
    def metrics_endpoint(request: Request) -> dict:
        """阶段 29/30：基础指标 + LLM 熔断状态 + 存储计数；启用 auth 时需 admin。"""
        snapshot = _metrics_snapshot()
        return {"success": True, "data": snapshot, "requestId": getattr(request.state, "request_id", "")}

    @app.get("/metrics/prometheus", tags=["meta"])
    def metrics_prometheus_endpoint(request: Request) -> PlainTextResponse:
        """阶段 31：Prometheus text exposition v0.0.4（需要 admin 角色，启用 auth 时）。"""
        return PlainTextResponse(render_prometheus(_metrics_snapshot()), media_type="text/plain; version=0.0.4; charset=utf-8")

    return app


app = create_app()
