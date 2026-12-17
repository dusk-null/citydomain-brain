# 阶段 9：补齐最后两个白名单工具（Registry 14/14）+ `optimization.solve_mclp` 通用求解 + `candidate.generate_and_score`

> 阶段 8 见 [agent-chat-phase8-analysis-skills.md](agent-chat-phase8-analysis-skills.md)；阶段 1–7 见对应文档。
> 本阶段把候选生成/单点评分与 MCLP 求解也注册为可独立调用/审计的 Skill：`candidate.generate_and_score`、`optimization.solve_mclp`。至此用户列出的首期工具名 **14 个全部在 Registry 中**（3 区域 + task.create_analysis + 阶段 8 的 8 个 + 本阶段 2 个）。**仍未把这些工具接入对话图 Planner 的自动多步编排/任务执行图统一节点**，见 §4。

## 1. 新增工具

### 1.1 `candidate.generate_and_score`

- 输入（`CandidateGenerateInput`）：
  `regionId: str`、`pharmaciesDataset: dict`（UnifiedDataset JSON）、`thresholdMeters: float(0,5000]`、`newFacilityCount: int(0..12)`、可选 `roadsDataset/waterwaysDataset/demandAnchorsDataset: dict|None`。
- 输出（`CandidateGenerateOutput`）：
  `regionId, thresholdMeters, requestedFacilityCount, demandPointCount, demandGridBasis?, demandGridIsProxy:true, demandGridNotPopulation:true, candidateCount, skipped, coverageOnly, selectedCandidateIds:[], singlePointTopIds[], candidates[]（Candidate.api_item 列表）, scoring{version,weightsOriginal,weightsApplied,unavailableDimensions}, hardConstraints, baselineCoverageRatio, warnings[], message?, note?`
- 实现：`AnalysisToolbox.generate_candidates`：
  - 解析 `UnifiedDataset`（无状态，不读 TaskWorkspace）；`epsg = region.metricCrs`；
  - 既有 `analyze_euclidean_coverage(region, pharmacies points, threshold, epsg, buffer_resolution)` → `coverage.uncovered_metric`；
  - 既有 `generate_demand_grid(region, spacing=demandGridMeters, max_points=maxDemandPoints, anchors=demandAnchorsDataset points（如有）, anchor_influence_radius_meters, weight_floor, epsg)`；
  - `newFacilityCount==0` → 不生成候选/不评分：`candidateCount=0, skipped=true, coverageOnly=true, selectedCandidateIds=[]`；
  - k>0：用既有 `generate_candidates(...)`（候选网格、距既有设施最小距离、水系排除缓冲、道路/水系评分、道路衰减、单点评分权重、strategy disclosures）→ 返回 `api_item()` 列表与 scoring/hardConstraints/baselineCoverageRatio；
  - 硬约束/水/路 metric 通过本地 `_union_metric`（与任务图同实现：shapely + project_to_metric + unary_union）；**不运行 MCLP/What-if**，输出 note 与 `selectedCandidateIds=[]` 明确此点；候选点不是可建设地块/审批结论。
- timeout 120s、risk MEDIUM、permissions `read:region_store/read:datasets`；preconditions 空（handler 校验 region/数据）。无缓存（每次调用重新计算，确定性数据由调用方提供）。

### 1.2 `optimization.solve_mclp`

- 输入（`SolveMclpInput`）：`weights: list[float]`（需求点权重）、`covering: list[list[int]]`（covering[i] 为覆盖需求 i 的候选索引）、`k:int(1..200)`、`timeLimitSeconds?: float(0,60]`。
- 输出（`SolveMclpOutput`）：`{solution: <既有 McplpSolution.summary()>, timeLimitSeconds}`；
  `solution` 含 `status/hasSolution/objectiveValue/objectiveUnit/selectedIndices/selectedCount/k/solveTimeMs/gap/solverStatusRaw/message/candidateCount/demandCount/demandCoveredCount/modelScale/constraints/algorithmName/algorithmVersion/solver`。
- 实现：`AnalysisToolbox.solve_mclp` 校验 `len(weights)==len(covering)`、`k` 合法后调用既有 `solve_mclp(weights, covering, k, time_limit_seconds=...)`；**它是通用 MCLP 求解器工具**，不负责从原始 GIS 构建 weights/covering（该覆盖矩阵由上游空间分析/调用方提供）。
- timeout 60s、risk LOW、permissions `read:weights/read:covering`。
- 注意：`candidate.generate_and_score` 当前不输出 MCLP 所需的 `weights/covering` 矩阵；两个工具目前**不能自动串联**成完整选址，需要后续 Planner/上游工具提供该矩阵（见 §4）。

## 2. Registry 终态（14 个，`GET /api/v1/agent/skills`）

```
region.resolve_administrative
region.resolve_address_buffer
region.use_current_drawing
task.create_analysis
map.locate_region
data.fetch_pharmacy_poi
data.fetch_roads
data.fetch_waterways
spatial.normalize
coverage.euclidean
environment.detect
candidate.generate_and_score
optimization.solve_mclp
explanation.compose
```

阶段 9 重启后端后实测 `GET /api/v1/agent/skills` → HTTP 200，`len(names)=14`（按上述顺序）。Registry 自描述包含输入输出 JSON Schema/timeout/risk/permissions/enabled；新增两个均 enabled=true、timeout>0。`tests/agent/test_analysis_skills.py` 的注册表测试断言 14 个、`test_agent_chat.py` 的 registry.names() 期望同步更新。

## 3. 测试与验证（Stage 9）

```powershell
cd backend
.\.venv\Scripts\python.exe -m ruff check app tests scripts\benchmark.py scripts\eval_agent_live.py
.\.venv\Scripts\python.exe -m pytest tests/agent/test_analysis_skills.py -q
.\.venv\Scripts\python.exe -m pytest tests -q
# 服务重启后
Invoke-RestMethod http://127.0.0.1:8000/api/v1/agent/skills
```

实测（2026-12-17）：
- Ruff 通过；后端全量 **252 passed, 1 skipped, 1084 warnings**（阶段 8 为 250；新增 2 项通过，无回归）。
- `tests/agent/test_analysis_skills.py` 由 6→**8** 项，新增：
  1. **candidate.generate_and_score**：`data.fetch_*`（MOCK pharmacies/roads/waterways）→ candidate skill k=2 成功；`candidateCount==len(candidates)`、`demandPointCount>0`、`demandGridIsProxy/NotPopulation=true`、`selectedCandidateIds=[]`、note 含“未运行 MCLP”、scoring version 存在；若候选>0，topIds=min(5,count) 且首项含 `cand_` id/score/scoreBreakdown。k=0 → `candidateCount=0, skipped=true, coverageOnly=true, selectedCandidateIds=[]`。
  2. **optimization.solve_mclp**：weights[1,2,3]、covering[[0],[0,1],[1]]、k=1 → solution `hasSolution=true, selectedIndices=[1], objectiveValue≈5.0`, timeLimitSeconds=2.0；weights/covering 长度不一致 → Registry `FAILED` code `MCLP_INPUT_INVALID`（toolbox 抛 AppError）。
- 既有 `test_agent_chat.py` 16 项通过（registry 14 项）。
- 后端已重启到阶段 9（`http://127.0.0.1:8000`），`GET /api/v1/agent/skills` → 200/14（上面顺序）。
- 前端未改；阶段 7 的 typecheck/lint/test(10)/build 通过仍有效；本轮未重跑浏览器 E2E（对话/任务执行路径未改）。

## 4. 边界与未完成项（目标仍 active）

- **Planner/对话图尚未自动编排这 14 个工具中的 10 个新工具**：`ConversationNodes.plan_capabilities` 仍只选择 `task.create_analysis`；`execute_tools` 仍只执行该任务创建 Skill；新工具没有进入对话响应 `plannedSkills/uiEvents/skillCalls` 自动流程，也不驱动任务 SSE/任务结果。
- **任务执行图仍非 Registry 驱动**：`backend/app/agent/graph/nodes.py` 的 17 节点仍直接调用 Application/算法；未统一为 `task/analysis → build_evidence → generate_explanation → post_validate` 的对话/任务共用节点；新工具执行不会写入 `TaskWorkspace`/任务审计/结果。
- **工具链尚不能自动完成选址**：`candidate.generate_and_score` 不输出 `weights/covering`，`optimization.solve_mclp` 只接受该矩阵；需后续 Planner 多步编排/工具间数据契约（或由 candidate 工具补充覆盖矩阵输出），以及调用上限/预算下的多工具执行。
- 新工具无 HTTP 执行端点/前端入口（仅 Registry + `GET /agent/skills` 自描述）；`data.fetch_*` 缓存仍单 Worker 内存、无失效；工具结果不持久化到任务仓库（独立调用只返回结果给调用方）。
- 仍未做：token 级 LLM 流式文本、统一序列化 `timeline`、多 Worker/持久化、阶段 6 已披露的预算/失败模式边界。
- **结论**：用户列出的首期工具名已全部进入白名单 Registry 并可独立执行/测试（14/14）；但“由对话 Planner 自动调用这些 GIS Skills 形成统一图并产出任务结果”的统一编排仍是最大剩余项，因此暂不将总目标标记完成。

## 5. 改动文件（Stage 9）

新增：
- `docs/agent-chat-phase9-registry-complete.md`

修改：
- `backend/app/application/analysis_toolbox.py`：`_dataset_points/_union_metric`；`generate_candidates()`；`solve_mclp()`
- `backend/app/agent/skills/analysis_skills.py`：`CandidateGenerateInput/Output`、`SolveMclpInput/Output`、handler、注册（在 explanation.compose 前）
- `backend/tests/agent/test_analysis_skills.py`：注册表 12→14 + 候选/ MCLP 两个测试（共 8 项）
- `backend/tests/api/test_agent_chat.py`：registry.names() 期望 14
- README / 测试/开发报告：计数 250→252；API `/agent/skills` 行更新为 14 个工具
