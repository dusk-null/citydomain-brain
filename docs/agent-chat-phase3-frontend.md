# 阶段 3（前端迁移）：对话主入口切换到 `POST /api/v1/agent/chat`

> **阶段 5 更新**：前端主流程进一步改用 `POST /api/v1/agent/chat/stream`（逐节点 SSE 进度 + 最终完整 `AgentChatResponse`；数据结构/确认语义不变），见 [agent-chat-phase5-streaming.md](agent-chat-phase5-streaming.md)。本文档中“前端调用 `/agent/chat`”的同步描述为阶段 3 快照；同步接口仍保留。

> 阶段 1–2 的后端文档见 [agent-chat-phase1.md](agent-chat-phase1.md)、[agent-chat-phase2.md](agent-chat-phase2.md)。本阶段把既有 Vue 3 对话主入口从“前端调 `/agent/parse` + 前端自己拼 `/analyses`”迁移为“前端只调 `/agent/chat`（普通轮解析、确认轮 `confirm:true` 创建任务）”。旧 `/agent/parse` 仍保留为后端兼容入口，前端主流程已不再调用；旧 `/analyses` 前端 API 封装保留给脚本/兼容用途。
> 仍未实现：真正 token 级流式回复、后端其余数据/GIS Skill 与审计/后置校验（见 §6）；本阶段不做“假流式”。

## 1. 前端调用链变化

| 阶段 | 之前（阶段 2 及更早） | 现在（阶段 3） |
|---|---|---|
| 发送自然语言 | `agentStore.parsePrompt` → `POST /agent/parse` | `agentStore.parsePrompt` → `POST /agent/chat`，body `{sessionId, message, dataMode, currentRegionId?, context?}`，`confirm` 默认 false |
| 确认（按钮/文本） | `agentStore.startAnalysis` 前端组装 `region + analysisConfig + parsedParameters` → `POST /analyses` | `agentStore.startAnalysis` → `POST /agent/chat`，body `{sessionId, confirm:true, dataMode, context?}`（不传 message）；后端 `plan_capabilities → task.create_analysis → TaskService.create_task` |
| 任务 ID 获取 | 取 `/analyses` 返回的 `taskId` | 取 `/agent/chat` 返回的 `taskCreated.taskId`；没有 `taskCreated` 视为未成功（澄清/错误不导航） |
| 数据模式 | `/analyses` 的 dataMode | 普通轮与确认轮都随 `/agent/chat` 传 `dataMode`；确认轮以确认时的选择为准 |
| 参数来源 | 前端自行按 parameter.source 拆 `analysisConfig`/`parsedParameters` | 前端只回传 `context{regionId,parameters:{name:{value,source}}}`；由后端 `resolve_parameters` + `execute_tools` 拆分、保留来源 |
| 区域同步 | `/agent/parse` | `/agent/chat`（`parsePrompt('使用当前选中的区域', { silentUser:true, keepLastPrompt:true })`），后端回复同样进入对话 |
| 任务进度/结果 | 既有 `/tasks/:id`、SSE、候选、图层、结果接口 | 不变（本阶段未新增任务 SSE 事件） |

前端 `parseAgentMessage` 类型/函数仍保留在 `src/api/agent.ts`（旧接口兼容），但 `stores/agent.ts` 只导入 `chatWithAgent`。

## 2. API 类型与消息类型（`src/api/agent.ts`）

```ts
/** 前端统一的消息类型（对话主入口）：与 ChatPanel/卡片组件/assistant 文本气泡一一映射。 */
export type AgentUiMessageType = 'user' | 'agent_text' | 'region_card' | 'clarification_card' | 'task_card' | 'error_card'

export interface AgentUiEvent { type: AgentUiMessageType | string; data: Record<string, any> }

export interface AgentTaskCreated {
  taskId: string; status: string; createdAt: string; sessionId: string
  requestedDataMode: DataMode; progress: number | null
}

export interface AgentChatPayload {
  sessionId?: string; message?: string; currentRegionId?: string | null
  context?: AgentParseContext
  confirm?: boolean       // 确认按钮：true 时可不传 message
  dataMode?: DataMode
}

export interface AgentChatResponse {
  sessionId: string; turnId: string; reply: string; supported: boolean
  parseSource?: string | null; warning?: string | null; warnings?: string[]
  regionIntent?: AgentRegionIntent | null; regionResolved?: RegionRecord | null
  regionError?: AgentRegionError | null; needsRegion?: boolean
  parameters?: Record<string, ParameterValue>; parameterCatalog?: AgentParameterCatalogItem[]
  clarifications?: ClarificationField[]; needsClarification?: boolean; canConfirm?: boolean
  draft?: AgentDraftPayload | null; uiEvents?: AgentUiEvent[]; skillCalls?: AgentSkillCall[]
  workflow?: AgentChatWorkflow
  taskCreated?: AgentTaskCreated | null; plannedSkills?: string[]; capabilityPlan?: Record<string, any>
  updatedAt?: string
}

export function chatWithAgent(payload: AgentChatPayload): Promise<AgentChatResponse> {
  return apiPost<AgentChatResponse>('/agent/chat', payload)
}
```

### 2.1 消息类型 → 组件/仓库映射

| 消息类型 | 前端承载 | 说明 |
|---|---|---|
| `user` | `chat` store 的 `role=user` 气泡 | 用户发送的自然语言或确认文本 |
| `agent_text` | `chat` store 的 `role=assistant` 气泡（kind normal/info/region/clarification/result） | `resp.reply` / `uiEvents type=agent_text` 文本；确认成功/reply 为结果气泡 |
| `region_card` | `RegionConfirmCard.vue` + `draft.regionResolved` | `uiEvents region_resolved` → `draft.regionResolved` 后出现在对话流；显示区域名称/类型/来源/坐标/面积/顶点 +「开始分析/修改参数/重新选区域」 |
| `clarification_card` | `AgentClarificationCard.vue` + `clarifications` | `uiEvents clarification_required(scope=parameters)` 的字段；支持「只分析现状（0 家）」/数字补充；区域类澄清(scope=region) 以 agent_text 说明 |
| `task_card` | **新增 `AgentTaskCard.vue`** + `agent.latestTask` / `taskCreated`；任务过程 `TaskProgress.vue` | 显示 taskId / QUEUED→实时 taskStore 状态 / 请求数据模式 / 创建时间 /「查看任务进度」路由链接 |
| `error_card` | assistant 气泡 `kind=error` + composer `error` 提示（`chatWithAgent` 返回的 `uiEvents error_card` / 失败 reply） | 不创建任务、不伪装成功 |

`agentStore` 同时保存最近一轮 `lastUiEvents: AgentUiEvent[]`（来自 `/agent/chat` 的 `uiEvents`，用于后续 UI 状态对齐/调试）和 `latestTask: AgentTaskCreated | null`（来自 `taskCreated`，驱动 `task_card`）。当前阶段卡片仍以 `draft/clarifications/latestTask` 的状态驱动展示，`uiEvents` 与之一致并可在响应中被测试断言。

## 3. `agentStore` 关键改动（`src/stores/agent.ts`）

### 3.1 普通消息解析

```ts
const payload: AgentChatPayload = {
  sessionId: sessionId.value,
  message: trimmed,
  dataMode: dataMode.value,
  currentRegionId: options.currentRegionId ?? regionStore.current?.regionId ?? null,
  ...(context ? { context } : {}),
}
const resp = await chatWithAgent(payload)
lastUiEvents.value = resp.uiEvents ?? []
if (!resp.supported) { chat.addAssistant(resp.reply || '…', 'error'); return false }
applyResponse(resp, lastPrompt)       // 写 draft/regionResolved/parameters/clarifications/sessionId
chat.addAssistant(resp.reply, resp.needsClarification ? 'clarification' : resp.needsRegion ? 'info' : 'region')
if (resp.regionResolved) { regionStore.setCurrent(resp.regionResolved); mapStore.requestFit() }
else if (resp.needsRegion && regionStore.current) regionStore.clear()
```

`applyResponse(resp: AgentChatResponse, lastPrompt, { preserveStarted? })` 在普通轮把 `latestTask` 清空、写 `lastUiEvents`；确认轮用 `preserveStarted:true` 后由 `startAnalysis` 写入 `startedTaskId` 与 `latestTask`。

### 3.2 确认（按钮 / “开始分析”）

```ts
async function startAnalysis(): Promise<string | null> {
  const current = draft.value; const region = current?.regionResolved
  if (!current || !region || !canConfirm.value) return null
  if (starting.value) return null
  if (taskStore.isActive) { error.value = '当前任务仍在执行…'; return null }
  starting.value = true; error.value = null
  try {
    const resp = await chatWithAgent({
      sessionId: sessionId.value,
      confirm: true,                 // ← 不再前端拼 /analyses 或 analysisConfig/parsedParameters
      dataMode: dataMode.value,
      ...(context ? { context } : {}),
    })
    lastUiEvents.value = resp.uiEvents ?? []
    if (resp.supported && resp.taskCreated) {
      applyResponse(resp, previousLastPrompt, { preserveStarted: true })
      latestTask.value = resp.taskCreated
      if (draft.value) { draft.value.startedTaskId = resp.taskCreated.taskId; draftVersion.value++ }
      if (resp.reply) chat.addAssistant(resp.reply, 'result')
      return resp.taskCreated.taskId
    }
    if (resp.supported) applyResponse(resp, previousLastPrompt)
    const kind = resp.needsClarification ? 'clarification' : 'error'
    if (resp.reply) chat.addAssistant(resp.reply || '创建分析任务失败', kind)
    if (!resp.needsClarification) error.value = resp.reply || '创建分析任务失败'
    return null
  } catch (err) { error.value = apiErrorMessage(err); chat.addError(`创建分析任务失败：${error.value}`); return null }
  finally { starting.value = false }
}
```

`useStartAnalysis()`（`src/composables/useStartAnalysis.ts`）不变：`const taskId = await agentStore.startAnalysis(); if (taskId) router.push({ name:'task', params:{ taskId } })`。因此**只有后端返回 `taskCreated` 才会进入任务路由**；澄清/错误响应留在工作台，保留草稿。

`ChatComposer.vue`：
- 普通发送 → `agent.parsePrompt(text)`；成功后清空输入框。
- 文本“开始分析/开始/确认/执行…”拦截 → `useStartAnalysis().start()`；若当前 `!canConfirm` 只输出对话提示、不调用后端；否则进入确认路径。
- 按钮「开始分析」直接 `start()`；未确认前按钮 disabled，`send` 只解析。
- 数据模式下拉 `v-model="agent.dataMode"`，随普通轮/确认轮 payload 传给后端。

### 3.3 `AgentTaskCard.vue`（新增）

`src/components/chat/AgentTaskCard.vue`：`v-if="agent.latestTask"` 渲染 `task_card`，内容：
- `taskId`、`requestedDataMode`（若 `taskStore.taskId` 相同展示实时 `task.status/effectiveDataMode`）、创建时间；
- 说明“由白名单工具 `task.create_analysis` 创建异步任务；阶段进度由任务 SSE 推送，结果就绪后右侧面板自动加载”；
- `RouterLink → /tasks/:taskId` 「查看任务进度」。
`ChatPanel.vue` 在 `RegionConfirmCard`、`AgentClarificationCard` 之后渲染 `<AgentTaskCard v-if="agent.latestTask" />`；任务进入 `/tasks/:id` 后左侧 `TaskProgress.vue` 仍显示阶段/事件/取消，右侧结果区照旧自动加载。

## 4. `regionStore → 地图` 联动关键代码（本阶段沿用并验证）

```ts
// stores/agent.ts（/agent/chat 返回 regionResolved 后）
regionStore.setCurrent(resp.regionResolved)  // 地图区域真源
mapStore.requestFit()                         // 同区域追问修改参数时也重新定位

// views/WorkspaceView.vue：精确设置/地图绘制手动区域 → 自动同步进对话
watch(() => regionStore.current?.regionId, (id) => {
  const region = regionStore.current
  if (!id || !region) return
  if (agentStore.draft?.regionId === region.regionId) return
  void agentStore.syncCurrentRegion(region)  // → parsePrompt('使用当前选中的区域', {silentUser:true, keepLastPrompt:true})
})

// components/map/MapCanvas.vue 渲染 AMapMapCanvas/VectorMapCanvas；AMapMapCanvas.vue 内：
watch(() => regionStore.current?.regionId, () => { void nextTick(() => fitToContent()) })
watch(() => mapStore.fitRequest, () => fitToContent())
// syntheticRegionLayer = computed(() => regionStore.current → GeoJSON Feature（WGS84）)
// AMap 显示前逐点 WGS84→GCJ-02（utils/amapCoords.ts）；绘制 MouseTool 返回 GCJ-02 原样提交后端专用纠偏
```

- 地图绘制工具栏保留：`AMap.MouseTool` 矩形/多边形 / Vector 回退；`MapCanvas` submit `regionStore.resolveDrawing(geometry, 'GCJ02')` → `WorkspaceView` watcher → `agentStore.syncCurrentRegion` → `/agent/chat` 回执“已锁定你绘制的区域…面积…顶点…”，对话出现确认卡/澄清卡；**不直接创建任务**。
- 精确设置抽屉（`PreciseSettingsDrawer.vue`，默认收起）里的 `RegionSelector` 三种方式同理。
- 右侧结果区在任务完成后自动展开/加载：`ResultPanel.vue` / `taskStore.attach` 逻辑未改；本阶段只改对话入口。

## 5. 本阶段改动文件

新增：
- `frontend/src/components/chat/AgentTaskCard.vue`
- `docs/agent-chat-phase3-frontend.md`（本文档）

修改：
- `frontend/src/api/agent.ts`：新增 `AgentUiMessageType`、`AgentUiEvent`、`AgentTaskCreated`、`AgentChatPayload`、`AgentChatResponse`、`chatWithAgent()`；保留旧 `parseAgentMessage` 兼容导出
- `frontend/src/stores/agent.ts`：`parsePrompt`/`startAnalysis` 改用 `/agent/chat`；`applyResponse` 接受 `AgentChatResponse` 并写 `lastUiEvents`/`latestTask`；参数编辑清 `latestTask`；移除 `createAnalysis` 直接调用与前端组包
- `frontend/src/components/chat/ChatPanel.vue`：嵌入 `AgentTaskCard`
- `backend/app/agent/conversation/nodes.py`：修正 `reused` 措辞判定（只有 `intent.type=="NONE"` 静默沿用时才说“已沿用当前区域”；手动选区域/指代仍“已解析/已锁定”，与旧 `/agent/parse` 一致）——是在前端迁移 E2E 中发现并修复的
- `docs/agent-chat-phase2.md`、README/测试/开发/实现说明：迁移状态与计数同步（见 §7）
- `frontend/scripts/e2e-mock.mjs`：阶段 2 已把示例 prompt 改为“分析深圳市南山区…”（重名硬约束）；本阶段重跑并刷新截图 01–18

> 后端阶段 2 的 API 契约/测试未因本阶段改变（除 `reused` 回执措辞修复），`/agent/chat` 相关测试仍为 **16 项** `test_agent_chat.py`。

## 6. 测试与验证（本轮）

```powershell
# 前端（frontend 目录；dev server 已重启加载新模块）
npm run typecheck
npm run lint
npm test
npm run build

# 浏览器 E2E（前后端已启动；frontend/.env 已配置 AMap JS Key）
node scripts/e2e-mock.mjs
node scripts/e2e-chat-regions.mjs
node scripts/e2e-real-chat.mjs
# 可选：复用已完成 REAL 任务刷新截图
$env:E2E_TASK_ID='task_6be50a249fa94782'; node scripts/e2e-real-view.mjs
```

实测结果（2026-12-17，前端迁移后）：
- 前端：`typecheck` 通过、`lint` 0 warnings、`npm test` **10 passed**、`npm run build` 通过（770 modules；dist JS 1.445 MB / gzip 491.9 KB；CSS 65.4 KB / gzip 12.09 KB）。
- 后端回归：Ruff `All checks passed!`、`pytest tests -q` → **225 passed, 1 skipped**（`test_agent_chat.py` 16 项全过；`reused` 文案修复不影响其他断言）。
- **`e2e-mock.mjs` 通过**（新 `/agent/chat` 前端）：约 2.6s 解析“分析深圳市南山区药店覆盖，推荐 3 家，服务半径 800 米” → `/agent/chat` 返回并定位；chip 改半径 1000m；确认按钮 → `/agent/chat confirm:true` → `taskCreated` → task `task_7b80ed53439541e9` COMPLETED；16 设施/65 候选/3 个 picked；参数来源 `3=LLM_PARSED`、`radius=USER_EXPLICIT(1000)`；候选/What-if/数据质量/道路懒加载；“改成只分析现状”后再次确认 → task `task_34bd0ab2a5b4484f` `SKIPPED_COVERAGE_ONLY`、无候选、覆盖/需求基线仍输出；刷新 `/tasks/:id` 恢复成功；截图 01–10 刷新（含新的 `task_card`）。
- **`e2e-chat-regions.mjs` 通过**：A 地址+半径缺新增数量 → Agent 澄清卡 → 只分析现状(0 家) → 文本“开始分析”确认 → `/agent/chat confirm:true` 建任务 `task_2793467a55574c3e` 完成，`newFacilityCount=0/USER_EXPLICIT`、服务半径默认 `APPLICATION_DEFAULT`；B 地图矩形绘制自动同步 → `/agent/chat` 回执锁定区域 → 澄清卡只现状 → 确认建任务 `task_12a225ee70e740d3` 完成（源 GCJ02 → WGS84，1.36 km²，无候选）；C 精确设置抽屉地址+半径（1200m）手动解析 → 自动同步进对话（回执“已解析区域/已在地图上定位该区域”），未建任务；截图 11–16 刷新。
- **`e2e-real-chat.mjs` 通过**：新 `/agent/chat` / REAL 模式，解析“在深圳大学附近 3 公里内分析药店覆盖，推荐 2 家，服务半径 500 米” → 确认（`confirm:true`）→ task `task_6be50a249fa94782` COMPLETED，**REAL**，152 设施 / 80 候选 / 2 个 picked（cand_018、cand_038）/ 覆盖率 71.5%；截图 17/18 刷新。
- **`e2e-real-view.mjs` 通过**（task `task_6be50a249fa94782`）：AMap JS API 2.0，REAL 徽标，152/80/2，10 个图层元数据，道路图层 5665 条 Polyline 懒加载；点击地图绿色候选 `cand_038` 打开右侧评分详情；截图 `09-real-analysis.png` / `10-real-candidates.png` 刷新。
- `AgentTaskCard.vue` 在任务完成后显示于对话流（截图 04 可见“分析任务已创建…taskId…请求 MOCK…查看任务进度”卡片）。

## 7. 文档同步

- `README.md` §4.4 最短演示路径/§5.5/§5.7 改为：前端对话主入口调用 `/agent/chat`；确认按钮 `confirm:true`；`task_created` uiEvent；`/agent/parse` 作为后端兼容入口仍保留；计数 225 backend、前端 build 大小更新。
- `docs/agent-chat-phase2.md` 顶部加“阶段 3 已迁移前端”的 supersede 说明（历史内容保持不变）。
- `docs/implementation-notes.md` §7.1 前端对话主入口说明改为 `/agent/chat` + `uiEvents` + `AgentTaskCard`；`docs/development-report.md` / `docs/test-report.md` 补充阶段 3 测试记录；`docs/demo-script.md` 补充“对话调用 `/agent/chat`，确认由后端建任务”的说明。

## 8. 未完成项（下一步继续，仍单 Worker 内存）

- **流式回复未实现**：当前 `/agent/chat` 是同步 JSON 请求/响应（`uiEvents` 在完整响应里返回）；未做 token 级 SSE/流式输出，也未做“流式假打字”。后续若新增 `/agent/chat/stream` 或 SSE 事件，将同步后端 publisher、前端 parser、契约测试。
- **后端剩余 Skills/统一图未做**：`map.locate_region`、`data.fetch_*`、`spatial.normalize`、`environment.detect`、`coverage.euclidean`、`candidate.generate_and_score`、`optimization.solve_mclp`、`explanation.compose` 仍由既有 TaskExecutor/任务图执行，不在 `container.skills` 注册表；对话图仍 8 节点，未包含 `task/analysis → build_evidence → generate_explanation → post_validate` 统一节点。
- **审计/后置校验/失败模式未完成**：LLM 原始输出/token 用量/模型名+Prompt 版本落任务审计、独立 post_validate（引用 ID 存在性/禁用词/数值回查）、强制超时中断、通用重试/预算/循环上限、State 序列化失败兜底等（阶段 1–2 文档已列详细）。
- **消息历史不是统一序列化数组**：目前文本在 `chat` store、卡片由 `draft/clarifications/latestTask` 派生；`AgentUiMessageType` 定义了六类，组件也已承载，但未把所有消息持久化成单一 `timeline: AgentUiMessage[]`（刷新页面仍丢聊天历史/草稿，仅任务页可从服务端恢复任务结果）。
- 内存会话草稿/`lastTaskId` 重启丢失；单 Worker 限制不变。
- 未知/新 uiEvent 类型目前前端 `lastUiEvents` 保留原始对象，不会崩溃，但未做未知类型诊断面板。
