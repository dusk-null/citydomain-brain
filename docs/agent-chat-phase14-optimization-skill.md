# 阶段 14：`run_optimization` 的 MCLP 求解改经 SkillRegistry 执行 `optimization.solve_mclp`

> 阶段 13 见 [agent-chat-phase13-normalize-skill.md](agent-chat-phase13-normalize-skill.md)；阶段 1–12 见前序文档。
> 本阶段把任务执行图 MCLP 组合优化中的求解调用从直接 `solve_mclp(...)` 改为**经白名单 `SkillRegistry.execute("optimization.solve_mclp", …)`**；Skill/工具内部仍调用同一 OR-Tools `solve_mclp`。主解与 What-if 各设施数量场景的求解都走该 Skill。
>
> 现在任务图已有 **5 个节点**真正经 Registry 执行：`normalize_spatial_data → spatial.normalize`、`run_coverage_analysis → coverage.euclidean`、`detect_environment → environment.detect`、`run_optimization → optimization.solve_mclp`、`generate_explanation → explanation.compose`；加上对话图实际执行的 `task.create_analysis`，共 **6/11 个计划步骤**真正经 Registry 调用。其余 5 个仍为 `task_executor_equivalent`（见 §4）。

## 1. `optimization.solve_mclp` Skill 扩展

- `SolveMclpInput` 新增可选 `candidateCount: int|None (0..5000)`（默认 None → 既有 solve_mclp 从 covering 推导）。
- `SolveMclpOutput` 不变（`{solution: McplpSolution.summary(), timeLimitSeconds}`）。
- `AnalysisToolbox.solve_mclp(..., candidate_count=None)` 透传 `candidate_count` 给既有 `solve_mclp(weights, covering, k, time_limit_seconds, candidate_count)`。
- 仍为通用 MCLP 求解工具（输入 weights/covering/k），不计算 GIS/覆盖矩阵；不持久化结果；没有取消回调（见 §4）。

## 2. `WorkflowNodes.run_optimization` 改为经 Registry 求解

`backend/app/agent/graph/nodes.py`：

- 移除 `from app.spatial.optimization.mclp import solve_mclp`，改为导入 `McplpSolution`。
- 原 `solve_for(k_value)`：
  ```python
  solve_mclp(weights, covering, k_value, time_limit_seconds=time_limit, candidate_count=len(cands_by_index), cancel_check=…)
  ```
  现：
  ```python
  skill_result = self.container.skills.execute(
      "optimization.solve_mclp",
      {"weights": weights, "covering": covering, "k": k_value,
       "timeLimitSeconds": time_limit, "candidateCount": len(cands_by_index)},
      container=self.container, preconditions={},
  )
  # 失败 → AppError("OPTIMIZATION_FAILED", "MCLP 求解工具执行失败：…", {skill,error}, 422)
  summary = skill_result.output["solution"]
  return McplpSolution(status=summary["status"], objective_weight=float(summary["objectiveValue"]),
      selected_indices=[…], solve_time_ms=…, wall_time_seconds=…, gap=…, solver_status_raw=…, message=…,
      k=…, candidate_count=…, demand_count=…, demand_covered_count=…, model_scale=…, constraints=…)
  ```
- 主解 `solution = solve_for(k)` 与 What-if `solve_for(count)` 都经同一个白名单 Skill 执行；输出 `summary()` 重建既有 `McplpSolution` dataclass 供选中标记/What-if/结果持久化使用。
- `ws.optimization`/候选 selectedByOptimization/optimizationGroupRank/selectionMethod/What-if 场景/事件与结果输出沿用原逻辑；`_checkpoint(task_id)` 仍在求解调用后检查（取消不再在 CP-SAT 求解中实时响应；见 §4）。
- k=0（仅分析现状）分支在求解前已返回 `SKIPPED_COVERAGE_ONLY`，不会调用该 Skill。

## 3. Planner / 前端计划摘要同步

- `planner.py`：`optimization.solve_mclp` 改为 `execution="task_executor_registry"`、`invokedViaRegistry=true`（k=0 仍 skipped）；
- `toolPlanNote`：`spatial.normalize、environment.detect、coverage.euclidean、optimization.solve_mclp 与 explanation.compose` 由 TaskExecutor 节点经 SkillRegistry 实际调用；其余等价/尚未逐节点调用。
- 前端 `AgentTaskCard` 动态摘要：`Registry 工具计划 11 步：task.create_analysis 对话执行；5 项由 TaskExecutor 节点经 Registry 执行；5 项由 TaskExecutor 等价执行。`
- 现执行分类：
  - conversation_planner：`task.create_analysis`
  - task_executor_registry（5）：`spatial.normalize`、`environment.detect`、`coverage.euclidean`、`optimization.solve_mclp`、`explanation.compose`
  - task_executor_equivalent（5）：`map.locate_region`、`data.fetch_pharmacy_poi`、`data.fetch_roads`、`data.fetch_waterways`、`candidate.generate_and_score`
  - k=0 skipped：`candidate.generate_and_score`、`optimization.solve_mclp`

## 4. 边界与风险（须随交付说明）

- `optimization.solve_mclp` 的 `McplpSolution` 由 `summary()` 重建：`objective_weight` 取 summary 的 `objectiveValue`（已 round 6）；原直接求解保留完整 float。现有测试/E2E 通过（结果 metrics 按既有 round 输出）；极端小数精度可能有末位差异（正式来源仍以既有结果 JSON 为准）。
- 求解中取消不再实时响应（原 `cancel_check` 未传入 Skill；Skill schema 不允许传回调）；入口前与每次 Skill 返回后 `_checkpoint` 仍检查取消（What-if 各场景之间）。
- 主解/What-if 每次 solve 都经 Registry（schema 校验/JSON 往返/重建 McplpSolution），开销相对直接函数调用增加；MOCK E2E 正常（总时长约数秒）；REAL 未基准。
- 仍无逐工具 `TaskRecord.skillCalls`/独立 skill_call 审计（Registry 节点通过 Planner 标记+既有审计/事件体现）；`optimization.solve_mclp` 执行未写任务审计日志条目（结果中的优化指标/算法清单仍输出）。
- 剩余 5 个 `task_executor_equivalent` 工具未 Registry 执行：`map.locate_region`、`data.fetch_pharmacy_poi`、`data.fetch_roads`、`data.fetch_waterways`、`candidate.generate_and_score`（数据获取合并 acquire、候选生成节点）。
- `candidate.generate_and_score` 尚未输出 weights/covering 自动串联；Planner 固定计划无动态循环；`AGENT_MAX_TOOL_CALLS` 只统计 `task.create_analysis`。
- 未做：token 级 LLM 流式文本、统一序列化 `timeline`、多 Worker/持久化；单 Worker 内存 TaskStore/审计日志/会话草稿/toolbox 缓存重启丢失；阶段 6 预算为节点边界协作式检查。

## 5. 测试与验证

```powershell
cd backend
.\.venv\Scripts\python.exe -m ruff check app tests scripts\benchmark.py scripts\eval_agent_live.py
.\.venv\Scripts\python.exe -m pytest tests/agent/test_analysis_skills.py tests/api/test_agent_chat_planner.py -q
.\.venv\Scripts\python.exe -m pytest tests -q
cd ..\frontend
node scripts/e2e-mock.mjs
```

实测（2026-12-17，阶段 14）：
- Ruff 通过；后端全量 **257 passed, 1 skipped, 1197 warnings**（测试数持平，既有任务/MCLP/What-if/审计/后置校验全通过）。
- `tests/agent/test_analysis_skills.py`（9 项）：spy 测试新增断言 `optimization.solve_mclp` 被任务图实际调用（连同 spatial.normalize/environment.detect/explanation.compose/coverage.euclidean）；任务 COMPLETED、结果/后置校验正常、MCLP 选中与 What-if 场景数（3）正常。
- `tests/api/test_agent_chat_planner.py`（4 项）：`registry_executed` 加入 `optimization.solve_mclp`（5 registry / 5 equivalent）；note 断言更新；全部通过。
- 前端未改代码；阶段 11 typecheck/lint/test(10)/build 通过仍有效。
- **E2E-MOCK ALL GOOD（阶段 14 后端 + 前端动态摘要）**：流式解析 3947ms（本轮 LLM 波动） → 确认卡 → 改半径 1000m → 流式确认 → `task_cee4256d0f4a4545` COMPLETED（16 设施/65 候选/3 picked；`count=LLM_PARSED(3)`、`radius=USER_EXPLICIT(1000)`；`aiBadge=DeepSeek 润色 · 数字证据校验通过`；What-if 3 场景）→ 仅现状 → `task_3a5fc0925ed14c37` `SKIPPED_COVERAGE_ONLY`（无候选，覆盖/需求基线正常）→ 刷新恢复；截图 01–10 刷新（04 显示 5 registry / 5 equivalent）。
- 后端已重启到阶段 14：`http://127.0.0.1:8000`；前端 `http://127.0.0.1:5173/workspace`。

## 6. 改动文件（Stage 14）

新增：
- `docs/agent-chat-phase14-optimization-skill.md`

修改：
- `backend/app/application/analysis_toolbox.py`：`solve_mclp(..., candidate_count=None)` 透传
- `backend/app/agent/skills/analysis_skills.py`：`SolveMclpInput.candidateCount` + handler 透传
- `backend/app/agent/graph/nodes.py`：`run_optimization.solve_for` 经 Registry 调 `optimization.solve_mclp` 并重建 `McplpSolution`；imports 调整（移除 `solve_mclp`、导入 `McplpSolution`）
- `backend/app/agent/conversation/planner.py`：执行标记与 note
- `backend/tests/agent/test_analysis_skills.py`、`backend/tests/api/test_agent_chat_planner.py`：断言扩展
- README / 测试/开发报告：阶段 14 说明；截图 01–10（E2E task_cee4256d0f4a4545 / task_3a5fc0925ed14c37）
