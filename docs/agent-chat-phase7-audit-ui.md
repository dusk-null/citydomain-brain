# 阶段 7：对话回合审计持久化 + 前端后置校验/任务审计/预算透明化

> 阶段 1–6 见 [agent-chat-phase1.md](agent-chat-phase1.md)、[agent-chat-phase2.md](agent-chat-phase2.md)、[agent-chat-phase3-frontend.md](agent-chat-phase3-frontend.md)、[agent-chat-phase4-audit-postvalidation.md](agent-chat-phase4-audit-postvalidation.md)、[agent-chat-phase5-streaming.md](agent-chat-phase5-streaming.md)、[agent-chat-phase6-failure-modes.md](agent-chat-phase6-failure-modes.md)。
> 本阶段补两块：**对话回合级 LLM 审计**（响应 + 会话内存日志 + 查询接口）与**前端透明化**（任务「数据与口径」新增后置校验/审计明细卡；对话流底部显示本轮 parseSource/模型/耗时/token/预算）。不改变对话/任务执行语义，不改任务 SSE。

## 1. 后端：对话回合审计（Conversation Turn Audit）

### 1.1 `AgentChatResponse.turnAudit`（Pydantic `AgentTurnAudit`，阶段 7 新增字段）

```python
class AgentTurnAudit(BaseModel):
    turnId: str
    at: str
    parseSource: str | None = None
    llm: dict[str, Any] = Field(default_factory=dict)
    budget: dict[str, Any] = Field(default_factory=dict)
    needsClarification: bool = False
    needsRegion: bool = False
    taskCreated: str | None = None
```

- 同步 `/agent/chat` 与流式 `/agent/chat/stream` 的最终 `agent_result` 都包含 `turnAudit`（同一 `_finalize_turn`）。
- `llm` 为 `parse_intent` 节点的 LLM 解析审计（来自 `RequestParser` 的 `ParseOutcome`）：
  - 普通回合：`source`(`LLM`/`RULE`/`RULE_FALLBACK`)、`skipped:false`、`model`、`temperature`、`seed`、`promptVersion`、`rawOutput`、`tokenUsage`、`attempts`、`fallbackReason`、`validation{status,errors}`；
  - 确认回合（`confirm:true`/确认文本）：`source:"CONFIRMATION"`、`skipped:true`、`attempts:0`、`validation.status:"SKIPPED"`、`model:null`、`rawOutput:null`（不调用 LLM/高德）；
  - 规则回退/无 Key：`source:"RULE"`/`"RULE_FALLBACK"`，`validation.status:"NOT_CALLED"`/`"FALLBACK_TO_RULE"`。
- `budget` 与响应顶层 `budget` 相同（阶段 6：elapsedMs/tokenUsage/toolCallsUsed/clarificationRounds + 上限）。
- `needsClarification`/`needsRegion` 来自本回合最终状态；`taskCreated` 为真实 `taskId` 或 `null`。
- 读取示例：
  ```json
  {
    "turnId": "turn_abc123",
    "at": "2026-12-17T11:05:20Z",
    "parseSource": "LLM",
    "llm": {
      "source": "LLM", "skipped": false, "model": "deepseek-chat", "temperature": 0.0, "seed": null,
      "promptVersion": "agent_parse_v1.0.0", "rawOutput": "{\"applicationType\":\"PHARMACY\",…}",
      "tokenUsage": {"input_tokens": 2300, "output_tokens": 90, "total_tokens": 2390},
      "attempts": 1, "fallbackReason": null,
      "validation": {"status": "PASSED", "errors": []}
    },
    "budget": {"elapsedMs": 2056.0, "maxElapsedSeconds": 60.0, "tokenUsage": {"total_tokens": 2390}, "maxTokensPerTurn": 8000, "toolCallsUsed": 0, "maxToolCalls": 4, "clarificationRounds": 0, "maxClarificationRounds": 6},
    "needsClarification": false, "needsRegion": false, "taskCreated": null
  }
  ```

### 1.2 会话内存 `turnAuditLog` + `GET /api/v1/agent/sessions/{session_id}/audit`

- `AgentChatService._save_session` 维护 `turnAuditLog`：每成功保存一个受支持回合追加本回合 `turnAudit`，**保留最近 50 轮**（`turnAuditLog = previous[-49:] + [current]`）；仍为单 Worker 内存，重启丢失。
- 新查询接口 `GET /api/v1/agent/sessions/{session_id}/audit`（无请求体；响应统一 envelope）：
  ```json
  {
    "sessionId": "turn_audit_confirm",
    "count": 2,
    "turnCount": 2,
    "lastTaskId": "task_...",
    "turns": [ { "turnId": "…", "at": "…", "parseSource": "LLM", "llm": {…}, "budget": {…}, "needsClarification": false, "needsRegion": false, "taskCreated": null }, { "…确认回合…": "…", "llm": {"source": "CONFIRMATION", "skipped": true, …}, "taskCreated": "task_…" } ]
  }
  ```
  未知 session 返回 `count=0, turnCount=0, lastTaskId=null, turns=[]`（HTTP 200）。
- **范围**：仅成功 finalize 的受支持回合追加；预检失败（澄清轮次超限）与 `_error_response` 失败回合（预算/执行/State 失败）不追加到 `turnAuditLog`（但同步错误响应仍带自身 `budget`；流式错误发 `agent_error`）。原始 `rawOutput` 只在 API/响应，不在前端 UI 显示。
- 与任务审计的区别：任务审计日志（`/tasks/{id}/audit`）记录任务执行图 `parse_intent`+解释+post_validate；对话回合审计记录对话图 `parse_intent` 的 LLM 元数据/预算/任务创建结果；二者都保留在内存、格式独立。

### 1.3 状态/Schema 改动

- `AgentConversationState` 新增 `llm_audit: dict|None`（可 JSON 序列化）。
- `ConversationNodes.parse_intent`：确认分支写 skipped 审计；普通分支写 `outcome` 元数据 + `tokenUsage`；非支持/空消息分支按实际缺省（服务端 `turnAudit.llm` 可为空字典）。
- `AgentChatResponse` 新增 `turnAudit: AgentTurnAudit | None`；`AgentTurnAudit` 定义在 `app/schemas/agent.py`。
- `AgentChatService`：`_save_session` 新参 `turn_audit`、`turnAuditLog` 保留 50；`_finalize_turn` 计算 budget/turnAudit；`get_session_audit()`；路由 `GET /sessions/{session_id}/audit`。

## 2. 前端：审计/后置校验透明化

### 2.1 任务「数据与口径」新增只读卡（`DataQualityNotice.vue`）

- 位置：环境摘要/算法/限制之后、完整报告之前；`data-testid="post-validation-card"`。
- 显示：
  - 后置校验状态徽标（后置校验通过 / 后置校验未通过 / 解释已回退模板 / 无记录）；
  - 5 项检查徽标：结构 Schema、参数二次校验、解释数字回查、引用 ID 存在性、禁用表述（各自 ✓/✗，来自 `result.postValidation.checks`）；
  - 校验问题列表（`postValidation.errors`）；解释回退提示（`fallbackApplied`+`fallbackReason`）；校验版本、解释来源与 `explanation.validation`；
  - 任务审计摘要「任务审计日志 N 条…」；
  - `<details>` 展开每条审计：`#seq 阶段（需求解析/解释生成/后置校验） kind`、模型名或“规则/确定性（未调用模型）”、温度、Seed（如有）、Prompt 版本、Token 用量、校验结果。
- 类型（`frontend/src/api/types.ts`）：新增 `PostValidationCheck / PostValidationIssue / PostValidationReport / TaskAuditEntry / TaskAuditLog`，`AnalysisResult` 新增 `postValidation?`、`audit?`。
- 不在 UI 展示 `rawOutput`（API 仍可查看）；审计明细默认折叠。
- 新截图 `docs/screenshots/19-audit-postvalidation.png`：真实 LLM 任务的数据与口径页，卡内 5 项后置校验全通过、审计 3 条明细可见。

### 2.2 对话流底部本轮审计行（`ChatPanel.vue` + `agentStore`）

- `agentStore` 新增 `lastTurnAudit: Ref<Record<string, any> | null>`；`applyResponse` 从 `resp.turnAudit` 写入；`parsePrompt`/`startAnalysis` 成功回合后可见。
- `ChatPanel.vue` 在 `AgentTaskCard` 之后显示 `data-testid="agent-turn-audit"` 小字行：
  `本轮审计 · LLM · deepseek-chat · 2056 ms · 2402 tokens · 上限 60 s / 8000 tokens`
  （确认轮显示 `CONFIRMATION`，无模型名；只读/低对比度，不替代错误信息）。
- `AgentChatResponse` 前端类型新增 `turnAudit?: Record<string, any> | null`。
- E2E 日志确认正常解析后该行出现（例如：`本轮审计 · LLM | · deepseek-chat | · 2056 ms | · 2402 tokens | · 上限 60 s / 8000 tokens`）。

## 3. 改动文件（阶段 7）

新增：
- `backend/tests/api/test_agent_chat_turn_audit.py`（4 项）
- `docs/agent-chat-phase7-audit-ui.md`（本文档）
- `docs/screenshots/19-audit-postvalidation.png`

修改：
- `backend/app/agent/conversation/state.py`：`llm_audit`
- `backend/app/agent/conversation/nodes.py`：parse_intent 写 LLM/skipped 审计
- `backend/app/schemas/agent.py`：`AgentTurnAudit`、`AgentChatResponse.turnAudit`
- `backend/app/application/agent_chat_service.py`：turnAuditLog/`get_session_audit`/`_finalize_turn`、`_save_session`
- `backend/app/api/v1/agent.py`：`GET /sessions/{session_id}/audit`
- `frontend/src/api/types.ts`：后置校验/任务审计类型 + `AnalysisResult` 字段
- `frontend/src/components/analysis/DataQualityNotice.vue`：后置校验与任务审计卡 + 样式
- `frontend/src/api/agent.ts`：`AgentChatResponse.turnAudit?`
- `frontend/src/stores/agent.ts`：`lastTurnAudit`
- `frontend/src/components/chat/ChatPanel.vue`：本轮审计行 + 样式
- README/测试/开发报告：计数 240→244、阶段 7 说明；截图 01–10 由 E2E 刷新

## 4. 测试与验证

```powershell
cd backend
.\.venv\Scripts\python.exe -m ruff check app tests scripts\benchmark.py scripts\eval_agent_live.py
.\.venv\Scripts\python.exe -m pytest tests/api/test_agent_chat_turn_audit.py -q
.\.venv\Scripts\python.exe -m pytest tests -q
cd ..\frontend
npm run typecheck && npm run lint && npm test && npm run build
node scripts/e2e-mock.mjs
```

实测（2026-12-17，阶段 7）：
- 后端 Ruff `All checks passed!`；后端全量 **244 passed, 1 skipped, 996 warnings**（阶段 6 为 240；新增 4 项全过，无回归）。
- 新增 4 项（`tests/api/test_agent_chat_turn_audit.py`）：
  1. 规则回合：`turnAudit.turnId == turnId`、`parseSource=RULE`、`llm.source=RULE/skipped=false/attempts=0/promptVersion=agent_parse_v1.0.0/model=null/validation.status=NOT_CALLED`、`budget == data.budget`、`needsClarification/needsRegion=false`；`GET /sessions/{sid}/audit` count1=turnCount1=turns[0]==turnAudit；
  2. fake LLM 元数据：`model=fake-deepseek-chat/temperature=0/seed=11/rawOutput/tokenUsage{100,20,120}/attempts=1/validation=PASSED`，`budget.tokenUsage` 一致；会话审计保留 rawOutput；
  3. 确认回合：`llm.source=CONFIRMATION/skipped=true/attempts=0/validation=SKIPPED/model=null/rawOutput=null`、`parseSource=CONFIRMATION`、`taskCreated=task_...`、`budget.toolCallsUsed=1`、`lastTaskId=taskId`、审计 turns 顺序为 `[firstTurnId, confirmedTurnId]`；
  4. 未知 session：`{sessionId, count:0, turnCount:0, lastTaskId:null, turns:[]}`；`EXPLANATION_PROMPT_VERSION` 稳定。
- 前端：`typecheck` 通过、`lint` 0 warnings、`npm test` **10 passed**、`npm run build` 通过（770 modules；dist JS 1,452.08 kB / gzip 494.38 kB；CSS 66.69 kB / gzip 12.28 kB）。
- **E2E-MOCK 重跑 ALL GOOD**（新后端/新前端，Chrome+AMap）：行政区流式解析 3137ms → 确认卡（回复尾与“本轮审计 · LLM · deepseek-chat · 2056 ms · 2402 tokens · 上限 60 s / 8000 tokens”可见）→ 改半径 1000m → 流式确认 → `task_735dd92c4a4d4bad` COMPLETED（16 设施/65 候选/3 picked；`count=LLM_PARSED(3)`、`radius=USER_EXPLICIT(1000)`）→ “改成只分析现状” → `task_f31b773793814bab` `SKIPPED_COVERAGE_ONLY` → 刷新恢复；截图 01–10 刷新。
- **审计/后置校验 UI 实测**（临时 Playwright 检查脚本，已删除；任务 `task_735dd92c4a4d4bad`）：打开 `/tasks/...` → 点「数据与口径」→ `[data-testid="post-validation-card"]` 可见；文本含 `后置校验通过`、`✓ 结构 Schema`、`✓ 参数二次校验`、`✓ 解释数字回查`、`✓ 引用 ID 存在性`、`✓ 禁用表述`、`校验版本 v1.0.0`、`解释：LLM 润色（已通过）`、`任务审计日志 3 条`；展开明细含 `#1 需求解析 llm_parse deepseek-chat · 温度 0 · Prompt agent_parse_v1.0.0 · 2402 tokens · 校验 PASSED`、`#2 解释生成 llm_explanation deepseek-chat · 温度 0.1 · Prompt explanation_v1.0.0 · 1977 tokens · 校验 PASSED_NUMBER_GROUNDING`、`#3 后置校验 deterministic_validation 规则/确定性 · Prompt post_validate_v1.0.0 · 校验 PASSED`；截图 19 保存。

## 5. 未完成项 / 限制（目标仍 active）

- **其余 10 个数据/GIS/解释 Skills 仍未注册进 `container.skills` 白名单**：`map.locate_region`、`data.fetch_pharmacy_poi`、`data.fetch_roads`、`data.fetch_waterways`、`spatial.normalize`、`environment.detect`、`coverage.euclidean`、`candidate.generate_and_score`、`optimization.solve_mclp`、`explanation.compose`；对话图仍 8 节点，未统一 `task/analysis → evidence → explanation → post_validate`；这些阶段仍由既有 17 节点任务图执行。**这是与目标最大的剩余差距。**
- 对话回合审计为**会话内存**（最近 50 轮，重启丢失）；预检/失败回合不追加 `turnAuditLog`；`GET /sessions/{id}/audit` 无前端页面（仅响应 `turnAudit` 在 ChatPanel 底部显示摘要；完整会话审计可用接口查）。
- 任务审计 UI 不显示 `rawOutput`；只显示元数据；默认折叠明细。
- 仍非 token 级 LLM 流式文本（阶段 5 是逐节点进度 + 最终完整响应）；流不可重放。
- 统一序列化 `timeline: AgentUiMessage[]` 未实现（消息仍在 chat store + 派生卡片）；单 Worker 内存 TaskStore/审计日志/会话草稿重启丢失；预算为协作式节点边界检查（不强行中断在途单次 LLM/HTTP 请求）。
- 阶段 6 已披露：Token 预算仅对话 parse_intent、工具调用上限为未来扩展兜底、流式 `AGENT_STATE_INVALID` 分支未单测、`execute_tools` 成功创建任务后状态非法的流式边界只发 `agent_error` 无 taskId。
