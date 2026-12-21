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
| 数据接入：高德 POI（polygon 分页检索、限流退避）、实时 OSM Overpass（道路/水系/桥隧，无需本地 PBF）、确定性 MOCK | 已实现；REAL 与 MOCK 全链路实测 |
| 数据模式：REAL 失败不降级 / MOCK 全链路标识 / AUTO 仅显式允许时降级并披露 | 已实现并测试（含事件、元数据、界面警告） |
| 欧氏距离覆盖、未覆盖区、需求代理网格（锚点 POI 密度代理 / 均匀，非人口） | 已实现并测试 |
| 候选点生成、硬约束过滤、可解释单点评分（权重外置、缺失维度处理） | 已实现并测试 |
| MCLP 组合优化（OR-Tools CP-SAT）、What-if 1/2/3 家方案、单点评分与组合优化区分 | 已实现并测试（含与暴力枚举对照、真实任务 OPTIMAL） |
| LangGraph 17 节点 Agent 工作流（含 `post_validate`）、Capability Registry、DeepSeek 结构化解析与有限重试/回退、任务审计日志（模型/温度/seed/Prompt 版本/原始输出/token/校验结果） | 已实现并测试（在线 55 条固定请求评估；真实任务审计实测） |
| 任务状态机、后台线程执行器、协作式取消、澄清与同 taskId 恢复 | 已实现并测试 |
| SSE：17 个注册事件、回放/Last-Event-ID、断线不影响后台、前端重连恢复、未知事件诊断、eventId 去重 | 已实现并测试（含浏览器 E2E 断线与刷新恢复） |
| 证据化报告（确定性模板 + DeepSeek 润色数字证据校验）、数据质量/算法版本/限制披露 | 已实现并实测 |
| Vue 3 + TypeScript 三栏工作台、**Agent 对话主入口**（自然语言解析区域/参数 → 地图定位 → 区域确认卡/澄清卡 → 确认后才创建任务；**阶段 5 `/agent/chat/stream` 逐节点 SSE 进度**、任务卡 `AgentTaskCard`）、**高德地图 JS API 2.0 底图（GCJ-02 显示 + WGS84↔GCJ-02 纠偏，失败自动回退内置 SVG 矢量地图）**、地图浏览/矩形/多边形圈选（右键取消选中）、图层控制/懒加载、候选详情、What-if、ECharts、窄屏标签布局 | 已实现并通过浏览器 E2E 与生产构建（对话解析 + 确认流程 + stream 进度、AMap 与内置矢量引擎均已验证） |
| 环境感知：道路密度、水系、桥隧标签、步行路网连通性诊断 | 已实现（真实 OSM 实测）；**网络距离覆盖未启用**（仅欧氏覆盖） |

**验证结果**：后端 `313 passed, 1 skipped`、Ruff 全通过、`pip check` 无冲突；前端 typecheck / ESLint / Node 测试 10 项（SSE 解析 5 + GCJ/WGS 转换 5）/ 生产构建全部通过（JS 1,439.86 kB / gzip 491.12 kB）；真实 Chrome 的 **高德 JS API 2.0 底图 + Agent 对话主入口** E2E 通过（自然语言行政区/地址+半径/绘制区域指代 → 地图自动定位 → 区域确认卡/澄清卡 → 用户确认后才创建任务；`改成只分析现状` → `newFacilityCount=0` 仅现状覆盖；候选/道路懒加载/刷新恢复）；REAL 高德+OSM+DeepSeek 任务在 AMap 引擎与新对话流程下实测通过（阶段 19–23 最新 REAL 河南任务 `task_a1f8a8da33264959` 约 12.6 s 完成：40 药店/175 需求锚点/316 道路/9 水系/10 桥隧，全部 REAL；SQLite 持久化 + LLM tool loop + 网络可达性/网络 MCLP 证据；详见 `docs/agent-phase19-23-gap-closure.md`）；内置 SVG 矢量地图兜底也已在空 Key 模式下验证。

> 详细阶段对照见 [开发完成报告](docs/development-report.md)，测试与验收记录见 [测试报告](docs/test-report.md)，性能数据见 [性能报告](docs/performance-report.md)，接口补充与实现语义见 [实现说明](docs/implementation-notes.md)。

## 2. 截图

| 对话主入口（初始） | 一句话解析区域/参数并定位 | 对话继续修改服务半径 |
|---|---|---|
| ![初始](docs/screenshots/01-workspace-initial.png) | ![解析](docs/screenshots/02-conversation-region-confirmed.png) | ![对话改半径](docs/screenshots/03-dialogue-radius-updated.png) |

| 确认后 MOCK 摘要 | 候选评分详情 | What-if 方案对比 |
|---|---|---|
| ![摘要](docs/screenshots/04-result-summary.png) | ![候选点](docs/screenshots/05-candidates.png) | ![方案对比](docs/screenshots/06-whatif.png) |

| 数据质量与口径 | 改成“只分析现状”后待确认 | 仅现状覆盖结果（不启用选址优化） |
|---|---|---|
| ![质量](docs/screenshots/07-data-quality.png) | ![仅现状追问](docs/screenshots/08-followup-coverage-only.png) | ![仅现状结果](docs/screenshots/09-coverage-only-result.png) |

| 地址+半径：缺少新增数量 → 对话内澄清卡 | 地图绘制自动同步进对话 | REAL 真实任务（新对话 UI） |
|---|---|---|
| ![地址澄清](docs/screenshots/11-address-clarify.png) | ![绘制同步](docs/screenshots/14-drawing-auto-sync.png) | ![真实任务](docs/screenshots/09-real-analysis.png) |

## 3. 目录结构

```text
citydomain-brain/
├─ README.md
├─ .gitignore
├─ docs/
│  ├─ development-report.md / test-report.md / performance-report.md / demo-script.md
│  ├─ implementation-notes.md（接口补充、实现语义、已知偏离）
│  ├─ screenshots/*.png（对话主入口、澄清卡、仅现状覆盖、REAL 等 20 张）
│  └─ samples/{real-analysis-snapshot.json, agent-live-eval.json, benchmark-results.json}
├─ CityDomain-Brain-V3.0-完整开发文档/   # 需求与设计基线（未改动）
├─ backend/
│  ├─ app/
│  │  ├─ main.py / api/v1/ / schemas/ / core/
│  │  ├─ domain/        # 枚举、状态迁移、参数治理、事件注册表、数据集/区域/任务模型
│  │  ├─ spatial/       # coordinate / geometry / coverage / demand / candidates / optimization / environment / network
│  │  ├─ applications/  # pharmacy/config.json + strategy（药店规则仅在行业层）
│  │  ├─ providers/     # amap / osm / mock
│  │  ├─ application/   # region、agent_parse_service、map_data、spatial_normalizer、task_service、layer/report builder
│  │  ├─ agent/         # llm、rule_parser、region_parser、post_validation、schemas、graph（17 节点）、registry/capabilities、skills、conversation
│  │  └─ infrastructure/# store、events、executor、container
│  ├─ tests/            # 225 项测试（空间/领域/Provider/API/Agent 55 条固定请求/契约同步/对话解析与仅现状/agent chat 阶段 1–2）
│  ├─ scripts/          # stage0/00–10、benchmark.py、eval_agent_live.py
│  ├─ docs/stage0-report.md
│  （无本地 OSM PBF：OSM 数据全部实时从 Overpass 拉取；已删除 168.5MB PBF 文件）
│  ├─ requirements.txt / requirements-lock.txt / pyproject.toml / .env.example
└─ frontend/
   ├─ src/{api,stores,utils,composables,components/{chat,map,analysis},views,router,assets}
   ├─ tests/sse.test.mjs / amapCoords.test.mjs
   ├─ scripts/e2e-mock.mjs / e2e-chat-regions.mjs / e2e-real-chat.mjs / e2e-real-view.mjs
   └─ package.json / package-lock.json / vite.config.ts / eslint.config.js / .env.example
```

## 4. 快速开始

### 4.1 环境要求

- Windows 11 x64、Python 3.14.x 64 位（本机 3.14.10）、Node.js 24.x（本机 24.15.0）、npm 11.x、Google Chrome（仅 E2E 截图脚本可选）。
- 仓库工作区已含 `backend/.venv`（依赖已安装）；**不再包含/要求本地 PBF**，OSM 道路/水系/桥隧从 Overpass 实时拉取（默认 openstreetmap.fr 镜像，也可配置 `OSM_OVERPASS_API_URL`）。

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
| `OSM_ENABLED` / `OSM_ONLINE_FALLBACK_ENABLED` / `OSM_OVERPASS_ENABLED` / `OSM_OVERPASS_API_URL` / `NETWORK_DIAGNOSTICS_ENABLED` | OSM 实时数据源开关/镜像；不再有本地 PBF；实时模式不提供 pyrosm 步行路网诊断 |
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

### 4.4 最短演示路径（对话主入口）

1. 打开工作台：地图会在浏览器授权定位后自动居中到当前位置并显示蓝色“我的位置”圆点（未授权则保留默认中心）。左栏只有 **Agent 对话区**（历史消息、区域确认卡/澄清卡）和底部**对话输入框 + 发送按钮**；上下文状态条（区域/半径/新增数量那排 chips）也已删除。无快捷提示词/数据模式选择器；等待 AI 回复时对话区只显示转圈；页头只保留品牌，不再显示示范场景/内存存储/后端在线标签和本轮审计信息。
2. 在输入框直接输入：`分析深圳市南山区药店覆盖，推荐 3 家，服务半径 800 米`（或 `在深圳大学附近 3 公里内分析药店覆盖`、`分析我刚才画的区域，推荐 2 家药店`），点 **发送**。前端调用 **`POST /api/v1/agent/chat/stream`**（普通消息，`confirm` 默认 false；阶段 5 起前端主流程用 SSE 流）：LangGraph 对话 Agent 每完成一个节点即推送轻量 `agent_progress`（对话气泡显示“正在理解你的需求…/正在解析并定位区域…”），最终 `agent_result` 返回完整 `AgentChatResponse`（含 `regionResolved` + `uiEvents` + `reply`），**不会直接创建任务**；地图自动定位并绘制区域，对话出现**区域确认卡**与参数回执（如 `推荐新增药店 3 家`、`服务半径 800 米`）。同步 `POST /api/v1/agent/chat` 保留；`/agent/parse` 作为旧接口兼容保留，前端主流程不再使用。
3. 精准设置抽屉/手动地点表单已移除；继续修改直接在对话框输入，例如“把服务半径改成 1000 米”（来源 `LLM_PARSED`）。地图左上工具栏始终保留 **浏览 / 矩形 / 多边形**：矩形按住拖拽释放、多边形逐点单击+双击结束；绘制后或解析区域后，**在地图上右键可取消选中**（区域确认卡消失、区域图层清除）；绘制过程中右键或 Esc 取消绘制。
4. 如果自然语言缺少 `newFacilityCount`（例如只说覆盖未说推荐几家），区域仍会在地图上定位，但确认卡禁用并出现 **Agent 澄清卡**（对话内）；可填数量或点「只分析现状（0 家）」。此时不创建任务、不进入长耗时执行。
5. 确认区域与参数后，点 AI 回复确认卡里的 **开始分析** 按钮，或直接回复“开始分析”→ 前端调用 **`POST /api/v1/agent/chat/stream`（`confirm:true` + `dataMode` + 当前草稿 `context` 的 SSE 流；同步 `/agent/chat` 等价）**；后端 `check_clarification → plan_capabilities → execute_tools`，仅由白名单 `task.create_analysis` Skill 调 `TaskService.create_task` 创建异步任务（来源按 `USER_EXPLICIT`/`LLM_PARSED` 分开保存），返回 `taskCreated` + `uiEvents task_created`；前端看到 `taskCreated` 后才自动进入 `/tasks/:taskId`，并在对话流出现 `AgentTaskCard`（task_card）。左侧 `TaskProgress` 显示任务阶段/事件，中间看覆盖/未覆盖/候选点（绿色带数字为 MCLP 选中，橙色为未入选），右侧结果面板完成后加载摘要/候选/What-if/数据与口径。前端不再显示数据模式选择：默认按 `VITE_DEFAULT_DATA_MODE`（本地 REAL）请求；REAL 需本机高德/DeepSeek/PBF，MOCK 仅由测试/评测或显式 API 使用（AUTO 已移除）。旧 `POST /analyses` 仍保留供脚本/兼容调用。
6. 返回工作台继续补充，如输入 **“改成只分析现状”** → Agent 保留当前区域与已确认半径，更新 `newFacilityCount=0`（来源 `LLM_PARSED`）；确认卡可再次确认，任务以 **仅现状覆盖** 完成：不生成候选点、不运行单点评分与 MCLP、不产生 What-if，但覆盖与需求代理基线完整输出。之后再输入“推荐 2 家”可改回选址推荐。
7. 完整讲解与更多例子见 [演示脚本](docs/demo-script.md)。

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
- OSM 数据实时从 Overpass 拉取（`OSM_OVERPASS_LIVE`，默认 openstreetmap.fr 镜像）：道路/水系/桥隧；本地 PBF 已删除。OSM 数据为 WGS84，ODbL 署名。真实新乡任务 `task_561f01e0236e471b` 实时拉取 39 道路/27.12 km、4 水系、2 桥隧。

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

- LangGraph **17 节点**（任务执行图）：`parse_intent → extract_parameters → resolve_parameters → validate_parameters → check_clarification →(暂停澄清→END | 继续)→ plan_capabilities → acquire_region_data → normalize_spatial_data → detect_environment → select_algorithm → run_coverage_analysis → generate_candidates → run_optimization → build_evidence → generate_explanation → post_validate → persist_result`。State 仅可序列化数据；重几何在任务 workspace 引用中，不进入 State/前端。`post_validate` 对证据/报告/解释做确定性 schema、参数二次校验、数值回查、引用 ID 存在性、禁用表述检查；解释类失败回退模板化解释并记录审计，结构/参数一致性失败显式 `POST_VALIDATION_FAILED` 不伪装成功（详见 [阶段 4 文档](docs/agent-chat-phase4-audit-postvalidation.md)）。
- Capability Registry 登记名称/版本/输入输出/前置条件/数据依赖/超时/重试/风险/权限/启用状态；规划后每个执行节点再次检查真实前置条件。
- DeepSeek 使用 `with_structured_output(ParsedRequest)` 做意图与参数抽取；未配置/失败自动回退确定性中文规则解析并披露；LLM 输出一律经 ParameterSpec 二次校验。越权提示词只作数据，不执行任何工具/SQL/Shell/文件操作。
- 解释：确定性证据模板生成 summary/report；可选 DeepSeek 仅润色 `narration`，所有数字必须在结构化证据数字集合中（`PASSED_NUMBER_GROUNDING`），否则自动回退模板。真实任务实测润色通过。
- 参数治理：`USER_EXPLICIT > LLM_PARSED > APPLICATION_DEFAULT`；每项保留 `value/source/userConfirmed/validationStatus/effectiveValue`；非法显式值直接 422 `ANALYSIS_CONFIG_INVALID`，非法 LLM 值 `NEEDS_CONFIRMATION` 并进入澄清，不被低优先级默认值覆盖。缺少必填 `newFacilityCount`（没有安全默认值）→ `WAITING_CLARIFICATION`（旧任务接口路径）/ 对话阶段 `needsClarification=true`（`/agent/chat` 路径，返回 `AgentClarificationCard`，不创建任务）。
- **对话式区域解析（主入口 `/agent/chat`；`/agent/parse` 兼容保留）**：LangGraph 对话图先从自然语言识别三类 `regionIntent`：`ADMINISTRATIVE`（如“深圳市南山区”“广东省”）、`ADDRESS_BUFFER`（地址+半径，如“深圳大学附近 3 公里”“河南师范大学平原湖周边 3 公里”）、`DRAWING_REFERENCE`（刚才画的 / 当前区域 / 我框的区域）。LLM 输出的 `regionIntent` 与规则回退 `region_parser.py` 合并；`resolve_region_intent` **只通过白名单 SkillRegistry** 调用 `region.resolve_administrative` / `region.resolve_address_buffer` / `region.use_current_drawing`（Skill 仅调用 `RegionService`），返回 `regionResolved`（含 geometry、源坐标、内部 CRS）；`uiEvents`/`draft` 驱动地图与对话卡片。普通消息**不创建任务**；只有用户点击确认按钮（`confirm:true`）或发送“开始分析/确认/执行”等且 `validate_parameters` 通过、`check_clarification` 路由为 execute 时，才进入 `plan_capabilities → execute_tools` 并调用白名单 `task.create_analysis` Skill 创建任务（详见 [阶段 2 文档](docs/agent-chat-phase2.md)）。`needsRegion=true`（找不到/重名未消歧/指代无区域）时对话式问询。**行政区重名且未提供上级城市时必须澄清，绝不猜测默认城市**（例如只输入“南山区”会返回 `REGION_NOT_FOUND` 并请补充“深圳市南山区”等完整名称；输入“深圳市南山区”才锁定区域）。
- **会话草稿与参数来源保留**：`/agent/chat` 普通轮返回 `parameters`（`ParameterValue`）、`parameterCatalog`、`clarifications`、`draft{regionId,regionIntent,parameters}`、`uiEvents`、`skillCalls`；会话草稿保存在内存（按 `sessionId`，单 Worker），前端也携带 `context` 以支持追问（如“改成只分析现状”“把半径改成1000米”“推荐 2 家”）。确认轮前端发送 `confirm:true` + `context`（不再直接拼 `analysisConfig/parsedParameters` 或调用 `/analyses`）；后端 `execute_tools` 将 `USER_EXPLICIT` 放 `analysisConfig`、`LLM_PARSED` 纯值放 `parsedParameters`，`APPLICATION_DEFAULT` 由任务 Strategy 重新兜底；`task.create_analysis` 只调 `TaskService.create_task`。来源不丢失也不伪装成用户显式输入。`newFacilityCount=0` 表示仅分析现状：后端不生成候选点、不运行单点评分/MCLP/What-if；优化状态 `SKIPPED_COVERAGE_ONLY`、选择方法 `NONE_COVERAGE_ONLY`，但面积覆盖与需求代理基线完整输出。

### 5.6 任务、取消、澄清与 SSE

- 状态：`QUEUED → RUNNING → {WAITING_CLARIFICATION, COMPLETED, FAILED, CANCELLED}`；`WAITING_CLARIFICATION → QUEUED`（澄清恢复）；终态无出边。详情含 `currentStage`、`progress:null`（不伪造百分比）、`requestedDataMode/effectiveDataMode`、错误、参数、澄清字段、降级信息、警告。
- 取消：协作式标志 + 原子置 CANCELLED；节点阶段入口与计算检查点检查；后台线程不会覆盖终态；终态取消返回 `TASK_NOT_CANCELLABLE`（409），成功取消为 `CANCELLED`；不强杀线程。
- 澄清：提交答案（plain values）→ 校验 → 合并为显式配置（USER_EXPLICIT）→ 同 `taskId` 重新 QUEUED 由执行器从图起点重跑（**不是 LangGraph interrupt/checkpoint 就地恢复**；MVP 文档允许此边界并在 UI/文档如实说明）。澄清非法答案 422 并保持等待；非等待状态提交返回 `CLARIFICATION_NOT_REQUIRED`（409）。
- SSE：`GET /api/v1/tasks/{taskId}/events`，envelope `{eventId,taskId,eventType,timestamp,data}`；17 个事件：`task_started, region_resolved, parameter_resolution_completed, clarification_required, data_acquisition_started, data_acquisition_completed, spatial_data_normalized, environment_detected, algorithm_selected, coverage_analysis_completed, candidates_generated, optimization_completed, layer_ready, task_completed, task_failed, task_cancelled, data_mode_fallback`。后端发布与前端解析共用清单（有契约测试逐项比对）。支持 `Last-Event-ID` 头或 `?lastEventId=` 回放其后事件；未知 lastId 从头回放（客户端 eventId 去重）；终态或 `clarification_required` 后服务端结束当前流。SSE 仅通知，不承载执行；客户端断开不影响后台任务；前端指数退避重连（先 GET 权威状态，终态直接拉结果），断线不标失败；未知事件只记录诊断不崩溃；刷新 `/tasks/:id` 可从服务端恢复结果与图层（E2E 已测）。

### 5.7 结果、候选点、图层接口（均在 `/api/v1`）

| 方法与路径 | 说明 |
|---|---|
| `GET /health` | 状态、版本、非敏感能力布尔值、MVP 运行限制 |
| `POST /regions/drawing` | 地图用户绘制区域（统一 envelope；矩形/多边形/坐标体系标准化）。原手动精确设置接口 `/regions/geocode`、`/regions/administrative`、`/regions/address-buffer` 已移除；行政区/地址解析通过 Agent 对话中的 Region Skill 完成 |
| `POST /agent/parse` | **对话式预解析（不创建任务）**：输入 `sessionId/userPrompt/currentRegionId/context{regionId,parameters,clarificationFields}`；返回 `regionIntent/regionResolved/regionError/needsRegion/parameters/parameterCatalog/clarifications/needsClarification/canConfirm/reply/draft/sessionId`；LLM 解析失败自动回退规则 `region_parser.py` |
| `POST /agent/chat/stream`（**阶段 5，前端主入口，SSE**） | 与 `/agent/chat` 同请求/同最终响应：逐节点 `agent_progress`（`AgentChatProgressEvent`，轻量不含 GeoJSON）→ 最终 `agent_result`（完整 `AgentChatResponse`，阶段 6 起含 `budget` 预算摘要）/异常或预算超限 `agent_error`；事件名 `AGENT_CHAT_STREAM_EVENTS` 与前端常量、契约测试同步；非 token 级文本流、不重放不落库；详见 [阶段 5 说明](docs/agent-chat-phase5-streaming.md) 与 [阶段 6 失败模式](docs/agent-chat-phase6-failure-modes.md) |
| `POST /agent/chat`（**阶段 1–7，同步保留**） | 新 LangGraph 对话图 `agent_conversation`（parse_intent → extract_parameters → resolve_region_intent → resolve_parameters → validate_parameters → check_clarification →(仅确认)→ plan_capabilities → execute_tools）+ 白名单 `SkillRegistry`（region.resolve_administrative / region.resolve_address_buffer / region.use_current_drawing / task.create_analysis）；多轮 `sessionId` 草稿；普通消息只回显确认，`confirm:true` 或“开始分析”确认且校验通过后，才经 `task.create_analysis` 调用 `TaskService.create_task`（实际 GIS 仍由既有 TaskExecutor 确定性运行，进度走既有任务 SSE）；返回 `reply/regionResolved/parameters/clarifications/uiEvents/skillCalls/taskCreated/plannedSkills/capabilityPlan/workflow`。**阶段 3 前端已迁移调用对话接口**（`AgentTaskCard` task_card、`AgentUiMessageType` 六类消息、uiEvents 写入 `lastUiEvents`）；**阶段 5 起前端主流程改走 `/agent/chat/stream`**，本同步接口保留兼容。详见 [阶段 1](docs/agent-chat-phase1.md)、[阶段 2](docs/agent-chat-phase2.md)、[阶段 3 前端](docs/agent-chat-phase3-frontend.md)、[阶段 4 审计/后置校验](docs/agent-chat-phase4-audit-postvalidation.md)、[阶段 5 流式](docs/agent-chat-phase5-streaming.md)；其余数据/GIS Skill、统一对话图节点、token 级流式与失败模式在后续阶段 |
| `GET /agent/skills`（阶段 8–9） | 白名单 SkillRegistry 自描述（只读）：**15 个 Skill**（4 区域（含 region.resolve_user_location 浏览器当前位置缓冲区） + task.create_analysis + map.locate_region + data.fetch_pharmacy_poi/roads/waterways + spatial.normalize + coverage.euclidean + environment.detect + candidate.generate_and_score + optimization.solve_mclp + explanation.compose）的版本、输入/输出 JSON Schema、preconditions、dataDependencies、timeoutSeconds、maxRetries、retryPolicy、riskLevel、permissions、enabled；不执行工具/不建任务。**新 10 个工具尚未被对话 Planner 自动编排，任务执行仍由既有 17 节点任务图完成**（详见 docs/agent-chat-phase8-analysis-skills.md / phase9-registry-complete.md） |
| `GET /agent/sessions/{sessionId}/audit`（阶段 7） | 对话会话回合审计（内存最近 50 轮）：`turnId/at/parseSource/llm{model,temperature,seed,promptVersion,rawOutput,tokenUsage,attempts,fallbackReason,validation}/budget/needsClarification/needsRegion/taskCreated`；确认轮 llm skipped=`true`；未知会话返回 count=0 |
| `POST /analyses` | 创建任务（202，返回 taskId/status=QUEUED/createdAt）；支持可选 `parsedParameters`（已确认的 LLM_PARSED 纯值，与 `analysisConfig` 的 USER_EXPLICIT 分开） |
| `GET /tasks/{id}` | 任务详情（状态权威来源） |
| `GET /tasks/{id}/events` | SSE 事件流 |
| `POST /tasks/{id}/clarifications` | 提交澄清答案 |
| `POST /tasks/{id}/cancel` | 取消（终态 409 `TASK_NOT_CANCELLABLE`） |
| `GET /tasks/{id}/result` | 摘要、指标、参数来源、数据模式、质量、算法、限制、报告、证据、**`postValidation`**、**`audit{entries,count}`**（阶段 4） |
| `GET /tasks/{id}/audit`（阶段 4/15） | 任务审计日志（只追加）：LLM 原始输出/模型名/温度/seed/Prompt 版本/token 用量/尝试次数/校验与回退结果；含 `llm_parse`、`llm_explanation`、`deterministic_validation`，以及阶段 15 起实际经 Registry 执行的任务节点 `skill_call` 记录（skill/version/status/attempts/elapsedMs/error/stage） |
| `GET /tasks/{id}/candidates` | 候选点（WGS84 坐标、评分分项、理由、限制、MCLP 选中） |
| `GET /tasks/{id}/layers` / `layers/{layerId}` | 图层元数据 / 独立 GeoJSON（懒加载，声明坐标语义） |

- 图层 ID：`region`、`facilities`、`roads`、`waterways`、`bridges`、`coverage`、`uncovered_areas`、`demand_proxy`、`candidates`，以及 MCLP 有解时的 `candidate_service_areas`。图层 meta 含 `layerId/layerType/title/source/featureCount/coordinateSystem/coordinateSemantic/qualityStatus/warnings/dataMode/updatedAt/url` 及类型特有字段；`layer_ready` 事件只传元数据与 URL，不推 GeoJSON。完整字段与补充错误码（`UNSUPPORTED_APPLICATION/CLARIFICATION_NOT_REQUIRED/RESULT_NOT_READY/LAYER_NOT_FOUND`）见 [实现说明](docs/implementation-notes.md)。

## 6. 测试与质量门禁

### Agent 交互质量回归门禁（V3.1 新增）

修改意图识别、AgentSession、草稿/参数、位置上下文、confirmationToken 或任务状态时，先运行：

```powershell
# 仓库根目录；后端相关回归 + Ruff + 前端 typecheck/lint/unit/build + 离线确定性全链路 E2E
python scripts/agent_interaction_gate.py --with-e2e
# 更严格：再加完整后端 pytest
python scripts/agent_interaction_gate.py --with-e2e --full-backend
```

CI 使用同一入口（`.github/workflows/agent-interaction-quality.yml`，无真实外部 API/Key）；完整审计、根因、状态图、意图矩阵和未解决问题见 [Agent 交互质量审计报告](docs/agent-interaction-quality-audit-report.md) 与 [意图矩阵](docs/agent-interaction-intent-matrix.json)。多轮场景位于 `backend/tests/interaction/`，离线全链路浏览器测试为 `frontend/e2e/interaction-quality.mjs`（`npm run test:e2e:interaction`，由 `frontend/scripts/run-interaction-e2e.mjs` 自启动隔离后端/Vite，不影响已有 dev server）。

```powershell
# 后端（backend 目录）
.\.venv\Scripts\python.exe -m pytest tests -q
.\.venv\Scripts\python.exe -m ruff check app tests scripts\benchmark.py scripts\eval_agent_live.py
.\.venv\Scripts\python.exe -m pip check
# 可选：实时 Overpass 集成测试（默认 skipped）
$env:RUN_OSM_INTEGRATION='1'; .\.venv\Scripts\python.exe -m pytest tests\providers\test_providers.py::test_osm_realtime_overpass_integration_small_bbox -q
# 可选基准 / 在线 LLM 回归（后者消耗模型调用）
.\.venv\Scripts\python.exe scripts\benchmark.py
.\.venv\Scripts\python.exe scripts\eval_agent_live.py

# 前端（frontend 目录）
npm run typecheck
npm run lint
npm test
npm run build

# 浏览器 E2E（先启动后端单 Worker 与前端 dev；需要本机 Chrome）
node scripts/e2e-mock.mjs             # 对话主流程：行政区 → 抽屉改半径 → 确认 → MOCK → 道路 → 改成只分析现状
node scripts/e2e-chat-regions.mjs     # 地址+半径澄清卡 → “开始分析”确认；地图绘制自动同步；对话地址+半径（精准设置已移除）
node scripts/e2e-real-chat.mjs        # 可选：真实 DeepSeek + 高德 + 实时 OSM Overpass + REAL 数据模式（约 13–30s）
# 可选：打开已有 REAL 任务截图
$env:E2E_TASK_ID='task_xxx'; node scripts/e2e-real-view.mjs
```

- 后端 **313 passed, 1 skipped**（新增 **OSM 实时化：完全移除本地 PBF/`OSM_PBF_PATH` 与 168.5MB 文件，`fetch_bundle` 始终优先 Overpass 实时拉取真实道路/水系/桥隧（默认 openstreetmap.fr 镜像，OSM API 备用），步行网络诊断改为 NOT_AVAILABLE，`test_osm_amap_real_fallbacks.py` +1 项；真实新乡任务 `task_561f01e0236e471b` COMPLETED 12.9s / 39道路/4水系/2桥隧实时**；另含 **候选点合理标注：地图仅显示 MCLP 选中点、候选上限 80→24；OSM 水系缺失时用高德公园/湖泊 POI 250m 缓冲近似排除湖面/公园候选**；另含 **OSM 道路缺失显式退化：REAL 继续欧氏覆盖并标 DEGRADED，不切 MOCK；在线 OSM 超时/重试/冷却优化，`test_osm_road_degradation.py`**；另含 **当前位置/我的位置按浏览器 WGS84 定位解析为缓冲区（USER_LOCATION，region.resolve_user_location Skill），不再复用旧会话/默认深圳；`test_agent_user_location.py` 3 项**；另含 **UI 精简第二轮：移除快捷提示词/底部开始分析按钮/提示文案/前端数据模式选择器，后端移除 AUTO 优先真实与自动降级；新增 1 个 AUTO 拒绝用例、移除 2 个 AUTO fallback 用例；另含 **第一轮 UI 精简：移除精准设置前后端 + 地图右键取消选中；`test_regions.py` 新增移除路由 404 用例**；另含 **阶段 31：`/metrics/prometheus` Prometheus 文本指标 + 最终回归、阶段 30：LLM 熔断/退避/fallback 模型路由，`test_llm_resilience.py` 3 项**；另含 **阶段 29：可选 API Key/角色/限流 + /metrics，`test_api_security_metrics.py` 3 项**；另含 **阶段 28：独立语义校验器 + 工具输出 Prompt Injection 防护 + 扩大评测，`test_agent_verification_security.py` 4 项**；另含 **阶段 27：任务 checkpoint 中途恢复 1 项 + 长期用户记忆 `userId` 跨会话/跨重启测试 2 项**；另含 **阶段 26：任务租约/心跳与多实例 RUNNING 安全回收 `test_persistence.py` +3 项**；另含 **阶段 24–25：`tests/api/test_agent_tool_loop_actions.py` 3 项（直接 Region Skill→regionId 复用分析工作流；取消/重试/导出/审计工具与权限门；retry API）+ `test_agent_tool_loop.py` 反思 verifier 1 项**；另含 **阶段 19–23：`tests/api/test_persistence.py` 3 项（SQLite 重启恢复/多实例/原子 claim）+ `tests/api/test_agent_tool_loop.py` 3 项（LLM 自主 tool-calling 多步循环/任务查询比较）+ `tests/spatial/test_network_accessibility.py` 4 项（真实 OSM 道路最短路径可达性/网络 MCLP）**；另含 **阶段 18 `tests/api/test_agent_chat_conversation_gate.py` 10 项**（LLM 对话入口：`你是谁`/`那你能做什么` 自然回复、历史上下文、不误入区域解析、保留草稿、流式/回退、OSM 瞬时 SSL 重试 1 项）；**阶段 17 `tests/api/test_agent_auto_count.py` 5 项 + `tests/providers/test_osm_amap_real_fallbacks.py` 3 项**；说明：阶段 19–23 已接入真实 LLM `bind_tools` 多步工具循环（`app/agent/tool_loop.py::AgentToolLoop`），LLM 可自主选择 `analysis_run_workflow` 与任务查询/比较工具并观察 ToolMessage 继续决策（金标集 7/7 PASS）；原始 GIS Skill 仍通过 `analysis_run_workflow` 内部的确定性 LangGraph/SkillRegistry 执行；后续第 1 步已扩到 12 个工具（直接 Region Skill、cancel/retry/export/audit 权限门、轻量自检反思），金标集 9/9 PASS，详见 `docs/agent-step24-25-direct-tools-actions-reflection.md` 与 `docs/agent-phase19-23-gap-closure.md`；阶段 17 真实场景“分析河南师范大学附近2km的药店”已验证：REAL、自动评估 3 家、OSM 道路 316 条、任务 COMPLETED/OPTIMAL，详见 `docs/agent-chat-phase17-auto-k-real-data.md`）、**阶段 17 `tests/api/test_agent_auto_count.py` 5 项 + `tests/providers/test_osm_amap_real_fallbacks.py` 2 项**（未指定新增数量自动评估 AUTO_ESTIMATED、分析指令自动开始、显式数量不覆盖仍确认；AMap 粗粒度 geocode→POI 文本搜索纠偏；本地 PBF 外→真实 OSM API 在线兜底）；真实场景“分析河南师范大学附近2km的药店”已验证：REAL、自动评估 3 家、OSM 道路 316 条、任务 COMPLETED/OPTIMAL，详见 `docs/agent-chat-phase17-auto-k-real-data.md`）、**`tests/api/test_agent_chat_small_talk.py` 3 项**（hello/你好友好回复、不改既有草稿、流式无错误；Enter 发送修复见 `docs/agent-chat-greeting-enter-fix.md`）、**阶段 10 `tests/api/test_agent_chat_planner.py` 4 项**（Registry 驱动 toolPlan 11 步/缺工具拒绝确认/仅现状跳过候选与 MCLP/前端计划摘要）、**阶段 8–16 `tests/agent/test_analysis_skills.py` 9 项**（白名单注册表 14 工具/自描述 HTTP、map.locate_region、data.fetch_* MOCK+缓存、spatial.normalize→environment.detect 链、coverage.euclidean（含任务图重建 CoverageResult）、candidate.generate_and_score、optimization.solve_mclp、explanation.compose、任务图经 Registry 调 map.locate_region/spatial.normalize/coverage.euclidean/environment.detect/optimization.solve_mclp/explanation.compose）、**阶段 1–2 `tests/api/test_agent_chat.py` 16 项**、**阶段 4 `tests/agent/test_audit_post_validation.py` 6 项**（解析有限重试/回退元数据、解释元数据、任务审计结果/审计接口、post_validate 解释回退模板、纯函数禁用表述/数值校验）、**阶段 5 `tests/api/test_agent_chat_stream.py` 3 项**（普通流式进度/最终完整结果、确认流复用会话/节点顺序/任务完成、前后端事件名契约同步）、**阶段 6 `tests/api/test_agent_chat_failures.py` 6 项**（澄清轮次上限、Token 预算、耗时预算、工具调用上限、非法 State 兜底、流式 agent_error 失败事件）、**阶段 7 `tests/api/test_agent_chat_turn_audit.py` 4 项**（回合审计响应/会话查询/LLM 元数据/确认轮 skipped）；及：对话图 8 节点、4 个白名单 Skill、白名单/前置条件/schema 校验、行政区重名澄清、地址+半径、多轮沿用草稿/“改成只分析现状”/“推荐2家、半径1000米”、绘制指代、非法参数不静默默认、不支持行业不调用 Skill/不建任务；新增确认后 `task.create_analysis` → `TaskService.create_task` 异步任务完成且来源保留、`confirm:true` 无 message 按钮路径、缺参确认不建任务、无草稿确认不建任务、任务创建失败显式 error_card 不伪造成功）；原有坐标、几何、覆盖、需求代理、MCLP 与暴力枚举对照、路网/桥梁/断路、参数优先级、状态机、取消、SSE 契约、REAL/MOCK/AUTO、图层、Agent 55 条固定请求等测试全部通过。
- 前端：**typecheck / ESLint(0 warnings) / Node 测试 10 项（SSE 解析 5 + 前端 GCJ/WGS 坐标转换 5） / 生产构建**全部通过；Chrome E2E 通过（AMap 底图 + Agent 对话主入口：行政区/地址+半径/绘制解析并自动定位、区域确认卡/澄清卡、`开始分析` 文本确认、抽屉改参回显、来源保留、仅现状覆盖、道路懒加载、候选标记点击、刷新恢复）；内置矢量地图空 Key 兜底独立验证通过。
- 真实数据实测快照与在线评估：[real-analysis-snapshot.json](docs/samples/real-analysis-snapshot.json)、[agent-live-eval.json](docs/samples/agent-live-eval.json)（复跑：55 条全部调用成功；类型 54/55、数量 48/55、阈值 54/55、三字段全对 46/55=83.6%，差异逐条复核见测试报告）。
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
2. **MVP 内存状态**：单 Worker、内存 `InMemoryStore`/线程池；重启丢任务/区域/结果/事件/**对话会话草稿**；`/agent/chat` 会话草稿按 `sessionId` 仅存进程内，多实例不共享；无任务历史 `/history` 持久化、无多租户/RBAC。
3. **网络距离覆盖未启用**：只提供欧氏距离覆盖；步行路网仅做连通性诊断供环境摘要与披露，不能宣称真实步行时间/可达性。p-median/p-center 未实现。
4. **需求代理非人口**：均匀网格或住宅小区等 POI 密度代理，不是人口/真实需求；UI/结果/图层处处标注；不使用“真实人口覆盖率”表述。
5. **数据不完整披露**：高德分页上限可能截断（真实实测需求锚点 100/599，DEGRADED 警告）；OSM 为 Overpass 实时拉取（公共镜像可能限流/延迟；桥梁/隧道标签按 way 计数，缺失不等于现实无桥）；实时模式不提供步行路网连通性诊断；少数环境 POI 可能因分页上限缺失。
6. **MOCK 非现实**：仅用于演示流程与可复现测试；不能用于任何现实决策。
7. **LLM 解析歧义**：最新在线评估 46/55（83.6%）三字段精确一致（相对规则期望；较上轮 44/55 改善，A07/A19 已对齐）；剩余差异多为不支持行业句中也抽出数字/行业归类歧义；所有 LLM 值均被参数 Spec 与业务约束二次校验，且 LLM 从不生成覆盖率/距离/评分/优化解数字；解释润色仅接受证据中存在的数字。新 `regionIntent` 不在旧 55 条统计范围内，另由 `test_agent_parse.py` 与浏览器对话 E2E 验证。
8. **澄清恢复方式**：任务级澄清仍是同一 taskId 重新入队重跑，不是 LangGraph interrupt/checkpoint 就地恢复（MVP 允许边界，已披露）。对话主入口的缺参澄清在 `/agent/chat` 阶段以 `needsClarification=true` + 对话内 `AgentClarificationCard` 完成，此时**尚未创建任务**；只有参数完整且用户确认（`confirm:true` 或“开始分析”文本）后，由 `task.create_analysis` Skill 调用 `TaskService.create_task` 创建任务。`newFacilityCount=0` 仅现状覆盖是显式合法值（`min=0`），任务完成但优化状态为 `SKIPPED_COVERAGE_ONLY`，不提供候选推荐；旧的任务级 `WAITING_CLARIFICATION` 仍由 API/旧路径及执行器节点支持。
9. **未实现/后续**：人口栅格、建筑/用地/规划/产权数据、多行业策略（仅 PHARMACY，新增需新策略与配置）、生产级持久化/认证/多实例、前端组件级单测与移动真机 E2E、Nginx 生产反代实测。
10. **测试依赖告警**：pytest 的 539 条 warnings 来自第三方库 DeprecationWarning；非失败。默认跳过的 1 项实时 Overpass 集成测试需 `RUN_OSM_INTEGRATION=1` 单独运行（已做真实任务验证）。

## 9. 原始设计文档

原始 14 个 Markdown 照原样保留在 [CityDomain-Brain-V3.0-完整开发文档](CityDomain-Brain-V3.0-完整开发文档/README.md)（另有同名 zip 备份）；建议阅读顺序见其 README。相对原规范的补充/明确化（字段、错误码扩展、SSE 关闭语义、澄清恢复方式、地图引擎双实现与回退策略等）统一记录在 [docs/implementation-notes.md](docs/implementation-notes.md)。
