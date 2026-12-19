"""阶段 29：可选 API Key + 角色（read/write/admin）+ 进程内滑动窗口限流 + 基础指标。

- 默认关闭认证（`API_AUTH_ENABLED=false`），本地开发/现有 E2E 不受影响；
  生产可设置 `API_AUTH_ENABLED=true` 与 `API_READ_TOKEN / API_WRITE_TOKEN / API_ADMIN_TOKEN`；
- 认证令牌通过 `Authorization: Bearer <token>` 或 `X-API-Key: <token>` 传入；比较使用 compare_digest；
- 权限：read（GET/HEAD）、write（POST/PUT/PATCH）、admin（DELETE 与 /metrics）；
  admin token 同时拥有 read/write 权限；
- `/health`、OPTIONS 不要求 auth、不计数限流；
- 限流按 (role/token or anon, client host) 的 60 秒滑动窗口；`RATE_LIMIT_PER_MINUTE<=0` 关闭；
- `/metrics` 返回进程内请求计数/状态计数/路径 Top/耗时累计/鉴权失败/限流次数 + 任务存储统计（不涉及业务数据/密钥）。
"""

from __future__ import annotations

import math
import secrets
import threading
import time
from collections import Counter, defaultdict, deque
from typing import Any

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from app.domain.events import utc_now_iso

ROLE_RANK = {"read": 1, "write": 2, "admin": 3}


class MetricsRegistry:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.started_at = time.time()
        self.started_at_iso = utc_now_iso()
        self.request_count = 0
        self.status_counts: Counter[str] = Counter()
        self.method_counts: Counter[str] = Counter()
        self.path_counts: Counter[str] = Counter()
        self.duration_ms_total = 0.0
        self.auth_failures = 0
        self.rate_limited = 0

    def record(self, *, method: str, path: str, status: int, elapsed_ms: float) -> None:
        with self._lock:
            self.request_count += 1
            self.method_counts[method] += 1
            self.path_counts[path] += 1
            self.status_counts[str(status)] += 1
            self.duration_ms_total += max(0.0, elapsed_ms)

    def inc_auth_failure(self) -> None:
        with self._lock:
            self.auth_failures += 1

    def inc_rate_limited(self) -> None:
        with self._lock:
            self.rate_limited += 1

    def snapshot(self, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        with self._lock:
            top_paths = [{"path": p, "count": c} for p, c in self.path_counts.most_common(20)]
            data: dict[str, Any] = {
                "startedAt": self.started_at_iso,
                "uptimeSeconds": round(time.time() - self.started_at, 2),
                "requestCount": self.request_count,
                "statusCounts": dict(self.status_counts),
                "methodCounts": dict(self.method_counts),
                "topPaths": top_paths,
                "durationMsTotal": round(self.duration_ms_total, 2),
                "avgDurationMs": round(self.duration_ms_total / self.request_count, 3) if self.request_count else 0.0,
                "authFailures": self.auth_failures,
                "rateLimited": self.rate_limited,
            }
        if extra:
            data.update(extra)
        return data


class SlidingWindowRateLimiter:
    def __init__(self, limit_per_minute: int) -> None:
        self.limit = max(0, int(limit_per_minute))
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str, now: float | None = None) -> tuple[bool, int]:
        """返回 (allowed, retry_after_seconds)。limit<=0 表示关闭。"""
        if self.limit <= 0:
            return True, 0
        now = time.monotonic() if now is None else now
        window = 60.0
        with self._lock:
            bucket = self._buckets[key]
            while bucket and now - bucket[0] >= window:
                bucket.popleft()
            if len(bucket) >= self.limit:
                retry_after = max(1, int(math.ceil(window - (now - bucket[0]))))
                return False, retry_after
            bucket.append(now)
            return True, 0


class ApiSecurityMiddleware(BaseHTTPMiddleware):
    def __init__(self, app: Any, *, settings: Any, metrics: MetricsRegistry) -> None:
        super().__init__(app)
        self.settings = settings
        self.metrics = metrics
        self.limiter = SlidingWindowRateLimiter(int(getattr(settings, "rate_limit_per_minute", 0) or 0))

    @staticmethod
    def _error(code: str, message: str, status_code: int, *, details: dict[str, Any] | None = None, headers: dict[str, str] | None = None, request_id: str = "") -> JSONResponse:
        return JSONResponse(
            status_code=status_code,
            content={"success": False, "code": code, "message": message, "details": details or {}, "requestId": request_id},
            headers=headers or {},
        )

    def _token(self, request: Request) -> str:
        auth = request.headers.get("authorization") or ""
        if auth.lower().startswith("bearer "):
            return auth[7:].strip()
        return (request.headers.get("x-api-key") or "").strip()

    def _role(self, request: Request) -> str | None:
        if not bool(getattr(self.settings, "api_auth_enabled", False)):
            return "anonymous"
        token = self._token(request)
        if not token:
            return None
        for role, attr in (("admin", "api_admin_token"), ("write", "api_write_token"), ("read", "api_read_token")):
            expected = str(getattr(self.settings, attr, "") or "")
            if expected and secrets.compare_digest(token, expected):
                return role
        return None

    @staticmethod
    def _required_role(method: str, path: str) -> str:
        if path == "/metrics" or path.startswith("/metrics/"):
            return "admin"
        if method in ("GET", "HEAD"):
            return "read"
        if method in ("POST", "PUT", "PATCH"):
            return "write"
        return "admin"

    async def dispatch(self, request: Request, call_next: Any) -> Response:
        started = time.perf_counter()
        path = request.url.path
        method = request.method

        def finish(response: Response) -> Response:
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            self.metrics.record(method=method, path=path, status=response.status_code, elapsed_ms=elapsed_ms)
            return response

        if method == "OPTIONS" or path == "/health":
            response = await call_next(request)
            return response if method == "OPTIONS" else finish(response)
        request_id = request.headers.get("x-request-id") or ""
        role = self._role(request)
        auth_enabled = bool(getattr(self.settings, "api_auth_enabled", False))
        if auth_enabled and role is None:
            self.metrics.inc_auth_failure()
            return finish(self._error("AUTH_REQUIRED", "缺少或无效的 API 令牌（Authorization: Bearer <token> 或 X-API-Key）", 401, headers={"WWW-Authenticate": "Bearer"}, request_id=request_id))
        required = self._required_role(request.method, path)
        actual = ROLE_RANK.get(role or "anonymous", 0)
        allowed = (not auth_enabled) or actual >= ROLE_RANK[required]
        if not allowed:
            return finish(
                self._error(
                    "FORBIDDEN_ROLE",
                    f"当前令牌角色 {role} 无权执行 {request.method} {path}；需要 {required} 或更高角色",
                    403,
                    details={"role": role, "requiredRole": required},
                    request_id=request_id,
                )
            )
        client = request.client.host if request.client else "unknown"
        limiter_key = f"{role or 'anon'}:{client}"
        ok, retry_after = self.limiter.check(limiter_key)
        if not ok:
            self.metrics.inc_rate_limited()
            return finish(
                self._error(
                    "RATE_LIMITED",
                    f"请求过于频繁：每 60 秒最多 {self.limiter.limit} 次，请 {retry_after} 秒后重试",
                    429,
                    details={"limitPerMinute": self.limiter.limit, "retryAfterSeconds": retry_after},
                    headers={"Retry-After": str(retry_after)},
                    request_id=request_id,
                )
            )
        response = await call_next(request)
        return finish(response)


__all__ = ["ApiSecurityMiddleware", "MetricsRegistry", "SlidingWindowRateLimiter"]


def render_prometheus(snapshot: dict[str, Any]) -> str:
    """将 /metrics 快照渲染为 Prometheus text exposition v0.0.4（轻量、无第三方依赖）。"""
    lines: list[str] = []

    def add(name: str, value: float | int, labels: dict[str, str] | None = None, *, help_text: str = "", mtype: str = "gauge") -> None:
        if help_text:
            lines.append(f"# HELP {name} {help_text}")
            lines.append(f"# TYPE {name} {mtype}")
        label_text = ""
        if labels:
            encoded = []
            for key, raw in labels.items():
                val = str(raw).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
                encoded.append(f'{key}="{val}"')
            label_text = "{" + ",".join(encoded) + "}"
        lines.append(f"{name}{label_text} {value}")

    add("citydomain_uptime_seconds", snapshot.get("uptimeSeconds", 0), help_text="Process uptime in seconds")
    add("citydomain_requests_total", snapshot.get("requestCount", 0), help_text="Total HTTP requests handled", mtype="counter")
    for status, count in (snapshot.get("statusCounts") or {}).items():
        add("citydomain_requests_by_status_total", count, {"status": status}, help_text="HTTP responses by status code", mtype="counter")
    for method, count in (snapshot.get("methodCounts") or {}).items():
        add("citydomain_requests_by_method_total", count, {"method": method}, help_text="HTTP responses by method", mtype="counter")
    for item in snapshot.get("topPaths") or []:
        add("citydomain_requests_by_path_total", item.get("count", 0), {"path": item.get("path", "")}, help_text="Top HTTP request paths", mtype="counter")
    add("citydomain_auth_failures_total", snapshot.get("authFailures", 0), help_text="Rejected API authentication attempts", mtype="counter")
    add("citydomain_rate_limited_total", snapshot.get("rateLimited", 0), help_text="Rate-limited requests", mtype="counter")
    add("citydomain_duration_ms_total", snapshot.get("durationMsTotal", 0), help_text="Accumulated request duration in ms", mtype="counter")
    for component, guard in (snapshot.get("llmCircuit") or {}).items():
        if not isinstance(guard, dict):
            continue
        for model, state in (guard.get("models") or {}).items():
            labels = {"component": str(component), "model": str(model)}
            add("citydomain_llm_failures_total", state.get("failureCount", 0), labels, help_text="LLM call failures", mtype="counter")
            add("citydomain_llm_success_total", state.get("successCount", 0), labels, help_text="LLM call successes", mtype="counter")
            add("citydomain_llm_fallback_used_total", state.get("fallbackUsed", 0), labels, help_text="LLM fallback model uses", mtype="counter")
            add("citydomain_llm_circuit_open", 1 if state.get("state") == "open" else 0, labels, help_text="1 if LLM circuit is open")
    return "\n".join(lines) + "\n"
