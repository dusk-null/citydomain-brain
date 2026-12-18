# Agent 升级第 3 步（阶段 29）：可选 API Key / 角色权限 / 限流 + 基础 /metrics

> 接阶段 28（`382bdc1`：语义 verifier、工具注入筛查、11 项评测）。本轮补安全与可观测性的第一批。

## 1. 可选 API 认证 + 角色权限

`Settings` 新增（默认关闭，兼容本地开发/现有 E2E）：

- `api_auth_enabled: bool = False`
- `api_read_token: str = ""`
- `api_write_token: str = ""`
- `api_admin_token: str = ""`

当 `API_AUTH_ENABLED=true`：

- 令牌通过 `Authorization: Bearer <token>` 或 `X-API-Key: <token>` 传入；
- 令牌比较使用 `secrets.compare_digest`；
- 角色等级 read < write < admin：
  - read：GET/HEAD（例如 `/api/v1/agent/skills`、任务查询/结果/审计）；
  - write：POST/PUT/PATCH（对话、区域绘制、创建分析任务、取消/重试等）；
  - admin：DELETE 与 `/metrics`；admin token 同时拥有 read/write；
- 缺失/错误令牌 → `401 AUTH_REQUIRED`（带 `WWW-Authenticate: Bearer`）；
- 角色不足 → `403 FORBIDDEN_ROLE`（details 给出 role/requiredRole）；
- `/health` 与 OPTIONS 永远免认证；`/health` 新增 `security` 字段（是否启用 auth、限流值、各角色 token 是否配置，不泄露 token）。

前端：`frontend/src/api/http.ts` 新增 `apiAuthHeaders()`，从 `VITE_API_TOKEN` 读取可选 token；
Axios 拦截器与 `/agent/chat/stream` 的 fetch 都带 `Authorization: Bearer ...`（未配置 VITE_API_TOKEN 时不带，兼容本地）。

## 2. 滑动窗口限流

`Settings.rate_limit_per_minute: int = 600`（0=关闭；测试 make_settings 默认 0 避免旧测试受影响）。

- `backend/app/api/security.py::SlidingWindowRateLimiter`：按 `(role/token or anon, client_host)` 分桶的 60 秒滑动窗口；
- 超限 → `429 RATE_LIMITED`，返回 `Retry-After` 与 `details.{limitPerMinute,retryAfterSeconds}`；
- `/health` / OPTIONS 豁免；401/403/429 也计入 metrics；
- 纯进程内（每 worker 独立），多实例时需要移到 Redis/网关统一限流（见限制）。

## 3. 基础 `/metrics`

`MetricsRegistry`（`backend/app/api/security.py`）+ `GET /metrics`（启用 auth 时要求 admin）：

- 返回：startedAt/uptimeSeconds/requestCount/statusCounts/methodCounts/topPaths(20)/durationMsTotal/avgDurationMs/authFailures/rateLimited；
- 额外：service/version、store 统计（regions/tasks/events 等计数）、recovery 统计；
- 仅聚合计数，不含业务数据/密钥；本轮 JSON 格式，不是 Prometheus exposition 格式，无持久化/无告警。

## 4. 验证

- 新增 `tests/api/test_api_security_metrics.py`（3 项）：
  1. auth 默认关闭时 `/metrics` 可读，health 报告 security 字段；
  2. auth 开启：无 token/错误 token 401；read 可 GET 不可 POST（403 requiredRole=write）；write 可 POST 不可 `/metrics`（403 requiredRole=admin）；admin 可 `/metrics`/可写；
  3. `rate_limit_per_minute=3`：第 4 次 429 RATE_LIMITED + Retry-After；health 免限流。
- 后端全量：**305 passed, 1 skipped, 2088 warnings（24.47 s）**（阶段 28 302 + 3 项安全测试），Ruff 通过；
- 前端：typecheck / lint 0 warnings / 10 tests / build 通过（JS 1,454.61 kB / gzip 495.41 kB）；
- 真实 LLM 金标集：**11/11 PASS，32.03 s**（安全中间件默认关闭下复跑，仍通过）。

## 5. 本轮未完成 / 后续

- LLM 熔断/退避/多模型路由、监控告警、Prometheus 格式、指标持久化/追踪（OpenTelemetry）仍待做；
- 认证仍是静态 token/RBAC 角色，不是用户账号/OAuth/OIDC/租户隔离；token 存于环境变量；
- 限流是进程内，不是分布式；没有按接口/用户细粒度配额；
- 本地默认关闭 auth，是生产可选开关；生产部署需显式启用并配置令牌/网关；
- 跨模型/规则 verifier、生产 CI/容器部署、真实 E2E 重跑、记忆自动应用于确定性参数等仍未完成。

## 6. 涉及文件

新增：
- `backend/app/api/security.py`（ApiSecurityMiddleware、MetricsRegistry、SlidingWindowRateLimiter）
- `backend/tests/api/test_api_security_metrics.py`
- `docs/agent-step29-api-security-metrics.md`

修改：
- `backend/app/core/config.py`：api_auth_enabled/api_read_token/api_write_token/api_admin_token/rate_limit_per_minute
- `backend/app/main.py`：注册中间件、`/metrics`、/health security 字段
- `backend/tests/conftest.py`：测试默认 rate_limit_per_minute=0
- `frontend/src/api/http.ts`、`frontend/src/api/agent.ts`：VITE_API_TOKEN 可选 Authorization（Axios + SSE fetch）
- README / 开发 / 测试 / 最终报告：302→305、2088 warnings、阶段 29 说明
- `backend/eval/agent_loop_eval_report.json`：复跑 11/11（32.03 s）
