# CityDomain Brain（城域智脑）V3.0

> 通用 AI 城市空间智能决策平台 · 首期示范应用：**药店选址与服务覆盖分析**
> 开发基线：[CityDomain-Brain-V3.0-完整开发文档](CityDomain-Brain-V3.0-完整开发文档/README.md)（文档包 V3.0.1）

**核心原则：Agent 负责理解、参数治理、能力编排与解释；覆盖率、面积、距离、评分与组合优化全部由后端确定性 GIS / OR-Tools 计算，LLM 不计算也不编造空间事实数字。**

![REAL 真实数据任务截图](docs/screenshots/09-real-analysis.png)

## 1. 当前状态

截至 **2026-12-17**，已按开发文档完成阶段 0–9 的可运行实现：

| 能力 | 状态 |
|---|---|
| 三种区域输入：行政区 / 地址+半径 / 地图绘制（矩形、多边形） | 已实现并测试（含真实高德行政区与地址缓冲实测） |
| 坐标体系：GCJ-02 ↔ WGS84 专用偏移纠正、WGS84→UTM 米制投影、不重复偏移 | 已实现并测试 |
| 数据接入：高德 POI（polygon 分页检索、限流退避）、本地 OSM PBF（道路/水系/桥隧）、确定性 MOCK | 已实现；REAL 与 MOCK 全链路实测 |
| 数据模式：REAL 失败不降级 / MOCK 全链路标识 / AUTO 仅显式允许时降级并披露 | 已实现并测试（含事件、元数据、界面警告） |
| 欧氏距离覆盖、未覆盖区、需求代理网格（锚点 POI 密度代理 / 均匀，非人口） | 已实现并测试 |
| 候选点生成、硬约束过滤、可解释单点评分（权重外置、缺失维度处理） | 已实现并测试 |
| MCLP 组合优化（OR-Tools CP-SAT）、What-if 1/2/3 家方案、单点评分与组合优化区分 | 已实现并测试（含与暴力枚举对照、真实任务 OPTIMAL） |
| LangGraph 16 节点 Agent 工作流、Capability Registry、DeepSeek 结构化解析与回退 | 已实现并测试（在线 55 条固定请求评估） |
| 任务状态机、后台线程执行器、协作式取消、澄清与同 taskId 恢复 | 已实现并测试 |
| SSE：17 个注册事件、回放/Last-Event-ID、断线不影响后台、前端重连恢复、未知事件诊断、eventId 去重 | 已实现并测试（含浏览器 E2E 断线与刷新恢复） |
| 证据化报告（确定性模板 + DeepSeek 润色数字证据校验）、数据质量/算法版本/限制披露 | 已实现并实测 |
| Vue 3 + TypeScript 三栏工作台、**高德地图 JS API 2.0 底图（GCJ-02 显示 + WGS84↔GCJ-02 纠偏，失败自动回退内置 SVG 矢量地图）**、图层控制/懒加载、候选详情、What-if、ECharts、窄屏标签布局 | 已实现并通过浏览器 E2E 与生产构建（AMap 与内置矢量引擎均已验证） |
| 环境感知：道路密度、水系、桥隧标签、步行路网连通性诊断 | 已实现（真实 OSM 实测）；**网络距离覆盖未启用**（仅欧氏覆盖） |

**验证结果**：后端 `200 passed, 1 skipped`、Ruff 全通过、`pip check` 无冲突；前端 typecheck / ESLint / Node 测试 10 项（SSE 解析 5 + GCJ/WGS 转换 5）/ 生产构建全部通过；真实 Chrome 的 **高德 JS API 2.0 底图**下 MOCK 全流程 E2E 通过（含 MouseTool 矩形/多边形绘制、候选标记点击、澄清恢复、刷新恢复）；REAL 高德+OSM+DeepSeek 任务在 AMap 引擎下实测通过（约 30.7 s，见下）；内置 SVG 矢量地图兜底也已在空 Key 模式下验证。

> 详细阶段对照见 [开发完成报告](docs/development-report.md)，测试与验收记录见 [测试报告](docs/test-report.md)，性能数据见 [性能报告](docs/performance-report.md)，接口补充与实现语义见 [实现说明](docs/implementation-notes.md)。

## 2. 截图

| 初始工作台 | 矩形绘制区域 | MOCK 摘要与选中候选 |
|---|---|---|
| ![初始](docs/screenshots/01-workspace-initial.png) | ![绘制](docs/screenshots/02-region-drawn.png) | ![摘要](docs/screenshots/03-result-summary.png) |

| 候选评分详情 | What-if 方案对比 | 数据质量与口径 |
|---|---|---|
| ![候选点](docs/screenshots/04-candidates.png) | ![方案对比](docs/screenshots/05-whatif.png) | ![质量](docs/screenshots/06-data-quality.png) |

| 澄清表单 | 澄清恢复完成 | REAL 候选点 |
|---|---|---|
| ![澄清](docs/screenshots/07-clarification.png) | ![恢复](docs/screenshots/08-clarification-completed.png) | ![真实候选](docs/screenshots/10-real-candidates.png) |

## 3. 目录结构

```text
citydomain-brain/
├─ README.md
├─ .gitignore
├─ docs/
│  ├─ development-report.md / test-report.md / performance-report.md / demo-script.md
│  ├─ implementation-notes.md（接口补充、实现语义、已知偏离）
│  ├─ screenshots/01…10-*.png
│  └─ samples/{real-analysis-snapshot.json, agent-live-eval.json, benchmark-results.json}
├─ CityDomain-Brain-V3.0-完整开发文档/   # 需求与设计基线（未改动）
├─ backend/
│  ├─ app/
│  │  ├─ main.py / api/v1/ / schemas/ / core/
│  │  ├─ domain/        # 枚举、状态迁移、参数治理、事件注册表、数据集/区域/任务模型
│  │  ├─ spatial/       # coordinate / geometry / coverage / demand / candidates / optimization / environment / network
│  │  ├─ applications/  # pharmacy/config.json + strategy（药店规则仅在行业层）
│  │  ├─ providers/     # amap / osm / mock
│  │  ├─ application/   # region、map_data、spatial_normalizer、task_service、layer/report builder
│  │  ├─ agent/         # llm、rule_parser、schemas、graph（16 节点）、registry/capabilities
│  │  └─ infrastructure/# store、events、executor、container
│  ├─ tests/            # 200 项测试（空间/领域/Provider/API/Agent 55 条固定请求/契约同步）
│  ├─ scripts/          # stage0/00–10、benchmark.py、eval_agent_live.py
│  ├─ docs/stage0-report.md
│  ├─ data/osm/guangdong-261207.osm.pbf   # 本地 PBF 快照（体积大，不提交 Git；按需放置）
│  ├─ requirements.txt / requirements-lock.txt / pyproject.toml / .env.example
└─ frontend/
   ├─ src/{api,stores,utils,components/{chat,map,analysis},views,router,assets}
   ├─ tests/sse.test.mjs
   ├─ scripts/e2e-mock.mjs / e2e-real-view.mjs
   └─ package.json / package-lock.json / vite.config.ts / eslint.config.js / .env.example
```

## 4. 快速开始

### 4.1 环境要求

- Windows 11 x64、Python 3.14.x 64 位（本机 3.14.10）、Node.js 24.x（本机 24.15.0）、npm 11.x、Google Chrome（仅 E2E 截图脚本可选）。
- 仓库工作区已含 `backend/.venv`（依赖已安装）与本地 PBF `backend/data/osm/guangdong-261207.osm.pbf`；全新 clone 需要重建虚拟环境并放置 PBF（或仅使用 MOCK 模式）。

### 4.2 后端

```powershell
cd backend
# 全新环境时：
# py -3.14 -m venv .venv
# .\.venv\Scripts\python.exe -m pip install -r requirements.txt
# 配置：复制 .env.example 为 .env 后填写密钥（.env 不提交 Git）
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1
```

- 健康检查：<http://127.0.0.1:8000/health>；OpenAPI 文档：<http://127.0.0.1:8000/docs>。
- **必须单 Worker**：任务、区域、事件、结果、图层均在进程内存；`--workers > 1` 或重启会丢失/不共享状态。生产不启用 `--reload`。

`.env` 关键项（完整模板见 [backend/.env.example](backend/.env.example)）：

| 变量 | 说明 |
|---|---|
| `DEEPSEEK_API_KEY` / `DEEPSEEK_BASE_URL` / `DEEPSEEK_MODEL` | 服务端 DeepSeek 密钥与模型；未配置或调用失败自动回退确定性规则解析 |
| `AGENT_LLM_ENABLED` / `AGENT_EXPLANATION_ENABLED` | 可单独关闭 LLM 解析/解释润色 |
| `AMAP_WEB_SERVICE_KEY` | 服务端高德 Web 服务 Key（REAL 必需） |
| `AMAP_REQUEST_INTERVAL_SECONDS` | 顺序请求间隔，默认 `0.4`（免费 Key 并发限制）；配额类错误有限退避重试 |
| `AMAP_POI_MAX_PAGES` / `AMAP_DEMAND_POI_MAX_PAGES` | 药店/需求锚点分页上限（每页 25），超限会 DEGRADED 警告而不冒充全量 |
| `DATA_MODE` | `REAL`（默认） / `MOCK` / `AUTO` |
| `ALLOW_AUTO_MOCK_FALLBACK` | 默认 `false`；只有 true 才允许 AUTO 整批降级并全链路披露 |
| `OSM_PBF_PATH` / `OSM_ENABLED` / `NETWORK_DIAGNOSTICS_ENABLED` | 本地 PBF 与步行路网诊断开关 |
| `MCLP_TIME_LIMIT_SECONDS` | CP-SAT 单次求解时间上限，默认 5s |

### 4.3 前端

```powershell
cd frontend
npm ci
npm run dev
# 打开 http://127.0.0.1:5173/workspace
```

- Vite 代理 `/api` 与 `/health` 到 `http://127.0.0.1:8000`；可通过 `frontend/.env` 的 `VITE_API_PROXY_TARGET`、`VITE_DEFAULT_DATA_MODE` 调整。
- 前端不保存任何服务端 Key（DeepSeek / 高德 Web 服务 Key 只在后端 `.env`）。浏览器端地图使用 `frontend/.env` 的公开变量：
  - `VITE_AMAP_JS_KEY`：高德 **Web端(JS API)** Key；
  - `VITE_AMAP_SECURITY_CODE`：对应的安全密钥 `securityJsCode`；
  - 并在高德控制台该 Key 的「域名白名单」加入本机开发源（`127.0.0.1`、`localhost`，按控制台要求可带端口）与线上域名。
  - 这两个值留空、网络不可用或 AMap 初始化失败时，地图自动回退到内置 WGS84 SVG 矢量画布，并在顶部显示回退提示（悬停可看原因）。`frontend/.env` 已被 Git 忽略，不提交密钥；修改后需重启 `npm run dev`。
- 生产构建：`npm run build` → `frontend/dist`（需由 Nginx/网关把 `/api`、`/health` 同源代理到后端；SSE 代理必须关闭缓冲，见 §7）。

### 4.4 最短演示路径

1. 左侧「1 分析区域」→ 选「地图绘制」→ 点「矩形绘制」→ 在地图上拖拽（地图右下角 `+ / −` 可缩放；区域建议约 20 km²，过小且被完全覆盖时不会产生候选缺口）。
2. 左下「数据模式」选 **MOCK**（离线演示）或 **REAL**（本机已配置高德/DeepSeek/PBF）。提示词默认“分析当前药店覆盖情况，并推荐 3 家药店，服务半径 800 米”。
3. 点「开始分析」→ 左侧观察阶段/事件；中间看覆盖/未覆盖/候选点（绿色带数字为 MCLP 选中，橙色为未入选）；右侧看摘要、候选点评分详情、方案对比、数据与口径。
4. 返回工作台点快捷「只分析现状（触发澄清）」→ 在左侧澄清表单输入数量（如 2）→ 提交后同一 taskId 恢复完成。
5. 完整讲解见 [演示脚本](docs/demo-script.md)。

## 5. 功能与关键口径

### 5.1 区域与坐标

- `regionType` 只表示来源：`ADMINISTRATIVE`、`ADDRESS_BUFFER`、`USER_DRAWING`；内部几何只允许 `Polygon`/`MultiPolygon`，Rectangle 输入被转换为闭合 Polygon 并记录修复。
- 区域/候选点/所有图层输出坐标统一为 **WGS84**（GeoJSON `[longitude, latitude]`）；`sourceCoordinateSystem` 保留源语义（高德数据 `GCJ02`）。高德 GCJ-02 使用独立偏移算法并迭代反解，**不使用 `to_crs()` 代替纠偏**；地址 buffer 在适用 UTM（深圳 EPSG:32649）米制投影中执行；境外坐标不偏移。
- 自相交几何用 `make_valid` 修复并记录原因/警告；空几何、越界、>20000 顶点、面积 <10 m² 或异常超大均拒绝。

### 5.2 数据模式与来源

- 默认 **REAL**；真实药店 POI 或 OSM 道路获取失败 → 任务 `FAILED`，`effectiveDataMode=null`，绝不静默切换 MOCK。
- **MOCK** 使用确定性 `MockDataProvider`，`provider/dataMode=MOCK`、质量 DEGRADED、警告贯穿数据集/事件/任务/结果/候选点/图层/摘要/解释。
- **AUTO** 仅当 `ALLOW_AUTO_MOCK_FALLBACK=true` 且真实失败时整批降级，发布 `data_mode_fallback` 并记录 `dataModeFallback{requested,effective,reason,failedCode}`；关闭时明确失败并给出 `fallbackAllowed=false`。
- 真实数据元数据记录：`provider`、`fetchedAt`、`dataMode`、`sourceCrs/sourceCoordinateSystem/internalCrs/transformationApplied`、`featureCount`、`qualityStatus(GOOD/DEGRADED/INSUFFICIENT)`、`warnings`、`licenseMetadata`（高德条款/署名；OSM ODbL © OpenStreetMap contributors）。界面的「数据与口径」完整展示。
- 高德正式使用 `/v3/place/polygon` 分页检索 + 区域 `covers` 精确过滤 + poiId 去重（避免 place/text 同名异地混入）；默认药店最多 10 页、需求锚点（住宅小区）最多 4 页；达到上限会警告截断并标记 DEGRADED。
- OSM 正式读取本地 PBF（Overpass 阶段 0 实测不可用）：道路 5665 / 水系 78 / bridge+tunnel 标签 640（真实任务示例）。OSM 数据为 WGS84，ODbL 署名。

### 5.3 覆盖与需求代理

- **欧氏距离覆盖**：UTM 下既有药店 800/500 等阈值的圆缓冲并集 ∩ 区域；未覆盖区 = 区域 − 并集；`面积覆盖率 = 覆盖区面积 ÷ 分析区域面积`；输出分子/分母、阈值、米制 CRS、算法名/版本/方法。**不是道路可达性/步行时间**。
- **需求代理网格**：默认起始 250 m 自适应网格（上限 1800 点）。有真实锚点 POI（高德住宅小区，过滤到区域）时权重 `0.25 + 0.75×锚点数/最大锚点数`（影响半径 800 m，basis=`ANCHOR_POI_DENSITY_PROXY`）；无锚点/获取失败则均匀权重（`UNIFORM_GRID`）并声明；全局 `isProxy=true`, `notPopulation=true`，**绝不称为人口覆盖率**。
- **环境摘要**：道路长度/密度、水系、桥隧标签（way 计数，非独立座数）、步行路网连通性诊断（真实示例：9017 节点/13201 边/1 连通分量/悬挂节点 13.7%）。**网络距离覆盖未启用**（Capability 注册但 disabled；界面、结果、限制均披露）；桥隧标签缺失只提示证据不足，不推断现实无桥。
- 真实地址缓冲实测（2026-12-17）：深圳大学 3000 m → 28.26 km²，152 家药店（AMAP），500 m 阈值 → 面积覆盖率 71.5%，80 候选，448 需求代理点，MCLP OPTIMAL 选 3 个，代理需求覆盖率 78.1% → 84.6%。

### 5.4 候选点、单点评分与 MCLP

- 候选仅从未覆盖区生成（自适应网格，默认上限 80；水体缓冲 30 m、距既有药店最小 80 m 硬约束；网格无点时取最大未覆盖多边形内部代表点；无候选时如实告知）。
- 单点评分（通用引擎 + 药店应用配置 `backend/app/applications/pharmacy/config.json` 权重版本 1.0.0）：`demandDensity 0.45`、`coverageGap 0.35`、`roadAccessibility 0.20`；缺失维度（如无道路数据）标记不可用、实际权重为 0 并仅对有效维度重新归一化；每项原始值/归一化/权重/贡献可追溯。**前 k 单点评分 ≠ 组合最优**。
- **MCLP（CP-SAT 1 worker，时间上限默认 5s，固定种子）**：`max Σ w_i y_i`，`y_i ≤ Σ_{j∈N(i)} x_j`，`Σ x_j ≤ k`；`w_i` 为尚未被既有药店覆盖的代理需求权重；状态 `OPTIMAL/FEASIBLE/INFEASIBLE/TIMEOUT/MODEL_INVALID/NO_CANDIDATES/NO_UNMET_DEMAND/INVALID_INPUT`，记录目标值、选中候选、约束、耗时、gap。仅 OPTIMAL/FEASIBLE 输出推荐；否则 `selectedCandidateIds=[]`，`selectionMethod="SINGLE_POINT_SCORE_RANKING_NOT_OPTIMIZED"`，UI/报告明确“仅排序、不代表组合最优”。候选地图标记：绿色带数字=MCLP 选中（标记序号非优先级），橙色=未入选；单点评分名次在列表中单独显示。
- **What-if**：默认比较新增 1、2、3 家及本次 k 的并集，同一数据快照/网格/候选/服务半径/算法版本；输出设施数、选中候选、状态、覆盖率前→后（**需求代理权重口径**）、提升、新增权重、耗时、gap 与假设说明；不是未来真实结果保证。
- 没有实现 p-median/p-center（后续迭代）。

### 5.5 Agent 工作流与解释

- LangGraph 16 节点：`parse_intent → extract_parameters → resolve_parameters → validate_parameters → check_clarification →(暂停澄清→END | 继续)→ plan_capabilities → acquire_region_data → normalize_spatial_data → detect_environment → select_algorithm → run_coverage_analysis → generate_candidates → run_optimization → build_evidence → generate_explanation → persist_result`。State 仅可序列化数据；重几何在任务 workspace 引用中，不进入 State/前端。
- Capability Registry 登记名称/版本/输入输出/前置条件/数据依赖/超时/重试/风险/权限/启用状态；规划后每个执行节点再次检查真实前置条件。
- DeepSeek 使用 `with_structured_output(ParsedRequest)` 做意图与参数抽取；未配置/失败自动回退确定性中文规则解析并披露；LLM 输出一律经 ParameterSpec 二次校验。越权提示词只作数据，不执行任何工具/SQL/Shell/文件操作。
- 解释：确定性证据模板生成 summary/report；可选 DeepSeek 仅润色 `narration`，所有数字必须在结构化证据数字集合中（`PASSED_NUMBER_GROUNDING`），否则自动回退模板。真实任务实测润色通过。
- 参数治理：`USER_EXPLICIT > LLM_PARSED > APPLICATION_DEFAULT`；每项保留 `value/source/userConfirmed/validationStatus/effectiveValue`；非法显式值直接 422 `ANALYSIS_CONFIG_INVALID`，非法 LLM 值 `NEEDS_CONFIRMATION` 并进入澄清，不被低优先级默认值覆盖。缺少必填 `newFacilityCount`（没有安全默认值）→ `WAITING_CLARIFICATION`。

### 5.6 任务、取消、澄清与 SSE

- 状态：`QUEUED → RUNNING → {WAITING_CLARIFICATION, COMPLETED, FAILED, CANCELLED}`；`WAITING_CLARIFICATION → QUEUED`（澄清恢复）；终态无出边。详情含 `currentStage`、`progress:null`（不伪造百分比）、`requestedDataMode/effectiveDataMode`、错误、参数、澄清字段、降级信息、警告。
- 取消：协作式标志 + 原子置 CANCELLED；节点阶段入口与计算检查点检查；后台线程不会覆盖终态；终态取消返回 `TASK_NOT_CANCELLABLE`（409），成功取消为 `CANCELLED`；不强杀线程。
- 澄清：提交答案（plain values）→ 校验 → 合并为显式配置（USER_EXPLICIT）→ 同 `taskId` 重新 QUEUED 由执行器从图起点重跑（**不是 LangGraph interrupt/checkpoint 就地恢复**；MVP 文档允许此边界并在 UI/文档如实说明）。澄清非法答案 422 并保持等待；非等待状态提交返回 `CLARIFICATION_NOT_REQUIRED`（409）。
- SSE：`GET /api/v1/tasks/{taskId}/events`，envelope `{eventId,taskId,eventType,timestamp,data}`；17 个事件：`task_started, region_resolved, parameter_resolution_completed, clarification_required, data_acquisition_started, data_acquisition_completed, spatial_data_normalized, environment_detected, algorithm_selected, coverage_analysis_completed, candidates_generated, optimization_completed, layer_ready, task_completed, task_failed, task_cancelled, data_mode_fallback`。后端发布与前端解析共用清单（有契约测试逐项比对）。支持 `Last-Event-ID` 头或 `?lastEventId=` 回放其后事件；未知 lastId 从头回放（客户端 eventId 去重）；终态或 `clarification_required` 后服务端结束当前流。SSE 仅通知，不承载执行；客户端断开不影响后台任务；前端指数退避重连（先 GET 权威状态，终态直接拉结果），断线不标失败；未知事件只记录诊断不崩溃；刷新 `/tasks/:id` 可从服务端恢复结果与图层（E2E 已测）。

### 5.7 结果、候选点、图层接口（均在 `/api/v1`）

| 方法与路径 | 说明 |
|---|---|
| `GET /health` | 状态、版本、非敏感能力布尔值、MVP 运行限制 |
| `POST /regions/geocode` / `administrative` / `address-buffer` / `drawing` | 区域解析（统一 envelope） |
| `POST /analyses` | 创建任务（202，返回 taskId/status=QUEUED/createdAt） |
| `GET /tasks/{id}` | 任务详情（状态权威来源） |
| `GET /tasks/{id}/events` | SSE 事件流 |
| `POST /tasks/{id}/clarifications` | 提交澄清答案 |
| `POST /tasks/{id}/cancel` | 取消（终态 409 `TASK_NOT_CANCELLABLE`） |
| `GET /tasks/{id}/result` | 摘要、指标、参数来源、数据模式、质量、算法、限制、报告、证据 |
| `GET /tasks/{id}/candidates` | 候选点（WGS84 坐标、评分分项、理由、限制、MCLP 选中） |
| `GET /tasks/{id}/layers` / `layers/{layerId}` | 图层元数据 / 独立 GeoJSON（懒加载，声明坐标语义） |

- 图层 ID：`region`、`facilities`、`roads`、`waterways`、`bridges`、`coverage`、`uncovered_areas`、`demand_proxy`、`candidates`，以及 MCLP 有解时的 `candidate_service_areas`。图层 meta 含 `layerId/layerType/title/source/featureCount/coordinateSystem/coordinateSemantic/qualityStatus/warnings/dataMode/updatedAt/url` 及类型特有字段；`layer_ready` 事件只传元数据与 URL，不推 GeoJSON。完整字段与补充错误码（`UNSUPPORTED_APPLICATION/CLARIFICATION_NOT_REQUIRED/RESULT_NOT_READY/LAYER_NOT_FOUND`）见 [实现说明](docs/implementation-notes.md)。

## 6. 测试与质量门禁

```powershell
# 后端（backend 目录）
.\.venv\Scripts\python.exe -m pytest tests -q
.\.venv\Scripts\python.exe -m ruff check app tests scripts\benchmark.py scripts\eval_agent_live.py
.\.venv\Scripts\python.exe -m pip check
# 可选：本地 PBF 集成测试（默认 skipped）
$env:RUN_OSM_INTEGRATION='1'; .\.venv\Scripts\python.exe -m pytest tests\providers\test_providers.py::test_osm_local_pbf_integration_small_bbox -q
# 可选基准 / 在线 LLM 回归（后者消耗模型调用）
.\.venv\Scripts\python.exe scripts\benchmark.py
.\.venv\Scripts\python.exe scripts\eval_agent_live.py

# 前端（frontend 目录）
npm run typecheck
npm run lint
npm test
npm run build

# 浏览器 E2E（先启动后端单 Worker 与前端 dev；需要本机 Chrome）
node scripts/e2e-mock.mjs
# 可选：打开已有 REAL 任务截图
$env:E2E_TASK_ID='task_xxx'; node scripts/e2e-real-view.mjs
```

- 后端 **200 passed, 1 skipped**（3.6s）；覆盖坐标、几何、覆盖、需求代理、MCLP 与暴力枚举对照、路网/桥梁/断路、参数优先级、状态机、终态取消、SSE 契约/回放/断线、REAL/MOCK/AUTO 语义、澄清恢复、图层、Agent 55 条固定请求等。
- 前端：**typecheck / ESLint(0 warnings) / Node 测试 10 项（SSE 解析 5 + 前端 GCJ/WGS 坐标转换 5） / 生产构建**全部通过；Chrome E2E 通过（高德 JS API 2.0 引擎：MouseTool 矩形/多边形绘制 + MOCK 全流程 + 澄清恢复 + 刷新恢复 + 道路图层懒加载 + 候选标记点击联动）；内置矢量地图空 Key 兜底独立验证通过。
- 真实数据实测快照与在线评估：[real-analysis-snapshot.json](docs/samples/real-analysis-snapshot.json)、[agent-live-eval.json](docs/samples/agent-live-eval.json)（55 条全部调用成功；类型 54/55、数量 47/55、阈值 53/55、三字段全对 44/55=80%，差异逐条复核见测试报告）。
- 测试细节与缺陷修复记录见 [docs/test-report.md](docs/test-report.md)；阶段验收对照见 [docs/development-report.md](docs/development-report.md)。

## 7. 部署要点（MVP）

- **后端必须单 Worker**：`uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1`（生产关闭 `--reload`）。Uvicorn 进程重启会丢任务/区域/事件/结果；只能单实例。
- 前端 `npm run build` 后由 Nginx 提供静态文件并反代 `/api`、`/health` 到后端；SPA 需 `try_files $uri /index.html`。SSE 代理片段示例：

```nginx
location /api/ {
  proxy_pass http://127.0.0.1:8000;
  proxy_http_version 1.1;
  proxy_set_header Connection "";
  proxy_buffering off;
  proxy_cache off;
  proxy_read_timeout 300s;
  gzip off;
}
```

- 服务端密钥只放后端 `.env`，不要放入 `VITE_*`；`.env` 不入库。
- 高德数据缓存/落盘/展示按高德开放平台条款执行；OSM 需署名 `© OpenStreetMap contributors`（ODbL）。MVP 数据仅保存在任务内存中，不长期落盘外部地图数据。
- 未来生产化：持久化 TaskStore/事件/结果、共享队列、持久化 Checkpointer、认证/RBAC、多 Worker 与监控后再开放。

## 8. 已知限制与已披露偏离（务必阅读）

1. **高德地图 JS API 2.0 已接入（依赖 Key/白名单/网络）**：地图引擎 `AMapMapCanvas.vue` 使用 `frontend/.env` 的 `VITE_AMAP_JS_KEY` + `VITE_AMAP_SECURITY_CODE` 加载高德 JS API 2.0 底图（本机已用用户提供的 Key 验证底图瓦片与 MouseTool 矩形/多边形绘制）；所有 WGS84 业务图层逐点纠偏为 GCJ-02 后叠加显示，绘制结果以 `coordinateSystem:"GCJ02"` 提交后端执行专用纠偏（不误标、不重复偏移）。未配置 Key、脚本加载失败或地图初始化失败时自动回退**内置 WGS84 SVG 矢量地图**（无在线底图、离线可演示、全部业务图层/绘制仍可用），并在顶部显示回退原因提示。部署到其他域名时需在高德控制台配置域名白名单；`VITE_*` 变量会进入浏览器构建产物（仅放公开的 JS API Key/安全密钥，绝不放服务端 Key）。详见 [实现说明 §10](docs/implementation-notes.md)。
2. **MVP 内存状态**：单 Worker、内存 `InMemoryStore`/线程池；重启丢任务/区域/结果/事件；无任务历史 `/history` 持久化、无多租户/RBAC。
3. **网络距离覆盖未启用**：只提供欧氏距离覆盖；步行路网仅做连通性诊断供环境摘要与披露，不能宣称真实步行时间/可达性。p-median/p-center 未实现。
4. **需求代理非人口**：均匀网格或住宅小区等 POI 密度代理，不是人口/真实需求；UI/结果/图层处处标注；不使用“真实人口覆盖率”表述。
5. **数据不完整披露**：高德分页上限可能截断（真实实测需求锚点 100/599，DEGRADED 警告）；OSM PBF 为本地快照（桥梁/隧道标签按 way 计数，缺失不等于现实无桥）；时效性未验证；少数环境 POI 可能因分页上限缺失。
6. **MOCK 非现实**：仅用于演示流程与可复现测试；不能用于任何现实决策。
7. **LLM 解析歧义**：在线评估 80% 三字段精确一致（相对规则期望）；差异多为自然语言歧义；所有 LLM 值均被参数 Spec 与业务约束二次校验，且 LLM 从不生成覆盖率/距离/评分/优化解数字；解释润色仅接受证据中存在的数字。
8. **澄清恢复方式**：同一 taskId 重新入队重跑，不是 LangGraph interrupt/checkpoint 就地恢复（MVP 允许边界，已披露）。
9. **未实现/后续**：人口栅格、建筑/用地/规划/产权数据、多行业策略（仅 PHARMACY，新增需新策略与配置）、生产级持久化/认证/多实例、前端组件级单测与移动真机 E2E、Nginx 生产反代实测。
10. **测试依赖告警**：pytest 的 539 条 warnings 来自第三方库 DeprecationWarning；非失败。默认跳过的 1 项本地 PBF 集成测试需 `RUN_OSM_INTEGRATION=1` 单独运行（本次已单独通过并在 REAL 任务中使用）。

## 9. 原始设计文档

原始 14 个 Markdown 照原样保留在 [CityDomain-Brain-V3.0-完整开发文档](CityDomain-Brain-V3.0-完整开发文档/README.md)（另有同名 zip 备份）；建议阅读顺序见其 README。相对原规范的补充/明确化（字段、错误码扩展、SSE 关闭语义、澄清恢复方式、地图引擎双实现与回退策略等）统一记录在 [docs/implementation-notes.md](docs/implementation-notes.md)。
