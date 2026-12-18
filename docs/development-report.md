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
| 7 Agent 工作流与任务系统 | 完成 | DeepSeek 结构化解析适配 + 有限重试 + 规则回退；LangGraph **17 节点**（新增 `post_validate`）；Capability Registry；参数优先级与来源追踪；澄清（同 taskId 重新入队）；任务状态机；协作式取消与终态保护；SSE 事件注册表、回放/Last-Event-ID/keepalive；内存 EventPublisher；证据化报告 + LLM 润色数字证据校验；**阶段 4**：任务审计日志（模型名/温度/seed/Prompt 版本/原始输出/token/校验与回退结果，`GET /tasks/{id}/audit`）、确定性 post_validate（schema/参数二次校验/数值回查/引用 ID/禁用表述、解释回退模板） |
| 8 前后端联调与地图可视化 | 完成 | Vue 3 三栏工作台、**Agent 对话主入口**（上下文状态条、区域确认卡/澄清卡、可折叠精确设置抽屉、快捷提示词+输入框+数据模式+发送/开始分析）、区域输入与绘制、对话/澄清/任务过程、SSE 手写解析与重连恢复、图层控制/图例/懒加载、候选点列表与评分详情、What-if、数据质量/算法口径/限制/报告视角；**高德地图 JS API 2.0 底图已接入**（`AMapMapCanvas.vue` + `amapCoords.ts` + `amapLoader.ts`，GCJ-02 显示与 WGS84↔GCJ-02 纠偏、MouseTool 绘制提交 GCJ02），保留内置 SVG 矢量地图作为无 Key/加载失败兜底；新增 `POST /agent/parse`（自然语言区域意图 ADMINISTRATIVE/ADDRESS_BUFFER/DRAWING_REFERENCE → 区域解析+地图定位+参数回显，不直接创建任务），`/analyses` 携带 `parsedParameters` 保留 LLM_PARSED 来源；`newFacilityCount=0` 仅现状覆盖（不生成候选点/不跑MCLP/What-if）；真实/模拟任务均在 AMap 与新对话流程下浏览器实测，内置兜底单独验证 |
| 9 测试、性能优化与演示交付 | 完成 | 后端 **302 项**自动测试通过（1 项本地 PBF 集成测试默认跳过，已单独实测；阶段 28 新增语义 verifier/注入防护 4 项；阶段 27 新增 checkpoint 中途恢复 1 项 + 长期用户记忆 2 项；阶段 26 新增任务租约/心跳/多实例安全回收 3 项；阶段 24–25 新增 `test_agent_tool_loop_actions.py` 3 项 + 反思 verifier 1 项；阶段 19–23 新增 `test_persistence.py` 3 项 + `test_agent_tool_loop.py` 3 项 + `test_network_accessibility.py` 4 项；含 `test_agent_parse.py` 9 项 + **阶段 18 `test_agent_chat_conversation_gate.py` 10 项**（LLM 对话入口、历史上下文、不误入区域解析、草稿保留、流式/回退）+ **阶段 17 `test_agent_auto_count.py` 5 项 + `test_osm_amap_real_fallbacks.py` 3 项** + **`test_agent_chat_small_talk.py` 3 项** + **阶段 10 `test_agent_chat_planner.py` 4 项**、**阶段 11 任务图 Skill 委托测试（`test_analysis_skills.py` 9 项）**、 **阶段 1–2 `test_agent_chat.py` 16 项**、**阶段 4 `test_audit_post_validation.py` 6 项**、**阶段 5 `test_agent_chat_stream.py` 3 项**、**阶段 6 `test_agent_chat_failures.py` 6 项**、**阶段 7 `test_agent_chat_turn_audit.py` 4 项**、**阶段 8–9 `test_analysis_skills.py` 8 项**：`/agent/chat` 8 节点 LangGraph、4 个白名单 Skill（3 区域 + `task.create_analysis`）、前置/schema 校验、重名澄清、地址+半径、多轮草稿、绘制指代、非法参数、确认后任务创建与来源保留、按钮 `confirm:true`、缺参/无草稿不建任务、创建失败不伪装成功）；前端 typecheck/lint/test(10 项)/build 通过；浏览器 E2E 通过（新对话主入口 MOCK 全流程 + 地址/绘制/精确设置分支）；REAL 对话任务实测通过（新任务 `task_0f04dab8420d4fea`，152 药店/80 候选/2 选中）；55 条固定请求在线 LLM 解析评估复跑 46/55（83.6%）与离线规则回归通过；基准脚本与报告、README、演示脚本、20 张截图、样本快照、Git 提交 |

## 2. 交付物清单

### 后端（`backend/`）

- `app/core/`：Settings（真实 `.env` 工作区已配置，示例见 `.env.example`）、统一异常/错误码、requestId 中间件、统一响应封装、日志。
- `app/domain/`：枚举/状态迁移表、参数治理（来源优先级/校验/澄清字段）、事件注册表、统一数据集、区域记录、任务记录。
- `app/spatial/`：`coordinate/gcj02.py`、`coordinate/projection.py`、`geometry/validator.py`、`coverage/euclidean.py`、`demand/proxy.py`、`candidates/generator.py`、`optimization/mclp.py`、`environment/analyzer.py`、`network/graph.py`。均为不依赖 FastAPI/LLM SDK 的纯计算模块。
- `app/applications/pharmacy/`：`config.json`（参数规格、默认值、内部网格参数、评分权重、免责声明）+ `strategy.py`；`applications/registry.py` 仅注册 PHARMACY。
- `app/providers/`：`amap/client.py`、`osm/client.py`、`mock/provider.py`。
- `app/application/`：`region_service.py`、**`agent_parse_service.py`（/agent/parse：区域意图解析/区域解析/参数草稿/会话上下文/仅现状澄清）**、`map_data_service.py`、`spatial_normalizer.py`、`task_service.py`、`layer_builder.py`、`report_builder.py`、`workspace.py`、`ports.py`。
- `app/agent/`：`schemas.py`（新增 `RegionIntent`）、`rule_parser.py`（区域意图/覆盖-only/改参表达）、**`region_parser.py`**、`llm.py`（DeepSeek regionIntent 提示与规则补全）、`graph/state.py`、`graph/nodes.py`（`extract_parameters` 携带 `parsedParameters`、k=0 仅现状分支）、`graph/builder.py`、`registry/capabilities.py`。
- `app/infrastructure/`：`store.py`（线程安全内存存储/事件/结果/图层/`parsed_config`）、`events.py`、`executor.py`（线程池后台执行器）、`container.py`（依赖组装/`agent_parse`）。
- `app/api/v1/`：`regions.py`、**`agent.py`（POST /agent/parse）**、`analyses.py`（支持 `parsedParameters`）、`tasks.py`（含 SSE、clarification、cancel、result、candidates、layers、layer）、`router.py`；`app/main.py` 应用工厂 `create_app`（测试可注入独立 Settings）。
- `tests/`：空间/领域/Provider/API/Agent 固定集/前端事件同步/标准化测试；**`tests/api/test_agent_parse.py`（9 项对话预解析/确认/仅现状测试）**；`tests/fixtures/agent_requests.jsonl`（55 条，A19 口语省略量词期望更新为 3）。
- `scripts/benchmark.py`、`scripts/eval_agent_live.py`；原有 `scripts/stage0/00–10` 保留。
- `docs/stage0-report.md`（补充复核记录）。
- `requirements.txt`（直接依赖，已修正为 `pydantic-settings==2.16.4` 并加入 `pyrosm==0.29.1`）、`requirements-lock.txt`（重新 `pip freeze`）。

### 前端（`frontend/`）

- `src/api/`：`types.ts`（完整契约类型；`CreateAnalysisPayload.parsedParameters`）、`http.ts`（Axios 统一封装）、`regions.ts`、`tasks.ts`、`events.ts`（17 事件注册表，与后端契约测试比对）、**`agent.ts`（AgentParseRequest/Response 类型与 POST /agent/parse）**。
- `src/stores/`：`chat.ts`（消息 `kind` 增加 region/clarification）、**`agent.ts`（对话草稿、解析/确认/开始、澄清回答、参数显式修改、设置抽屉状态）**、`region.ts`（手动区域写入不再直接回执，由 agentStore 统一走 `/agent/parse`）、`map.ts`、`task.ts`（fetch SSE 流解析、eventId 去重、未知事件诊断、指数退避重连、权威状态恢复、结果/图层懒加载、取消与澄清）。
- `src/utils/`：`sse.ts`（分块 SSE 解析器）、`format.ts`、`amapCoords.ts`（与后端同源的 WGS84↔GCJ-02 专用转换）、`amapLoader.ts`（动态加载高德 JS API 2.0、设置 `_AMapSecurityConfig.securityJsCode`、超时/失败提示，不打印 Key）。
- `src/components/chat/`：**`ContextStatusBar.vue`、`ChatComposer.vue`、`RegionConfirmCard.vue`、`AgentClarificationCard.vue`、`PreciseSettingsDrawer.vue`**、`RegionSelector.vue`（支持 embedded，保留行政区/地址+半径/绘制三种方式且默认收进精确设置）、`ChatPanel.vue`（对话流+确认卡/澄清卡+解析中状态）、`TaskProgress.vue`、`ClarificationForm.vue`；旧 `PromptInput.vue` 已移除。
- `src/composables/useStartAnalysis.ts`：确认后调用 `agentStore.startAnalysis()` 并进入 `/tasks/:taskId`；发送自然语言只调用 `/agent/parse`，不允许未确认直接创建任务。
- `src/components/map/`：`MapCanvas.vue`（引擎选择器：AMap 优先，失败/无 Key 回退 Vector）、`AMapMapCanvas.vue`（高德 JS API 2.0 底图；Polygon/Polyline/Marker/CircleMarker overlay 组、按需懒加载、GCJ↔WGS 坐标转换、MouseTool 矩形/多边形绘制、候选 marker 点击/悬浮 tooltip、图层控制/图例/缩放/光标读数/空状态）、`VectorMapCanvas.vue`（内置 WGS84 SVG 矢量地图兜底：Web Mercator 投影、GeoJSON Path 渲染、矩形/多边形绘制、平移缩放、比例尺）、`LayerControl.vue`。
- `src/components/analysis/`：`ResultPanel.vue`、`MetricSummary.vue`、`CandidateList.vue`、`CandidateDetail.vue`、`WhatIfTable.vue`、`DataQualityNotice.vue`、`AnalysisChart.vue`（ECharts）。
- `src/views/WorkspaceView.vue`、`src/router/index.ts`、`src/App.vue`、`src/assets/main.css`。
- `tests/sse.test.mjs`、`tests/amapCoords.test.mjs`（Node 原生测试共 10 项）；`scripts/e2e-mock.mjs`（新对话主流程+改参+仅现状+刷新）、`scripts/e2e-chat-regions.mjs`（地址+半径澄清卡/“开始分析”文本确认/地图绘制自动同步/精确设置手动选区域）、`scripts/e2e-real-chat.mjs`（REAL 新对话流程）、`scripts/e2e-real-view.mjs`（打开已有 REAL 任务截图）；均 Playwright-core + 本机 Chrome，自动识别 AMap/Vector 引擎，可选。
- `package.json` / `package-lock.json`、`vite.config.ts`、`tsconfig*.json`、`eslint.config.js`、`.prettierrc.json`、`.env.example`、`public/favicon.svg`、本地 `frontend/.env`（Git 忽略，含用户提供的高德 JS API Key + 安全密钥）。

### 根目录与文档

- `README.md`（启动、配置、演示、架构、测试、限制）。
- `docs/implementation-notes.md`（相对原规范的补充字段/扩展错误码/实现语义/偏离/限制）。
- `docs/test-report.md`、`docs/performance-report.md`、`docs/demo-script.md`、本报告。
- `docs/screenshots/*.png`（20 张当前 UI/对话/澄清/仅现状/REAL 浏览器真实截图）。
- `docs/samples/real-analysis-snapshot.json`、`agent-live-eval.json`、`benchmark-results.json`。
- `.gitignore`（根，忽略 `.venv`、`.env`、`node_modules`、`dist`、PBF 等）。
- Git 仓库已初始化并完成初始提交（本报告生成后提交）。

## 3. 验收结果摘要

- 自动测试：后端 `pytest tests -q` → **302 passed, 1 skipped**（`tests/api/test_agent_parse.py` 9 项 + **阶段 28 语义 verifier/注入防护 4 项** + **阶段 27 checkpoint 恢复 1 项 + 长期记忆 2 项** + **阶段 26 任务租约/心跳测试 3 项** + **阶段 24–25 `test_agent_tool_loop_actions.py` 3 项 + 反思 verifier 1 项** + **阶段 19–23 `test_persistence.py` 3 项 + `test_agent_tool_loop.py` 3 项 + `test_network_accessibility.py` 4 项** + **阶段 18 `tests/api/test_agent_chat_conversation_gate.py` 10 项** + **阶段 17 `tests/api/test_agent_auto_count.py` 5 项 + `tests/providers/test_osm_amap_real_fallbacks.py` 3 项** + **`tests/api/test_agent_chat_small_talk.py` 3 项** + **阶段 10 `tests/api/test_agent_chat_planner.py` 4 项** + **阶段 11 `test_analysis_skills.py::test_task_graph_invokes_environment_and_explanation_via_skill_registry`** + **阶段 1–2 `tests/api/test_agent_chat.py` 16 项** + **阶段 4 `tests/agent/test_audit_post_validation.py` 6 项** + **阶段 5 `tests/api/test_agent_chat_stream.py` 3 项** + **阶段 6 `tests/api/test_agent_chat_failures.py` 6 项** + **阶段 7 `tests/api/test_agent_chat_turn_audit.py` 4 项** + **阶段 8–9 `tests/agent/test_analysis_skills.py` 8 项**；默认跳过的是需要设置 `RUN_OSM_INTEGRATION=1` 的本地 PBF 集成测试，该测试单独运行已通过）；Ruff `All checks passed`；`pip check` 无冲突。前端 `typecheck`、`lint`（0 warning）、`npm test`（**10 passed**：SSE 解析器 5 项 + 前端 GCJ/WGS 坐标转换 5 项）、`build` 均通过（生产 JS 1.443 MB / gzip 491 KB；CSS 64.3 KB / gzip 11.95 KB）。
- 真实数据首轮实测快照（REAL，DeepSeek + 高德 + 本地 OSM，k=3）：
  - 区域：地址“深圳大学（深圳市）”+ 3000 m，输出 Polygon，28.26 km²，EPSG:32649，源 GCJ02 经专用转换→WGS84。
  - 参数：`newFacilityCount=3`、`serviceThresholdMeters=500` 均为 `LLM_PARSED/VALID`。
  - 数据：药店 POI 152 条（AMAP，GOOD）；需求锚点 100 条（分页截断，DEGRADED 并警告）；道路 5665、水系 78、bridge+tunnel 640（OSM，GOOD）；步行路网 9017 节点/13201 边/1 连通分量/悬挂节点 13.7%。
  - 覆盖：面积覆盖率 71.5%（覆盖 20.22 km² / 未覆盖 8.05 km²）。
  - 优化：80 个候选、448 个需求代理点、MCLP **OPTIMAL** 1.104 s，选中 3 个候选（cand_018、cand_038、cand_064）；What-if 1/2/3 家的代理需求覆盖率分别 80.6% / 82.9% / 84.6%（新增权重 5.013 / 9.675 / 13.175），状态均 OPTIMAL。
  - 解释：DeepSeek 润色 `llmUsed=true`、`validation=PASSED_NUMBER_GROUNDING`。
  - 首轮任务耗时约 30.7 s（含 AMap 分页限速等待、OSM PBF 读取、路网诊断、LLM 解析与润色）；首轮快照见 `docs/samples/real-analysis-snapshot.json`（k=3 历史实测；当前截图已更新为本轮对话流程 k=2 的新任务，见下）。
  - **本轮对话流程 REAL 实测（`e2e-real-chat.mjs`，task_0f04dab8420d4fea）**：新会话输入“在深圳大学附近 3 公里内分析药店覆盖，推荐 2 家，服务半径 500 米” → Agent 解析地址+半径 3000m、count=2、threshold=500（均 LLM_PARSED）→ 地图定位、区域确认卡（未确认前 URL 仍 /workspace）→ 点击确认卡「开始分析」→ 真实任务 OPTIMAL，生效 REAL；152 设施 marker、80 候选 marker、2 个绿色选中（cand_018、cand_038），面积覆盖率 71.5%（20.22 / 28.26 km²），耗时约 13.1 s；对话输入与确认截图为 `17-real-confirm.png` / `18-real-analysis-chat.png`。
  - **高德 JS API 2.0 地图验证**：在 `frontend/.env` 配置用户提供的 `VITE_AMAP_JS_KEY` / `VITE_AMAP_SECURITY_CODE` 后，真实任务在 Chrome 中以高德底图渲染（徽标 REAL）：设施/候选 marker、绿色 MCLP 选中标记、核心图层（region/facilities/coverage/candidates/uncovered_areas）由 AMap overlay 组成；按需打开道路图层加载 5665 条 OSM 道路 polyline；`e2e-real-view.mjs` 打开真实任务并点击地图上绿色候选标记 `cand_038` 打开右侧评分详情（marker click → store → 候选详情联动），截图 `09-real-analysis.png` / `10-real-candidates.png` 已更新为新对话 UI 下的任务视图。WGS84 业务图层转 GCJ-02 后与高德底图和 POI 位置对齐。
- 模拟数据浏览器 E2E（MOCK，高德 JS API 2.0 引擎 + 对话主入口）：
  - `e2e-mock.mjs`：打开工作台（精确设置默认收起）→ 输入“分析深圳市南山区药店覆盖，推荐 3 家，服务半径 800 米”→ Agent 解析为深圳市南山区（行政区 200.75 km²），地图定位/区域确认卡，URL 仍 /workspace → 点上下文“半径”chip 打开精确设置并输入 1000m（USER_EXPLICIT）→ 选择 MOCK → 确认卡开始分析 → MOCK 结果 16 设施 / 65 候选 / 3 个 MCLP 选中（AMap 标记）、来源验证 `count=LLM_PARSED(3)` 与 `radius=USER_EXPLICIT(1000)` → 候选/What-if/数据质量/道路懒加载 → 返回工作台输入“改成只分析现状” → count=0、区域/半径保留、仍未建任务 → 确认后新任务 `SKIPPED_COVERAGE_ONLY`、空候选/无 candidate 图层/指标卡“未启用”、覆盖与需求代理仍输出 → 刷新恢复；全部通过，截图 01–10。
  - `e2e-chat-regions.mjs`：A 地址+半径缺少新增数量 → 对话内澄清卡 → 点「只分析现状（0 家）」→ 来源为 USER_EXPLICIT 的 count=0 + 默认 800 半径（APPLICATION_DEFAULT）→ 输入“开始分析”文本确认才建任务 → ADDRESS_BUFFER 仅现状结果；B 点击地图左上「矩形」工具绘制 → 自动写回 regionStore 并回复“已锁定你绘制的区域（面积/顶点数）” → 澄清卡只分析现状 → 确认建任务 → USER_DRAWING、sourceCoordinateSystem=GCJ02、转换链含 GCJ02→WGS84、仅现状结果；C 精确设置抽屉选地址+半径（1200m）→ 自动同步为对话确认卡并回执，未建任务；全部通过，截图 11–16。
  - 内置 SVG 矢量兜底此前以空 Key 模式独立验证（`.map-svg` 正常渲染、无 AMap 根节点）；本轮 HMR/重启后仍保留该兜底代码路径（未重新跑空 Key 模式）。
- 在线 Agent 固定集（复跑）：DeepSeek 结构化解析 55 条，`applicationType` 54/55、`newFacilityCount` 48/55、`serviceThresholdMeters` 54/55、三字段全对 46/55（83.6%）；差异逐条复核见 `docs/test-report.md`，无越权工具调用/文件访问/无证据数字被采纳。离线确定性规则解析测试 60 项全部通过。新 `regionIntent` 由规则/真实 LLM 对话 E2E 与 `test_agent_parse.py` 单独验证，不在旧 55 条三字段统计中。

- **阶段 3（前端迁移，最新）**：前端对话主入口已从 `/agent/parse + /analyses` 迁移到 `/agent/chat`：普通轮 `message` 解析、确认轮 `confirm:true` 建任务（只认 `taskCreated` 才路由 `/tasks/:id`）；新增 `AgentTaskCard.vue`（task_card）与 `AgentUiMessageType` 六类消息定义（user/agent_text/region_card/clarification_card/task_card/error_card），`uiEvents` 写入 `agentStore.lastUiEvents`；`regionStore → 地图` 联动与精确设置/绘制保持。前端 typecheck/lint/npm test(10)/build 通过（770 modules，JS 1.445 MB/gzip 491.9 KB）；后端 225 passed,1 skipped；`e2e-mock`、`e2e-chat-regions`、`e2e-real-chat`、`e2e-real-view` 全部在新前端上重跑通过并刷新截图 01–18。详见 `docs/agent-chat-phase3-frontend.md`。真实流式回复、其余数据/GIS Skill、统一对话图与审计/后置校验仍为后续阶段。
- **阶段 5（流式，最新）**：新增 `POST /api/v1/agent/chat/stream`（与 `/agent/chat` 同请求/同最终响应）：LangGraph `graph.stream(stream_mode="updates")` 逐节点 `agent_progress`（轻量 `AgentChatProgressEvent`）→ 最终 `agent_result`（完整 `AgentChatResponse`），异常 `agent_error`；前端 `chatWithAgentStream`（fetch + `parseSseBuffer`）接入 `parsePrompt`/`startAnalysis`，`streamNode/streamStage` 显示“正在理解/正在解析并定位区域/正在创建任务…”阶段；`AGENT_CHAT_STREAM_EVENTS` 前后端常量 + 契约测试同步。**不是 token 级流式**。后端全量 234 passed,1 skipped,917 warnings（新增 `test_agent_chat_stream.py` 3 项）；前端 typecheck/lint/npm test(10)/build 通过（JS 1,447.52 kB / gzip 492.80 KB）；真实流式冒烟 8 个事件约 1.83s；`e2e-mock`（task_34d27a999d3f4a4f / task_b4f92fb2dcc3462c）与 `e2e-chat-regions`（task_3341c1f5fec94fe1 / task_87cadb47b16b421e）在流式前端上 ALL GOOD，截图 01–16 刷新。详见 `docs/agent-chat-phase5-streaming.md`。

- **阶段 6（失败模式/预算，最新）**：对话图/会话新增协作式预算与上限：`AGENT_TURN_TIMEOUT_SECONDS=60`、`AGENT_MAX_TOKENS_PER_TURN=8000`、`AGENT_MAX_TOOL_CALLS=4`、`AGENT_MAX_CLARIFICATION_ROUNDS=6`；新模块 `conversation/budget.py`、State 的 `deadline_monotonic/token_usage/tool_calls_used`、节点入口耗时检查、parse_intent 的 Token 校验、execute_tools 工具上限、会话澄清轮次（确认轮绕过，可手动补齐）；响应新增 `budget` 摘要；超预算/执行异常/非法 State 在同步返回 `error_card`（`AGENT_TIME_BUDGET_EXCEEDED`/`AGENT_TOKEN_BUDGET_EXCEEDED`/`TOOL_CALL_LIMIT_EXCEEDED`/`CLARIFICATION_LIMIT_EXCEEDED`/`AGENT_EXECUTION_FAILED`/`AGENT_STATE_INVALID`），流式发送 `agent_error` 失败事件、不发送伪造 `agent_result`；`error_card` 不伪装 taskCreated。后端全量 240 passed,1 skipped,951 warnings（新增 `test_agent_chat_failures.py` 6 项）；前端 typecheck/lint 通过；`e2e-mock` 在新后端重跑 ALL GOOD（task_9c9bb7ecb0c74e0e / task_47964ff9243a4fec），截图 01–10 刷新。详见 `docs/agent-chat-phase6-failure-modes.md`。

- **阶段 7（对话回合审计 + 审计透明化，最新）**：`AgentConversationState.llm_audit` + `parse_intent` 写 LLM/确认轮审计，`AgentChatResponse.turnAudit`（`AgentTurnAudit`），会话 `turnAuditLog` 保留最近 50 轮；新接口 `GET /api/v1/agent/sessions/{session_id}/audit`；前端 `DataQualityNotice.vue` 新增只读「后置校验与任务审计」卡（5 项检查/回退提示/审计 3 条明细）、`ChatPanel.vue` 底部显示本轮审计（parseSource/模型/耗时/token/上限），`agentStore.lastTurnAudit`；新增 `tests/api/test_agent_chat_turn_audit.py` 4 项 → 后端 244 passed,1 skipped,996 warnings；前端 typecheck/lint/test(10)/build 通过（JS 1,452.08 kB / gzip 494.38 kB）；`e2e-mock` 重跑 ALL GOOD（task_735dd92c4a4d4bad / task_f31b773793814bab），审计/后置校验 UI Playwright 实测 ALL GOOD，新增截图 19-audit-postvalidation.png。详见 `docs/agent-chat-phase7-audit-ui.md`。

- **阶段 8（白名单分析 Skills，最新）**：`AnalysisToolbox`（app/application/analysis_toolbox.py）+ `analysis_skills.py` 注册 8 个新工具：`map.locate_region`、`data.fetch_pharmacy_poi`/`fetch_roads`/`fetch_waterways`（共享单 Worker acquire 缓存）、`spatial.normalize`、`coverage.euclidean`、`environment.detect`、`explanation.compose`；Registry 4→12；新增只读 `GET /api/v1/agent/skills` 自描述。**边界：新工具尚未被对话 Planner 自动编排，也未接入任务执行图/统一节点；任务执行仍由既有 17 节点 TaskExecutor 完成**；剩余 `candidate.generate_and_score`、`optimization.solve_mclp` 未独立注册。新增 `test_analysis_skills.py` 6 项 → 后端 250 passed,1 skipped,1055 warnings；重启后 `GET /agent/skills` 实测 200/12 个；前端未改，本轮未重跑浏览器 E2E。详见 `docs/agent-chat-phase8-analysis-skills.md`。

- **阶段 9（Registry 补齐 14/14，最新）**：注册 `candidate.generate_and_score`（复用既有覆盖/需求代理/候选生成+单点评分，k=0 仅现状不生成，输出候选 api_item 列表/scoring/hardConstraints，不运行 MCLP/What-if）与 `optimization.solve_mclp`（通用 weights/covering/k 输入，调用既有 OR-Tools `solve_mclp` 返回 solution summary）；`AnalysisToolbox` 新增 `generate_candidates`/`solve_mclp` 与同口径 `_dataset_points/_union_metric`。Registry **14 个**全部 enabled 并可通过 `GET /api/v1/agent/skills` 自描述；后端全量 **252 passed,1 skipped,1084 warnings**（新增 2 项测试，`test_analysis_skills.py` 共 8 项）；重启后实测 `GET /agent/skills` 200/14。**仍未自动编排**：对话 Planner 仍仅选择 `task.create_analysis`，任务图仍 17 节点直接调服务；`candidate.generate_and_score` 与 `optimization.solve_mclp` 目前不能自动串联（后者需上游 weights/covering）。前端未改，本轮未重跑浏览器 E2E。详见 `docs/agent-chat-phase9-registry-complete.md`。

- **阶段 10（Planner 工具计划 v2，最新）**：`conversation/planner.py::build_analysis_tool_plan` 从 14-tool Registry 生成有序 11 步 `toolPlan`（task.create_analysis + map.locate_region + data.fetch_*×3 + spatial.normalize + environment.detect + coverage.euclidean + candidate.generate_and_score + optimization.solve_mclp + explanation.compose）；逐项 Registry 核验；任一必需工具缺失/无前置则 Planner 拒绝（`CAPABILITY_PLAN_REJECTED`，不建任务）。`capabilityPlan` 新增 toolPlan/delegatedSkills/skippedSkills/executionMode 等；k=0 时候选与 MCLP 标记 skipped。前端 `agentStore.lastCapabilityPlan` + `AgentTaskCard` 显示“Registry 工具计划 11 步…”. **边界：只有 task.create_analysis 经 Registry 实际执行；其余标为 task_executor_equivalent/invokedViaRegistry=false，仍由 TaskExecutor 确定性执行，未逐节点 Skill 化**。新增 4 项 Planner 测试 → 后端 256 passed,1 skipped,1157 warnings；前端 typecheck/lint/test(10)/build 通过（JS 1,452.94 kB/gzip 494.68 KB）；`e2e-mock` 重跑 ALL GOOD（task_5c5651b5b6c6446f / task_90e34a4281974b76），截图 01–10 刷新。详见 `docs/agent-chat-phase10-planner-tool-plan.md`。

- **阶段 11（任务图节点经 SkillRegistry 执行，最新）**：`WorkflowNodes.detect_environment` 改调白名单 `environment.detect` Skill（失败显式 ENVIRONMENT_DETECTION_FAILED），`generate_explanation` 改调 `explanation.compose` Skill（失败回退确定性模板+审计/警告）；Planner `toolPlan` 同步 `environment.detect`/`explanation.compose` 为 `execution=task_executor_registry, invokedViaRegistry=true`，其余 8 个 delegated 仍 `task_executor_equivalent`；前端 AgentTaskCard 摘要显示“2 项由 TaskExecutor 节点经 Registry 执行；8 项等价执行”。后端全量 **257 passed,1 skipped,1197 warnings**（新增任务图 spy 测试验证两 Skill 真被调用、结果/审计仍正确）；前端 typecheck/lint/test(10)/build 通过（JS 1,453.19 kB/gzip 494.79 KB）；`e2e-mock` ALL GOOD（task_ad6fa6effdfc4f43 / task_2587f836c0df478d），截图 01–10 刷新。详见 `docs/agent-chat-phase11-task-skill-delegation.md`。

- **阶段 12（覆盖节点经 SkillRegistry 执行，最新）**：`CoverageEuclideanInput.includeGeometry`（默认 false 保持轻量）→ true 时输出米制 `coverageGeoJson/uncoveredGeoJson/regionGeoJson/bufferResolution/facilityBufferCount/metricBounds`；任务节点 `run_coverage_analysis` 改经 Registry 调 `coverage.euclidean`，重建既有 `CoverageResult` 供候选/MCLP（不再直接 import `analyze_euclidean_coverage`；失败显式 SPATIAL_ANALYSIS_FAILED）；Planner 标记 coverage 为 `task_executor_registry`（现 3 项 TaskExecutor 节点经 Registry + 1 项对话执行，7 项仍等价）。后端全量 **257 passed,1 skipped,1197 warnings**（无新增测试数；spy/Planner 断言更新通过）；`e2e-mock` ALL GOOD（task_3024daacdd1843dd / task_4f85b59e60fe43b0，16 设施/65 候选/3 picked，仅现状无候选），截图 01–10 刷新。详见 `docs/agent-chat-phase12-coverage-skill.md`。

- **阶段 13（标准化节点经 SkillRegistry 执行，最新）**：`normalize_spatial_data` 节点将数据获取后的 `SpatialNormalizer.normalize_all` 改为经 Registry 调 `spatial.normalize`（raw datasets JSON 输入 → 输出重建 `UnifiedDataset` 字典；失败显式 SPATIAL_ANALYSIS_FAILED；取消改为 Skill 完成后检查）；Planner 标记 spatial.normalize 为 `task_executor_registry`（现 4 个 TaskExecutor 节点经 Registry + task.create_analysis 对话执行；6 个 equivalent）。后端全量 **257 passed,1 skipped,1197 warnings**（测试数持平；spy/Planner 断言更新通过）；`e2e-mock` ALL GOOD（task_dd83592a13594eea / task_b0908af61f8e4574，16 设施/65 候选/3 picked，仅现状无候选），截图 01–10 刷新。详见 `docs/agent-chat-phase13-normalize-skill.md`。

- **阶段 14（MCLP 节点经 SkillRegistry 执行，最新）**：`AnalysisToolbox.solve_mclp`/`SolveMclpInput` 增加可选 `candidateCount`；`run_optimization.solve_for` 改经 Registry 调 `optimization.solve_mclp`（主解+What-if 各场景），由 `solution.summary()` 重建 `McplpSolution`；失败显式 OPTIMIZATION_FAILED；取消不再在 CP-SAT 求解中实时响应（入口/每次 Skill 返回后检查）。Planner 标记 optimization 为 `task_executor_registry`（现 5 个 TaskExecutor 节点经 Registry + task.create_analysis 对话执行；5 个 equivalent）。后端全量 **257 passed,1 skipped,1197 warnings**；`e2e-mock` ALL GOOD（task_cee4256d0f4a4545 / task_3a5fc0925ed14c37，16 设施/65 候选/3 picked，What-if 3 场景，仅现状无候选），截图 01–10 刷新。详见 `docs/agent-chat-phase14-optimization-skill.md`。

- **阶段 15（skill_call 任务审计 + UI 明细，最新）**：`WorkflowNodes._audit_skill` 在 5 个实际经 Registry 执行的任务节点（spatial.normalize/environment.detect/coverage.euclidean/optimization.solve_mclp 主解+What-if/explanation.compose）调用后追加 `kind="skill_call"` 审计（skill/version/status/attempts/elapsedMs/error/outputKeys/stage；失败也记录）；任务审计与 `/result audit` 自动含之（典型 MOCK 任务 10 条：llm_parse + 7 skill_call + llm_explanation + deterministic_validation）。前端 `DataQualityNotice` 审计明细展示 `SkillRegistry · <skill>` 行与状态/版本/次数/耗时/阶段，摘要文案含 SkillRegistry 调用；截图 19 已刷新（task_679ce9ea5a344c3d 展开 10 条）。后端全量 **257 passed,1 skipped,1197 warnings**（`test_audit_post_validation.py` 断言更新为 skill_call 序列并校验字段）；前端 typecheck/lint/build 通过（JS 1,453.59 kB/gzip 494.95 KB）；`e2e-mock` ALL GOOD（task_679ce9ea5a344c3d / task_e8d183b512644852），审计 UI Playwright 实测 ALL GOOD。详见 `docs/agent-chat-phase15-skill-call-audit.md`。

- **阶段 16（map.locate_region 节点经 SkillRegistry，最新）**：`acquire_region_data` 的 centroid/bbox 改由 Registry 调 `map.locate_region` Skill 提供（原 RegionRecord 字段仍用于 name/area/CRS 等）；Skill 失败显式 `REGION_VIEWPORT_UNAVAILABLE`；`_audit_skill` 追加 map 的 `skill_call`。Planner 标记 map 为 `task_executor_registry`（现 6 个 TaskExecutor 节点经 Registry + task.create_analysis 对话执行；4 个 equivalent：data.fetch_*×3、candidate.generate_and_score）。后端全量 **257 passed,1 skipped,1197 warnings**（测试数持平，spy/Planner/审计断言更新通过）；`e2e-mock` ALL GOOD（task_4eda47a2b3774b0f / task_06e1667365654158，16 设施/65 候选/3 picked，What-if 3 场景，仅现状无候选），截图 01–10 刷新。详见 `docs/agent-chat-phase16-map-locate-skill.md`。

- **后续修复（hello 无回答 / Enter 发送 / 寒暄）**：`ChatComposer.vue` 改为 Enter 发送、Shift+Enter 换行、IME 组字不误发；`AgentChatService` 新增整句寒暄白名单 `_is_small_talk` + `_small_talk_response`（不调 LLM/高德、不建任务、不改草稿；`parseSource=SMALL_TALK`、`turnAudit.llm.skipped=true`）；前端 `parsePrompt` 对 `SMALL_TALK` 只加 info 气泡不 `applyResponse`，丢草稿问题避免；欢迎语/placeholder 示例改为完整“深圳市南山区”。新增 `test_agent_chat_small_talk.py` 3 项 → 后端 **260 passed,1 skipped,1238 warnings**；前端 typecheck/lint/test(10)/build 通过（JS 1,453.77 kB/gzip 495.01 KB）；新增 `e2e-hello.mjs` Enter 发送回归 ALL GOOD，`e2e-mock` ALL GOOD（task_c4c2197c9386408b / task_f543c0ff567f4f36），截图 01–10、20 刷新。详见 `docs/agent-chat-greeting-enter-fix.md`。

- **阶段 17（自动评估新增数量 + 自动开始 + 真实数据兜底，最新）**：`ParameterSource.AUTO_ESTIMATED` + `facility_count_planner.estimate_new_facility_count`（AREA_QUOTA_V1：区域面积×45%÷πr²，向上取整 1–12；优先级 USER_EXPLICIT > LLM_PARSED > AUTO_ESTIMATED > APPLICATION_DEFAULT；autoParameters 经 task skill/TaskService/store 进入任务图 resolve_parameters）；未给新增数量且消息含分析动作词时自动开始分析（普通轮直接 taskCreated，前端自动 router 到任务页）；显式数量/手动选区域仍保留确认。AMap geocode 粗粒度→POI 文本搜索纠偏（河南师范大学→新乡市牧野区 113.915524,35.327753）；本地 PBF 外→真实 OSM API 0.6 map 在线兜底（解析 roads/waterways/bridges/tunnels，ODbL、缓存、bbox≤0.2 平方度、无 MOCK 回退）。实测用户原句：REAL、自动 k=3、40 药店/79 锚点/316 路/9 水系/10 桥隧，COMPLETED 约 25s，覆盖率 82.2%，MCLP OPTIMAL（task_3deed8059f814ac5 / UI task_a715061270184a5d）。后端全量 **267 passed,1 skipped,1448 warnings**；前端 typecheck/lint/test(10)/build 通过（JS 1,454.06 kB/gzip 495.17 KB）；`e2e-hello`、`e2e-mock`、更新后的 `e2e-chat-regions`、新增 `e2e-henan-auto` 全部 ALL GOOD；新截图 21–24。详见 `docs/agent-chat-phase17-auto-k-real-data.md`。

- **Agent 升级第 3 步（阶段 28：独立语义 verifier + 工具注入防护 + 扩大评测，最新）**：`app/agent/verification.py::AnswerVerifier` 独立 LLM 结构化语义校验（只依据工具证据；REJECTED 注入反思最多 2 次，二次拒绝返回安全兜底；UNAVAILABLE 不阻断；token 计入；trace.verification）；`app/agent/security.py::screen_tool_output` 对工具输出注入模式 flags 并用 `[UNTRUSTED_TOOL_DATA]` 包裹（正常内容不变，trace.securityFlags）；AgentToolLoop 集成；系统 prompt 安全规则；金标集 9→**11 项**（memory_remember/memory_recall + verificationStatusIn PASSED），报告记录 verificationStatus/reflections/securityFlags；真实 LLM **11/11 PASS，32.58s**；新增 4 项离线测试；后端 **302 passed,1 skipped,2086 warnings**；详见 `docs/agent-step28-verifier-security-eval.md`。仍未做：认证/RBAC、监控告警/LLM 熔断、跨模型 verifier、生产部署。

- **Agent 升级第 2 步续（阶段 27：checkpoint 中途恢复 + 长期记忆）**：`app/agent/graph/checkpoint.py` 包装重节点（acquire/normalize/coverage/candidates/optimization/evidence/explanation/post_validate/persist_result）保存 state JSON + Workspace pickle BLOB 到 `task_checkpoints`；`TaskExecutor._resume_from_checkpoint` 载入 ws/state 后顺序执行剩余线性节点（从 run_optimization 崩溃后只跑 build_evidence→…→persist_result），审计 `task_resume`；正常完成/失败/取消/等待澄清清理 checkpoint，硬中断 RUNNING 保留；测试 SystemExit 模拟崩溃→重启 COMPLETED。长期记忆：`AgentChatRequest.userId`（缺省 sessionId）、前端 localStorage 匿名键；`agent_memories` 表；工具 `remember_user_preference`（权限词门）/`recall_user_preferences`，loop system context 带 `longTermPreferences`；跨会话召回 + SQLite 重启持久化测试。后端 **298 passed,1 skipped,2086 warnings**；前端 checks 通过（JS 1,454.47 kB/gzip 495.34 KB）；真实 LLM 金标 9/9 PASS 26.68s；详见 `docs/agent-step27-checkpoint-memory.md`。限制：checkpoint 仅线性尾段/同版本；记忆尚未自动套用到确定性参数解析。

- **Agent 升级第 2 步（阶段 26：任务租约/心跳）**：SQLite `task_leases(task_id, owner_id, expires_at, heartbeat_at)`；`claim_queued_task` 写 owner 租约；`TaskExecutor` 每实例 owner_id+daemon 心跳线程（`task_lease_seconds=60`, `task_heartbeat_seconds=15` 可配），finally 释放；`requeue_interrupted_task` 仅对 RUNNING 无有效租约/已过期者重置 QUEUED，active lease 的 RUNNING 被 `recover_tasks` 跳过并计入 `activeLeaseSkipped`（不误回收仍在执行的旧实例任务）；InMemory 同语义；+3 项租约测试（active 拒回收/续租/到期回收、重启跳过 active 租约再过期回收、executor 完成释放租约）；后端 **295 passed,1 skipped,2046 warnings**；详见 `docs/agent-step26-task-leases.md`。中途 checkpoint 断点续跑、长期记忆仍为后续项。

- **Agent 升级第 1 步（阶段 24–25）**：工具 6→12：直接 Region Skill（`region_resolve_administrative/address_buffer`；regionId 经 `region_override_id` 走 `region.use_current_drawing` 复用进 `analysis_run_workflow`，不重复地理编码）；行动工具 `cancel_task/retry_task/export_analysis_report/get_task_audit_summary` + 权限门（取消/重试无用户明确意图返回 CONFIRMATION_REQUIRED）；`TaskService.retry_task` + stores `reset_task_for_retry` + API `POST /tasks/{id}/retry`；`AgentToolLoop._verify_final_text` 轻量自检（编造 taskId/隐瞒失败/确认要求→注入自省并纠错，trace.reflections）；金标集 9 项真实 LLM **9/9 PASS，27.69s**；后端 **292 passed,1 skipped,1968 warnings**；详见 `docs/agent-step24-25-direct-tools-actions-reflection.md`。

- **阶段 19–23（三项缺口补齐）**：① `app/agent/tool_loop.py::AgentToolLoop` 用真实 `ChatOpenAI.bind_tools` 实现 Agent 多步工具循环（`analysis_run_workflow` + `list_recent_tasks/get_task_status/get_task_result_summary/compare_analysis_tasks/compare_what_if_scenarios`，ToolMessage 回灌、最多 6 步/4 次工具调用、trace 入 `turnAudit.agentLoop`、失败回灌不伪造）；`parseSource=LLM_AGENT` 仅信息不改草稿；金标集 `backend/eval/agent_loop_golden.json` + `scripts/eval_agent_loop.py` 真实 DeepSeek **7/7 PASS, passRate 1.0, 20.4s**（报告 `backend/eval/agent_loop_eval_report.json`）。② `SqliteStore`（默认 `sqlite:///backend/data/citydomain.sqlite3`，WAL/busy_timeout；regions/tasks/configs/events/results/candidates/layers/audit/agent_sessions）；会话记忆持久化；`TaskExecutor.recover_tasks` 重启把 RUNNING 重置 QUEUED 重跑（清旧输出保留配置/审计）；`claim_queued_task` 原子跨实例领取 + SSE 轮询 SQLite + health 动态披露；3 项持久化测试。③ 真实 AMap 居住类 POI 多关键词合并（河南任务 79→175 锚点）；OSM 道路最短路径可达性（Dijkstra，`metrics.networkAccessibility`，基线/主解覆盖）；网络口径增量 MCLP 辅助模型（top40+主解候选池，OPTIMAL，河南任务网络最优 81.63% vs 欧氏主解网络覆盖 77.49%）；后端 **288 passed,1 skipped,1771 warnings**；前端 checks 通过（JS 1,454.12 kB/gzip 495.18 KB）；E2E hello/chat-dialog/mock/chat-regions/henan-auto 全 ALL GOOD。详见 `docs/agent-phase19-23-gap-closure.md`。

- **阶段 18（LLM 对话入口）**：新增 `app/agent/conversational_llm.py::ConversationalGate`；元问题/闲聊走真实 DeepSeek 自然语言回复（不再强制 JSON），带最近会话历史；`你是谁`/`那你能做什么`/`谢谢，今天天气不错`/`你刚才说什么` 实测 parseSource=LLM_CHAT，无区域解析/澄清/任务/草稿改动；无 LLM/门面失败也有兜底且不会落进区域解析；前端接受 LLM_CHAT、不 applyResponse。分析请求仍走确定性 LangGraph + SkillRegistry；**严格 LLM 自主多工具 ReAct 循环尚未完成**，已在文档/README 明示，不宣称已完成。同时增加 OSM 在线 API SSL/5xx 有限重试 `osm_online_max_attempts=3`，重跑用户原句 REAL 任务 `task_ea1c368bb571477f` 全部成功；新增浏览器 `e2e-chat-dialog.mjs` ALL GOOD（截图 25）。后端全量 **278 passed,1 skipped,1491 warnings**；前端 typecheck/lint/test(10)/build 通过（JS 1,454.09 kB/gzip 495.17 KB）。详见 `docs/agent-chat-phase18-llm-conversation.md`。

## 4. 已披露偏离与限制（必须随交付说明）

1. **地图引擎与 Key 配置（已接入高德 JS API 2.0）**：当前默认使用高德 JS API 2.0 底图（`frontend/.env` 的 `VITE_AMAP_JS_KEY`、`VITE_AMAP_SECURITY_CODE`，用户提供的 Key 已实测）。WGS84 图层逐点纠偏为 GCJ-02 叠加；高德 MouseTool 绘制结果显式以 `coordinateSystem:"GCJ02"` 提交后端纠偏；`VITE_*` 会进入浏览器产物，只允许放公开的 JS API Key/安全密钥。没有 Key、脚本加载失败或地图初始化异常时自动回退**内置 WGS84 SVG 矢量地图**并显示提示；部署到新域名需更新高德控制台域名白名单（本机 `127.0.0.1`/`localhost` 已验证）。详见 `implementation-notes.md §10`。
2. **MVP 内存状态**：单 Worker、任务/区域/结果/事件/**Agent 对话草稿（按 sessionId）**在进程内，重启丢失；无任务历史接口与跨实例恢复；`progress` 恒为 null（不伪造百分比）。
3. **网络覆盖未启用**：只有欧氏距离覆盖；路网连通性仅用于环境摘要/诊断与披露，不用于覆盖指标；不宣称真实步行时间/可达性。
4. **需求代理非人口**：均匀网格或住宅小区等 POI 密度代理，不是人口数据；所有结果、UI、候选与图层均标注代理口径。
5. **数据可用性限制**：高德分页上限（药店 10 页/住宅小区 4 页）可能截断；真实实测需求锚点 100/599，已 DEGRADED 警告；OSM 为本地快照，bridge/tunnel 标签按 way 计数不是独立结构数、缺失不能推断现实无桥；时效性未验证。
6. **澄清恢复与对话确认语义**：任务级澄清仍是同一 taskId 重新入队重跑（非 LangGraph interrupt/checkpoint 就地恢复）；事件流在 clarification_required 后关闭，前端在提交后重新连接并按 eventId 去重。对话主入口的缺参澄清发生在 `/agent/parse` 的 `needsClarification` 阶段（尚未创建任务），确认卡/澄清卡补齐后才创建任务；`newFacilityCount=0` 是合法“只分析现状”值（min 0），任务完成但 `optimization.status=SKIPPED_COVERAGE_ONLY`、不生成候选点/不做 MCLP/What-if；需推荐时改为 1–12 家重新确认。区域名跨市重名且未给上级城市时必须对话式澄清，绝不猜测默认城市（需提供“深圳市南山区”等完整名称）。
7. **未实现项**：p-median/p-center、人口栅格、建筑/用地/规划数据、多行业策略（仅药店）、生产级持久化/认证/多实例；高德 JS 底图依赖外部 Key/白名单/网络，离线或失败时回退内置矢量地图（已披露设计行为）。
8. **LLM 在线解析差异**：最新在线评估 46/55（83.6%）与规则期望完全一致（上轮 44/55，A07/A19 已对齐）；剩余差异为非法阈值 0 被保留后由校验拦截、对不支持行业也抽出数量（任务在 parse_intent 即失败 / `/agent/parse` 直接 `supported=false` 不解析区域不建任务）、A48 行业归类为 PHARMACY 但无数量/阈值。所有值均经后端校验/任务流程约束，不产生空间事实数字。
9. **依赖告警**：pytest 有第三方库（langsmith / pyrosm / osmnx 等）DeprecationWarning，当前约 750 条（随测试数增加），不影响通过；未升级依赖以免偏离已验证的固定候选版本。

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
