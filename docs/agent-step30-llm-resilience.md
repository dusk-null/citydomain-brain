# Agent 升级第 3 步（阶段 30）：LLM 熔断 / 有限重试退避 / fallback 模型路由

> 接阶段 29（`2613d37`：可选 API Key/角色/限流/metrics）。本轮补 LLM 韧性：
> 每组件/每模型熔断、对连接/超时/限流类错误有限重试退避、可选 `DEEPSEEK_FALLBACK_MODEL` 回退；状态进 `/metrics`。

## 1. `app/agent/llm_resilience.py`

- `LLMGuard`：每组件持有（ConversationalGate、AgentToolLoop 各一个，测试隔离）：
  - 按模型维护 `consecutiveFailures / successCount / failureCount / openCount / fallbackUsed / openedUntil`；
  - `allow(model)`：closed 允许；连续失败达到阈值 → open（拒绝调用）；冷却 `llm_circuit_reset_seconds` 后 half-open 允许试探；成功闭合恢复，失败重新 open；
  - `snapshot()` 供 `/metrics` 查看（state=open/closed/attempting、openedForSeconds 等）。
- `run_with_llm_fallback(settings, guard, invoke)`：
  - 候选 `[deepseek_model]` + 可选 `deepseek_fallback_model`（同 base_url/key，模型名不同）；
  - 每个模型最多 `llm_max_attempts` 次（默认 2）；仅对 transient（连接/超时/服务/限流类）重试，指数退避 `llm_retry_backoff_seconds`（默认 0.5s）；`ValueError/TypeError/validation` 不重试；
  - 主模型失败/熔断后尝试 fallback；fallback 成功记录 `fallbackUsed`；全部不可用抛 `LLMCircuitOpenError`，由调用方走原有确定性/兜底逻辑（不伪造结果）；
- 配置字段（`Settings`）：
  - `deepseek_fallback_model: str = ""`
  - `llm_max_attempts: int = 2`
  - `llm_retry_backoff_seconds: float = 0.5`
  - `llm_circuit_fail_threshold: int = 3`
  - `llm_circuit_reset_seconds: float = 30.0`
- 已集成：
  - `ConversationalGate.decide`：LLM 调用走 guard/fallback；成功时 audit 增加 `model`（实际使用模型）与 `fallbackUsed`；所有候选失败时原有 except 返回 `UNCLEAR`（调用方回退确定性元回复/流程）；
  - `AgentToolLoop.run`：每次模型调用 `invoke_ai` 走 guard/fallback（`bind_tools` 后 `.invoke(messages)`）；audit 增加 `fallbackUsed`/实际 model；熔断/全部失败由 loop 原有异常路径返回 fallback 到确定性流程；
  - `/metrics` 新增 `llmCircuit.chatGate` 与 `llmCircuit.agentLoop` 的 guard snapshot。
- 未集成（如实）：`RequestParser`、`ExplanationGenerator`、`AnswerVerifier` 仍各自原有调用逻辑（parser 已有自身 2 次重试；verifier 异常 UNAVAILABLE 不阻断）；fallback 仅同 provider 同 base_url 的新模型名，不是跨厂商路由。

## 2. 测试（新增 3 项）

`tests/agent/test_llm_resilience.py`：

1. `LLMGuard` 两次失败 open；冷却后 half-open allow；成功闭合；transient 分类（ConnectionError transient / ValueError 不重试）；
2. `run_with_llm_fallback`：primary 2 次失败（attempts=2）→ fallback 成功；记录 failure/success/fallbackUsed；
3. `ConversationalGate`：primary 抛 ConnectionError，fallback 返回自然语言；audit.model=fallback-model、fallbackUsed=true；primary 达到阈值=1 后 open；第二次调用跳过 primary 直接 fallback，fallbackUsed 计数增加。

## 3. 验证

- 后端 Ruff 通过；全量 pytest：**308 passed, 1 skipped, 2088 warnings（25.96 s）**（阶段 29 305 + 3 项韧性测试）。
- 真实 LLM 金标集：**11/11 PASS，32.11 s**（主模型正常时无行为变化；verifier/memory 等上轮能力仍通过；`eval/agent_loop_eval_report.json` 更新）。
- 前端本轮无改动（上轮 checks/build 通过）。
- 未重跑真实外网 E2E。

## 4. 仍未完成（后续）

- Prometheus 格式指标/告警、指标持久化/OpenTelemetry；熔断状态跨 worker 共享/管理；
- 跨厂商多模型路由（不同 base_url / 不同供应商）、LLM 成本预算/速率配额、RequestParser/Explanation/Verifier 全量接入 guard；
- OAuth/OIDC/账号/多租户（当前仅静态 API token 角色）、分布式限流；
- CI/容器/生产部署、真实数据 E2E 重跑、跨模型 verifier、长期记忆自动应用于确定性参数解析；更大规模评测。
