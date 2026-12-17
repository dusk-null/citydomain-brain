# 阶段 10：Planner 工具计划 v2（Registry 驱动的显式多步计划；执行边界透明）

> 阶段 1–9 见 [agent-chat-phase1.md](agent-chat-phase1.md) … [agent-chat-phase9-registry-complete.md](agent-chat-phase9-registry-complete.md)。
> 本阶段在 `plan_capabilities` 中新增 **Registry 驱动的显式工具计划**：确认后 Planner 从 14 个白名单工具生成有序 `toolPlan`，逐项经 `SkillRegistry.check` 核验；只要计划内某个必需工具缺失/未 enabled/前置不满足，Planner 就拒绝进入 `execute_tools`（`CAPABILITY_PLAN_REJECTED`），**不会只凭 task.create_analysis 继续**。
> **仍未改变的事实**：当前只有 `task.create_analysis` 由对话图实际通过 Registry 执行；其余工具仍由既有 TaskExecutor 17 节点确定性流水线**等价执行**，尚未逐节点通过 SkillRegistry 调用。`execution`/`invokedViaRegistry` 字段明确标注这一边界，不把“已计划/已核验”说成“已由 Registry 执行”。

## 1. Planner 工具计划（`app/agent/conversation/planner.py`）

`build_analysis_tool_plan(state, skills) -> dict`（纯函数，不计算指标、不写任务/区域）：

- 从 `state["parameter_values"]["newFacilityCount"]["effectiveValue"]` 读取 k；读取 `state["region_resolved"]`/`validation_passed` 用于 task.create_analysis 的 Registry 前置检查。
- 计划步骤固定有序（11 步）：
  1. `task.create_analysis` — `phase="task_creation"`，`execution="conversation_planner"`，`invokedViaRegistry=true`，`registryCheck` 使用真实前置条件 `{region_resolved, analysis_plan_ready}`。
  2. `map.locate_region`
  3. `data.fetch_pharmacy_poi`
  4. `data.fetch_roads`
  5. `data.fetch_waterways`
  6. `spatial.normalize`
  7. `environment.detect`
  8. `coverage.euclidean`
  9. `candidate.generate_and_score`（k=0 时 `status="skipped"`, 带 `skipReason="newFacilityCount=0：…"`）
  10. `optimization.solve_mclp`（k=0 时 skipped）
  11. `explanation.compose`
- 第 2–11 项：`execution="task_executor_equivalent"`、`invokedViaRegistry=false`；仍对每项执行 `skills.check(name, {})`，输出 `registered/enabled/satisfied/registryCheck`。
- 返回字段：`toolPlan[]`（每项 `step/skill/phase/execution/status/registered/enabled/satisfied/invokedViaRegistry/registryCheck[/skipReason]`）、`toolPlanVersion="1.0.0"`、`toolCount`、`delegatedSkills`（status=planned 且非 task_creation 的工具名）、`skippedSkills`（k=0 时两项）、`allRegisteredPreconditionsSatisfied`、`executionMode="CONVERSATION_PLUS_TASK_EXECUTOR"`、`note`。

## 2. `plan_capabilities` 变更（`app/agent/conversation/nodes.py`）

- 先 `check = skills.check("task.create_analysis", preconditions)`；再 `tool_plan = build_analysis_tool_plan(state, self.skills)`。
- 选择规则：`selected = ["task.create_analysis"]` **仅当** `check.satisfied` 且 `tool_plan.allRegisteredPreconditionsSatisfied`；否则 `selected=[]`、`rejected` 包含缺失/不满足的计划工具名（以及 task.create_analysis）。`planned_skills=selected`。
- `capability_plan` 保持向后兼容字段（`registryVersion/preconditions/checks/selected/rejected`），新增：
  `registrySkillCount`(14)、`registeredSkills`(14 个名称)、`toolPlan`、`toolPlanVersion`、`delegatedSkills`、`skippedSkills`、`allRegisteredPreconditionsSatisfied`、`executionMode`、`toolPlanNote`。
- 普通轮（未进入 execute）响应 `capabilityPlan` 仍为 `{}`、`plannedSkills=[]`（未确认不规划/不创建任务）。
- 缺失工具门禁：若 Registry 中没有 `data.fetch_roads`（测试用 monkeypatch 删除），确认回合 `capabilityPlan.selected=[]`、`rejected` 含 `data.fetch_roads` 与 `task.create_analysis`、`plannedSkills=[]`，`execute_tools` 返回 `error_card code=CAPABILITY_PLAN_REJECTED`、`taskCreated=null`，**不会创建任务**。

## 3. 前端：任务卡显示工具计划摘要

- `agentStore` 新增 `lastCapabilityPlan: Ref<Record<string, any> | null>`；`applyResponse` 从 `resp.capabilityPlan` 写入（空对象则 null）；确认成功且 `latestTask` 存在时 `AgentTaskCard` 可见。
- `AgentTaskCard.vue` 新增 `data-testid="agent-tool-plan"` 行（小字、只读）：
  `Registry 工具计划 11 步：task.create_analysis 对话执行；10 项由 TaskExecutor 等价执行。`
  - k=0（仅现状）时追加：`；仅现状跳过 2 项（候选 / MCLP）`。
  - `title` 为 `delegatedSkills.join(' → ')`；`skippedSkills` 用于计数；不展示/不伪造未执行的指标。
- 截图 04（E2E-mock 刷新）可见该计划摘要行（task_5c5651b5b6c6446f）。
- 未新增前端执行入口；计划摘要仅展示后端 `capabilityPlan`。

## 4. 测试与验证（Stage 10）

```powershell
cd backend
.\.venv\Scripts\python.exe -m ruff check app tests scripts\benchmark.py scripts\eval_agent_live.py
.\.venv\Scripts\python.exe -m pytest tests/api/test_agent_chat_planner.py -q
.\.venv\Scripts\python.exe -m pytest tests -q
cd ..\frontend
npm run typecheck && npm run lint && npm test && npm run build
node scripts/e2e-mock.mjs
```

实测（2026-12-17）：
- 后端 Ruff 通过；全量 **256 passed, 1 skipped, 1157 warnings**（阶段 9 为 252；新增 `tests/api/test_agent_chat_planner.py` 4 项，无回归）。
- 新增 4 项 Planner 测试：
  1. 完整分析（k=2）确认：普通轮 capabilityPlan 仍 `{}`；确认响应 `capabilityPlan.toolPlan` 11 步按顺序、`step=1..11`，全部 `registered/enabled/satisfied/status=planned`；`registryVersion=1.0.0`、`registrySkillCount=14`、`registeredSkills` 含 `optimization.solve_mclp`；`selected=["task.create_analysis"]`、`plannedSkills=["task.create_analysis"]`；`executionMode=CONVERSATION_PLUS_TASK_EXECUTOR`；`delegatedSkills` 10 项、`skippedSkills=[]`；task.create_analysis `execution=conversation_planner/invokedViaRegistry=true`，其他为 `task_executor_equivalent/invokedViaRegistry=false`；note 含“尚未逐节点通过 SkillRegistry 调用”；task 最终 COMPLETED；
  2. 仅现状（确认时 context 显式 newFacilityCount=0 USER_EXPLICIT）：`candidate.generate_and_score`、`optimization.solve_mclp` 均 `status=skipped`、`skipReason` 含 `newFacilityCount=0`，不在 `delegatedSkills`、在 `skippedSkills`；coverage/explanation 仍在 delegated；`selected=["task.create_analysis"]`；
  3. 缺失注册表工具（纯函数：从 registry 删除 `data.fetch_roads`）：`allRegisteredPreconditionsSatisfied=false`，该步骤 `registered=false,satisfied=false`，`delegatedSkills` 包含它、`toolPlan` 仍 11 项；
  4. 缺失注册表工具（API 确认）：删除 `data.fetch_roads` 后 normal 仍可解析（canConfirm=true），confirm → `taskCreated=null, plannedSkills=[]`、`capabilityPlan.selected=[]`、`rejected` 含 `data.fetch_roads` + `task.create_analysis`、`error_card CAPABILITY_PLAN_REJECTED`、无任务创建；teardown 恢复 Registry。
- 前端：`typecheck` 通过、`lint` 0 warnings、`npm test` 10 passed、`npm run build` 通过（770 modules；JS 1,452.94 kB / gzip 494.68 kB；CSS 66.69 kB / gzip 12.28 kB）。
- **E2E-MOCK 重跑 ALL GOOD（阶段 10 后端 + 带计划摘要前端，Chrome+AMap）**：解析 3129ms → 确认卡（本轮审计行）→ 改半径 1000m → 流式确认 → `task_5c5651b5b6c6446f` COMPLETED（16 设施/65 候选/3 picked；`count=LLM_PARSED(3)`、`radius=USER_EXPLICIT(1000)`）→ “改成只分析现状”→ `task_90e34a4281974b76` `SKIPPED_COVERAGE_ONLY` → 刷新恢复；截图 01–10 刷新（04 可见“Registry 工具计划 11 步…”摘要）。
- 后端已重启到阶段 10：`http://127.0.0.1:8000`；前端重启到阶段 10：`http://127.0.0.1:5173/workspace`。

## 5. 改动文件（Stage 10）

新增：
- `backend/app/agent/conversation/planner.py`
- `backend/tests/api/test_agent_chat_planner.py`（4 项）
- `docs/agent-chat-phase10-planner-tool-plan.md`

修改：
- `backend/app/agent/conversation/nodes.py`：`plan_capabilities` 调用 `build_analysis_tool_plan`，Registry 前置检查门禁 + 扩展 `capability_plan`
- `frontend/src/stores/agent.ts`：`lastCapabilityPlan`
- `frontend/src/components/chat/AgentTaskCard.vue`：工具计划摘要行
- README / 测试/开发报告：计数 252→256、Planner toolPlan 说明；截图 01–10 刷新

## 6. 未完成项 / 明确边界（目标仍 active）

- **仍未真正由 SkillRegistry 逐工具执行分析流水线**：`toolPlan` 中 10 个 `task_executor_equivalent` 工具只是“计划 + Registry 核验”；实际仍由 TaskExecutor 17 节点直接调用 Application/算法；不写入 `skillCalls`、不产生各工具的独立审计/SSE 事件，任务结果由既有 TaskExecutor 生成。`invokedViaRegistry=false` 明示。
- 无多步工具循环/动态重规划：Planner 是固定有序计划（k=0 跳过候选/优化）；工具参数依赖未建模（如 `optimization.solve_mclp` 仍需 weights/covering，`candidate.generate_and_score` 尚未输出该矩阵）；`AGENT_MAX_TOOL_CALLS` 目前只对 `task.create_analysis` 生效。
- 未统一任务图节点：`task/analysis → build_evidence → generate_explanation → post_validate` 仍是任务图内部代码，不是对话图工具节点；任务执行图仍 17 节点非 Registry 驱动。
- 新工具无 HTTP 执行端点/前端调用入口；`data.fetch_*` 缓存单 Worker 内存无失效；工具输出不持久化到任务仓库。
- 仍非 token 级 LLM 流式文本；统一序列化 `timeline` 未实现；单 Worker 内存 TaskStore/审计日志/会话草稿/缓存重启丢失；阶段 6 预算为节点边界协作式检查。
