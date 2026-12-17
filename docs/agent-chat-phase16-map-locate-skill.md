# 阶段 16：`acquire_region_data` 经 SkillRegistry 执行 `map.locate_region`（任务图第 6 个 Registry 节点）

> 阶段 15 见 [agent-chat-phase15-skill-call-audit.md](agent-chat-phase15-skill-call-audit.md)；阶段 1–14 见前序文档。
> 本阶段把任务执行图 `acquire_region_data` 节点里的地图视图定位（center/bbox）改由**白名单 `SkillRegistry.execute("map.locate_region", …)`** 提供；算法仍为既有 `RegionService.get_region`（返回已登记区域），并将其实际调用写入任务审计 `skill_call`。
>
> 现在任务图已有 **6 个节点**真正经 Registry 执行：`acquire_region_data → map.locate_region`、`normalize_spatial_data → spatial.normalize`、`run_coverage_analysis → coverage.euclidean`、`detect_environment → environment.detect`、`run_optimization → optimization.solve_mclp`、`generate_explanation → explanation.compose`；加上对话图实际执行的 `task.create_analysis`，共 **7/11 个计划步骤**真正经 Registry 调用。其余 4 个仍为 `task_executor_equivalent`（见 §4）。

## 1. `acquire_region_data` 节点变更

`backend/app/agent/graph/nodes.py`：

- 保留 `store.get_region(state["region_id"])` 取 `RegionRecord`、设置 `ws.region`。
- 新增：
  ```python
  viewport_result = self.container.skills.execute(
      "map.locate_region", {"regionId": region.regionId}, container=self.container, preconditions={}
  )
  self._audit_skill(task_id, "acquire_region_data", viewport_result)
  # 失败 → AppError("REGION_VIEWPORT_UNAVAILABLE", "地图区域定位工具执行失败：…", {skill,error}, 422)
  viewport = viewport_result.output
  ```
- `resolved["centroid"] = viewport["center"]`、`resolved["bbox"] = viewport["bbox"]`（Skill 返回与 `region.centroid/bbox` 相同的 WGS84 坐标）；其余 resolved 字段仍来自 RegionRecord（area/name/CRS/transforms/warnings 等）。
- 仍发布 `region_resolved` 事件并返回 `region_resolved + warnings`。
- Skill 失败（region 缺 centroid/bbox、输入/输出校验失败）→ 任务显式 `REGION_VIEWPORT_UNAVAILABLE`（422），不继续用空视图；RegionRecord 正常时无行为差异。
- 新 `skill_call` 审计条目：stage=`acquire_region_data`、skill=`map.locate_region`（成功/失败都记，由阶段 15 `_audit_skill` 统一写入）。

## 2. Planner / 前端计划摘要同步

- `planner.py`：`map.locate_region` → `execution="task_executor_registry"`、`invokedViaRegistry=true`；
- `toolPlanNote`：`map.locate_region、spatial.normalize、environment.detect、coverage.euclidean、optimization.solve_mclp 与 explanation.compose` 由 TaskExecutor 节点经 SkillRegistry 实际调用；其余能力仍等价/尚未逐节点调用。
- 前端 `AgentTaskCard` 动态摘要：`Registry 工具计划 11 步：task.create_analysis 对话执行；6 项由 TaskExecutor 节点经 Registry 执行；4 项由 TaskExecutor 等价执行。`
- 执行分类：
  - conversation_planner：`task.create_analysis`
  - task_executor_registry（6）：`map.locate_region`、`spatial.normalize`、`environment.detect`、`coverage.euclidean`、`optimization.solve_mclp`、`explanation.compose`
  - task_executor_equivalent（4）：`data.fetch_pharmacy_poi`、`data.fetch_roads`、`data.fetch_waterways`、`candidate.generate_and_score`
  - k=0 skipped：`candidate.generate_and_score`、`optimization.solve_mclp`

## 3. 测试与验证

```powershell
cd backend
.\.venv\Scripts\python.exe -m ruff check app tests scripts\benchmark.py scripts\eval_agent_live.py
.\.venv\Scripts\python.exe -m pytest tests/agent/test_analysis_skills.py tests/api/test_agent_chat_planner.py tests/agent/test_audit_post_validation.py -q
.\.venv\Scripts\python.exe -m pytest tests -q
cd ..\frontend
node scripts/e2e-mock.mjs
```

实测（2026-12-17，阶段 16）：
- Ruff 通过；后端全量 **257 passed, 1 skipped, 1197 warnings**（测试数持平；既有任务/审计/规划测试全部通过）。
- `tests/agent/test_analysis_skills.py`（9 项）：spy 测试新增断言任务实际调用 `map.locate_region`（连同 spatial.normalize/environment.detect/coverage.euclidean/optimization.solve_mclp/explanation.compose）；任务 COMPLETED、结果/后置校验正常。
- `tests/api/test_agent_chat_planner.py`（4 项）：`registry_executed` 加入 `map.locate_region`（6 registry / 4 equivalent）；note 断言更新。
- `tests/agent/test_audit_post_validation.py`：skill_call 审计集合新增 `map.locate_region`；审计断言通过。
- 前端未改代码；阶段 11 typecheck/lint/test(10)/build 通过仍有效。
- **E2E-MOCK ALL GOOD（阶段 16 后端 + 前端动态摘要）**：流式解析 2635ms → 确认卡 → 改半径 1000m → 流式确认 → `task_4eda47a2b3774b0f` COMPLETED（16 设施/65 候选/3 picked；`count=LLM_PARSED(3)`、`radius=USER_EXPLICIT(1000)`；What-if 3 场景；数字证据校验通过）→ 仅现状 → `task_06e1667365654158` `SKIPPED_COVERAGE_ONLY`（无候选）→ 刷新恢复；截图 01–10 刷新（04 显示 6 registry / 4 equivalent）。
- 后端已重启到阶段 16：`http://127.0.0.1:8000`；前端 `http://127.0.0.1:5173/workspace`。

## 4. 未完成项 / 边界（目标仍 active）

- **剩余 4 个 `task_executor_equivalent` 工具仍未被任务图调用**：`data.fetch_pharmacy_poi`、`data.fetch_roads`、`data.fetch_waterways`、`candidate.generate_and_score`（数据获取为合并 `MapDataService.acquire`，候选生成节点仍直接调 `generate_demand_grid`/`generate_candidates` 等）。
- 数据获取阶段需同时拿到全部分层、network_stats、fallback/timings 与模式披露，当前三个分层 `data.fetch_*` 技能不是直接 drop-in；候选节点需要的内部 `DemandGrid`/`CandidateGenerationResult` 对象需额外序列化契约，尚未改造。
- `map.locate_region` 仅返回已登记区域定位参数，不计算几何；若 RegionRecord 缺 centroid/bbox，任务会显式 `REGION_VIEWPORT_UNAVAILABLE`（原实现可能继续携带空值）；正常路径无差异。
- 仍非 token 级 LLM 流式文本；统一序列化 `timeline` 未实现；单 Worker 内存 TaskStore/审计日志/会话草稿/toolbox 缓存重启丢失；阶段 6 预算为节点边界协作式检查；工具经 Registry 的 JSON 序列化/重建开销与取消延迟（阶段 12–14 已披露）仍适用；`candidate.generate_and_score` 尚未输出 weights/covering 自动串联。
- `skill_call` 审计只记元数据（outputKeys），不记完整输出；`task.create_analysis`/区域 Skills 不写入任务审计。截图 19 为阶段 15 的 10 条审计示例；阶段 16 正常任务会再多一条 `map.locate_region` 的 `skill_call`（典型 11 条），本轮未重拍 19。

## 5. 改动文件（Stage 16）

新增：
- `docs/agent-chat-phase16-map-locate-skill.md`

修改：
- `backend/app/agent/graph/nodes.py`：`acquire_region_data` 经 `map.locate_region` Skill 获取 center/bbox + `_audit_skill`
- `backend/app/agent/conversation/planner.py`：map 执行标记 + note
- `backend/tests/agent/test_analysis_skills.py`：spy 测试加入 map.locate_region
- `backend/tests/api/test_agent_chat_planner.py`：registry_executed + note 断言
- `backend/tests/agent/test_audit_post_validation.py`：skill_call 集合加入 map.locate_region
- README / 测试/开发报告：阶段 16 说明；截图 01–10（E2E task_4eda47a2b3774b0f / task_06e1667365654158）
