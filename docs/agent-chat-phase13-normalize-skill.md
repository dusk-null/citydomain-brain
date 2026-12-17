# 阶段 13：`normalize_spatial_data` 经 SkillRegistry 执行 `spatial.normalize`（任务图第 4 个 Registry 节点）

> 阶段 12 见 [agent-chat-phase12-coverage-skill.md](agent-chat-phase12-coverage-skill.md)；阶段 1–11 见前序文档。
> 本阶段把任务执行图 `normalize_spatial_data` 节点中的空间标准化改为**经白名单 `SkillRegistry.execute("spatial.normalize", …)`**；内部仍调用同一 `SpatialNormalizer.normalize_all`（坐标统一/区域裁剪/几何有效性处理），输出重建为 `UnifiedDataset` 字典写回 `ws.datasets`。
>
> 现在任务图已有 **4 个节点**真正经 Registry 执行：`normalize_spatial_data → spatial.normalize`、`run_coverage_analysis → coverage.euclidean`、`detect_environment → environment.detect`、`generate_explanation → explanation.compose`；加上对话图实际执行的 `task.create_analysis`，共 **5/11 个计划步骤**真正经 Registry 调用。其余 6 个仍为 `task_executor_equivalent`（见 §4）。

## 1. `normalize_spatial_data` 节点变更

`backend/app/agent/graph/nodes.py`：

- 数据获取（`MapDataService.acquire`、数据模式/fallback/事件/task元数据）不变，仍在该节点前半段执行。
- 原：`normalized = self.normalizer.normalize_all(outcome.datasets, region_geom, check_cancel=lambda: self._checkpoint(task_id))`
- 现：
  ```python
  raw_payload = {key: ds.model_dump(mode="json") for key, ds in outcome.datasets.items()}
  skill_result = self.container.skills.execute(
      "spatial.normalize",
      {"regionId": region.regionId, "datasets": raw_payload},
      container=self.container, preconditions={},
  )
  # 失败/输出非 dict → AppError("SPATIAL_ANALYSIS_FAILED", "空间标准化工具执行失败：…", {skill,error}, 422)
  normalized = {key: UnifiedDataset.model_validate(value) for key, value in skill_result.output["datasets"].items()}
  # 解析失败 → AppError("SPATIAL_ANALYSIS_FAILED", "…无法解析为 UnifiedDataset…", 500)
  self._checkpoint(task_id)
  ws.datasets = normalized
  ```
- `spatial.normalize` Skill 经 `AnalysisToolbox.normalize_datasets` 调既有 `SpatialNormalizer.normalize_all`，输出 `datasets{key: UnifiedDataset JSON}/datasetKeys/featureCounts/warnings`；节点重建 `UnifiedDataset` 对象后，后续 `meta = [ds.metadata()]`、warnings、pharmacies 空检查、`spatial_data_normalized` 事件、`dataset_refs`、`effective_data_mode` 等返回与原实现完全一致。
- 移除了节点对 `normalizer.normalize_all` 的直接调用；新增 `from app.domain.dataset import UnifiedDataset`。
- **取消语义变化**：原 `normalize_all(..., check_cancel=lambda: self._checkpoint(task_id))` 可在标准化过程中逐数据集中断；现在 Skill 调用内无 check_cancel，节点在 Skill 完成后调用 `self._checkpoint(task_id)`。入口前（`_enter`）仍检查取消；标准化中途取消会延迟到完成后生效（见 §4 限制）。
- 性能：原始数据集经 JSON 序列化 → Skill 内重新解析 → 输出 JSON → 节点重建 `UnifiedDataset`；MOCK 测试/E2E 正常（E2E 全流程仍约数秒），REAL 大数据集有额外序列化/反序列化开销（未基准）。

## 2. Planner / 前端计划摘要同步

- `planner.py`：`spatial.normalize` 改为 `execution="task_executor_registry"`、`invokedViaRegistry=true`；
- `toolPlanNote` 更新为：`task.create_analysis` 对话执行；`spatial.normalize、environment.detect、coverage.euclidean 与 explanation.compose` 由 TaskExecutor 节点经 SkillRegistry 实际调用；其余能力仍等价执行/尚未逐节点通过 SkillRegistry 调用。
- 前端 `AgentTaskCard` 动态计数自动为：
  `Registry 工具计划 11 步：task.create_analysis 对话执行；4 项由 TaskExecutor 节点经 Registry 执行；6 项由 TaskExecutor 等价执行。`（仅现状追加跳过 2 项）；本轮前端无代码改动。
- 当前执行分类：
  - conversation_planner：`task.create_analysis`
  - task_executor_registry：`spatial.normalize`、`environment.detect`、`coverage.euclidean`、`explanation.compose`（4）
  - task_executor_equivalent：`map.locate_region`、`data.fetch_pharmacy_poi`、`data.fetch_roads`、`data.fetch_waterways`、`candidate.generate_and_score`、`optimization.solve_mclp`（6）
  - k=0 skipped：`candidate.generate_and_score`、`optimization.solve_mclp`

## 3. 测试与验证

```powershell
cd backend
.\.venv\Scripts\python.exe -m ruff check app tests scripts\benchmark.py scripts\eval_agent_live.py
.\.venv\Scripts\python.exe -m pytest tests/agent/test_analysis_skills.py tests/api/test_agent_chat_planner.py -q
.\.venv\Scripts\python.exe -m pytest tests -q
cd ..\frontend
node scripts/e2e-mock.mjs
```

实测（2026-12-17，阶段 13）：
- Ruff 通过；后端全量 **257 passed, 1 skipped, 1197 warnings**（测试数持平；原有任务/覆盖/候选/MCLP/审计/后置校验全通过）。
- `tests/agent/test_analysis_skills.py`（9 项）：spy 测试新增断言 **`spatial.normalize` 被任务图实际调用**（连同 coverage/environment/explanation）；任务 COMPLETED、结果/后置校验正常。
- `tests/api/test_agent_chat_planner.py`（4 项）：`registry_executed` 集合加入 `spatial.normalize`（4 registry / 6 equivalent）；note 断言更新；全部通过。
- 前端未改代码；阶段 11 typecheck/lint/test(10)/build 通过仍有效。
- **E2E-MOCK ALL GOOD（阶段 13 后端 + 前端动态摘要）**：流式解析 3154ms → 确认卡 → 改半径 1000m → 流式确认 → `task_dd83592a13594eea` COMPLETED（16 设施/65 候选/3 picked；`count=LLM_PARSED(3)`、`radius=USER_EXPLICIT(1000)`；`aiBadge=DeepSeek 润色 · 数字证据校验通过`）→ 仅现状 → `task_b0908af61f8e4574` `SKIPPED_COVERAGE_ONLY`（无候选，覆盖/需求基线正常）→ 刷新恢复；截图 01–10 刷新（04 显示 4 registry / 6 equivalent）。
- 后端已重启到阶段 13：`http://127.0.0.1:8000`；前端 `http://127.0.0.1:5173/workspace`。

## 4. 未完成项 / 限制（目标仍 active）

- **剩余 6 个 `task_executor_equivalent` 工具仍未被任务图调用**：`map.locate_region`、`data.fetch_pharmacy_poi/roads/waterways`、`candidate.generate_and_score`、`optimization.solve_mclp`；对应任务阶段（acquire 数据获取、候选生成、MCLP）仍直接调 Application/算法。
- 数据获取阶段使用合并的 `MapDataService.acquire`（含所有层/网络诊断/fallback），目前无法直接由三个分层的 `data.fetch_*` 技能替代；`map.locate_region` 无对应任务节点（区域视图由既有区域信息计算）。
- 逐工具 `TaskRecord.skillCalls`/独立 skill 审计仍未记录（Registry 调用的 4 个节点通过 Planner 标记与既有审计/事件体现）；如需要可按阶段 4 审计格式追加 `skill_call` 记录（会改变既有审计条目测试）。
- 经 Skill 传输标准化数据集/几何有 JSON 开销；标准化/覆盖进行中的协作式取消延迟到 Skill 完成后检查；失败时任务显式失败（SPATIAL_ANALYSIS_FAILED）不降级伪造。
- `candidate.generate_and_score` 尚未输出 weights/covering 供 MCLP 自动串联；Planner 固定计划无动态循环；`AGENT_MAX_TOOL_CALLS` 仅统计 `task.create_analysis`。
- 未做：token 级 LLM 流式文本、统一序列化 `timeline`、多 Worker/持久化；单 Worker 内存 TaskStore/审计/会话草稿/toolbox 缓存重启丢失；阶段 6 预算为节点边界协作式检查。

## 5. 改动文件（Stage 13）

新增：
- `docs/agent-chat-phase13-normalize-skill.md`

修改：
- `backend/app/agent/graph/nodes.py`：`normalize_spatial_data` 经 `spatial.normalize` Skill；新增 `UnifiedDataset` import
- `backend/app/agent/conversation/planner.py`：`spatial.normalize` 执行标记 + note
- `backend/tests/agent/test_analysis_skills.py`：spy 测试加入 spatial.normalize
- `backend/tests/api/test_agent_chat_planner.py`：registry_executed 加入 spatial.normalize + note 断言
- README / 测试/开发报告：阶段 13 说明；截图 01–10（E2E task_dd83592a13594eea / task_b0908af61f8e4574）
