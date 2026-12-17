# 阶段 8：白名单 GIS/数据/解释 Skills（Skill Registry 4 → 12）+ 工具自描述接口

> 阶段 1–7 见 [agent-chat-phase1.md](agent-chat-phase1.md) … [agent-chat-phase7-audit-ui.md](agent-chat-phase7-audit-ui.md)。
> 本阶段把此前仅由既有 17 节点任务执行图执行的能力中的 **8 个**接入 `container.skills: SkillRegistry`，成为可独立校验、执行与审计的白名单工具；并新增只读 `GET /api/v1/agent/skills` 自描述。**这些新工具尚未被对话图 Planner 自动选择/编排，也未接入任务图的统一节点执行**；见 §5 边界与未完成项。

## 1. 注册表现状（12 个，registryVersion `1.0.0`）

| # | 名称 | 类别 | 阶段 | 执行入口 |
|---|---|---|---|---|
| 1 | `region.resolve_administrative` | 区域 | 1 | `RegionService.create_administrative` |
| 2 | `region.resolve_address_buffer` | 区域 | 1 | `RegionService.create_address_buffer` |
| 3 | `region.use_current_drawing` | 区域 | 1 | `RegionService.get_region` |
| 4 | `task.create_analysis` | 任务 | 2 | `TaskService.create_task`（仅确认后） |
| 5 | `map.locate_region` | 地图 | **8** | `AnalysisToolbox.locate_region` → `RegionService.get_region` |
| 6 | `data.fetch_pharmacy_poi` | 数据 | **8** | `AnalysisToolbox.fetch_layer("pharmacies")` → `MapDataService.acquire` |
| 7 | `data.fetch_roads` | 数据 | **8** | `AnalysisToolbox.fetch_layer("roads")` → `MapDataService.acquire` |
| 8 | `data.fetch_waterways` | 数据 | **8** | `AnalysisToolbox.fetch_layer("waterways")` → `MapDataService.acquire` |
| 9 | `spatial.normalize` | 空间 | **8** | `AnalysisToolbox.normalize_datasets` → `SpatialNormalizer.normalize_all` |
| 10 | `coverage.euclidean` | 空间 | **8** | `AnalysisToolbox.coverage_euclidean` → 既有 `analyze_euclidean_coverage` |
| 11 | `environment.detect` | 空间 | **8** | `AnalysisToolbox.detect_environment` → 既有 `analyze_environment` |
| 12 | `explanation.compose` | 解释 | **8** | `AnalysisToolbox.compose_explanation` → 既有 `ExplanationGenerator.polish` |

**仍未注册（2 个，下一阶段）**：`candidate.generate_and_score`、`optimization.solve_mclp`（目前只在既有 TaskExecutor 任务图内执行）。

## 2. 新增 Skills 的输入/输出 Schema（Pydantic，定义在 `app/agent/skills/analysis_skills.py`）

所有 Input 继承 `SkillInput`（`extra="forbid"`）；所有 Output 也继承 `SkillInput` 并在 Registry 中二次校验/序列化。`preconditions` 均为空（工具自身在 handler 校验 region/mode/datasets）；`maxRetries=0`、`retryPolicy="NONE"`。

| Skill | Input 字段 | Output 字段 | timeout / risk |
|---|---|---|---|
| `map.locate_region` | `regionId: str(1..160)` | `regionId, name?, center:[lon,lat], bbox:[w,s,e,n], fit:true, internalCoordinateSystem, displayCoordinateSystem, note` | 5s / LOW |
| `data.fetch_pharmacy_poi` / `data.fetch_roads` / `data.fetch_waterways` | `regionId: str`, `requestedDataMode?: "REAL"|"MOCK"|"AUTO"`, `applicationType="PHARMACY"` | `layer("pharmacies"/"roads"/"waterways"), regionId, applicationType, requestedDataMode, effectiveDataMode, dataset(UnifiedDataset JSON), warnings[], networkDiagnosticsReason?, fallback?, timingsMs, cacheUsed` | 60s / MEDIUM |
| `spatial.normalize` | `regionId: str`, `datasets: dict[str, UnifiedDatasetJSON]` | `regionId, datasets{key: UnifiedDatasetJSON}, datasetKeys[], featureCounts{key:int}, warnings[]` | 60s / LOW |
| `coverage.euclidean` | `regionId: str`, `pharmaciesDataset: dict`, `thresholdMeters: float(0,5000]`, `bufferResolution: int(4..64, default 16)` | `regionId, thresholdMeters, facilityCount, metricEpsg, metrics{distanceType:"EUCLIDEAN", areaCoverageRatio, coveredAreaSquareMeters, uncoveredAreaSquareMeters, regionAreaSquareMeters, facilityCount, thresholdMeters, algorithmName/version, …}, note` | 120s / LOW |
| `environment.detect` | `regionId: str`, `datasets: dict[str, UnifiedDatasetJSON]`, `networkStats?: dict`, `networkDiagnosticsReason?: str`, `dataMode?: str` | `regionId, environment{areaSquareKilometers, roadLengthKilometers, roadDensityKmPerKm2, roadFeatureCount, waterFeatureCount, waterArea/Length, bridgeCount, tunnelCount, network, networkCoverageEnabled:false, warnings[], summary, …}, dataMode` | 30s / LOW |
| `explanation.compose` | `evidence: dict`, `templateSummary?: str` | `templateSummary, narration, llmUsed, validation, warning?, rejectedNumbers[], audit{model,temperature,seed,promptVersion,rawOutput,tokenUsage,attempts,validation,fallbackReason}` | 45s / LOW |

- `data.fetch_*` 的 `dataset` 是 `UnifiedDataset.model_dump(mode="json")`（含 geojson、dataset_type、feature_count、data_mode、warnings 等）；`spatial.normalize`/`environment.detect`/`coverage.euclidean` 可直接串联 `data.fetch_*` 的输出（测试覆盖 MOCK 链）。
- 模式语义沿用 `MapDataService.acquire`：REAL 失败不静默降级；MOCK 显式标注；AUTO 仅 `ALLOW_AUTO_MOCK_FALLBACK=true` 时降级并带 fallback/warnings；`data.fetch_*` 输出 requested/effective 模式与 warnings，不隐藏模拟数据。
- `coverage.euclidean` 只计算**既有设施欧氏面积覆盖**（非需求代理、非候选点、非 MCLP、非网络覆盖）；`note` 明确披露。
- `explanation.compose` 只做语言组织（LLM 数字回查仍在 `ExplanationGenerator` 内）；不会修改任何指标/证据/任务结果；无 Key/关闭时返回 `TEMPLATE_ONLY`。
- `map.locate_region` 返回内部 WGS84 中心/bbox + 显示 GCJ02 提示，不重算几何。

## 3. Application 入口：`AnalysisToolbox`（`backend/app/application/analysis_toolbox.py`）

- 新容器属性 `container.toolbox = AnalysisToolbox(settings, region_service, map_data, applications, normalizer, explainer)`（`infrastructure/container.py` 在 `explainer` 后创建）。
- `fetch_layer`：
  - 校验 `layer ∈ {pharmacies, roads, waterways}`、`dataMode ∈ DataMode`、`applicationType` 可解析；
  - `RegionService.get_region` → `MapDataService.acquire(region, requested_mode, strategy)`（与任务图同一数据获取/模式披露/失败处理）；
  - **采集缓存**：单 Worker 内存 `_acquisition_cache[(regionId, effectiveRequestedMode, applicationType)] = AcquisitionOutcome`；同一区域/模式/行业首次 `data.fetch_pharmacy_poi` 后，`data.fetch_roads`/`data.fetch_waterways` 复用同一次 `acquire` 结果（输出 `cacheUsed:true`），不重复请求高德/OSM/MOCK Provider。缓存不失效、重启清空；未参与任务执行图（任务图仍按自身流程采集，互不共享）。
  - 若 `outcome.datasets` 缺该 layer → 显式 `AppError DATA_LAYER_UNAVAILABLE`（经 Registry → `SKILL_EXECUTION_FAILED`/code；不伪造空数据层）。
- `normalize_datasets`：解析 `UnifiedDataset` 字典 → `shape_from_geojson(region.geometry)` → `SpatialNormalizer.normalize_all`；空输入/非法数据集 → 显式 `AppError`。
- `coverage_euclidean`：从 `pharmaciesDataset.geojson` 取 Point 坐标（WGS84）→ `analyze_euclidean_coverage(region_geom, facilities, threshold, epsg=region.metricCrs, buffer_resolution)` → `coverage.metrics()`；`CoverageError` → `AppError COVERAGE_FAILED`（422）。
- `detect_environment`：解析数据集 → `analyze_environment(region_area_square_meters=region.areaSquareMeters, epsg, datasets, network_stats, network_diagnostics_reason, data_mode)`；无新算法。
- `compose_explanation`：`templateSummary` 缺省时先 `build_report_bundle(evidence)["summary"]` → `explainer.polish(evidence, summary)`；输出含 `audit` 元数据。
- 所有方法返回纯 JSON 可序列化 dict；无 State 重对象泄漏。

## 4. 自描述接口：`GET /api/v1/agent/skills`

- 只读，返回 `ok(request, container.skills.describe_all())`：
  ```json
  {
    "registryVersion": "1.0.0",
    "skills": [
      {"name": "map.locate_region", "version": "1.0.0", "title": "定位地图区域", "description": "…", "inputSchema": {"type": "object", …}, "outputSchema": {"type": "object", …}, "preconditions": [], "dataDependencies": ["region_store"], "timeoutSeconds": 5.0, "maxRetries": 0, "retryPolicy": "NONE", "riskLevel": "LOW", "permissions": ["read:region_store"], "enabled": true, "disabledReason": null}
      // …12 个
    ]
  }
  ```
- 不执行任何 Skill、不创建任务、不暴露密钥/内部状态。无请求体/查询参数（除统一 requestId/envelope）。
- 测试断言 12 个全 enabled、输入输出 schema 为 object、timeout>0、permissions 为 list。

## 5. 关键边界（必须随交付说明）

- **Planner 尚未编排这 8 个新工具**：`ConversationNodes.plan_capabilities` 仍只检查/选择 `task.create_analysis`；`execute_tools` 仍只调 `task.create_analysis` → `TaskService.create_task` → 既有 TaskExecutor 17 节点执行图。新工具是**白名单可独立调用能力**，不是当前对话自动工作流的一部分；`tool_calls_used`/`AGENT_MAX_TOOL_CALLS` 仍只统计 `task.create_analysis`。
- **任务执行图未改写为 Registry 驱动**：`acquire_region_data`/`normalize_spatial_data`/… 仍直接调用 Application 服务；没有把 17 个任务节点改为调用新 Skills，也没有统一的 `task/analysis → build_evidence → generate_explanation → post_validate` 对话图节点。新工具的执行不会更新 `TaskWorkspace`/任务结果/任务 SSE。
- 新工具未在 `/agent/chat` 响应/前端暴露入口；`GET /agent/skills` 可查询注册表；如需经由对话自动执行这些能力，需要后续扩展 Planner 的多步计划与工具循环（并沿用阶段 6 的调用上限/预算）。
- `data.fetch_*` 一次 acquire 获取全部图层（pharmacies/demand_anchors/roads/waterways/bridges/network diagnostics），只返回请求的 layer；缓存仅此工具箱内存、不失效；`MapDataService.acquire` 仍可能因真实数据不足/Provider 失败而显式失败（不静默降级，除非 AUTO 允许）。
- `spatial.normalize`/`environment.detect`/`coverage.euclidean` 数据集输入可能很大（含 GeoJSON）；当前仅作为内部工具/白名单调用，未直接暴露为 HTTP 大请求接口。

## 6. 改动文件（阶段 8）

新增：
- `backend/app/application/analysis_toolbox.py`
- `backend/app/agent/skills/analysis_skills.py`
- `backend/tests/agent/test_analysis_skills.py`（6 项）
- `docs/agent-chat-phase8-analysis-skills.md`（本文档）

修改：
- `backend/app/infrastructure/container.py`：创建 `self.toolbox = AnalysisToolbox(...)`
- `backend/app/agent/skills/region_skills.py`：`build_default_skill_registry()` 调用 `register_analysis_skills(registry)`（在 task skill 之后）
- `backend/app/api/v1/agent.py`：`GET /skills` 自描述
- `backend/tests/api/test_agent_chat.py`：registry.names() 期望 4→12（含 8 个新技能）
- README / 测试/开发报告：注册表/测试计数 244→250、技能清单说明

## 7. 测试与验证

```powershell
cd backend
.\.venv\Scripts\python.exe -m ruff check app tests scripts\benchmark.py scripts\eval_agent_live.py
.\.venv\Scripts\python.exe -m pytest tests/agent/test_analysis_skills.py -q
.\.venv\Scripts\python.exe -m pytest tests -q
# 服务已重启到阶段 8 后：
Invoke-RestMethod http://127.0.0.1:8000/api/v1/agent/skills
```

实测（2026-12-17，阶段 8）：
- Ruff `All checks passed!`；后端全量 **250 passed, 1 skipped, 1055 warnings**（阶段 7 为 244；新增 6 项全部通过，既有 244 项无回归）。
- 新增 `tests/agent/test_analysis_skills.py` 6 项：
  1. `GET /api/v1/agent/skills` 返回 12 个 enabled 工具，输入输出 schema 为 object、timeout>0、permissions list，不创建任务；
  2. `map.locate_region`：返回 regionId/center(2)/bbox(4)/fit=true/WGS84→GCJ02 提示；未知 region 显式 FAILED；
  3. `data.fetch_pharmacy_poi`/`data.fetch_roads`/`data.fetch_waterways`（MOCK）：各返回对应 layer、requested/effective=MOCK、dataset 含 geojson、MOCK warnings；**cacheUsed 首次 false、随后 roads/waterways 均 true**（共享 acquire 缓存）；非法 mode → `SKILL_INPUT_INVALID`；未注册工具 → `SKILL_NOT_REGISTERED`；
  4. `spatial.normalize`（MOCK 三层 fetch→normalize → `environment.detect`）：norm 输出 keys/featureCounts、warnings 含“不计算覆盖或候选”；env 输出 MOCK 环境 summary、area>0、road/water feature 数、MOCK warnings；空 datasets → `NORMALIZE_INPUT_EMPTY`；
  5. `coverage.euclidean`：对 MOCK pharmacies + threshold 800 成功，`areaCoverageRatio∈[0,1]`、`distanceType=EUCLIDEAN`、`thresholdMeters=800`、facilityCount 一致、note 声明不包含候选/MCLP/What-if；threshold=0 → `SKILL_INPUT_INVALID`；
  6. `explanation.compose`：测试 Settings（LLM 关闭）返回模板 narration=`templateSummary`、`llmUsed=false`、`TEMPLATE_ONLY`、audit promptVersion=`explanation_v1.0.0`、attempts=0；空 evidence → `EXPLANATION_INPUT_INVALID`。
- `test_agent_chat.py` 更新 registry.names() 期望为 12；16 项对话测试全通过。
- 重启后端到阶段 8 后实测 `GET /api/v1/agent/skills` → HTTP 200，`len(names)=12`：
  `region.resolve_administrative, region.resolve_address_buffer, region.use_current_drawing, task.create_analysis, map.locate_region, data.fetch_pharmacy_poi, data.fetch_roads, data.fetch_waterways, spatial.normalize, coverage.euclidean, environment.detect, explanation.compose`。
- 前端未改运行代码/类型（仅后端新增接口/技能），阶段 7 的前端 typecheck/lint/test(10)/build 通过仍有效；本轮未重跑浏览器 E2E（对话/任务执行路径未改）。

## 8. 未完成项（目标仍 active）

- **剩余 2 个白名单工具未实现**：`candidate.generate_and_score`、`optimization.solve_mclp`（仍只在既有 TaskExecutor 任务图内部执行，未成为可独立调用 Skill）。
- **统一编排/对话图统一节点未做**：对话图仍 8 节点且 Planner 只选 `task.create_analysis`；任务图仍 17 节点直接调 Application 服务；未出现 `task/analysis → build_evidence → generate_explanation → post_validate` 作为对话图工具节点；新工具未被 Planner 选择、未进入任务审计日志、未驱动任务 SSE/uiEvents。
- 新工具无 HTTP 执行端点/前端入口（仅 Registry + `GET /agent/skills` 描述）；缓存无失效/清理、内存单 Worker。
- 仍非 token 级流式；统一 `timeline` 未实现；单 Worker 内存 TaskStore/审计日志/会话草稿/缓存重启丢失；预算为节点边界协作式检查（阶段 6 已披露）。
