# CityDomain Brain V3.0 开发完成报告

- 报告日期：2026-12-17
- 文档基线：`CityDomain-Brain-V3.0-完整开发文档/`（文档包 V3.0.1，项目 V3.0）
- 代码状态：阶段 0–9 的后端、前端、测试、演示与部署文档已落地；真实数据与模拟数据两条链路均完成端到端实测。
- 实现原则：Agent 负责理解、参数治理与编排；所有覆盖率、距离、评分与优化解由确定性 GIS/OR-Tools 计算，LLM 不产生空间事实数字。

## 1. 阶段完成情况（对照 09 号文档）

| 阶段 | 状态 | 主要交付与证据 |
|---|---|---|
| 0 技术与数据可行性验证 | 完成（含 2026-12-17 复核） | `backend/docs/stage0-report.md`、`backend/scripts/stage0/00–10`；Python 3.14.10 x64、依赖导入/`pip check` 通过；DeepSeek 对话/结构化/工具调用、GIS 最小算子、CP-SAT、AMap 三类接口、本地 PBF 路网、GCJ/WGS 叠加均验证；正式 Provider 已替换阶段 0 探测脚本中的临时实现 |
| 1 项目骨架与工程规范 | 完成 | `backend/app` 分层 `api/application/domain/spatial/applications/providers/agent/infrastructure/core/schemas`；Pydantic Settings、`.env.example`、日志、requestId、统一异常、`/health`、Ruff/pytest、依赖锁定；前端 Vue/TS/Vite 工程 |
| 2 区域输入与坐标系统 | 完成 | 行政区（AMap district，城市消歧）、地址+半径（地理编码→GCJ02→WGS84→UTM buffer→Polygon）、用户绘制（Polygon/MultiPolygon/Rectangle→Polygon、自相交 `make_valid` 记录修复、顶点/面积/坐标范围校验）；`RegionService`、坐标模块、单测与 API 测试 |
| 3 外部空间数据接入 | 完成 | `AmapProvider`（polygon 检索、分页、限流退避、错误映射）、`OsmProvider`（本地 PBF：道路/水系/bridge+tunnel）、`MockDataProvider`（确定性模拟、全链路标识）；`MapDataService` 严格 REAL/MOCK/AUTO；`SpatialNormalizer` GCJ→WGS、区域裁剪、去重与审计元数据 |
| 4 GIS 环境感知与网络构建 | 完成（网络覆盖按条件能力未启用） | `analyze_environment`：道路长度/密度、水系、bridge/tunnel 标签、连通性诊断摘要与质量警告；`OsmProvider.fetch_walking_network_stats` + `analyze_network_graph`（连通分量/最大分量/悬挂节点）；`network_coverage` 在能力注册表中显式禁用，所有覆盖指标为 EUCLIDEAN；河流/桥梁/断路合成图测试通过 |
| 5 覆盖分析与需求代理模型 | 完成 | 米制投影下缓冲区并集/区域求交、面积覆盖率、未覆盖区；自适应需求代理网格（锚点密度代理 / 均匀代理，显式非人口）；覆盖与代理指标可复算、图层独立返回；无人口数据检查项固定 NOT_AVAILABLE |
| 6 候选点生成与选址优化 | 完成 | 未覆盖区候选网格/兜底代表点、水体缓冲与最小间距硬约束；可解释单点评分（权重外置、版本记录、缺失维度不可用并重新归一化）；OR-Tools CP-SAT MCLP；What-if 同一快照/参数下多设施数量方案；选中集合与单点评分明确区分；最优性/可行/超时等状态 |
| 7 Agent 工作流与任务系统 | 完成 | DeepSeek 结构化解析适配 + 规则回退；LangGraph 16 节点；Capability Registry；参数优先级与来源追踪；澄清（同 taskId 重新入队）；任务状态机；协作式取消与终态保护；SSE 事件注册表、回放/Last-Event-ID/keepalive；内存 EventPublisher；证据化报告 + LLM 润色数字证据校验 |
| 8 前后端联调与地图可视化 | 完成（前端地图技术栈有披露偏离） | Vue 3 三栏工作台、区域输入与绘制、对话/澄清/任务过程、SSE 手写解析与重连恢复、图层控制/图例/懒加载、候选点列表与评分详情、What-if、数据质量/算法口径/限制/报告视角；真实与模拟任务均浏览器实测。地图使用内置 WGS84 SVG 矢量画布替代未配置 JS Key 的 AMap JS API（见 §4） |
| 9 测试、性能优化与演示交付 | 完成 | 后端 200 项自动测试通过（1 项本地 PBF 集成测试默认跳过，已单独实测）；前端 typecheck/lint/test/build 通过；浏览器 E2E 通过（MOCK 全流程）；真实数据任务实测通过；55 条固定请求在线 LLM 解析评估与离线规则回归通过；基准脚本与报告、README、演示脚本、截图、样本快照、Git 提交 |

## 2. 交付物清单

### 后端（`backend/`）

- `app/core/`：Settings（真实 `.env` 工作区已配置，示例见 `.env.example`）、统一异常/错误码、requestId 中间件、统一响应封装、日志。
- `app/domain/`：枚举/状态迁移表、参数治理（来源优先级/校验/澄清字段）、事件注册表、统一数据集、区域记录、任务记录。
- `app/spatial/`：`coordinate/gcj02.py`、`coordinate/projection.py`、`geometry/validator.py`、`coverage/euclidean.py`、`demand/proxy.py`、`candidates/generator.py`、`optimization/mclp.py`、`environment/analyzer.py`、`network/graph.py`。均为不依赖 FastAPI/LLM SDK 的纯计算模块。
- `app/applications/pharmacy/`：`config.json`（参数规格、默认值、内部网格参数、评分权重、免责声明）+ `strategy.py`；`applications/registry.py` 仅注册 PHARMACY。
- `app/providers/`：`amap/client.py`、`osm/client.py`、`mock/provider.py`。
- `app/application/`：`region_service.py`、`map_data_service.py`、`spatial_normalizer.py`、`task_service.py`、`layer_builder.py`、`report_builder.py`、`workspace.py`、`ports.py`。
- `app/agent/`：`schemas.py`、`rule_parser.py`、`llm.py`、`graph/state.py`、`graph/nodes.py`、`graph/builder.py`、`registry/capabilities.py`。
- `app/infrastructure/`：`store.py`（线程安全内存存储/事件/结果/图层）、`events.py`、`executor.py`（线程池后台执行器）、`container.py`（依赖组装）。
- `app/api/v1/`：`regions.py`、`analyses.py`、`tasks.py`（含 SSE、clarification、cancel、result、candidates、layers、layer）、`router.py`；`app/main.py` 应用工厂 `create_app`（测试可注入独立 Settings）。
- `tests/`：空间/领域/Provider/API/Agent 固定集/前端事件同步/标准化测试；`tests/fixtures/agent_requests.jsonl`（55 条）。
- `scripts/benchmark.py`、`scripts/eval_agent_live.py`；原有 `scripts/stage0/00–10` 保留。
- `docs/stage0-report.md`（补充复核记录）。
- `requirements.txt`（直接依赖，已修正为 `pydantic-settings==2.16.4` 并加入 `pyrosm==0.29.1`）、`requirements-lock.txt`（重新 `pip freeze`）。

### 前端（`frontend/`）

- `src/api/`：`types.ts`（完整契约类型）、`http.ts`（Axios 统一封装）、`regions.ts`、`tasks.ts`、`events.ts`（17 事件注册表，与后端契约测试比对）。
- `src/stores/`：`chat.ts`、`region.ts`、`map.ts`、`task.ts`（fetch SSE 流解析、eventId 去重、未知事件诊断、指数退避重连、权威状态恢复、结果/图层懒加载、取消与澄清）。
- `src/utils/sse.ts`（分块 SSE 解析器）、`format.ts`。
- `src/components/chat/`：`RegionSelector.vue`、`ChatPanel.vue`、`PromptInput.vue`、`TaskProgress.vue`、`ClarificationForm.vue`。
- `src/components/map/`：`MapCanvas.vue`（Web Mercator SVG 投影、GeoJSON Path 渲染、矩形/多边形绘制、平移缩放、比例尺、光标坐标、特征 tooltip、草稿图形、懒加载）、`LayerControl.vue`。
- `src/components/analysis/`：`ResultPanel.vue`、`MetricSummary.vue`、`CandidateList.vue`、`CandidateDetail.vue`、`WhatIfTable.vue`、`DataQualityNotice.vue`、`AnalysisChart.vue`（ECharts）。
- `src/views/WorkspaceView.vue`、`src/router/index.ts`、`src/App.vue`、`src/assets/main.css`。
- `tests/sse.test.mjs`（Node 原生测试，5 项）；`scripts/e2e-mock.mjs`、`scripts/e2e-real-view.mjs`（Playwright-core + 本机 Chrome，可选）。
- `package.json` / `package-lock.json`、`vite.config.ts`、`tsconfig*.json`、`eslint.config.js`、`.prettierrc.json`、`.env.example`、`public/favicon.svg`。

### 根目录与文档

- `README.md`（启动、配置、演示、架构、测试、限制）。
- `docs/implementation-notes.md`（相对原规范的补充字段/扩展错误码/实现语义/偏离/限制）。
- `docs/test-report.md`、`docs/performance-report.md`、`docs/demo-script.md`、本报告。
- `docs/screenshots/01…10-*.png`（浏览器真实截图）。
- `docs/samples/real-analysis-snapshot.json`、`agent-live-eval.json`、`benchmark-results.json`。
- `.gitignore`（根，忽略 `.venv`、`.env`、`node_modules`、`dist`、PBF 等）。
- Git 仓库已初始化并完成初始提交（本报告生成后提交）。

## 3. 验收结果摘要

- 自动测试：后端 `pytest tests -q` → **200 passed, 1 skipped**（默认跳过的是需要设置 `RUN_OSM_INTEGRATION=1` 的本地 PBF 集成测试；该测试单独运行已通过）；Ruff `All checks passed`；`pip check` 无冲突。前端 `typecheck`、`lint`（0 warning）、`npm test`（5 passed）、`build` 均通过。
- 真实数据实测（REAL，DeepSeek + 高德 + 本地 OSM）：
  - 区域：地址“深圳大学（深圳市）”+ 3000 m，输出 Polygon，28.26 km²，EPSG:32649，源 GCJ02 经专用转换→WGS84。
  - 参数：`newFacilityCount=3`、`serviceThresholdMeters=500` 均为 `LLM_PARSED/VALID`。
  - 数据：药店 POI 152 条（AMAP，GOOD）；需求锚点 100 条（分页截断，DEGRADED 并警告）；道路 5665、水系 78、bridge+tunnel 640（OSM，GOOD）；步行路网 9017 节点/13201 边/1 连通分量/悬挂节点 13.7%。
  - 覆盖：面积覆盖率 71.5%（覆盖 20.22 km² / 未覆盖 8.05 km²）。
  - 优化：80 个候选、448 个需求代理点、MCLP **OPTIMAL** 1.104 s，选中 3 个候选（cand_018、cand_038、cand_064）；What-if 1/2/3 家的代理需求覆盖率分别 80.6% / 82.9% / 84.6%（新增权重 5.013 / 9.675 / 13.175），状态均 OPTIMAL。
  - 解释：DeepSeek 润色 `llmUsed=true`、`validation=PASSED_NUMBER_GROUNDING`。
  - 任务耗时约 30.7 s（含 AMap 分页限速等待、OSM PBF 读取、路网诊断、LLM 解析与润色）；快照见 `docs/samples/real-analysis-snapshot.json`，浏览器截图为 `09-real-analysis.png` / `10-real-candidates.png`。
- 模拟数据浏览器 E2E（MOCK）：真实 Chrome 1440×900 下完成 矩形绘制 → MOCK 分析（DeepSeek 解析/润色可用）→ 地图上 13 药店/76 候选/3 个 MCLP 选中（绿色数字标记）→ 候选详情 → What-if 1/2/3 → 数据与口径 → 道路图层懒加载 → 触发澄清/次数 2 恢复同一 taskId → 刷新 `/tasks/:id` 恢复结果，全部通过；证据为 `docs/screenshots/01…08` 与 E2E 日志。
- 在线 Agent 固定集：DeepSeek 结构化解析 55 条，`applicationType` 54/55、`newFacilityCount` 47/55、`serviceThresholdMeters` 53/55、三字段全对 44/55（80%）；差异逐条复核见 `docs/test-report.md`，无越权工具调用/文件访问/无证据数字被采纳。离线确定性规则解析测试 60 项全部通过。

## 4. 已披露偏离与限制（必须随交付说明）

1. **前端地图技术栈偏离**：环境缺少浏览器端高德 JS API Key/安全密钥，当前使用内置 WGS84 SVG 矢量地图（无在线底图），未接入 AMap JS API 2.0 适配器。高德真实数据由后端 Web 服务接入并正确纠偏到内部 WGS84 后渲染。若验收强制要求 AMap JS，需提供 `VITE_AMAP_JS_KEY`/安全码并完成单独适配与验收；`implementation-notes.md §10` 有详细说明。
2. **MVP 内存状态**：单 Worker、任务/区域/结果/事件在进程内，重启丢失；无任务历史接口与跨实例恢复；`progress` 恒为 null（不伪造百分比）。
3. **网络覆盖未启用**：只有欧氏距离覆盖；路网连通性仅用于环境摘要/诊断与披露，不用于覆盖指标；不宣称真实步行时间/可达性。
4. **需求代理非人口**：均匀网格或住宅小区等 POI 密度代理，不是人口数据；所有结果、UI、候选与图层均标注代理口径。
5. **数据可用性限制**：高德分页上限（药店 10 页/住宅小区 4 页）可能截断；真实实测需求锚点 100/599，已 DEGRADED 警告；OSM 为本地快照，bridge/tunnel 标签按 way 计数不是独立结构数、缺失不能推断现实无桥；时效性未验证。
6. **澄清恢复语义**：同一 taskId 重新入队重跑（非 LangGraph interrupt/checkpoint 就地恢复，文档允许 MVP/P1 边界）；事件流在 clarification_required 后关闭，前端在提交后重新连接并按 eventId 去重。
7. **未实现项**：p-median/p-center、人口栅格、建筑/用地/规划数据、多行业策略（仅药店）、生产级持久化/认证/多实例、AMap JS 适配器。
8. **LLM 在线解析差异**：在线评估 44/55 与规则期望完全一致；差异主要来自自然语言歧义（如把“2 公里内”解析为阈值 2000 m、“新增 3 个”推断数量 3、非法阈值 0 被保留后由校验拦截、对不支持行业也抽出数字但在 parse_intent 即失败、A48 无明确行业归为 PHARMACY）。所有值均经后端校验/任务流程约束，不产生空间事实数字。
9. **依赖告警**：pytest 有第三方库（langsmith / pyrosm / osmnx 等）DeprecationWarning，共约 539 条，不影响通过；未升级依赖以免偏离已验证的固定候选版本。

## 5. 复现命令

```powershell
# 后端
cd backend
.\.venv\Scripts\python.exe -m pytest tests -q
.\.venv\Scripts\python.exe -m ruff check app tests scripts\benchmark.py scripts\eval_agent_live.py
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe scripts\benchmark.py
#   可选（消耗模型调用）：.\.venv\Scripts\python.exe scripts\eval_agent_live.py
#   启动单 Worker：
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1

# 前端（另开终端）
cd frontend
npm ci
npm run typecheck; npm run lint; npm test; npm run build
npm run dev
#   浏览器 E2E（需前后端已启动 + 本机 Chrome）：
node scripts/e2e-mock.mjs
```
