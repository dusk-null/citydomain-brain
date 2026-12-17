# 阶段 6：对话失败模式、上限与预算（`/agent/chat` 与 `/agent/chat/stream`）

> 阶段 1–5 见 [agent-chat-phase1.md](agent-chat-phase1.md)、[agent-chat-phase2.md](agent-chat-phase2.md)、[agent-chat-phase3-frontend.md](agent-chat-phase3-frontend.md)、[agent-chat-phase4-audit-postvalidation.md](agent-chat-phase4-audit-postvalidation.md)、[agent-chat-phase5-streaming.md](agent-chat-phase5-streaming.md)。
> 本阶段为对话图增加**协作式耗时/Token/工具调用/澄清轮次上限与非法 State 兜底**；不改变“普通消息不创建任务、只有确认且校验通过才经白名单 `task.create_analysis` 建任务”的语义，也不改任务执行图/任务 SSE。

## 1. 配置项（`backend/app/core/config.py`；可经 `.env` 覆盖）

| 配置 | 默认 | 作用 |
|---|---|---|
| `AGENT_TURN_TIMEOUT_SECONDS` | `60.0` | 单轮对话耗时预算。`_prepare_turn` 记录 `turn_started_monotonic` + `deadline_monotonic`；对话图每个节点开始时、以及 `parse_intent` 的 LLM 返回后、`execute_tools` 调 Skill 前检查；超限抛 `AgentBudgetExceeded(code="AGENT_TIME_BUDGET_EXCEEDED")` |
| `AGENT_MAX_TOKENS_PER_TURN` | `8000` | 单轮 LLM token 预算（使用 `RequestParser` 返回的 `token_usage` 的 `total_tokens`，缺省用 input+output）。`parse_intent` 在 LLM 返回后立即校验；超限不采用结果、不进入后续节点；`code="AGENT_TOKEN_BUDGET_EXCEEDED"` |
| `AGENT_MAX_TOOL_CALLS` | `4` | 单轮 `execute_tools` 调用工具次数上限（`tool_calls_used` 状态；当前无环对话图每轮最多 1 次 `task.create_analysis`，这是未来多工具/循环的兜底）。达到上限不调用 Skill，`code="TOOL_CALL_LIMIT_EXCEEDED"`，不创建任务 |
| `AGENT_MAX_CLARIFICATION_ROUNDS` | `6` | 同一会话连续“等待澄清/缺区域”的回合上限。`AgentChatService` 记录 `clarificationRounds`（等待澄清的 supported 回合 +1，成功非澄清回合重置 0）；下一普通消息轮若 `previous >= limit`，在运行对话图前直接返回 `CLARIFICATION_LIMIT_EXCEEDED`（不调用 LLM/区域 Skill、不建任务）。确认动作（`confirm:true` 或确认文本）**不受该 pre-check 限制**，用户手动补齐后仍可确认；否则进入 `check_clarification` 的正常校验 |

> 以上预算在 `AgentChatResponse.budget` 中可见（见 §2）；超限时**不伪造 taskCreated**。

## 2. 响应新增 `budget` 字段（`AgentChatResponse.budget: dict`，向后兼容默认 `{}`）

```json
{
  "budget": {
    "elapsedMs": 1832.4,
    "maxElapsedSeconds": 60.0,
    "tokenUsage": {"input_tokens": 2322, "output_tokens": 88, "total_tokens": 2410},
    "maxTokensPerTurn": 8000,
    "toolCallsUsed": 0,
    "maxToolCalls": 4,
    "clarificationRounds": 0,
    "maxClarificationRounds": 6
  }
}
```

- 普通轮：`elapsedMs` 覆盖 `_prepare_turn`→最终响应构造的耗时；`tokenUsage` 来自本轮 `parse_intent` 的 LLM 调用（确认轮/规则回退时为空 `{}`）。
- 失败响应额外有 `budget.errorCode`（如 `AGENT_TOKEN_BUDGET_EXCEEDED`）。
- 前端 `AgentChatResponse.budget?: Record<string, any>` 已加类型；UI 本轮未新增预算面板（数据可由后续展示）。

## 3. 失败模式矩阵（本阶段覆盖）

| 场景 | 同步 `/agent/chat` 行为 | 流式 `/agent/chat/stream` 行为 | 是否创建任务 |
|---|---|---|---|
| LLM 超时/非法结构化 JSON（重试耗尽） | `RequestParser` 已在阶段 4 有限重试（默认 2 次）；失败回退规则并披露 `warning`/审计 | 同左（graph 内同一节点） | 普通解析不创建；后续仍需确认 |
| 耗时预算超限 | `supported=false`、`uiEvents` 含 `error_card{code:"AGENT_TIME_BUDGET_EXCEEDED"}`、`reply/warnings` 明示、`budget.errorCode`、`taskCreated=null` | 已发过 `agent_progress` 后发 **`agent_error{code:"AGENT_TIME_BUDGET_EXCEEDED"}`**，不发 `agent_result`；无 `task_created` | 否（节点边界/execute_tools 调用前终止，不会在预算超限后继续建任务） |
| Token 预算超限 | `supported=false` + `error_card{code:"AGENT_TOKEN_BUDGET_EXCEEDED"}`，不采用 LLM 结果、不进入区域/参数流程 | `agent_error{code:"AGENT_TOKEN_BUDGET_EXCEEDED"}` | 否 |
| 澄清轮次达到上限（连续缺参/缺区域） | 下一普通轮直接 `supported=false` + `error_card{code:"CLARIFICATION_LIMIT_EXCEEDED"}`；不调用 LLM/区域；可手动补齐后 `confirm:true` 或新会话 | `agent_error{code:"CLARIFICATION_LIMIT_EXCEEDED"}`（不发送 result） | 普通轮否；用户手动补齐后的确认轮按正常链路校验/创建 |
| 工具调用次数达到上限 | `execute_tools` 不调 Skill，`error_card{code:"TOOL_CALL_LIMIT_EXCEEDED"}`，`next_action=task_failed`，`skillCalls` 无 `task.create_analysis`，`taskCreated=null` | 同 graph（`agent_result` 内 `error_card`；支持正常确认响应结构；`taskCreated=null`） | 否 |
| `task.create_analysis`/`TaskService.create_task` 抛错 | 既有阶段 2：`SkillResult FAILED` → `error_card`（如 `TASK_CREATE_FAILED`）+ `taskCreated=null`，不伪装成功 | 同左（最终 `agent_result` 携带失败；不会出现 `task_created`） | 否 |
| 执行异常（未预期，非预算） | `supported=false` + `error_card{code:"AGENT_EXECUTION_FAILED"}`、`reply` 明示“未完成解析/确认；未确认前不会创建任务” | **`agent_error{code:"AGENT_EXECUTION_FAILED"}`**，不发 result；后端 logger.exception | 否（异常前若已成功建任务则另说明，见 §5 限制） |
| 非法 State（不可 JSON 序列化 / 最终响应 schema 校验失败） | 捕获异常 → `supported=false` + `error_card{code:"AGENT_STATE_INVALID"}`；若异常前 `final.task_created` 已存在则保留该 `taskCreated` + `task_created` uiEvent，并提示前往任务页（不丢已真实创建的任务） | **`agent_error{code:"AGENT_STATE_INVALID"}`**，不发 result | 无；若已有真实 taskCreated 则响应保留它 |
| 流式 HTTP/参数校验失败 | — | 建流前仍是普通 JSON envelope（FastAPI 422/业务错误），不会返回 SSE | 否 |
| 未知/新增 SSE 事件 | — | 前端 `chatWithAgentStream` 透传 `onEvent`，不崩溃；最终必须有 `agent_result`，否则 `ApiError("STREAM_INCOMPLETE")` | — |
| `agent_error` | — | 前端转 `ApiError` → store catch → 错误气泡（`需求解析失败：…` 或 `创建分析任务失败：…`），不写 `latestTask`、不路由 | 否 |

### 3.1 具体实现点

- 新模块 `backend/app/agent/conversation/budget.py`：`AgentBudgetExceeded(code,message)`、`check_time_budget(state)`、`check_token_budget(usage,limit)`、`token_total`。
- `AgentConversationState` 新增可 JSON 序列化字段：`turn_started_monotonic: float`、`deadline_monotonic: float|None`、`token_usage: dict|None`、`tool_calls_used: int`。
- `ConversationNodes`：
  - 每个节点入口 `check_time_budget(state)`（无环图无循环，仍每节点检查协作式截止时间）；
  - `parse_intent`：`outcome.token_usage` 写 `token_usage`；`check_token_budget` 在 LLM 后、参数/区域处理前；LLM 超预算直接异常；
  - `execute_tools`：先检查耗时；读取 `agent_max_tool_calls` 与 `tool_calls_used`；达到上限返回 `TOOL_CALL_LIMIT_EXCEEDED` error_card；每次调用 `task.create_analysis` 后 `tool_calls_used += 1`；成功/失败响应都带 `tool_calls_used`；
  - **只返回白名单 Skill 结果**：工具上限/预算失败均不绕过 Registry，不调用 GIS/LLM。
- `AgentChatService`：
  - `_save_session` 增加 `clarificationRounds`（`_finalize_turn` 计算：`awaiting_clarification` +1，否则 0；不支持/错误回合不覆盖草稿也不重置）；
  - `_prepare_turn` 记录 `started_monotonic`、`deadline_monotonic`、`previous_clarification_rounds`，初始 State 设预算字段；
  - `_finalize_turn` 写 `budget` 摘要；
  - `_precheck_budget`：澄清轮次上限（确认轮绕过）；
  - `_error_response(prepared,code,message,task_created?)`：构造可被 `AgentChatResponse` 校验的显式失败响应（`error_card` + `agent_text`、supported、taskCreated 只在真实存在时设置）；
  - `chat()`：捕获 `AgentBudgetExceeded`、执行异常、`json.dumps(final)`/`_finalize_turn` 异常（`AGENT_STATE_INVALID`）；保留已真实创建的 taskCreated（如存在）；
  - `chat_stream()`：precheck 失败→`agent_error`；流迭代中捕获预算异常/其他异常→`agent_error`；所有状态在最终 yield 前 `json.dumps` + `_finalize_turn` 校验，失败→`agent_error AGENT_STATE_INVALID`；永不发送伪造 `agent_result`。
- 说明：`agent_error` 仍属阶段 5 的对话流自有事件协议，**不是任务 SSE 事件**；任务 SSE 注册表/前端 parser 未变。

## 4. 改动文件（阶段 6）

新增：
- `backend/app/agent/conversation/budget.py`
- `backend/tests/api/test_agent_chat_failures.py`（6 项）
- `docs/agent-chat-phase6-failure-modes.md`（本文档）

修改：
- `backend/app/agent/conversation/state.py`：4 个预算字段
- `backend/app/agent/conversation/nodes.py`：节点入口耗时检查、Token 预算、工具调用上限、`token_usage`/`tool_calls_used` 状态
- `backend/app/core/config.py`：4 个预算/上限配置
- `backend/app/application/agent_chat_service.py`：会话澄清轮次、预算预检、失败响应、同步/流式异常与非法 State 兜底、`budget` 响应
- `backend/app/schemas/agent.py`：`AgentChatResponse.budget`
- `frontend/src/api/agent.ts`：`budget?: Record<string, any>` 类型（仅类型；未改运行逻辑）
- README / 开发/测试报告：计数 234→240、阶段 6 说明

> 前端本轮运行代码仅新增可选类型字段；已跑 typecheck/lint 通过。阶段 5 的 `e2e-mock` 在阶段 6 后端上重跑通过（见 §5；任务号刷新）。

## 5. 测试与验证

```powershell
cd backend
.\.venv\Scripts\python.exe -m ruff check app tests scripts\benchmark.py scripts\eval_agent_live.py
.\.venv\Scripts\python.exe -m pytest tests/api/test_agent_chat_failures.py -q
.\.venv\Scripts\python.exe -m pytest tests -q
cd ..\frontend
npm run typecheck && npm run lint
node scripts/e2e-mock.mjs
```

实测（2026-12-17，阶段 6）：
- Ruff `All checks passed!`；后端全量 **240 passed, 1 skipped, 951 warnings**（阶段 5 为 234；新增 6 项失败模式测试全部通过，既有 234 项无回归）。
- 新增 6 项（`tests/api/test_agent_chat_failures.py`）：
  1. **澄清轮次上限**：`agent_max_clarification_rounds=2`；前两轮缺 `newFacilityCount` 各返回澄清（`budget.clarificationRounds=1/2`），第三轮同会话直接 `supported=false` + `error_card CLARIFICATION_LIMIT_EXCEEDED`、无任务；随后 `confirm:true` + context 手动补 `newFacilityCount=0`（USER_EXPLICIT）绕过 precheck，成功 `taskCreated` + `task_created` uiEvent；
  2. **Token 预算**：stub `token_usage.total_tokens=100`、预算 50 → `supported=false`、`error_card AGENT_TOKEN_BUDGET_EXCEEDED`、`taskCreated=null`、`budget.maxTokensPerTurn=50`；
  3. **耗时预算**：stub parser sleep 0.12s、`agent_turn_timeout_seconds=0.05` → `error_card AGENT_TIME_BUDGET_EXCEEDED`、`regionResolved=null`、`taskCreated=null`；
  4. **工具调用上限**：`agent_max_tool_calls=0` 后确认 → `error_card TOOL_CALL_LIMIT_EXCEEDED`、`skillCalls` 无 `task.create_analysis`、`taskCreated=null`、`budget.toolCallsUsed=0`；
  5. **非法 State**：monkeypatch `graph.invoke` 返回含 `object()` 的非法 State → HTTP 200、`supported=false`、`error_card AGENT_STATE_INVALID`、`taskCreated=null`（不伪装成功）；
  6. **流式失败事件**：token 超限 → 事件末尾 `agent_error{code:"AGENT_TOKEN_BUDGET_EXCEEDED"}` 且无 `agent_result`；monkeypatch `graph.stream` 抛 RuntimeError → `agent_error{code:"AGENT_EXECUTION_FAILED"}` 且无 `agent_result`；两错误均通过 `AgentChatStreamError` schema。
- 前端 `npm run typecheck` 通过、`npm run lint` 0 warnings（本轮未改运行逻辑；阶段 5 的 npm test 10 项/build 通过仍有效）。
- **E2E-MOCK 重跑 ALL GOOD（阶段 6 后端 + 阶段 5 流式前端）**：行政区流式解析 3.14s → 确认卡 → 改半径 1000m → 确认建任务 `task_9c9bb7ecb0c74e0e` COMPLETED（16 设施/65 候选/3 picked；`count=LLM_PARSED(3)`、`radius=USER_EXPLICIT(1000)`）→ 候选/What-if/数据质量/道路懒加载 → “改成只分析现状” → `task_47964ff9243a4fec` `SKIPPED_COVERAGE_ONLY`（无候选）→ 刷新恢复；截图 01–10 刷新（本轮 E2E 任务号已更新）。
- 阶段 4/5 既有：真实任务审计/后置校验、真实流式 8 事件与 `e2e-chat-regions`/`e2e-real-chat` 已分别通过；本轮后端仅新增预算/澄清/异常分支，未改任务执行/审计路径；`e2e-chat-regions` 未在本轮重跑。

## 6. 未完成项 / 明确限制（目标保持 active）

- **耗时预算为协作式节点边界检查**：不会强行中断已经发出的单次 LLM/高德 HTTP 请求（单次调用仍受 `DEEPSEEK_TIMEOUT_SECONDS`/`AMAP_TIMEOUT_SECONDS` 约束）；若一次调用在预算超限后仍返回，节点会在采用结果/调用工具前终止并报 `AGENT_TIME_BUDGET_EXCEEDED`。无异步任务取消/强制 kill。
- Token 预算只统计对话 `parse_intent` 的 LLM 用量（当前对话图只有这一次 LLM 调用；任务图解析/解释有各自审计但不计入对话预算）。无 session 级累计 Token 预算。
- `AGENT_MAX_TOOL_CALLS` 为未来多工具/循环兜底；当前对话图固定 8 节点无环、每轮最多执行 1 个 `task.create_analysis`。
- 非法 State 测试通过 monkeypatch `graph.invoke` 覆盖；流式 `AGENT_STATE_INVALID` 分支未单独写测试（同步分支已测；流式预算/执行异常已测）。若在 `execute_tools` 内任务创建成功但之后节点返回状态非法，同步响应保留 `taskCreated`；流式仅发 `agent_error`、不携带 taskId（客户端需查任务列表/重试风险，属已知边界）。
- 其余 10 个数据/GIS/解释 Skills 仍未注册进白名单；对话图仍 8 节点，未统一 `task/analysis → evidence → explanation → post_validate`（任务执行仍由既有 17 节点图完成）。
- 未做：token 级 LLM 流式文本、对话回合级 LLM 审计持久化、前端展示 `postValidation/audit/budget` 面板、统一序列化 `timeline` 消息数组；单 Worker 内存 TaskStore/审计/会话草稿重启丢失不变。
- 阶段 5 遗留：流不可重放；确认轮若在 `execute_tools` 已创建任务后断开，可能未拿到 taskId（任务仍后台执行）。
