# Agent 升级收尾（阶段 31）：Prometheus 文本指标 + 最终回归

> 接阶段 30（`61f9dc6`：LLM 熔断/重试/fallback）。本阶段补 Prometheus 文本暴露并做最终回归，
> 作为三步路线（自主工具/行动 → 租约/恢复/记忆 → 独立校验/安全/评测）的收尾。

## 1. `/metrics/prometheus`（Prometheus text exposition v0.0.4）

- `backend/app/api/security.py::render_prometheus(snapshot)` 将 `/metrics` JSON 快照渲染为文本（无第三方依赖）；
- 新端点 `GET /metrics/prometheus`（`text/plain; version=0.0.4; charset=utf-8`）；
- 中间件将 `/metrics` 及 `/metrics/*` 都归为 **admin** 角色（启用 API_AUTH 时）；默认关闭 auth 时可直接访问；
- 暴露指标：
  - `citydomain_uptime_seconds`、`citydomain_requests_total`（counter）；
  - `citydomain_requests_by_status_total{status}`、`citydomain_requests_by_method_total{method}`、`citydomain_requests_by_path_total{path}`；
  - `citydomain_auth_failures_total`、`citydomain_rate_limited_total`、`citydomain_duration_ms_total`；
  - LLM 熔断：`citydomain_llm_failures_total{component,model}`、`citydomain_llm_success_total`、`citydomain_llm_fallback_used_total`、`citydomain_llm_circuit_open`（1/0）；
- 更新 `tests/api/test_api_security_metrics.py` 既有断言：文本格式/核心 metric 存在、启用 auth 时 write 角色访问 `/metrics/prometheus` 403、admin 200；
- 限制：进程内计数，多 worker 各自独立；无持久化/告警/直方图；不是完整 OpenTelemetry tracing。

## 2. 最终回归（最新代码）

- 后端 Ruff 通过；全量 pytest：**308 passed, 1 skipped, 2088 warnings（24.48 s）**；
- 真实 DeepSeek Agent 金标集：**11/11 PASS，passRate 1.0，30.94 s**（MOCK 数据模式）；报告 `backend/eval/agent_loop_eval_report.json`；
- 前端（上一轮已通过，未改前端本阶段）：typecheck / lint 0 warnings / 10 tests / build 通过（JS 1,454.61 kB / gzip 495.41 kB）；
- 重启最新服务（后端 job `pwsh-a4c3020b6ae04747`，前端 job `pwsh-b630650d88424360`）：
  - `e2e-hello.mjs` **ALL GOOD**；
  - `e2e-mock.mjs` **ALL GOOD**（MOCK 数据完整流程 + candidate/whatif/reload；覆盖-only `task_e7149e4d53224158`）；
  - `e2e-henan-auto.mjs` 本次失败：公共 `api.openstreetmap.org` 3 次请求均 `ConnectTimeout`（约 21:55–21:56），任务 `task_387ef7dc136c4a15` 按设计显式 `FAILED`，**没有回退 MOCK**；这是外部网络不可达，不是本轮代码回归（此前成功 REAL 记录 `task_a1f8a8da33264959` 仍在 SQLite）。

## 3. 三步路线完成情况

| 路线步 | 内容 | 提交/证据 |
|---|---|---|
| 第 1 步 | 直接 Region Skill + cancel/retry/export/audit 行动工具 + 权限门 + 轻量自检反思 + 金标评测 | `799d89c`；329? 不——全套测试当时 292，见阶段24–25文档 |
| 第 2 步 | 任务租约/心跳 + 多实例安全回收 + 节点 checkpoint 断点续跑 + 匿名 userId 长期记忆 | `49ebb6e`, `0d94c3e` |
| 第 3 步 | 独立语义 verifier + 工具输出注入筛查 + 11 项金标评测 + API Key/RBAC/限流 + `/metrics` + LLM 熔断/重试/fallback + Prometheus 文本 | `382bdc1`, `2613d37`, `61f9dc6`, 本阶段 |

> 说明：表中第 1 步测试数当时为 292；经阶段 26–31 增补，现全量 308 passed / 1 skipped。

## 4. 如实保留的限制（不属于本轮已解决）

- 真实河南 E2E 依赖公共 OSM API；当前网络 ConnectTimeout 时显式失败，无 MOCK 回退；此前真实成功记录仍可作为证据；
- 认证只有静态 read/write/admin token（默认关闭），没有用户账号/OAuth/OIDC/多租户；限流、指标、熔断状态都在单进程内，不是分布式/持久化/告警系统；
- `RequestParser`/`ExplanationGenerator`/`AnswerVerifier` 未接入统一 LLMGuard/fallback（门面与工具循环已接入）；fallback 仅同 provider；
- verifier 与主回答同为 DeepSeek（独立 call 但不是跨模型）；注入筛查是正则启发式；
- checkpoint 恢复仅线性尾段/同版本；长期记忆尚未自动作用于确定性参数解析；
- 大量生产化项（CI、容器、日志聚合/追踪、压测、密钥管理、监管/合规）仍需后续。
