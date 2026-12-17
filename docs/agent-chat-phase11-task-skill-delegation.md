# 阶段 11：任务执行图节点开始真正经 SkillRegistry 执行（`environment.detect`、`explanation.compose`）

> 阶段 10 见 [agent-chat-phase10-planner-tool-plan.md](agent-chat-phase10-planner-tool-plan.md)；阶段 1–9 见前序文档。
> 本阶段把任务执行图的两个节点由“直接调 Application/算法”改为 **经白名单 `SkillRegistry.execute`**：
> - `WorkflowNodes.detect_environment` → Skill `environment.detect`（内部仍调既有 `analyze_environment`）
> - `WorkflowNodes.generate_explanation` → Skill `explanation.compose`（内部仍调既有 `ExplanationGenerator.polish`）
>
> Planner 的 `toolPlan` 同步把这两步标为 `execution="task_executor_registry"`、`invokedViaRegistry=true`。**其余 8 个分析工具仍为 `task_executor_equivalent`（TaskExecutor 直接调服务/算法）**，见 §5。

## 1. `detect_environment` 节点改为调用白名单 `environment.detect`

`backend/app/agent/graph/nodes.py::WorkflowNodes.detect_environment`：

1. 原实现直接 `analyze_environment(region_area_square_meters, epsg, datasets, network_stats, network_diagnostics_reason, data_mode)`。
2. 现在：把 `ws.datasets`（已标准化的 `UnifiedDataset`）序列化为 JSON-compatible dict → 调：
   ```python
   self.container.skills.execute(
       "environment.detect",
       {"regionId": ws.region.regionId, "datasets": datasets_payload,
        "networkStats": outcome.network_stats if outcome else None,
        "networkDiagnosticsReason": outcome.network_diagnostics_reason if outcome else None,
        "dataMode": state.get("effective_data_mode", "REAL")},
       container=self.container, preconditions={},
   )
   ```
3. Skill 经 `AnalysisToolbox.detect_environment` 重新解析 `UnifiedDataset` 并调用**同一个** `analyze_environment`；输出 `environment` 与原来一致（area/road/water/bridge/network/warnings/summary）。
4. 失败处理：`skill_result.success` 为 false（输入/输出 schema 校验失败/异常）→ **显式抛 `AppError("ENVIRONMENT_DETECTION_FAILED", …, 422)`**（含 skill/error details），不静默继续、不伪造成功。
5. 仍发布 `environment_detected` 事件，`ws.environment=environment`，返回 `environment_summary/warnings` 与原行为一致。

## 2. `generate_explanation` 节点改为调用白名单 `explanation.compose`

`WorkflowNodes.generate_explanation`：

1. 仍先 `build_report_bundle(ws.evidence)` 得到模板 `summary/report`。
2. 改为：
   ```python
   skill_result = self.container.skills.execute(
       "explanation.compose",
       {"evidence": ws.evidence, "templateSummary": bundle["summary"]},
       container=self.container, preconditions={},
   )
   ```
   Skill 经 `AnalysisToolbox.compose_explanation` 调同一个 `ExplanationGenerator.polish`（同一 LLM 开关/数字回查/审计元数据）。
3. 成功：`polished = dict(skill_result.output)`（含 narration/llmUsed/validation/warning/rejectedNumbers/audit）。
4. 工具失败（如输出 schema 不合法/异常）→ **明确回退确定性模板**（不调用 LLM 假称成功）：
   - `narration=template_summary`、`llmUsed=false`、`validation="FALLBACK_TO_TEMPLATE"`；
   - `warning="解释工具执行失败，已回退确定性模板解释（<code>）"`；
   - `audit` 记录 `attempts/skill error/fallbackReason`；仍按既有逻辑追加 `llm_explanation` 任务审计条目。
5. 之后的 `post_validate` 流程不变（仍做 schema/参数/数值/ID/禁用表述与模板回退）。

> 这两处节点仍可被现有 TaskExecutor/任务状态机/SSE/取消/审计/后置校验完整驱动；任务图节点数仍 17。

## 3. Planner `toolPlan` 的执行标记更新

`app/agent/conversation/planner.py`：
- `invokedViaRegistry = execution in ("conversation_planner", "task_executor_registry")`；
- `environment.detect`、`explanation.compose` → `execution="task_executor_registry"`、`invokedViaRegistry=true`；
- `task.create_analysis` → `execution="conversation_planner"`、`invokedViaRegistry=true`；
- 其余 8 个（map.locate_region、data.fetch_* ×3、spatial.normalize、coverage.euclidean、candidate.generate_and_score、optimization.solve_mclp）→ `execution="task_executor_equivalent"`、`invokedViaRegistry=false`；
- `toolPlanNote` 更新：明确 “task.create_analysis 由对话图白名单实际执行；environment.detect 与 explanation.compose 由 TaskExecutor 节点经 SkillRegistry 实际调用；其余能力由既有 TaskExecutor 17 节点确定性流水线等价执行，尚未逐节点通过 SkillRegistry 调用。”
- `delegatedSkills` 仍为 10 项（其中 2 项已通过 Registry 执行）；k=0 时候选/MCLP skipped 不变。

## 4. 前端计划摘要同步

`AgentTaskCard.vue`：
- 从 `lastCapabilityPlan.toolPlan` 统计 `execution === 'task_executor_registry'` 的数量；
- 文案改为：
  `Registry 工具计划 11 步：task.create_analysis 对话执行；2 项由 TaskExecutor 节点经 Registry 执行；8 项由 TaskExecutor 等价执行。`
  （仅现状时追加 `；仅现状跳过 2 项（候选 / MCLP）`）
- `data-testid="agent-tool-plan"` 保留；截图 04 由 E2E 刷新。

## 5. 边界（务必随交付说明）

- **仍未完全统一/ Registry 化**：17 节点任务图中只有 `detect_environment`、`generate_explanation` 两个节点真正通过 `SkillRegistry.execute` 调白名单工具；其余阶段（acquire_region_data、normalize_spatial_data、select_algorithm、run_coverage_analysis、generate_candidates、run_optimization、build_evidence、post_validate、persist_result 等）仍直接调 Application/算法，不写逐工具 `skillCalls` 审计。
- 8 个 `task_executor_equivalent` 工具仍未被任务图调用；`candidate.generate_and_score` 不输出 `optimization.solve_mclp` 所需 weights/covering 的自动串联仍未建立；Planner 仍固定计划非动态循环。
- `detect_environment` 为经 Skill 传输数据，会把已标准化数据集序列化/重新校验一次（内存/耗时开销；测试/本机 MOCK/REAL 正常；REAL 大数据集有额外序列化成本）。失败会显式 `ENVIRONMENT_DETECTION_FAILED`（任务失败），不会降级为无环境；`environment.detect` 仍非强制超时。
- `generate_explanation` 技能失败时回退模板并披露；`post_validate` 依然可能因模板解释中的其他校验独立判定。任务审计仍有 `llm_explanation` 条目（来自 skill 输出 audit 或失败 audit）。
- 未做：token 级 LLM 流式文本、统一序列化 `timeline`、多 Worker/持久化；单 Worker 内存 TaskStore/审计日志/会话草稿/toolbox 采集缓存重启丢失；阶段 6 预算为节点边界协作式检查。

## 6. 测试与验证

```powershell
cd backend
.\.venv\Scripts\python.exe -m ruff check app tests scripts\benchmark.py scripts\eval_agent_live.py
.\.venv\Scripts\python.exe -m pytest tests/agent/test_analysis_skills.py tests/api/test_agent_chat_planner.py -q
.\.venv\Scripts\python.exe -m pytest tests -q
cd ..\frontend
npm run typecheck && npm run lint && npm test && npm run build
node scripts/e2e-mock.mjs
```

实测（2026-12-17，阶段 11）：
- Ruff 通过；后端全量 **257 passed, 1 skipped, 1197 warnings**（阶段 10 为 256；新增 1 项任务图 skill 委托测试，无回归）。
- `tests/agent/test_analysis_skills.py` 新增（共 9 项）：
  - `test_task_graph_invokes_environment_and_explanation_via_skill_registry`：spy `container.skills.execute` 记录调用；经 `/tasks` 创建 MOCK 任务 → COMPLETED；调用列表包含 `environment.detect`、`explanation.compose`，不包含 `task.create_analysis`（直接任务路径）；结果 `environment.dataMode=MOCK`、`areaSquareKilometers` 存在、`explanation.validation ∈ {TEMPLATE_ONLY,PASSED_NUMBER_GROUNDING}`、`postValidation.passed=true`。
- `tests/api/test_agent_chat_planner.py` 更新：确认 toolPlan 11 步里 `environment.detect`/`explanation.compose` 为 `task_executor_registry + invokedViaRegistry=true`，其余 8 个 delegated 为 `task_executor_equivalent + false`；`toolPlanNote` 同时含新执行说明与“尚未逐节点通过 SkillRegistry 调用”；其余 4 项原有 Planner 测试（完整分析、仅现状 skipped、缺工具拒绝）全部通过。
- 全量回归：阶段 4 审计/后置校验、阶段 5 流式、阶段 6 失败预算、阶段 7 回合审计等测试均通过；`WorkflowNodes.detect_environment` 切换后既有任务/审计测试无需修改即通过（BEHAVIOR 相同）。
- 前端：`typecheck` 通过、`lint` 0 warnings、`npm test` 10 passed、`npm run build` 通过（770 modules；JS 1,453.19 kB / gzip 494.79 kB；CSS 66.69 kB / gzip 12.28 kB）。
- **E2E-MOCK 重跑 ALL GOOD（阶段 11 后端 + 前端计划摘要，Chrome+AMap）**：流式解析 3287ms → 确认卡 → 改半径 1000m → 流式确认 → `task_ad6fa6effdfc4f43` COMPLETED（16 设施/65 候选/3 picked；`count=LLM_PARSED(3)`、`radius=USER_EXPLICIT(1000)`；`aiBadge=DeepSeek 润色 · 数字证据校验通过`）→ 仅现状 → `task_2587f836c0df478d` `SKIPPED_COVERAGE_ONLY`（无候选）→ 刷新恢复；截图 01–10 刷新，AgentTaskCard 计划摘要显示“2 项由 TaskExecutor 节点经 Registry 执行；8 项等价执行”。
- 后端/前端已重启到阶段 11：`http://127.0.0.1:8000`、`http://127.0.0.1:5173/workspace`。

## 7. 改动文件（Stage 11）

新增：
- `docs/agent-chat-phase11-task-skill-delegation.md`

修改：
- `backend/app/agent/graph/nodes.py`：`detect_environment` 调 `environment.detect` Skill；`generate_explanation` 调 `explanation.compose` Skill（失败回退模板）；移除未使用的 `analyze_environment` import 与 epsg 变量
- `backend/app/agent/conversation/planner.py`：两个工具执行标记与 note 更新
- `backend/tests/agent/test_analysis_skills.py`：任务图 skill 委托测试（共 9 项）
- `backend/tests/api/test_agent_chat_planner.py`：toolPlan 执行标记断言更新
- `frontend/src/components/chat/AgentTaskCard.vue`：计划摘要区分 Registry 执行 vs 等价执行
- README / 测试/开发报告：计数 256→257、阶段 11 说明；截图 01–10 刷新
