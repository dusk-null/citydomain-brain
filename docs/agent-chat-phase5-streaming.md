# 阶段 5：`/agent/chat/stream` 流式进度 + 前端流式消费

> 阶段 1–4 见 [agent-chat-phase1.md](agent-chat-phase1.md)、[agent-chat-phase2.md](agent-chat-phase2.md)、[agent-chat-phase3-frontend.md](agent-chat-phase3-frontend.md)、[agent-chat-phase4-audit-postvalidation.md](agent-chat-phase4-audit-postvalidation.md)。
> 本阶段是**事件级流式**：LangGraph 每完成一个节点立即推送轻量 `agent_progress`，最后推送完整 `agent_result`；前端逐节点显示进度，最终结果仍一次性进入既有 store。**不是 token 级 LLM 文本流**（仍未实现，见 §7）。任务状态/进度仍走既有 `/tasks/{id}/events` 任务 SSE，未改任务事件注册表。

## 1. 新接口：`POST /api/v1/agent/chat/stream`

- 请求体：**与 `/agent/chat` 完全相同** `AgentChatRequest`（`sessionId`、`message`、`context`、`confirm:true`、`dataMode` 等；Pydantic 校验同一套）。校验失败（422）在建立流之前按普通 JSON envelope 返回。
- 成功响应：`200`，`Content-Type: text/event-stream; charset=utf-8`，headers `Cache-Control: no-cache, no-transform` / `Connection: keep-alive` / `X-Accel-Buffering: no`。
- 同步 `/agent/chat` **保留**（脚本/兼容/测试）；其返回值与流式 `agent_result` 的 data 相同。**前端主流程自阶段 5 起使用 `/agent/chat/stream`**。
- 一次流只服务一个 turn：发送完 `agent_result`（或 `agent_error`）即关闭；不支持 Last-Event-ID 重放，不写事件存储；`agent_result` 本身已包含全部 `uiEvents/skillCalls/taskCreated/...`。

### 1.1 SSE 事件（`AGENT_CHAT_STREAM_EVENTS`，后端常量 + 前端常量 + 契约测试三处同步）

| event | data（Pydantic schema） | 说明 |
|---|---|---|
| `agent_progress` | `AgentChatProgressEvent {sessionId?, turnId?, node, status}` | 先发 `node="start", status="started"`；之后每个 LangGraph 节点完成发 `node=<parse_intent/extract_parameters/resolve_region_intent/resolve_parameters/validate_parameters/check_clarification/plan_capabilities/execute_tools>, status="completed"`。**轻量**：不含 GeoJSON、证据、原始 LLM 输出；不伪造 `task_created` |
| `agent_result` | 完整 `AgentChatResponse`（同 `/agent/chat` 的 `data`） | 流最后一个事件；之后流关闭。包含 `reply/uiEvents/skillCalls/taskCreated/plannedSkills/capabilityPlan/workflow/draft/...` |
| `agent_error` | `AgentChatStreamError {sessionId?, turnId?, code, message}` | 仅执行异常时替代 `agent_result`；`code=AGENT_EXECUTION_FAILED`，不伪装成功、不调用/伪造任务创建；后端记录日志 |

示例（真实流式请求，session `stream_live_smoke`；毫秒/秒时间取自实际日志）：

```text
event: agent_progress
data: {"sessionId":"stream_live_smoke","turnId":"turn_…","node":"start","status":"started"}

event: agent_progress
data: {"sessionId":"stream_live_smoke","turnId":"turn_…","node":"parse_intent","status":"completed"}

event: agent_progress
data: {"sessionId":"stream_live_smoke","turnId":"turn_…","node":"extract_parameters","status":"completed"}

… resolve_region_intent → resolve_parameters → validate_parameters → check_clarification …

event: agent_result
data: {"sessionId":"stream_live_smoke","turnId":"turn_…","reply":"…","supported":true,"canConfirm":true,"taskCreated":null,"uiEvents":[…],"skillCalls":[…],"workflow":{"graph":"agent_conversation","nodes":[…8…]},"…":"…"}
```

实测正常行政区消息：`start` 约 0.02s → `parse_intent` 1.27s → `extract_parameters` 1.27s → `resolve_region_intent` 1.83s → 其余 1.83s → `agent_result` 1.83s（共 8 个事件）；确认轮会出现 `plan_capabilities`、`execute_tools` 进度并在 `agent_result` 携带 `taskCreated`。

### 1.2 契约与实现

- 后端常量：`app/application/agent_chat_service.py::AGENT_CHAT_STREAM_EVENTS = ("agent_progress","agent_result","agent_error")`；**本流是 `/agent/chat` 自有协议，不是任务 `EventPublisher` 的事件类型**（任务 SSE 注册表/事件序列化/任务 SSE 前端 parser 均未改）。
- 前端常量：`frontend/src/api/agent.ts::AGENT_CHAT_STREAM_EVENTS = ['agent_progress','agent_result','agent_error'] as const`。
- 契约测试：`backend/tests/api/test_agent_chat_stream.py::test_agent_chat_stream_event_names_match_frontend_contract` 读取前端 `agent.ts` 常量并与后端常量逐项比较；另有 Pydantic schema 校验进度/错误事件。
- 实现：`AgentChatService` 抽出 `_prepare_turn` / `_finalize_turn` 供同步与流式共用；`chat_stream` 用 `graph.stream(initial_state, stream_mode="updates")` 逐节点累积 State，逐节点 yield `agent_progress`；流结束调用 `_finalize_turn`（同一 session 草稿保存、同一 `AgentChatResponse.model_validate`）并 yield `agent_result`。`__` 内部通道跳过。异常捕获后 yield `agent_error`。
- 路由：`app/api/v1/agent.py::chat_with_agent_stream` 返回 `StreamingResponse`（同步生成器在线程池迭代）。
- 与任务的关系：确认轮在 `execute_tools` 节点内调用白名单 `task.create_analysis` → `TaskService.create_task` 后，任务立即进入后台队列；流随后发 `agent_result` 并关闭；之后进度/结果仍由任务 SSE `/tasks/{id}/events` 与 `/result` 提供。**客户端中途断开不会取消已创建的后台任务**（与既有任务 SSE 断开行为一致）。

## 2. 前端流式消费

### 2.1 API 层（`frontend/src/api/agent.ts`）

```ts
export const AGENT_CHAT_STREAM_EVENTS = ['agent_progress', 'agent_result', 'agent_error'] as const
export interface AgentChatProgress { sessionId?: string|null; turnId?: string|null; node: string; status: string }
export interface AgentChatStreamEvent { event: string; data: any }

export async function chatWithAgentStream(payload: AgentChatPayload, onEvent?: (e: AgentChatStreamEvent) => void): Promise<AgentChatResponse> {
  const response = await fetch('/api/v1/agent/chat/stream', {
    method: 'POST', headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
    body: JSON.stringify(payload),
  })
  if (!response.ok) throw new ApiError(body?.code || `HTTP_${response.status}`, body?.message || '…', …)
  if (!response.body) throw new ApiError('STREAM_UNSUPPORTED', '浏览器不支持流式响应或响应为空')
  const reader = response.body.getReader(); const decoder = new TextDecoder('utf-8')
  let buffer = ''; let finalResponse: AgentChatResponse | null = null
  while (true) {
    const { done, value } = await reader.read(); if (done) break
    buffer += decoder.decode(value, { stream: true })
    const parsed = parseSseBuffer(buffer); buffer = parsed.rest   // 复用既有 SSE 解析器（CRLF/多行 data/注释心跳）
    for (const raw of parsed.events) {
      const name = raw.event || 'message'; const data = JSON.parse(raw.data)
      if (name === 'agent_error') throw new ApiError(data.code, data.message, …)
      if (name === 'agent_result') finalResponse = data
      onEvent?.({ event: name, data })   // 未知事件透传不崩溃
    }
  }
  if (!finalResponse) throw new ApiError('STREAM_INCOMPLETE', 'Agent 流式响应未包含最终结果')
  return finalResponse
}
```

- 使用 `fetch` 流（`ReadableStream.getReader` + `TextDecoder` + `parseSseBuffer`），与 `taskStore` 消费任务 SSE 的模式一致；未新增前端依赖。
- HTTP 错误解析后端统一 JSON envelope → `ApiError`；`agent_error` → `ApiError`；不完整流 → `ApiError('STREAM_INCOMPLETE')`；非法 JSON → `ApiError('STREAM_INVALID_JSON')`；均被 `agentStore` catch 后显示错误，不创建任务。
- 未知事件名保留透传，不崩溃（向后兼容）。

### 2.2 Store / UI

- `agentStore.parsePrompt`：不再 `await chatWithAgent(payload)`，改为
  `await chatWithAgentStream(payload, evt => { if (evt.event==='agent_progress' && evt.data?.node) streamNode.value = String(evt.data.node) })`。
- `agentStore.startAnalysis`（`confirm:true`）同样使用 `chatWithAgentStream`；看到 `agent_result` 后仍按原逻辑：仅当 `resp.supported && resp.taskCreated` 才 `applyResponse(... preserveStarted:true)`、写 `startedTaskId/latestTask`，返回 taskId 供 `useStartAnalysis` 路由跳转。
- 新增 `streamNode: Ref<string|null>`、`streamStage: ComputedRef<string>`（节点中文文案：`parse_intent`→“正在理解你的需求…”；`resolve_region_intent`→“正在解析并定位区域…”；`plan_capabilities`→“正在规划白名单能力…”；`execute_tools`→“正在创建分析任务…” 等）；`parsePrompt`/`startAnalysis` 的 finally 中清空 `streamNode`。
- `ChatPanel.vue` typing 气泡改为 `v-if="agent.parsing || agent.starting"`，文案显示 `agent.streamStage`（普通解析轮尾部仍提示“未确认前不会创建任务”）；watch 依赖加入 `agent.starting` 与 `agent.streamStage`。
- 最终 `agent_result` 后的 `uiEvents/lastUiEvents/latestTask/AgentTaskCard` 等行为不变；`/agent/chat` 同步包 `chatWithAgent` 保留导出供兼容/降级用（前端主流程不再调用）。
- 流式 `agent_progress` 不驱动卡片；卡片仍由最终 `draft/clarifications/latestTask` 派生，避免中间状态误确认。

## 3. 改动文件（阶段 5）

新增：
- `backend/tests/api/test_agent_chat_stream.py`（3 项：普通流式进度/最终完整结果；确认轮复用会话/进度顺序/任务完成；前端事件名契约同步）
- `docs/agent-chat-phase5-streaming.md`（本文档）

修改：
- `backend/app/application/agent_chat_service.py`：抽 `_prepare_turn` / `_finalize_turn`；新增 `AGENT_CHAT_STREAM_EVENTS`、`chat_stream`（`graph.stream(stream_mode="updates")` + `_sse`）；同步 `chat()` 复用同一 helper
- `backend/app/api/v1/agent.py`：`POST /chat/stream` StreamingResponse 路由
- `backend/app/schemas/agent.py`：`AgentChatProgressEvent`、`AgentChatStreamError`
- `frontend/src/api/agent.ts`：`AGENT_CHAT_STREAM_EVENTS`、`AgentChatProgress`、`AgentChatStreamEvent`、`chatWithAgentStream`
- `frontend/src/stores/agent.ts`：parsePrompt/startAnalysis 改流式；`streamNode`/`streamStage` 与节点文案
- `frontend/src/components/chat/ChatPanel.vue`：typing 气泡显示流式阶段；watch 依赖
- README / 测试/开发报告 / 阶段 3 文档顶部迁移说明：前端主流程现走 `/agent/chat/stream`；后端计数 231→234
- `docs/screenshots/01–16`：E2E 重跑刷新（流式下最终 UI 行为一致）

> 未修改任务 SSE 事件注册表、`EventPublisher`、任务 SSE 前端 parser（`taskStore`）或任务 SSE 契约测试；`task_created` 仍是 `/agent/chat`（及流式 `agent_result`）的 uiEvent，不是任务 SSE 事件。

## 4. 测试与验证

```powershell
# backend
cd backend
.\.venv\Scripts\python.exe -m pytest tests/api/test_agent_chat_stream.py -q
.\.venv\Scripts\python.exe -m pytest tests -q
.\.venv\Scripts\python.exe -m ruff check app tests scripts\benchmark.py scripts\eval_agent_live.py

# frontend
cd ..\frontend
npm run typecheck && npm run lint && npm test && npm run build
node scripts/e2e-mock.mjs
node scripts/e2e-chat-regions.mjs
```

实测（2026-12-17，阶段 5 流式）：
- 后端 Ruff 通过；全量 **234 passed, 1 skipped, 917 warnings**（阶段 4 为 231；新增 3 项流式测试全部通过，无回归）。
- 新增测试：
  - 普通流式：事件序列 `agent_progress(start started)` + 6 个节点完成 + `agent_result`；进度事件不含 `geometry`；最终 `AgentChatResponse` 校验通过、`canConfirm=true`、`taskCreated=null`、`parseSource∈{LLM,RULE}`、含 `confirmation_required` uiEvent；
  - 确认流式：复用流式上一轮 session 草稿；进度出现 `check_clarification → plan_capabilities → execute_tools`；`agent_result` `taskCreated.taskId` 创建后 `wait_task` 为 `COMPLETED`，`parseSource=CONFIRMATION`、`plannedSkills=['task.create_analysis']`、含 `task_created` uiEvent；
  - 契约：前端 `AGENT_CHAT_STREAM_EVENTS` 与后端逐项一致；`AgentChatStreamError` schema 可通过。
- 前端：`typecheck` 通过、`lint` 0 warnings、`npm test` **10 passed**、`npm run build` 通过（770 modules；dist JS 1,447.52 kB / gzip 492.80 kB；CSS 65.40 kB / gzip 12.09 kB）。
- 真实流式冒烟（session `stream_live_smoke`，真实 DeepSeek+高德）：HTTP 200 `text/event-stream; charset=utf-8`；事件 `start→parse_intent→extract_parameters→resolve_region_intent→resolve_parameters→validate_parameters→check_clarification→agent_result`（8 个）；进度时间约 0.02s / 1.27s / 1.27s / 1.83s / 1.83s / 1.83s / 1.83s / 1.83s；最终 `canConfirm=true, parseSource=LLM, taskCreated=false`。
- **`e2e-mock.mjs` ALL GOOD（新流式前端，Chrome/AMap）**：行政区解析 3.14s → 确认卡 → 抽屉半径 1000m → 点击「开始分析」流式 confirm → `task_34d27a999d3f4a4f` COMPLETED（16 设施/65 候选/3 picked；`count=LLM_PARSED(3)`、`radius=USER_EXPLICIT(1000)`）→ 候选/What-if/道路懒加载 → “改成只分析现状”流式解析 → 确认 → `task_b4f92fb2dcc3462c` `SKIPPED_COVERAGE_ONLY`（无候选，覆盖/需求基线完整）→ 刷新恢复；截图 01–10 刷新。
- **`e2e-chat-regions.mjs` ALL GOOD**：A 地址+半径缺参→澄清卡→“开始分析”流式确认→`task_3341c1f5fec94fe1`（ADDRESS_BUFFER 3000m、count=0 USER_EXPLICIT、radius=800 APPLICATION_DEFAULT、无候选）；B 地图绘制自动同步→流式回执→仅现状确认→`task_87cadb47b16b421e`（源 GCJ02 纠偏、1.36 km²、无候选）；C 精确设置手动选区域→流式自动回执“已解析区域”，未建任务；截图 11–16 刷新。
- 阶段 3/4 已通过的 `e2e-real-chat`、`e2e-real-view` 与阶段 4 真实任务审计结果在本阶段无对应代码路径改动（streaming 只改变传输方式；任务执行/审计/后置校验未改），本轮未重复执行 REAL 浏览器 E2E（阶段 4 已通过；本阶段真实流式正常解析已验证）。

## 5. 已知限制 / 未完成项（目标仍 active）

- **不是 token 级流式**：只流式推送节点进度与最终完整结果；`reply` 文本不是逐 token 生成。若要 token-level，需要把 `RequestParser` / 解释生成的 `.invoke` 改为 `.astream` 并设计增量事件（当前结构化 JSON/LLM 输出不适合直接给用户拼接）。
- 流不持久化/不可重放：客户端断开后同一 turn 的进度无法续传；重新发送会再次解析（MCP 单 Worker 内存会话）。确认轮若在 `execute_tools` 已创建任务后断开，任务仍会后台执行（通过 `/tasks/{id}` 可查；但客户端可能未拿到 taskId）。
- 剩余 10 个数据/GIS/解释 Skills 仍未注册进 `SkillRegistry`；对话图仍 8 节点，尚未统一 `task/analysis → build_evidence → generate_explanation → post_validate`；任务/审计/后置校验仍由既有 17 节点任务图执行。
- 失败模式未完成：强制超时中断、通用重试/Token 耗时预算/工具循环上限/State 序列化失败兜底；`/agent/chat` 对话回合自身 LLM 审计未持久化（任务图审计已完成）。
- 前端仍无统一序列化的 `timeline` 消息数组；`postValidation/audit` 尚未在 UI 展示；单 Worker 内存 TaskStore/审计日志/会话草稿重启丢失不变。
