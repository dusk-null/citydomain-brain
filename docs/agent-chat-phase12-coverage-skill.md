# 阶段 12：`run_coverage_analysis` 任务节点真正经 SkillRegistry 执行（`coverage.euclidean`）

> 阶段 11 见 [agent-chat-phase11-task-skill-delegation.md](agent-chat-phase11-task-skill-delegation.md)；阶段 1–10 见前序文档。
> 本阶段把任务执行图的覆盖分析节点由直接调 `analyze_euclidean_coverage` 改为**经白名单 SkillRegistry 调 `coverage.euclidean`**，并由该 Skill 返回米制 GeoJSON 以重建既有 `CoverageResult` 供候选/MCLP 使用。算法/指标口径未变。
>
> 至此任务图已有 **3 个节点**真正经 Registry 执行：`run_coverage_analysis → coverage.euclidean`、`detect_environment → environment.detect`、`generate_explanation → explanation.compose`；加上对话图实际执行的 `task.create_analysis`，共 **4/11 个计划步骤**真正经 Registry 调用。其余 7 个仍为 `task_executor_equivalent`（见 §5）。

## 1. Skill `coverage.euclidean` 扩展（向后兼容）

- `CoverageEuclideanInput` 新增 `includeGeometry: bool = False`（默认 false → 独立工具输出仍轻量，不含几何）。
- `CoverageEuclideanOutput` 新增可选字段（仅 includeGeometry=true 时填充）：
  - `coverageGeoJson: dict|None`：`coverage.coverage_metric` 的 GeoJSON（米制 CRS，Shapely mapping）
  - `uncoveredGeoJson: dict|None`
  - `regionGeoJson: dict|None`
  - `bufferResolution: int|None`
  - `facilityBufferCount: int|None`
  - `metricBounds: list[float]|None`
- `AnalysisToolbox.coverage_euclidean(..., include_geometry=False)`：算法仍只调既有 `analyze_euclidean_coverage`；include_geometry=true 时附加几何/边界元数据；metrics/note 不变。
- 默认（includeGeometry 缺省/false）的独立工具输出与阶段 8–9 测试完全一致，不携带几何。

## 2. `WorkflowNodes.run_coverage_analysis` 改为调用白名单 Skill

`backend/app/agent/graph/nodes.py`：

1. 不再直接 `analyze_euclidean_coverage(...)`；改为：
   ```python
   skill_result = self.container.skills.execute(
       "coverage.euclidean",
       {"regionId": region.regionId,
        "pharmaciesDataset": ws.datasets["pharmacies"].model_dump(mode="json"),
        "thresholdMeters": threshold,
        "bufferResolution": int(strategy.internal.get("bufferResolution", 16)),
        "includeGeometry": True},
       container=self.container, preconditions={},
   )
   ```
2. 失败（schema/异常）→ 显式 `AppError("SPATIAL_ANALYSIS_FAILED", "覆盖分析工具执行失败：…", details={skill,error}, 422)`，不继续伪造指标。
3. 成功 → 从输出 `metrics/metricEpsg/thresholdMeters/facilityCount/facilityBufferCount/regionGeoJson/coverageGeoJson/uncoveredGeoJson/bufferResolution/metricBounds` 重建既有 `CoverageResult` dataclass（Shapely shape 解析米制 GeoJSON）；解析失败显式 `SPATIAL_ANALYSIS_FAILED`（500，带 skill 信息）。
4. `self._checkpoint(task_id)` 在 Skill 执行后检查取消（注意：覆盖计算进行中的协作式取消改为在完成后检查；阶段入口仍检查取消；见 §5 限制）。
5. `ws.coverage = coverage`；`metrics = coverage.metrics()`；仍发布 `coverage_analysis_completed` 事件并返回 `coverage_metrics`。
6. 移除了 nodes.py 对 `analyze_euclidean_coverage` 的直接 import，新增 `CoverageResult` import；`_dataset_points` 仍被 generate_candidates 使用，保留。
7. 后续 `generate_candidates`、`run_optimization` 等仍使用重建的 `coverage.uncovered_metric`/`metric_epsg` 等，测试验证行为一致（MOCK 全量任务通过）。

## 3. Planner / 前端计划摘要同步

- `planner.py`：`coverage.euclidean` 改为 `execution="task_executor_registry"`、`invokedViaRegistry=true`；
- `toolPlanNote`：改为 “…environment.detect、explanation.compose 与 coverage.euclidean 由 TaskExecutor 节点经 SkillRegistry 实际调用；其余能力…等价执行，尚未逐节点通过 SkillRegistry 调用。”
- 前端 `AgentTaskCard` 摘要自动变为：
  `Registry 工具计划 11 步：task.create_analysis 对话执行；3 项由 TaskExecutor 节点经 Registry 执行；7 项由 TaskExecutor 等价执行。`（仅现状仍追加跳过 2 项）；`AgentTaskCard.vue` 本轮无代码改动（上一阶段已按 `execution` 动态计数）。
- 执行标记统计（14 个 Registry 工具中）：
  - conversation_planner：`task.create_analysis`
  - task_executor_registry：`environment.detect`、`explanation.compose`、`coverage.euclidean`
  - task_executor_equivalent（7 个 delegated）：`map.locate_region`、`data.fetch_pharmacy_poi`、`data.fetch_roads`、`data.fetch_waterways`、`spatial.normalize`、`candidate.generate_and_score`、`optimization.solve_mclp`
  - k=0 skipped：`candidate.generate_and_score`、`optimization.solve_mclp`

## 4. 测试与验证

```powershell
cd backend
.\.venv\Scripts\python.exe -m ruff check app tests scripts\benchmark.py scripts\eval_agent_live.py
.\.venv\Scripts\python.exe -m pytest tests/agent/test_analysis_skills.py tests/api/test_agent_chat_planner.py -q
.\.venv\Scripts\python.exe -m pytest tests -q
cd ..\frontend
node scripts/e2e-mock.mjs
```

实测（2026-12-17，阶段 12）：
- Ruff 通过；后端全量 **257 passed, 1 skipped, 1197 warnings**（无新增测试数；阶段 11 为 257）。
- `tests/agent/test_analysis_skills.py::test_task_graph_invokes_environment_and_explanation_via_skill_registry`（名称保留，断言扩展）：spy `container.skills.execute` 确认 MOCK 任务实际调用 **`coverage.euclidean`**、`environment.detect`、`explanation.compose`；任务 COMPLETED；结果 environment/explanation/postValidation 正常（总 9 项测试通过）。
- `tests/api/test_agent_chat_planner.py`：`registry_executed` 断言集合加入 `coverage.euclidean`（3 项 registry，7 项 equivalent）；note 断言更新；4 项 Planner 测试通过。
- `tests/api/test_tasks.py` 等既有任务/覆盖/候选/MCLP/审计/后置校验测试全通过，证明重建 `CoverageResult` 后 metrics/候选/What-if/后置校验行为一致。
- 前端未改代码（计划摘要动态）；阶段 11 typecheck/lint/test(10)/build 仍有效。
- **E2E-MOCK ALL GOOD（阶段 12 后端 + 阶段 11 前端摘要）**：流式解析 3229ms → 确认卡 → 改半径 1000m → 流式确认 → `task_3024daacdd1843dd` COMPLETED（16 设施/65 候选/3 picked；count=LLM_PARSED(3)/radius=USER_EXPLICIT(1000)；aiBadge 数字证据校验通过）→ 仅现状 → `task_4f85b59e60fe43b0` `SKIPPED_COVERAGE_ONLY`（无候选、覆盖/需求基线正常）→ 刷新恢复；截图 01–10 刷新（04 显示“3 项由 TaskExecutor 节点经 Registry 执行；7 项等价执行”）。
- 后端已重启到阶段 12：`http://127.0.0.1:8000`；前端仍 `http://127.0.0.1:5173/workspace`。

## 5. 边界 / 未完成项（目标仍 active）

- **仍未完全统一/Registry 化**：7 个 `task_executor_equivalent` 工具仍未被任务图实际调用（`map.locate_region`、`data.fetch_pharmacy_poi/roads/waterways`、`spatial.normalize`、`candidate.generate_and_score`、`optimization.solve_mclp`）；对应任务阶段（acquire/normalize/candidates/MCLP）仍直接调 Application/算法；未逐工具写入 `skillCalls`/独立审计（当前 `coverage.euclidean`/environment/explanation 的 Registry 调用也未写入 `TaskRecord.skillCalls`，仅通过 Planner 标记/既有 node 审计体现；`coverage` 与 environment 调用没有新增 task audit 条目）。
- 经 Skill 传输的 Geometry/数据集有 JSON 序列化/反序列化开销（coverage 米制 GeoJSON、environment datasets）；真实大数据集性能未基准测试。
- 覆盖分析进行中的协作式取消无法及时中断（Skill 调用内无 `check_cancel`）；入口前与 Skill 完成后仍检查取消；极端取消时序与旧实现不同。
- `candidate.generate_and_score` 尚未输出 weights/covering 供 `optimization.solve_mclp` 自动串联；Planner 仍固定计划，无动态循环/重规划；`AGENT_MAX_TOOL_CALLS` 只约束 `task.create_analysis`。
- 未做：token 级 LLM 流式文本、统一序列化 `timeline`、多 Worker/持久化；单 Worker 内存 TaskStore/审计/会话草稿/toolbox 采集缓存重启丢失；阶段 6 预算为节点边界协作式检查。

## 6. 改动文件（Stage 12）

新增：
- `docs/agent-chat-phase12-coverage-skill.md`

修改：
- `backend/app/application/analysis_toolbox.py`：`coverage_euclidean(include_geometry=False)` + 可选几何/边界输出
- `backend/app/agent/skills/analysis_skills.py`：`CoverageEuclideanInput.includeGeometry`、`CoverageEuclideanOutput` 可选几何字段、handler 透传
- `backend/app/agent/graph/nodes.py`：`run_coverage_analysis` 改经 `coverage.euclidean` Skill，重建 `CoverageResult`；imports 调整
- `backend/app/agent/conversation/planner.py`：coverage 执行标记 + note
- `backend/tests/agent/test_analysis_skills.py`：spy 测试加入 coverage 断言
- `backend/tests/api/test_agent_chat_planner.py`：registry_executed 加入 coverage + note 断言
- README / 测试/开发报告：阶段 12 说明、E2E 任务号刷新；截图 01–10
