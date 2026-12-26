# 任务内动态编排、可行动失败提示与半径语义消歧（2026-12-25）

承接 L4（会话/工具循环层显式规划 + 重规划）后的四项完善。全部为向后兼容增量改动，后端 `657 passed, 1 skipped`、Ruff 通过；前端 `typecheck` / `ESLint` / `55 passed` / `build` 通过。

## 1. 可行动失败提示（最近设施距离 + 建议半径）

- 新增 `backend/app/application/actionable_diagnostics.py`：
  - `diagnose_missing_facilities(map_data, region, facility_label, search_radius_m=3000)` 调用 `MapDataService.diagnose_nearby_pharmacies`（高德 POI 矩形检索 → WGS84 直线距离近似），产出结构化 `actionable`：
    `kind=EXPAND_ANALYSIS_RADIUS`、`nearestFacility`、`suggestedAnalysisRadiusMeters`、`searchedRadiusMeters`、`distanceType=STRAIGHT_LINE_APPROXIMATE`、`dataSource=AMAP_POI_DIAGNOSTIC`、`warnings`、`suggestion`、`autoRetry=false`；
  - 消息后缀形如：`周边诊断：最近药店「医心堂大药房」距分析区域中心约 624 米（直线近似，不是步行距离）；可将分析范围半径扩大到约 800 米后重试（需重新确认，不会自动创建任务）。`
  - 诊断不可用/无结果只说明原因，**不编造**距离或建议半径；无结果时提示“周边 3000 米内也未检索到药店”。
- 接入两处 `DATA_INSUFFICIENT`：
  1. `MapDataService._acquire_real`：高德 POI 成功返回但区域内 0 家（含 OSM 备用源也为空）时；
  2. 任务图 `normalize_spatial_data`：裁剪/标准化后药店为 0 时。
- `AppError.details` 增加 `actionable`、`nearestFacility`、`suggestedAnalysisRadiusMeters`、`suggestion`（以及 `secondarySourceTried/secondarySourceWarnings/amapFailures`）。任务失败消息经既有 `task_failed` SSE → `WorkspaceView` 对话错误消息 / `TaskProgress` 错误框直接展示给用户。
- 保持语义边界：高德 provider 自身故障/未配置（所有请求均失败）仍抛原始 `DATA_PROVIDER_ERROR`，不伪装为区域无数据。
- 测试：`tests/agent/test_task_orchestration.py` 中三段（诊断结构/不可用不编造/任务失败消息与事件 details）。

## 2. 服务半径 vs 分析范围半径文案消歧

- 区域回执（`agent_formatting.format_region_reply`）对缓冲区统一表述：`分析范围半径 X 米，决定地图分析边界，不是药店服务半径`（保留既有子串“附近 1000 米”“分析范围半径 1000 米”以兼容回归断言）。
- 当用户仅说地点 + “500 米/1 公里”等范围、而服务半径仍是行业默认值时，`ConversationNodes.validate_parameters` 追加：
  `半径说明：本轮 500 米按分析范围半径处理（决定地图分析边界），不是药店服务半径；药店服务半径当前使用行业默认值 800 米，如需调整请说“服务半径 800 米”。`
  显式“服务半径/覆盖半径/阈值”解析为 `LLM_PARSED` 时不出现该默认说明。
- 澄清/缺少半径提示（`region_stage.py`、`agent_parse_service.py`、`format_clarification_sentence`）补注“分析范围半径不是药店服务半径”“药店服务半径是覆盖阈值，不是地图分析范围半径”。
- 测试：`tests/interaction/test_radius_semantics.py`（隐式范围带说明、显式服务半径不带默认说明）。

## 3. 任务内部 GIS 节点动态编排（L4 下沉到任务执行图）

- 新增 `backend/app/agent/graph/orchestrator.py`：
  - `build_task_plan(state)`：按 `newFacilityCount` 与请求数据模式为 11 个执行节点声明 `mode`（`RUN` / `BASELINE_ONLY` / `SKIP`）与理由；`k=0` → `generate_candidates=BASELINE_ONLY`、`run_optimization=SKIP`；声明数据源顺序（REAL：`AMAP_POI → OSM_OVERPASS_PHARMACY`；MOCK：`MOCK_GENERATOR`）与图层规划；
  - `next_node_after(node, state)`：条件路由，自动跳过 `SKIP` 节点（`generate_candidates → build_evidence`），无计划时退化为固定顺序兼容旧 checkpoint；
  - `record_revision(plan, ...)`：运行期修订写入 `revisions`；
  - `arrange_layers(plan, layers)`：按固定偏好顺序（区域 → 设施 → 道路/水系/桥隧 → 覆盖 → 未覆盖 → 坡度 → 候选 → 候选服务范围）排序并记录 `layerOrder/omitted`（缺失数据层省略不伪造）。
- 任务图（`agent/graph/builder.py`）：`plan_capabilities → orchestrate_plan → acquire_region_data ...`；`generate_candidates` 后增加条件边 `run_optimization | build_evidence`；`NODE_NAMES` 同步为 18 节点。`n=0` 跳过优化时，`generate_candidates` 补发与跳过语义一致的 `optimization_completed`（`skipped=true, selectionMethod=NONE_COVERAGE_ONLY`）并写 `optimization_summary`，保持事件/结果契约。
- Checkpoint 恢复（`infrastructure/executor.py` + `AnalysisWorkflow.next_node`）：按同一动态路由继续剩余节点（不再固定线性遍历），`k=0` 恢复时同样跳过优化。
- 数据源动态切换（真实数据，不降级 MOCK）：
  - `OsmProvider.fetch_pharmacies(bbox)`：Overpass `nwr["amenity"="pharmacy"] out center` → `PHARMACY_POI`（WGS84 Point，`meta.retrievalMethod=OSM_OVERPASS_PHARMACY`，失败抛 `AppError`）；
  - `MapDataService._acquire_real`：高德 POI 请求成功但区域内 0 家时启用备用源；成功则 `AcquisitionOutcome.fallback={kind: DATA_SOURCE_SWITCH, from: AMAP_POI, to: OSM_OVERPASS_PHARMACY, featureCount, reason, semantics, warning}` 并追加警告；备用源失败/为空则进入可行动失败（§1）。高德请求全部故障时仍抛原始 provider 错误、不切备用源。
- 事件与披露：新增 SSE 事件 `task_plan_created`、`task_plan_revised`（已同步 `events.py` 与前端 `api/events.ts` 注册表）；`data_acquisition_completed.data.dataSourceSwitch` 同步标记；结果新增 `result.taskPlan`（`steps / dataSources / layerPlan / revision / revisions`）。**不写入 audit log**，保持 audit 的 `llm_parse + skill_call* + llm_explanation + deterministic_validation` 契约不变。
- 测试：`tests/agent/test_task_orchestration.py`（计划/路由/修订/图层排序、MapDataService 源切换、REAL 任务事件与 `result.taskPlan`、`k=0` 结果仍为 `SKIPPED_COVERAGE_ONLY`）、`tests/providers/test_osm_pharmacy_fallback.py`（解析/去重/空结果/失败/非法 bbox）。

## 4. 前端展示 turnAudit 的 plan / replans

- `frontend/src/api/agent.ts`：新增 `AgentLoopPlanStep / AgentLoopReplan / AgentLoopPlan / AgentLoopTrace / AgentTurnAudit` 类型，`turnAudit` 改为 `AgentTurnAudit | null`（保留 `[key: string]: any` 兼容）。
- 新增 `frontend/src/components/chat/AgentLoopPlanCard.vue`，并在 `ChatPanel.vue` 中渲染（解析/启动中或该轮无计划/重规划时隐藏）：
  - 标题“L4 执行计划”、步数徽标、重规划次数徽标（`重规划 N 次`）；
  - 计划目标、逐步步骤（序号/工具名/状态 `待执行/已完成/失败`/目的/预期观察，`data-testid="agent-loop-step-N"`）；
  - 重规划记录（失败步骤 + 失败工具 + 错误码 → 新步骤 + 新工具；`ATTEMPTED` 显示“已执行调整”）；`replans` 为空时回退展示 `plan.revisions`；
  - 失败备选（`fallbackStrategy`）与追踪元数据（traceVersion、计划来源/模型、工具调用次数、校验状态）。
- 测试：`frontend/tests/unit/AgentLoopPlanCard.test.ts`（4 项）；前端测试基线 51 → 55（Node 31 + Vitest 24）。

## 复现与验证命令

```bash
# backend
cd backend
./.venv/Scripts/python.exe -m pytest -q                       # 657 passed, 1 skipped
./.venv/Scripts/ruff.exe check app tests

# frontend
cd frontend
npm run typecheck && npm run lint && npm test && npm run build
```
