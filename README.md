# CityDomain Brain（城域智脑）V3.1

> 通用 AI 城市空间智能决策平台 · 首期示范应用：**药店选址与服务覆盖分析**
> 开发基线：[CityDomain-Brain-V3.0-完整开发文档](CityDomain-Brain-V3.0-完整开发文档/README.md)（文档包 V3.0.1；当前代码版本 V3.1，`__version__ = 3.0.1`）

**核心原则：Agent 负责理解、参数治理、能力编排与解释；覆盖率、面积、距离、评分与组合优化全部由后端确定性 GIS / OR-Tools 计算，LLM 不计算也不编造空间事实数字。**

![REAL 真实数据任务截图](docs/screenshots/09-real-analysis.png)

## 1. 当前状态

截至 **2026-12-25**（最近一次提交 `c3134d4`，2026-12-22）：

| 能力 | 状态 |
|---|---|
| 三种区域输入：行政区 / 地址+半径 / 地图绘制（矩形、多边形）；另有浏览器当前位置缓冲区 | 已实现并测试（区域 Skill：`region.resolve_administrative / resolve_address_buffer / use_current_drawing / resolve_user_location / resize_buffer`） |
| 坐标体系：GCJ-02 ↔ WGS84 专用偏移纠正、WGS84→UTM 米制投影、不重复偏移 | 已实现并测试 |
| 数据接入：高德 POI（polygon 分页检索、限流退避）、OSM Overpass 实时拉取（道路/水系/桥隧，无本地 PBF）、确定性 MOCK | 已实现；REAL 与 MOCK 全链路实测 |
| 数据模式：`REAL` 失败显式降级/失败不静默切 MOCK；`MOCK` 全链路标识；`AUTO` 已移除（请求返回 422） | 已实现并测试 |
| 欧氏距离覆盖、未覆盖区、需求代理网格（锚点 POI 密度代理 / 均匀，非人口） | 已实现并测试 |
| **真实步行路网可达性 + 多目标选址**（V3.1）：OSM 步行图（桥隧/铁路/水体阻断）、道路边吸附、最短路；分层字典序 CP-SAT（覆盖 → 出行距离 → 最差距离 → 服务重叠） | 已实现并测试；无步行网络/MOCK 显式 `EUCLIDEAN_FALLBACK` 降级 |
| 候选点生成（真实道路边种子 / 网格）、硬约束过滤、可解释单点评分（权重外置、缺失维度处理） | 已实现并测试 |
| MCLP 组合优化（OR-Tools CP-SAT）、What-if 1/2/3 家方案、单点评分与组合优化区分、计数语义统一（请求预算/候选池/实际选中/建议数量） | 已实现并测试（含真实任务 OPTIMAL 与计数审计） |
| LangGraph 任务图（18 个具名节点 + 节点级自主编排中枢 `orchestrate_next`）+ 8 节点对话图（`agent_conversation`）、16 个白名单 Skill、16 个 LLM 工具（工具注册表 + 插件目录 + 隔离代码沙箱）、Capability Registry、DeepSeek 结构化解析与有限重试/回退 | 已实现并测试（LLM 工具循环金标集 11/11 PASS） |
| 语义校验器 `AnswerVerifier`、工具输出 Prompt Injection 防护、`post_validate` 后置校验、任务/回合审计日志 | 已实现并测试 |
| LLM 韧性：每模型熔断/退避重试/同 provider fallback 模型 | 已实现并测试 |
| 会话/任务状态：默认 SQLite 持久化（任务/事件/结果/候选/图层/审计/会话草稿/长期记忆/checkpoint/租约）；重启恢复、多实例共享 + 原子 claim + 租约心跳 | 已实现并测试（含 WAL 并发首次写回归修复，见 §4.6） |
| 确认与安全：一次性 `confirmationToken`（绑定草稿指纹、TTL、服务端消费）；多轮地点消歧 pending 交互（SQLite 持久化、原子 claim、TTL） | 已实现并测试 |
| 可选 API Key/RBAC、滑动窗口限流、`GET /metrics` + `/metrics/prometheus` | 已实现并测试（认证默认关闭） |
| SSE：17 个注册事件、回放/Last-Event-ID、断线不影响后台、前端重连恢复；对话流式 `agent_progress → agent_result / agent_error` | 已实现并测试（含浏览器 E2E） |
| **响应压缩与前端按需分包**：后端 GZip（≥1 KB，SSE 自动跳过）；路由/地图画布/图表异步加载，ECharts 独立分包 | 已实现并测试（首屏关键 JS 降至约 295 KB，图表 508 KB 按需加载） |
| **缓存与运维**：OSM 拉取结果落盘缓存（跨重启/多实例复用、TTL+上限）；SQLite 历史任务明细清理 + VACUUM 维护脚本；长期记忆 SQLite 跨会话 E2E | 已实现并测试 |
| 证据化报告（确定性模板 + DeepSeek 润色数字回查）、数据质量/算法版本/限制披露 | 已实现并实测 |
| Vue 3 + TypeScript 三栏工作台、Agent 对话主入口、区域确认卡/澄清卡/任务卡、高德 JS API 2.0 底图（失败回退内置 SVG 矢量地图）、图层控制/懒加载、What-if、ECharts | 已实现并通过离线确定性 E2E（150/150 checks）与生产构建 |
| 环境感知：道路密度、水系、桥隧标签、步行路网连通性诊断 | 已实现；旧 `network_coverage` 能力仍 disabled，步行口径由 `walkingNetworkOptimizationEnabled=true` 承担 |

**验证结果（2026-12-26 本机复跑）**：
- 后端 `724 passed, 1 skipped`（约 44s），Ruff `All checks passed!`，`pip check` 无冲突；1 skipped 为默认不跑的实时 Overpass 集成测试（`RUN_OSM_INTEGRATION=1` 时执行）
- 前端 `typecheck` / `ESLint --max-warnings=0` / `npm test` **71 passed**（31 Node 单测 + 40 Vitest Store/组件测试）/ `npm run build` 全部通过（已按路由/地图/图表/vendor 分包，ECharts 仅在结果图表出现时异步加载）；交互 E2E **59/59**（`pageErrors=[]`）
- 浏览器 E2E：`test:e2e:interaction` **59/59** 于 2026-12-26 前端地图架构治理后复跑通过（`pageErrors=[]`）；其余离线确定性 E2E（`test:e2e` 33/33、`test:e2e:geo` 22/22、`test:e2e:focus` 27/27、`test:e2e:location` 24/24、`test:e2e:pending` 12/12，2026-12-22 记录）合计 **150/150 checks**（均为无真实外部 Key 的离线确定性测试；`test:e2e` 连接真实上游的分支曾遇到高德日配额 `USER_ABROAD_DAILY_QUERY_OVER_LIMIT`，不属交互回归）
- 真实任务实测（详见各阶段报告）：REAL 高德 + Overpass + DeepSeek 任务多次 COMPLETED/OPTIMAL；**2026-12-26 真实五源全链路验证**（DeepSeek 解析/解释/任务内编排 + 高德 POI/地理编码/实时路况 + OSM Overpass + Open-Meteo DEM 同一任务参与，`task_59e9e0a606a342bf` COMPLETED/OPTIMAL，导出 md/docx/pdf/json 通过）见 `docs/real-live-chain-verification-2026-12-26.md`；步行路网升级后的真实 2 km / 1 km 对比实验见 `docs/road-walking-multiobjective-upgrade.md` §5; 在线解析评估（2026-12-17，55 条）46/55 三字段精确一致，LLM 工具循环金标集 11/11 PASS（`backend/eval/agent_loop_eval_report.json`）

> 详细文档：开发完成报告 [docs/development-report.md](docs/development-report.md)、测试记录 [docs/test-report.md](docs/test-report.md)、性能 [docs/performance-report.md](docs/performance-report.md)、实现语义与偏离 [docs/implementation-notes.md](docs/implementation-notes.md)；V3.1 三份专题报告见 §8。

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

| 地址+半径：缺少新增数量 → 对话内澄清卡 | 地图绘制自动同步进对话 | REAL 真实任务 |
|---|---|---|
| ![地址澄清](docs/screenshots/11-address-clarify.png) | ![绘制同步](docs/screenshots/14-drawing-auto-sync.png) | ![真实任务](docs/screenshots/09-real-analysis.png) |

| 后置校验与任务审计 | 浏览器定位任务 | 寒暄/能力问答 |
|---|---|---|
| ![审计](docs/screenshots/19-audit-postvalidation.png) | ![定位任务](docs/screenshots/00-location-analysis-result.png) | ![对话](docs/screenshots/25-chat-identity-capabilities.png) |

## 3. 目录结构

```text
citydomain-brain/
├─ README.md
├─ .github/workflows/agent-interaction-quality.yml   # 交互质量门禁 CI（无真实 Key/外部 API）
├─ scripts/agent_interaction_gate.py                  # 统一回归门禁入口
├─ docs/                                              # 42 份阶段/审计/报告文档 + screenshots/（29 张）+ samples/
├─ CityDomain-Brain-V3.0-完整开发文档/                  # 原始需求与设计基线（14 个 Markdown）+ 同名 zip
├─ backend/
│  ├─ app/
│  │  ├─ main.py                     # 入口：/health、/metrics、/metrics/prometheus、/api/v1
│  │  ├─ api/                        # v1 路由、security（可选鉴权/限流/指标）
│  │  ├─ core/                       # Settings、异常处理、日志、requestId、响应封装
│  │  ├─ domain/                     # 枚举、状态机、参数治理、事件注册表、facility_count 等
│  │  ├─ spatial/                    # coordinate / geometry / coverage / demand / candidates / optimization
│  │  │                              #   / environment / accessibility（步行）/ network
│  │  ├─ applications/pharmacy/      # config.json + strategy（药店规则只在行业层）
│  │  ├─ providers/                  # amap / osm（Overpass 实时 + 落盘缓存，无本地 PBF）/ mock
│  │  ├─ application/                # region、agent_chat / draft_updates / session / query、map_data、
│  │  │                              #   map_location、pending_location、spatial_normalizer、task_service、
│  │  │                              #   layer/report builder、workspace 等应用服务
│  │  ├─ agent/                      # llm + llm_resilience、rule_parser、region_parser、map_location_intent、
│  │  │                              #   conversation/（8 节点对话图）、graph/（17 节点任务图，按职责拆分 network/candidate/
│  │  │                              #   optimization/evidence/finalization 模块 + checkpoint）、
│  │  │                              #   registry/（Capability）、skills/（16 个白名单 Skill）、
│  │  │                              #   tool_loop + tool_schemas（14 个工具）、post_validation、verification、security
│  │  └─ infrastructure/             # sqlite_store / store、events、executor、container、workspace
│  ├─ tests/                         # 673 项：spatial / domain / providers / api / agent / application / interaction / architecture ...
│  ├─ scripts/                       # benchmark.py、eval_agent_live.py、eval_agent_loop.py、sqlite_maintenance.py、stage0/
│  ├─ eval/                          # agent_loop_golden.json、agent_loop_eval_report.json
│  ├─ data/                          # citydomain.sqlite3（默认持久化，Git 忽略）、exports/、cache/osm/（OSM 落盘缓存）
│  └─ requirements.txt / requirements-lock.txt / pyproject.toml / .env.example
└─ frontend/
   ├─ src/{api,assets,stores,utils,composables,components/{chat,map,analysis},views,router}
   ├─ tests/                         # 7 个 Node *.test.mjs（31 项）+ unit/（Vitest Store/组件测试 40 项）
   ├─ e2e/                           # acceptance / geolocation / map-focus / selected-location /
   │                                 #   pending-location / interaction-quality（Playwright）
   ├─ scripts/                       # 旧版独立 E2E 脚本（e2e-mock / e2e-chat-regions / e2e-hello /
   │                                 #   e2e-henan-auto / e2e-real-chat / e2e-real-view）与 run-interaction-e2e.mjs
   └─ package.json / package-lock.json / vite.config.ts / vitest.config.ts / eslint.config.js / .env.example
```

## 4. 快速开始

### 4.1 环境要求

- Windows 11 x64、Python 3.12+（CI 使用 3.12，本机 3.14.10）、Node.js 24.x（本机 24.15.0）、npm 11.x、Google Chrome（E2E/截图可选）。
- 仓库工作区已含 `backend/.venv`；**不再需要本地 OSM PBF**，道路/水系/桥隧从 Overpass 实时拉取（默认 `https://overpass.openstreetmap.fr/api/interpreter`）。

### 4.2 后端

```powershell
cd backend
# 全新环境时：
# py -3.14 -m venv .venv
# .\.venv\Scripts\python.exe -m pip install -r requirements.txt
# 复制 .env.example 为 .env 并填写密钥（.env 不提交 Git）
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1
```

- 健康检查：<http://127.0.0.1:8000/health>（含 `runtimeLimits`：`taskStore`、`restartLosesTasks`、`multiInstanceSafeClaim`、`walkingNetworkOptimizationEnabled` 等）；OpenAPI：<http://127.0.0.1:8000/docs>。
- 默认 **SQLite 持久化**（`backend/data/citydomain.sqlite3`，WAL）：任务/事件/结果/候选/图层/审计/会话草稿/长期记忆/checkpoint/租约均落库，重启恢复；支持多个实例共享同一 SQLite 文件，通过原子 claim + 租约/心跳避免重复执行。每个实例进程仍为单 Worker（`--workers 1`）。
- 显式设置 `DATABASE_URL=memory` 才退回进程内存存储（仅测试/临时演示，重启丢失、必须单 Worker）。

`.env` 关键项（完整模板见 [backend/.env.example](backend/.env.example)）：

| 变量 | 说明 |
|---|---|
| `DEEPSEEK_API_KEY` / `DEEPSEEK_BASE_URL` / `DEEPSEEK_MODEL` / `DEEPSEEK_FALLBACK_MODEL` | 服务端 DeepSeek 密钥、模型与可选同 provider fallback 模型；未配置或调用失败自动回退确定性规则解析 |
| `AGENT_LLM_ENABLED` / `AGENT_EXPLANATION_ENABLED` / `AGENT_LOOP_ENABLED` | 分别控制 LLM 解析 / 解释润色 / 自主工具循环 |
| `AGENT_TURN_TIMEOUT_SECONDS` / `AGENT_MAX_TOKENS_PER_TURN` / `AGENT_MAX_TOOL_CALLS` / `AGENT_LOOP_MAX_STEPS` / `AGENT_MAX_CLARIFICATION_ROUNDS` | 对话回合预算（默认 60s / 60000 / 6 / 8 / 6） |
| `AGENT_LOOP_EXPLICIT_PLANNING` / `AGENT_LOOP_MAX_REPLANS` | L4 规划：工具循环前显式生成 1–6 步执行计划（失败自动回退 ReAct）；工具失败/ok=false 后允许的重规划次数（默认 2；重复失败调用直接阻断） |
| `AGENT_TOOL_PLUGINS_DIR` | 工具插件目录（留空=`backend/app/agent/tools/plugins`，`none/off/-` 关闭插件加载）；插件写/危险工具可通过 `gate_action` 走用户原始消息授权门 |
| `AGENT_TASK_DYNAMIC_ORCHESTRATION` / `AGENT_TASK_ORCHESTRATION_MAX_RETRIES` | 任务内节点级 LLM 自主编排开关与每节点失败重试上限（默认 1）；无 LLM/非法输出时确定性回退 |
| `AGENT_SHORT_TERM_ENABLED` / `AGENT_SHORT_TERM_TRIGGER_MESSAGES` / `AGENT_SHORT_TERM_KEEP_RECENT_MESSAGES` / `AGENT_SHORT_TERM_CONTEXT_TOKEN_BUDGET` / `AGENT_SHORT_TERM_SUMMARY_MAX_CHARS` / `AGENT_SHORT_TERM_SUMMARY_ENABLED` | 短期对话记忆：历史达到阈值（16 条）后滚动摘要旧消息并保留最近原文（8 条）；注入模型前按 token 预算（2000）裁剪；摘要上限 1200 字，LLM 不可用/失败自动回退确定性摘要；仅上下文，不改草稿/确认等权威状态 |
| `AGENT_CONFIRMATION_TTL_SECONDS` / `AGENT_MAP_PENDING_TTL_SECONDS` | 待确认草稿、地点消歧 pending 交互有效期（默认 600s；pending 查询占位租约 30s） |
| `LLM_MAX_ATTEMPTS` / `LLM_CIRCUIT_FAIL_THRESHOLD` / `LLM_CIRCUIT_RESET_SECONDS` | LLM 重试与每模型熔断（默认 2 次 / 3 次失败 / 30s） |
| `AMAP_WEB_SERVICE_KEY` | 服务端高德 Web 服务 Key（REAL 必需） |
| `AMAP_REQUEST_INTERVAL_SECONDS` | 顺序请求间隔，默认 `0.4`（免费 Key 并发/QPS 限制），配额类错误有限退避重试 |
| `AMAP_POI_MAX_PAGES` / `AMAP_DEMAND_POI_MAX_PAGES` | 药店/需求锚点分页上限（每页 25），超限会 DEGRADED 警告而不冒充全量 |
| `DATA_MODE` | `REAL`（默认）/ `MOCK`；**AUTO 已移除**，请求 `AUTO` 返回 422 |
| `OSM_ENABLED` / `OSM_ONLINE_FALLBACK_ENABLED` / `OSM_OVERPASS_ENABLED` / `OSM_OVERPASS_API_URL` / `NETWORK_DIAGNOSTICS_ENABLED` | OSM 实时数据源开关/镜像；不读取本地 PBF |
| `OSM_CACHE_TTL_SECONDS` / `OSM_CACHE_MAX_ENTRIES` / `OSM_DISK_CACHE_ENABLED` / `OSM_DISK_CACHE_DIR` | OSM 拉取结果缓存：进程内 + 落盘（默认开启，TTL 900s、最多 32 条；目录缺省 `backend/data/cache/osm`） |
| `ACQUISITION_CACHE_TTL_SECONDS` / `ACQUISITION_CACHE_MAX_ENTRIES` | 工具层 `data.fetch_*` 采集结果缓存（有界 TTL-LRU，默认 900s / 16 条） |
| `WALKING_DEM_ENABLED` / `WALKING_DEM_API_URL` / `WALKING_DEM_MAX_SAMPLE_POINTS` / `WALKING_DEM_MIN_EDGE_LENGTH_METERS` / `WALKING_DEM_CACHE_TTL_SECONDS` / `WALKING_DEM_CACHE_DIR` / `WALKING_DEM_USE_ENV_PROXY` | 步行 DEM 坡度采样（默认开启；Open-Meteo Elevation 免 Key；采样上限 400 点、最短采样边 20 m、缓存 30 天；默认直连不走系统代理 `WALKING_DEM_USE_ENV_PROXY=false`；失败/超阈值噪声降级为 OSM 标签或平地并披露） |
| `WALKING_REALTIME_TRAFFIC_ENABLED` / `WALKING_REALTIME_TRAFFIC_CACHE_TTL_SECONDS` / `WALKING_REALTIME_TRAFFIC_MATCH_BUFFER_METERS` | 高德交通态势实时路况（默认开启；TTL 300s、匹配缓冲 30 m；**机动车口径代理，非实时步行人流**，仅按同向匹配叠加步行边阻抗系数并披露，失败降级） |
| `DATABASE_URL` | 默认 `sqlite:///…/backend/data/citydomain.sqlite3`；显式 `memory` 用进程内存（仅测试） |
| `TASK_MAX_WORKERS` / `TASK_LEASE_SECONDS` / `TASK_HEARTBEAT_SECONDS` | 执行线程池与任务租约/心跳（默认 2 / 60s / 15s） |
| `MCLP_TIME_LIMIT_SECONDS` | CP-SAT 单次求解时间上限，默认 5s |
| `WALKING_GAP_BRIDGE_MAX_METERS` | 步行图不连通分量虚拟桥接的最大几何间隙（米，默认 80，0=关闭） |
| `WALKING_WHEELCHAIR_ACCESSIBLE` | 轮椅可达模式（默认 false；true 时排除 `wheelchair=no` 与无坡道台阶） |
| `STANDALONE_SOLVER_TIME_LIMIT_SECONDS` | 独立 p-Median / p-Center 对照求解时间上限（默认 2s） |
| `API_AUTH_ENABLED` / `API_READ_TOKEN` / `API_WRITE_TOKEN` / `API_ADMIN_TOKEN` / `RATE_LIMIT_PER_MINUTE` | 可选 API Key/RBAC（读写/管理角色）与滑动窗口限流（默认关闭；限流默认 600/min，429 + Retry-After） |

### 4.3 前端

```powershell
cd frontend
npm ci
npm run dev
# 打开 http://127.0.0.1:5173/workspace
```

- Vite 代理 `/api` 与 `/health` 到 `http://127.0.0.1:8000`；可通过 `frontend/.env` 的 `VITE_API_PROXY_TARGET`、`VITE_DEFAULT_DATA_MODE`、`VITE_API_TOKEN` 调整。
- 前端不保存任何服务端 Key（DeepSeek / 高德 Web 服务 Key 只在后端 `.env`）。浏览器端地图变量：
  - `VITE_AMAP_JS_KEY`：高德 **Web端(JS API)** Key；
  - `VITE_AMAP_SECURITY_CODE`：对应的安全密钥 `securityJsCode`；
  - 并在高德控制台该 Key 的「域名白名单」加入本机开发源（`127.0.0.1`、`localhost`）与线上域名。
  - 两者留空、网络不可用或 AMap 初始化失败时，地图自动回退到内置 WGS84 SVG 矢量画布并在顶部提示原因。`frontend/.env` 已被 Git 忽略；修改后需重启 `npm run dev`。
- 生产构建：`npm run build` → `frontend/dist`（由 Nginx/网关把 `/api`、`/health` 同源代理到后端；SSE 代理必须关闭缓冲，见 §6）。

### 4.4 最短演示路径（对话主入口）

1. 打开工作台：地图在浏览器授权定位后居中到当前位置并显示蓝色“我的位置”圆点。左栏是 **Agent 对话区**（历史消息、区域确认卡/澄清卡、任务卡）和底部输入框 + 发送按钮；无快捷提示词/数据模式选择器，页头只保留品牌。
2. 直接输入：`分析深圳市南山区药店覆盖，推荐 3 家，服务半径 800 米`（或 `在深圳大学附近 3 公里内分析药店覆盖`、`分析我刚才画的区域，推荐 2 家药店`、`分析我当前位置 1 公里内的药店`）。前端调用 `POST /api/v1/agent/chat/stream`（SSE，普通消息 `confirm` 默认 false）：每个节点推送轻量 `agent_progress`，最终 `agent_result` 返回完整 `AgentChatResponse`（`regionResolved`、`uiEvents`、`reply`、`parameters`、`draft`、`confirmationToken` 等），**不会直接创建任务**；地图自动定位并绘制区域，对话出现 **区域确认卡** 与参数回执。
3. 参数修改直接在对话框输入，例如“把服务半径改成 1000 米”“推荐 2 家”“改成只分析现状”“取消修改”；短回复（如“1km吧”“三家”）会基于上一轮草稿上下文解析，修改后旧确认凭据立即失效。
4. 地图左上工具栏保留 **浏览 / 矩形 / 多边形**：矩形拖拽、多边形逐点单击+双击结束；右键取消选中/取消绘制（Esc 同理）。绘制区域自动同步进对话。
5. 自然语言缺少 `newFacilityCount`（例如只说覆盖未说推荐几家）时，区域仍会定位，对话出现 **Agent 澄清卡**（可补数量或点「只分析现状（0 家）」），此时不创建任务。多候选地点（重名/歧义）会先进入地点消歧，再确认区域。
6. 确认区域与参数后，点确认卡的 **开始分析**，或回复“开始分析/确认”；`confirm:true` 且校验通过后后端 `check_clarification → plan_capabilities → execute_tools`，仅由白名单 `task.create_analysis` Skill 调 `TaskService.create_task` 创建任务，前端看到 `taskCreated` 后进入 `/tasks/:taskId` 并显示 `AgentTaskCard`。默认按 `VITE_DEFAULT_DATA_MODE`（本地 REAL）；MOCK 由测试/评测或显式 API 使用；旧 `POST /analyses` 保留供脚本/兼容调用。
7. 返回工作台继续补充，如“改成只分析现状” → `newFacilityCount=0`（仅现状覆盖）：不生成候选点、不运行单点评分/组合优化/What-if，但面积覆盖、步行可达性与需求代理基线完整输出；之后说“推荐 2 家”可改回选址推荐。完整示例见 [演示脚本](docs/demo-script.md)。

## 5. 功能与关键口径

### 5.1 区域与坐标

- `regionType` 只表示来源：`ADMINISTRATIVE`、`ADDRESS_BUFFER`、`USER_DRAWING`；内部几何只允许 `Polygon`/`MultiPolygon`，Rectangle 输入被转换为闭合 Polygon 并记录修复。
- “当前位置/我附近”等 `regionIntent=USER_LOCATION` 由 `region.resolve_user_location` 使用前端上送的浏览器 WGS84 定位构造缓冲区（`sourceProvider=USER_LOCATION`），不复用旧会话/默认城市；无定位返回 `LOCATION_REQUIRED`。
- 区域/候选点/所有图层输出坐标统一为 **WGS84**（GeoJSON `[longitude, latitude]`）；`sourceCoordinateSystem` 保留源语义（高德数据 `GCJ02`）。高德 GCJ-02 使用独立偏移算法并迭代反解，**不使用 `to_crs()` 代替纠偏**；地址 buffer 在适用 UTM（深圳 EPSG:32649）米制投影中执行；境外坐标不偏移。
- 自相交几何用 `make_valid` 修复并记录原因/警告；空几何、越界、>20000 顶点、面积 <10 m² 或异常超大均拒绝。
- 行政区重名且未提供上级城市时必须澄清，绝不猜测默认城市（如只输入“南山区”返回 `REGION_NOT_FOUND` 并请补充“深圳市南山区”）。

### 5.2 数据模式与来源

- 默认 **REAL**；真实药店 POI 或 OSM 道路获取失败 → 显式失败或降级披露，**绝不静默切换 MOCK**。AUTO 模式及自动降级逻辑已移除（`DATA_MODE` 仅 REAL/MOCK，请求 `AUTO` 返回 422）。
- **MOCK** 使用确定性 `MockDataProvider`，`provider/dataMode=MOCK`、质量 DEGRADED、警告贯穿数据集/事件/任务/结果/候选点/图层/摘要/解释；单点评分缺失维度按可用性处理。
- 真实数据元数据记录：`provider`、`fetchedAt`、`dataMode`、`sourceCrs/sourceCoordinateSystem/internalCrs/transformationApplied`、`featureCount`、`qualityStatus(GOOD/DEGRADED/INSUFFICIENT)`、`warnings`、`licenseMetadata`（高德条款/署名；OSM ODbL © OpenStreetMap contributors）。界面「数据与口径」完整展示。
- 高德正式使用 `/v3/place/polygon` 分页检索 + 区域 `covers` 精确过滤 + poiId 去重；默认药店最多 10 页、需求锚点（住宅小区等）最多 4 页；达到上限会警告截断并标记 DEGRADED。
- OSM 数据实时从 Overpass 拉取（默认 openstreetmap.fr 镜像；OSM API 0.6 备用；失败冷却与有限重试）；**本地 PBF 已移除**。道路为空时 REAL 仍可继续欧氏覆盖并显式 DEGRADED（不切 MOCK），结果限制中说明未使用道路评分/路网。

### 5.3 覆盖、需求代理与步行路网可达性

- **欧氏距离覆盖**：UTM 下既有药店按阈值（如 800/500 m）做圆缓冲并集 ∩ 区域；未覆盖区 = 区域 − 并集；`面积覆盖率 = 覆盖区面积 ÷ 分析区域面积`；输出分子/分母、阈值、米制 CRS、算法名/版本/方法。它是**面积口径**，不等于步行可达性。
- **需求代理网格**：默认 250 m 自适应网格（上限 1800 点）。有真实锚点 POI（高德住宅类）时权重 `0.25 + 0.75×锚点数/最大锚点数`（影响半径 800 m，`basis=ANCHOR_POI_DENSITY_PROXY`）；无锚点则均匀权重（`UNIFORM_GRID`）并声明；全局 `isProxy=true`、`notPopulation=true`，**绝不称为人口覆盖率**。
- **真实步行路网可达性（V3.1；阻抗/独立求解器/DEM/路况升级 2026-12-25）**：REAL 且有可用 OSM 步行网络时启用，详见 [docs/road-walking-multiobjective-upgrade.md](docs/road-walking-multiobjective-upgrade.md)、[docs/walking-impedance-v3.2-and-standalone-solvers.md](docs/walking-impedance-v3.2-and-standalone-solvers.md) 与 [docs/walking-dem-and-realtime-traffic.md](docs/walking-dem-and-realtime-traffic.md)。
  - 图构建：OSM 可步行道路（保留 foot/access/sidewalk/highway/bridge/tunnel），排除无桥穿水边、无桥/隧穿铁路/围栏边并逐条计数警告；**边阻抗（等效步行米）= 几何长度 × 台阶(2.2)/路面(1.1–1.6)/坡度(OSM `incline` 或无标签时 DEM 端点高差，系数 1+4×坡度) 系数 + 过街等待（OSM `highway=crossing`：信号灯 20s / 无控制 6s / 斑马线 4s / 未知 8s，按 1.25 m/s 折算等效米），可按车行实时路况系数放大**。DEM 默认开启（Open-Meteo，采样上限 400 点、边 ≥20m、坡度 >35% 视为高程噪声剔除，失败降级为平地并使质量 DEGRADED）；实时路况默认开启（高德交通态势，30m 缓冲 + 同向匹配，畅通 1.0 / 缓行 1.15 / 拥堵 1.35 / 严重拥堵 1.6，TTL 300s），**仅机动车口径代理、非实时步行人流**；不可用/未匹配/未启用均在 `modelLimitations`、`quality`（`demStatus`/`inclineDataStatus`/`realTimeTrafficModeled`/`trafficDataStatus`）与警告中显式披露；可选 `WALKING_WHEELCHAIR_ACCESSIBLE=true` 启用轮椅可达模式（排除 `wheelchair=no` 与无坡道台阶）。
  - 吸附与距离：需求点/既有药店/候选点吸附最近道路边（吸附连接距离计入总距离，部分边按阻抗比例折算）；不可吸附点显式 `unsnapped`；**不连通分量按 ≤ `WALKING_GAP_BRIDGE_MAX_METERS`（默认 80 m）的最小几何间隙添加标记 `virtualGapBridge` 的虚拟连接并披露条数/最大间隙**；仍不可达的需求保留为空并给出 `CROSS_COMPONENT_UNREACHABLE` / `NO_SNAPPED_FACILITY` 等明确原因与计数（`unreachableDemandByReason`），不伪造步行距离，也不用欧氏替代步行口径。
  - 输出：`metrics.walkingAccessibility`（现状盲区/候选步行覆盖的指标口径）、`optimization.analysisMode` 与 **`walking_slopes`（逐步行边坡度：WGS84 LineString，属性含 `slopePercent/slopeBucket/slopeSource/slopeFactor/slopeDirection/demElevationDeltaMeters`，前端按 <2% 绿 / 2–5% 黄 / 5–8% 橙 / ≥8% 红着色并支持悬浮查看来源与高差）**；旧 `metrics.networkAccessibility` 仅为兼容诊断保留。需求代理网格、步行服务盲区与新增后步行覆盖不再输出地图图层（`demand_proxy` / `walking_blind_spots` / `walking_after_coverage` 已移除）。
  - **降级**：MOCK 或步行网络不可用 → `EUCLIDEAN_FALLBACK`，继续欧氏覆盖 + 旧网格候选，并在结果、UI、报告显式标注降级，不声称步行优化。
  - 健康检查：`runtimeLimits.networkCoverageEnabled=false`（旧 `network_coverage` 能力仍停用），`walkingNetworkOptimizationEnabled=true`。
- **环境摘要**：道路长度/密度、水系、桥隧标签（按 way 计数，非独立座数）、步行网络连通性诊断；桥隧标签缺失只提示证据不足，不推断现实无桥。

### 5.4 候选点、单点评分与多目标组合优化

- **候选生成**：REAL + 可用步行网络 → 在真实道路边按采样间距生成种子（优先采样覆盖现状需求盲点的边，过滤区域外/水体/距既有药店过近）；MOCK 或步行网络不可用 → 保留旧网格候选，并显式 `EUCLIDEAN_FALLBACK`。硬约束：仅未覆盖区、水体缓冲 30 m、距既有药店最小 80 m、候选上限 24；OSM 水系缺失时用高德公园/湖泊 POI 250 m 缓冲近似排除（标注近似警告）。
- **单点评分**（通用引擎 + 药店配置 `backend/app/applications/pharmacy/config.json`，权重版本 1.0.0）：`demandDensity 0.45`、`coverageGap 0.35`、`roadAccessibility 0.20`；缺失维度标记不可用、实际权重为 0 并仅对有效维度重新归一化；每项原始值/归一化/权重/贡献可追溯。**前 k 单点评分 ≠ 组合最优**。
- **主模型（REAL + 可用步行网络）**：分层字典序多目标 CP-SAT（1 worker、时间上限默认 5 s、固定种子）：
  1. 路网覆盖最大化（MCLP 同义，真实路网矩阵）；
  2. 保持覆盖最优后，最小化加权出行距离（只对基线可算需求比较）；
  3. 保持前两者后，最小化最差路网距离；
  4. 最后最小化选中候选间的需求共同覆盖重叠（tie-break，非固定间距惩罚）。
  各阶段与目标 breakdown、`stageSelections` 写入 `optimization`；预算约束 `Σ y_j ≤ k`，候选不足或额外候选无边际收益时允许实际选中少于 k，保留 `candidateShortfall/selectionShortfall` 并警告，**不伪造候选或推荐点**。
- **降级模型（MOCK / 无步行网络）**：欧氏 MCLP（`solve_mclp`）继续可用并显式标注降级；状态 `OPTIMAL/FEASIBLE/INFEASIBLE/TIMEOUT/MODEL_INVALID/NO_CANDIDATES/NO_UNMET_DEMAND/INVALID_INPUT`，非 `OPTIMAL/FEASIBLE` 时 `selectedCandidateIds=[]` 并明确“仅排序不代表组合最优”。
- **计数语义**：`requestedFacilityCount`（请求/自动初始预算 k）、`rawCandidateCount`（原始采样尝试数）、`candidateCount`（过滤后候选数）、`selectedFacilityCount`（实际选中）、`suggestedFacilityCount`（数据驱动的建议数量：REAL 步行模型可用时按实际边际收益给出 `WALKING_NETWORK_MARGINAL_BENEFIT` 或抑制为 `AUTO_ESTIMATED_SUPPRESSED_NO_WALKING_BENEFIT`）；用户显式/LLM 指定的数量不被自动改写，实际选中不足时如实报告 shortfall。
- **What-if**：默认比较新增 1、2、3 家及本次 k 的并集，同一数据快照/网络/候选/服务半径/算法版本；输出设施数、选中候选、状态、覆盖前→后、提升、新增权重、耗时与假设说明；不是未来真实结果保证。
- **独立 p-Median / p-Center 求解器**：`app/spatial/optimization/p_median_p_center.py` 在同一路网阻抗距离矩阵上独立求解标准 p-Median（最小化加权出行距离）与 p-Center（最小化最差最近设施距离），既有设施固定开放、不可达需求先最大化可达权重且不当作 0；路网主模式下随任务求解并写入 `metrics.walkingAccessibility.standaloneSolvers`（含选中候选、目标、状态、是否与主解相同），**仅作对照披露，不替代主推荐**。

### 5.5 Agent 工作流与解释

- **任务执行图（LangGraph 18 个具名节点 + 编排中枢）**：`parse_intent → ... → plan_capabilities → orchestrate_plan → orchestrate_next →(DAG 合法后继)→ acquire_region_data / normalize_spatial_data / detect_environment / select_algorithm / run_coverage_analysis / generate_candidates / run_optimization / build_evidence / generate_explanation / post_validate / persist_result → END`。每个 GIS 节点完成后回到 `orchestrate_next` 编排中枢决定下一步；重几何在任务 workspace 引用中，不进入 State/前端。
- **任务内节点级 LLM 自主编排（`app/agent/graph/llm_orchestrator.py`）**：确定性 `orchestrator.py` 生成 `task_plan`（节点模式/数据源/图层计划）之上，`TaskOrchestrator` 在真实决策点让 LLM 结合观测（设施数/覆盖率/候选数/警告）选择下一步：
  - **合法候选人**：由 DAG 前驱约束与已完成节点集合计算 `allowed_next_nodes`（如归一化后 `detect_environment` 与 `select_algorithm` 都可执行，允许先选算法把环境诊断延后到证据构建之前；`build_evidence` 要求环境诊断完成；`run_optimization` 仅 `k=0` 可跳过）；LLM 只能从候选人中选，非法输出回退确定性后继；
  - **数据源偏好**：`orchestrate_plan` 阶段可选择 `AUTO/OSM/AMAP`（默认 AUTO，无明确理由不猜）；`OSM` 时 `normalize_spatial_data` 跳过高德药店 POI 直接用 OSM 备用真实源并写 `SOURCE_PREFERENCE` + `DATA_SOURCE_SWITCH` 修订，`AMAP` 时不自动切备用源；MOCK 模式忽略偏好；
  - **失败重试**：`normalize_spatial_data` 抛出 `DATA_PROVIDER_ERROR` 时可询问编排器是否切换不同数据源重试（如 `AUTO → OSM`，每节点默认最多 1 次），写入 `NODE_RETRY` 修订；LLM 不可用/不重试时保持原错误失败；
  - **披露与回退**：每次决策写入 `task_plan.orchestration.decisions`（来源 LLM/确定性、合法候选、理由、promptVersion、tokenUsage、回退原因），偏离确定性路径写入 `revisions` 并发布 `task_plan_revised`；LLM 未配置/异常时自动确定性回退，不阻断任务；无合法候选时报错不伪造成功。
- **任务内动态编排补充（`app/agent/graph/orchestrator.py`）**：`orchestrate_plan` 依 `newFacilityCount`/数据模式生成 `task_plan`（每节点 RUN / BASELINE_ONLY / SKIP 与理由）；`k=0` 跳过 `run_optimization` 直接进入 `build_evidence`；高德 POI 在分析区域内无结果时动态切换到 **OSM Overpass 备用真实源**（真实数据、显式 `DATA_SOURCE_SWITCH` 修订与警告，不降级 MOCK）；`persist_result` 按实际可用数据动态排序图层并把 `layerOrder/omitted` 写回计划。计划与修订通过 `task_plan_created` / `task_plan_revised` SSE 事件与 `result.taskPlan` 披露（不污染 audit log 的 `llm_parse + skill_call + explanation/validation` 契约）。
- **可行动失败提示（`app/application/actionable_diagnostics.py`）**：分析区域内无设施（`DATA_INSUFFICIENT`）时，查询区域中心周边最近药店（直线近似），失败消息与 `error.details.actionable` 一并给出最近名称/距离、建议分析范围半径与“需重新确认、不会自动创建任务”，诊断不可用只说明原因不编造距离；任务失败消息经既有对话链展示给用户。
- **对话图（`agent_conversation`，8 节点）**：`parse_intent → extract_parameters → resolve_region_intent → resolve_parameters → validate_parameters → check_clarification →(仅确认)→ plan_capabilities → execute_tools`；普通轮只解析/定位/回显/澄清，确认轮才经白名单 `task.create_analysis` 创建任务。
- **LLM 自主工具循环（`app/agent/tool_loop.py`）**：DeepSeek `bind_tools` 多步循环，16 个工具，全部由**工具注册表**提供（`app/agent/tools/registry.py` + `builtin.py`）：`analysis_run_workflow`、任务查询/比较 `list_recent_tasks / get_task_status / get_task_result_summary / compare_analysis_tasks / compare_what_if_scenarios`、数据缺口诊断 `diagnose_analysis_gap`、区域解析 `region_resolve_administrative / region_resolve_address_buffer`、写操作 `cancel_task / retry_task / export_analysis_report / get_task_audit_summary`、长期记忆 `remember_user_preference / recall_user_preferences`、以及隔离代码沙箱 `run_code_sandbox`。每个工具是自描述 `ToolSpec`（名称/描述/Pydantic 入参/处理函数/权限 `read|write|dangerous`/来源/可选 `gate_action`）；启动时自动扫描 `app/agent/tools/plugins/*.py`（`TOOL_SPECS` 或 `register(registry)`，可用 `AGENT_TOOL_PLUGINS_DIR` 指向其他目录，单个插件失败只记 `plugin_errors` 不影响启动），扩展工具自动注入系统提示与执行计划，**新增工具无需改 `tool_loop.py`**。写/危险工具仅由服务端根据用户原始消息做确定性权限门（无明确意图返回 `CONFIRMATION_REQUIRED`）。
- **受限代码沙箱（`app/agent/sandbox.py` → 工具 `run_code_sandbox`）**：给模型一块可现场写纯计算 Python 的执行环境——静态 AST 白名单（仅 `math/statistics/json/csv/datetime/collections/itertools/re/decimal` 等纯计算标准库，禁止 `open/eval/exec/compile/__import__`、双下划线与文件/进程/网络属性）、独立子进程 `python -I -B -`、干净环境（不传任何 API Key/DB 配置）、临时工作目录（输入 JSON 注入 `DATA`，赋值 `result` 或 `print` 返回）、超时强杀（1–10 s）与输出截断、POSIX 额外 rlimit；返回 stdout/result/错误码/耗时/隔离说明。属尽力而为隔离，不是对抗恶意代码的强安全边界。
- **L4 规划与重规划**：循环前由规划器生成结构化执行计划（1–6 步、备选策略，注入系统提示并在 `turnAudit.agentLoop.plan` 披露步骤状态）；工具返回 `ok=false`/异常后自动注入重规划提示，允许最多 2 次换工具/改参数改道（`replans` 审计），禁止重复同一失败调用；`diagnose_analysis_gap` 只读查询区域中心周边最近药店并给出建议扩大半径（不创建任务、不改区域）。规划调用失败时自动回退普通 ReAct 循环，不影响主流程。前端 `AgentLoopPlanCard.vue` 直接展示 `turnAudit.agentLoop` 的 `plan`（目标/步骤/预期观察/状态/失败备选）与 `replans`（失败工具 → 新工具与重规划次数），调试无需翻 trace。
- **半径语义消歧**：区域缓冲区半径统一表述为“分析范围半径（决定地图分析边界，不是药店服务半径）”；当用户只说了地点 + “500 米/1 公里”且服务半径仍为行业默认值时，回复追加“半径说明：本轮 X 米按分析范围半径处理…服务半径当前使用行业默认值 800 米…如需调整请说‘服务半径 X 米’”；显式“服务半径/覆盖半径/阈值”才设置 `serviceThresholdMeters`（`LLM_PARSED`）且不再出现该默认说明。
- **对话理解**：`ConversationalGate` 处理元问题/寒暄（带短期上下文，`parseSource=LLM_CHAT/SMALL_TALK`，不解析区域、不改草稿、不建任务）。
- **短期对话记忆（`app/application/agent_short_term.py` + `app/agent/short_term_memory.py`）**：分析与规划回合也写入会话历史；原始历史达到 `AGENT_SHORT_TERM_TRIGGER_MESSAGES` 后，旧消息滚动压缩为 `chatSummary`（优先受控 LLM 摘要，失败/不可用回退确定性摘要），只保留最近 `AGENT_SHORT_TERM_KEEP_RECENT_MESSAGES` 条原文。送入 ToolLoop/ConversationalGate 前用 LangChain `trim_messages` 按 `AGENT_SHORT_TERM_CONTEXT_TOKEN_BUDGET` 裁剪；摘要作为只读 system 上下文注入，不能修改区域/参数/确认凭据。
- **白名单 SkillRegistry（16 个）**：5 个区域（`region.resolve_administrative / resize_buffer / resolve_address_buffer / use_current_drawing / resolve_user_location`）+ `task.create_analysis` + 10 个分析（`map.locate_region`、`data.fetch_pharmacy_poi / roads / waterways`、`spatial.normalize`、`coverage.euclidean`、`environment.detect`、`candidate.generate_and_score`、`optimization.solve_mclp`、`explanation.compose`）；`GET /agent/skills` 自描述版本、输入/输出 Schema、前置条件、超时/重试、风险、权限、启用状态；执行前逐项再检查启用与前置条件；任务图节点实际经 Registry 调用并写 `skill_call` 审计（部分数据获取/候选节点仍为等价内部实现，见 `docs/agent-chat-final-report.md` §5）。
- **参数治理**：`USER_EXPLICIT > LLM_PARSED > APPLICATION_DEFAULT`；每项保留 `value/source/userConfirmed/validationStatus/effectiveValue`；非法显式值 422 `ANALYSIS_CONFIG_INVALID`；非法 LLM 值 `NEEDS_CONFIRMATION` 进入澄清；缺少必填 `newFacilityCount`（无安全默认）→ 对话路径返回澄清卡/`WAITING_CLARIFICATION`。未给数量且明确要求分析时可自动评估为 `AUTO_ESTIMATED`（`AREA_QUOTA_V1` 或步行模型的实际边际收益；`newFacilityCount=0` 为合法显式值 = 仅分析现状）。
- **解释与校验**：确定性证据模板生成 summary/report；可选 DeepSeek 仅润色 `narration`，数字必须在证据数字集合中（`PASSED_NUMBER_GROUNDING`），否则回退模板；`AnswerVerifier` 独立语义校验（只依据 tool evidence，REJECTED 注入反思、有限重试、二次拒绝走安全兜底）；`screen_tool_output` 对工具输出做注入模式标记并包裹不可信标记；`post_validate` 对证据/报告/解释做 schema、参数二次校验、数值回查、引用 ID 存在性、禁用表述检查，解释类失败回退模板并记录，结构/参数一致性失败显式 `POST_VALIDATION_FAILED`。
- **通用行业策略框架（配置驱动）**：`app/applications/base.py` 提供 `GenericApplicationStrategy`（参数规格/权重/内部算法参数/别名/诊断与 OSM 备用源标签/披露）；`ApplicationRegistry` 启动时自动发现 `app/applications/*/config.json`（`_template` 忽略，支持 `register_config()` 运行期注册）。**新增行业只需新增 `<industry>/config.json`**（参考 `app/applications/_template/config.example.json` 与 `_template/README.md`），解析器（规则/LLM 提示）、参数治理、任务图、诊断/OSM 备用源、图层与报告文案按策略配置自动适配；默认仍只注册 `PHARMACY`（未注册设施仍判 `UNSUPPORTED`）。内部主数据层键仍沿用 `pharmacies` / `PHARMACY_POI` 作为“主要设施数据集”兼容标识；测试 `tests/application/test_application_registry.py` 演示运行期注册 `CHARGING_STATION` 后规则解析、对话确认与 MOCK 任务端到端完成。
- **刷新恢复（会话历史接口）**：`GET /agent/sessions/{sessionId}/history?limit=20` 返回最近对话消息（来自持久化 `chatHistory`）+ 最近一回合 `latestTurnAudit`（Agent 工具循环的 `plan/replans` 会合并写回 `turnAuditLog`）；前端 `WorkspaceView` 挂载时调用 `agentStore.restoreSessionHistory()` 回填对话记录与 `lastTurnAudit`，因此刷新后 `AgentLoopPlanCard`（L4 计划与重规划）仍能看到；无历史/接口失败保持欢迎页不报错。未确认草稿与 `confirmationToken` 仍不恢复（安全边界不变）。
- **报告导出（下载）**：`GET /tasks/{taskId}/export?format=md|docx|pdf|json` 返回附件下载（`Content-Disposition`）；Markdown/Word(.docx, python-docx)/PDF(A4, reportlab + 内置中文 CID 字体 STSong-Light)/JSON 共用同一份报告结构；结果未就绪 409 `RESULT_NOT_READY`，非法格式 422 `EXPORT_FORMAT_INVALID`。Agent 工具 `export_analysis_report` 复用同一 Markdown 生成器并返回 `downloadUrl` 与 `availableFormats`；前端结果面板头部新增 Markdown / Word / PDF 导出按钮（带错误提示与下载中状态）。
- **任务内执行编排可视化**：`ResultPanel` 新增 `TaskPlanCard` 展示 `result.taskPlan`：各节点模式（执行 / 仅基线 / 跳过）与理由、数据源与切换策略、运行期修订（数据源切换 `AMAP_POI → OSM_OVERPASS_PHARMACY`、节点重排 `STEP_REORDER`、失败重试 `NODE_RETRY`、数据源偏好 `SOURCE_PREFERENCE`、图层顺序与未生成层）、**节点级自主编排决策**（`orchestration.decisions`：来源 LLM/确定性、动作、节点变化与理由）、图层生成顺序 chips。
- **审计**：任务审计 `GET /tasks/{id}/audit`（`llm_parse`、`skill_call`、`llm_explanation`、`deterministic_validation`、`task_resume` 等）；对话回合审计 `turnAudit` 与 `GET /agent/sessions/{sessionId}/audit`（最近 50 轮，内存/SQLite payload）。

### 5.6 会话、确认、澄清与恢复

- 任务状态机：`QUEUED → RUNNING → {WAITING_CLARIFICATION, COMPLETED, FAILED, CANCELLED}`；`WAITING_CLARIFICATION → QUEUED`；终态无出边。详情含 `currentStage`、`progress:null`（不伪造百分比）、`requestedDataMode/effectiveDataMode`、错误、参数、澄清字段、降级信息、警告。
- **确认凭据**：`confirmationToken` 由服务端签发，绑定草稿指纹（regionId + 规范化有效参数及来源）、一次性消费、默认 600 s 过期；任何参数/区域修改都会轮换并失效旧凭据；确认与修改不能混在同一旧凭据回合；前端本地“看起来可确认”不构成授权，后端校验为准。
- **多轮地点消歧**：第一轮多个候选地点时写入 `pendingInteractions`（PENDING → RESOLVED/CANCELLED/EXPIRED；TTL 600 s，查询占位租约 30 s，SQLite 原子 claim 仅一个实例可认领），后续轮（如补充“百泉镇张雷村”）据此消歧，不丢失上下文；过期 pending 不劫持新草稿。
- **澄清**：提交答案（plain values）→ 校验 → 合并为显式配置（`USER_EXPLICIT`）→ 同 `taskId` 重新 `QUEUED` 由执行器从图起点重跑（不启用 LangGraph checkpointer 的原地恢复；对话缺参澄清发生在任务创建前，不创建任务）。非法澄清答案 422 并保持等待；非等待状态 409 `CLARIFICATION_NOT_REQUIRED`。
- **取消与重试**：取消为协作式标志 + 原子置 `CANCELLED`，终态不可被覆盖（终态取消返回 409 `TASK_NOT_CANCELLABLE`），不强杀线程；`POST /tasks/{id}/retry` 仅允许 `FAILED/CANCELLED` 重置为 `QUEUED` 并清理旧运行输出（保留配置与审计）。
- **持久化与恢复**：默认 SQLite（`regions / tasks / task_configs / events / results / candidates / layers / audit_logs / agent_sessions / task_leases / task_checkpoints / agent_memories`）；`PRAGMA journal_mode=WAL` + `busy_timeout`；对 `SQLITE_BUSY/LOCKED/READONLY` 瞬时错误做换连接指数退避重试（修复 Windows+WAL 下“最后连接关闭删除 -wal/-shm、两个新实例同时首次写立即报 readonly”的问题，回归测试见 `test_sqlite_wal_concurrent_first_writes_do_not_fail_with_readonly`）。启动时 `recover_tasks`：仅回收无有效租约或租约已过期的 `RUNNING` 任务，活跃租约（60 s 租约 / 15 s 心跳）跳过并披露 `activeLeaseSkipped`。
- **节点级 checkpoint**：任务线性尾段节点完成后保存 State JSON + workspace pickle 到 `task_checkpoints`，崩溃重启后可从中途节点恢复继续；完成/失败/取消/重试时清理。
- **短期记忆**：`agent_sessions.chatHistory` 保留最近原文 + `chatSummary`（滚动摘要，随会话 SQLite 持久化）；摘要生成发生在存储事务之外，仅在历史前缀未变化时写回；只影响 LLM 上下文，不是区域/参数/确认的真相来源。
- **长期记忆**：匿名 `userId` 的偏好存入 `agent_memories`（SQLite 跨重启），供工具 `recall_user_preferences` 与系统上下文召回。

### 5.7 SSE

- `GET /api/v1/tasks/{taskId}/events`：envelope `{eventId,taskId,eventType,timestamp,data}`；17 个注册事件：`task_started, region_resolved, parameter_resolution_completed, clarification_required, data_acquisition_started, data_acquisition_completed, spatial_data_normalized, environment_detected, algorithm_selected, coverage_analysis_completed, candidates_generated, optimization_completed, layer_ready, task_completed, task_failed, task_cancelled, data_mode_fallback`。后端发布与前端解析共用清单（契约测试逐项比对）。
- 支持 `Last-Event-ID` 头或 `?lastEventId=` 回放其后事件；未知 lastId 从头回放（客户端 eventId 去重）；终态或 `clarification_required` 后服务端结束当前流；SSE 仅通知，不承载执行，客户端断开不影响后台任务；前端指数退避重连、先查权威状态、刷新 `/tasks/:id` 可从服务端恢复结果与图层。
- 对话流式 `POST /agent/chat/stream`：逐节点 `agent_progress`（轻量，不含 GeoJSON）→ 最终 `agent_result`（完整响应，含 `budget`）或 `agent_error`；非 token 级文本流、不落库。事件名与前端常量、契约测试同步。

### 5.8 结果、候选点、图层与运维接口（均在 `/api/v1`，另有 `/health`、`/metrics`、`/metrics/prometheus`）

| 方法与路径 | 说明 |
|---|---|
| `GET /health` | 状态、版本、非敏感能力布尔值、运行时限制（存储/恢复/多实例/步行优化）、安全配置状态 |
| `GET /metrics` / `GET /metrics/prometheus` | 请求/状态/耗时/鉴权失败/限流/存储/恢复/LLM 熔断指标（JSON 与 Prometheus text v0.0.4；启用 auth 时需 admin 角色） |
| `POST /regions/drawing` | 地图用户绘制区域（矩形/多边形/坐标体系标准化，统一 envelope） |
| `POST /agent/parse` | 对话式预解析（旧兼容接口，不创建任务；前端主流程不用） |
| `POST /agent/chat/stream` | **前端主入口（SSE）**：逐节点 `agent_progress` → `agent_result` / `agent_error`；与 `/agent/chat` 同请求/同响应 |
| `POST /agent/chat` | **同步对话接口**：对话图 + 白名单 SkillRegistry + 多轮 `sessionId` 草稿、`confirmationToken`、`uiEvents`、`skillCalls`、`plannedSkills/capabilityPlan`、`budget`；普通消息不建任务，确认后经 `task.create_analysis` 创建 |
| `GET /agent/skills` | 白名单 SkillRegistry 只读自描述（16 个 Skill 的版本、Schema、前置条件、超时/重试、风险、权限、启用状态） |
| `GET /agent/sessions/{sessionId}/audit` | 对话会话回合审计（最近 50 轮：parseSource、LLM 元数据、校验、预算、澄清、token/taskCreated） |
| `GET /agent/sessions/{sessionId}/history` | 刷新恢复：最近 `limit` 条对话消息（`messages`）+ `latestTurnAudit`（含 L4 `plan/replans`）+ `lastTaskId/turnCount`；无会话返回空消息 |
| `GET /tasks/{id}/export` | 下载分析报告：`format=md`（默认）\|`docx`\|`pdf`\|`json`；结果未就绪 409，非法格式 422 |
| `POST /analyses` | 创建任务（202，兼容/脚本调用；支持 `parsedParameters` 与 `analysisConfig` 分开） |
| `GET /tasks/{id}` | 任务详情（状态权威来源） |
| `GET /tasks/{id}/events` | SSE 事件流 |
| `POST /tasks/{id}/clarifications` | 提交澄清答案 |
| `POST /tasks/{id}/cancel` | 取消（终态 409 `TASK_NOT_CANCELLABLE`） |
| `POST /tasks/{id}/retry` | 重试（仅 `FAILED/CANCELLED`，保留配置与审计） |
| `GET /tasks/{id}/result` | 摘要、指标（含 `walkingAccessibility`）、参数来源、数据模式、质量、算法、限制、报告、证据、`postValidation`、`audit` |
| `GET /tasks/{id}/audit` | 任务审计日志（`llm_parse`、`skill_call`、`llm_explanation`、`deterministic_validation`、`task_resume` 等） |
| `GET /tasks/{id}/candidates` | 候选点（WGS84、评分分项、理由、限制、选中标记、步行解释等） |
| `GET /tasks/{id}/layers` / `layers/{layerId}` | 图层元数据 / 独立 GeoJSON 懒加载（声明坐标语义） |

- 图层 ID：`region`、`facilities`、`roads`、`waterways`、`bridges`、`coverage`、`uncovered_areas`、`walking_slopes`、`candidates`、`candidate_service_areas`；图层 meta 含 `layerId/layerType/title/source/featureCount/coordinateSystem/coordinateSemantic/qualityStatus/warnings/dataMode/updatedAt/url` 及类型特有字段。
- 可选鉴权（`API_AUTH_ENABLED=true`）：`Authorization: Bearer <token>` 或 `X-API-Key`，分 read/write/admin 角色；启用后 `GET /metrics*` 需 admin；默认关闭。

## 6. 测试与质量门禁

### Agent 交互质量回归门禁（V3.1）

修改意图识别、AgentSession、草稿/参数、位置上下文、`confirmationToken` 或任务状态时，先运行：

```powershell
# 仓库根目录；后端相关回归 + Ruff + 前端 typecheck/lint/unit/build + 离线确定性全链路 E2E
python scripts/agent_interaction_gate.py --with-e2e
# 更严格：再加完整后端 pytest
python scripts/agent_interaction_gate.py --with-e2e --full-backend
```

CI 使用同一入口（`.github/workflows/agent-interaction-quality.yml`，无真实外部 API/Key）。多轮场景位于 `backend/tests/interaction/`（49 项），离线全链路浏览器测试为 `frontend/e2e/interaction-quality.mjs`（`npm run test:e2e:interaction`，由 `frontend/scripts/run-interaction-e2e.mjs` 自启动隔离后端/Vite，不影响已有 dev server）。审计、根因、状态图、75 条意图矩阵（100% 正确、0 高风险错误）见 [交互质量审计报告](docs/agent-interaction-quality-audit-report.md)。

```powershell
# 后端（backend 目录）
.\.venv\Scripts\python.exe -m pytest tests -q
.\.venv\Scripts\python.exe -m ruff check app tests scripts\benchmark.py scripts\eval_agent_live.py
.\.venv\Scripts\python.exe -m pip check
# 可选：清理 N 天前终态任务明细（保留任务摘要与审计）并 VACUUM 回收空间；--dry-run 只预演
.\.venv\Scripts\python.exe scripts\sqlite_maintenance.py --days 30 --dry-run
.\.venv\Scripts\python.exe scripts\sqlite_maintenance.py --days 30
# 可选：实时 Overpass 集成测试（默认 skipped）
$env:RUN_OSM_INTEGRATION='1'; .\.venv\Scripts\python.exe -m pytest tests\providers\test_providers.py::test_osm_realtime_overpass_integration_small_bbox -q
# 可选：基准 / 在线评测（后者消耗模型调用）
.\.venv\Scripts\python.exe scripts\benchmark.py
.\.venv\Scripts\python.exe scripts\eval_agent_live.py
.\.venv\Scripts\python.exe scripts\eval_agent_loop.py

# 前端（frontend 目录）
npm run typecheck
npm run lint
npm test
npm run build
# 离线确定性浏览器 E2E（需本机 Chrome/Chromium；会自启动隔离服务）
npm run test:e2e            # acceptance
npm run test:e2e:geo        # 浏览器定位
npm run test:e2e:focus      # 地图聚焦/区域恢复
npm run test:e2e:location   # 选中地点上下文
npm run test:e2e:pending    # 多轮地点消歧
npm run test:e2e:interaction # 交互质量全链路
# 旧版独立 E2E（需先启动后端单 Worker 与前端 dev；E2E_TASK_ID 可指定已有 REAL 任务截图）
node scripts/e2e-mock.mjs
node scripts/e2e-chat-regions.mjs
node scripts/e2e-real-chat.mjs
node scripts/e2e-real-view.mjs
```

- 后端基线：**724 passed, 1 skipped**（约 44 s；1 skipped 为需要 `RUN_OSM_INTEGRATION=1` 的实时 Overpass 集成测试）。测试分布在 `tests/{spatial,domain,providers,api,agent,application,architecture,core,interaction}`，覆盖区域/坐标/覆盖/候选/多目标优化/步行可达性/数据模式/Agent 图与工具循环/工具注册表与代码沙箱/任务内节点级 LLM 编排（重排/数据源偏好/失败重试）/可行动失败提示/半径语义/会话历史恢复/报告导出（md/docx/pdf/json）/通用行业策略框架/持久化与并发/响应压缩/缓存 TTL/长期记忆跨实例持久化/SQLite 维护脚本/安全与指标/契约同步等。
- 前端基线：`typecheck`、`ESLint --max-warnings=0`、`npm test` **71 passed**（31 项 Node 单测：SSE 解析、GCJ/WGS 转换、交互、定位、地图聚焦、任务流等 + 40 项 Vitest：task/agent store、MetricSummary、AgentLoopPlanCard、TaskPlanCard（含编排决策展示）、sessionRestore、exportDownload、historyViewingRegion（历史回看不触发确认卡）、地图生命周期与工具等）、生产构建通过（分包后 ECharts 异步加载）；交互 E2E 59/59。
- 浏览器 E2E（2026-12-22 审计报告，离线确定性）：acceptance 33/33、geolocation 22/22、map-focus 27/27、selected-location 24/24、pending-location 12/12、interaction-quality 32/32，共 **150/150 checks**，`pageErrors=[]`。`npm run test:e2e` 在配置真实 Key 时会走真实 LLM/高德分支，可能受外部配额影响，不属离线门禁。
- 真实数据/评测快照：[docs/samples/real-analysis-snapshot.json](docs/samples/real-analysis-snapshot.json)、[docs/samples/agent-live-eval.json](docs/samples/agent-live-eval.json)（2026-12-17，55 条：类型 54/55、数量 48/55、阈值 54/55、三字段全对 46/55）、[backend/eval/agent_loop_eval_report.json](backend/eval/agent_loop_eval_report.json)（LLM 工具循环金标 11/11 PASS）。
- 测试细节与缺陷修复记录见 [docs/test-report.md](docs/test-report.md)；阶段验收对照见 [docs/development-report.md](docs/development-report.md)；V3.1 专题见 §8。

## 7. 部署要点

- 后端：每个实例 `uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1`（生产关闭 `--reload`）。默认 SQLite 持久化单文件（`DATABASE_URL` 可指向共享盘），支持重启恢复与多个独立实例共享存储：任务通过 `BEGIN IMMEDIATE` 原子 claim，租约/心跳（默认 60 s / 15 s）防止重复执行与误回收；指标、限流窗口、工具采集缓存为进程内缓存不跨实例共享，OSM 拉取结果另有落盘缓存（默认 `backend/data/cache/osm`，TTL 900 s / 32 条，多实例或多进程在共享目录下可复用）。JSON 响应由后端 GZip 压缩（≥1 KB，SSE 自动跳过），反向代理无需二次压缩。`DATABASE_URL=memory` 仅用于测试/演示（重启丢失、必须单 Worker）。
- 前端 `npm run build` 后由 Nginx 提供 `frontend/dist` 静态文件并反代 `/api`、`/health`、`/metrics` 到后端；SPA 需 `try_files $uri /index.html`。SSE 代理片段示例：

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

- 服务端密钥只放后端 `.env`，不要放入 `VITE_*`；`.env` 不入库。高德数据缓存/展示须遵守高德开放平台条款；OSM 需署名 `© OpenStreetMap contributors`（ODbL）。任务/图层/结果/审计现已默认落盘到本机 SQLite（`backend/data/citydomain.sqlite3`），生产环境应制定数据留存、清理与备份策略：可用 `backend/scripts/sqlite_maintenance.py --days N` 清理过期终态任务明细（保留任务摘要与审计）并 `VACUUM`（建议低峰/离线窗口执行），并按外部地图数据许可评估是否长期保存其几何。
- 生产化前建议：启用 `API_AUTH_ENABLED` 并配置强随机 token（当前为静态 token）、在网关层做分布式限流与 TLS、监控 `/metrics/prometheus`、评估 SQLite 共享盘/写并发上限（多实例高并发时迁移到服务端数据库）。

## 8. 已知限制与已披露边界（务必阅读）

1. **高德地图 JS API 2.0 依赖 Key/白名单/网络**：地图引擎 `AMapMapCanvas.vue` 使用 `frontend/.env` 的 `VITE_AMAP_JS_KEY + VITE_AMAP_SECURITY_CODE`；所有 WGS84 业务图层逐点纠偏为 GCJ-02 后叠加显示，绘制结果以 `coordinateSystem:"GCJ02"` 提交后端执行专用纠偏。未配置 Key、脚本加载失败或初始化失败时自动回退内置 WGS84 SVG 矢量地图并显示原因提示。部署到其他域名需在高德控制台配置域名白名单。
2. **MVP 仍为单用户本地形态**：默认无认证（`API_AUTH_ENABLED=false`），`sessionId/userId` 由调用方提供，无多租户/RBAC 用户隔离；可选 API Key 为静态 token，限流/指标/熔断为进程内实现，未做分布式限流、告警或跨厂商模型路由。`/workspace` 刷新会从 `/agent/sessions/{id}/history` 回填对话记录与最近回合审计/计划卡，但不恢复未确认草稿与 `confirmationToken`（仅保留前端区域/选中地点；`/tasks/:id` 刷新可从后端恢复）。
3. **步行路网口径边界（V3.1，2026-12-25 修订）**：边阻抗（等效步行米）= 几何长度 × 台阶/路面/坡度（OSM `incline` 标签优先，无标签路段按公共 DEM 端点高差估算）系数 + 过街等待（`highway=crossing` 按类型取保守固定值）+ 可选高德实时路况（**机动车口径代理，非实时步行人流**）系数；**坡度使用公共 DEM 而非实测高程（短于 20 m、超过 35% 噪声阈值、采样超限或 DEM 失败时回退平地）、过街等待非实时信号配时、实时路况未含临时施工封闭且仅车行口径、个人步速未建模，无障碍仅通过 `WALKING_WHEELCHAIR_ACCESSIBLE` 模式排除 `wheelchair=no` 与无坡道台阶**；均写入 `modelLimitations` 与 `quality`（`demStatus`/`inclineDataStatus`/`crossingDataStatus`/`realTimeTrafficModeled`/`trafficDataStatus` 等）。不连通分量按 ≤ 80 m 最小几何间隙虚拟桥接（`virtualGapBridge`，非真实道路，计入警告并使质量 DEGRADED）；超过阈值的跨分量需求保留为空并标注 `CROSS_COMPONENT_UNREACHABLE` 等原因计数，不伪造也不用欧氏替代步行口径。OSM 桥梁/隧道/门闸/barrier 标签缺失或几何未共享节点可能断开网络或被过滤（已计数警告）。MOCK 或无步行网络时显式 `EUCLIDEAN_FALLBACK`。2026-12-26 真实五源全链路验证确认全部经验系数均在结果中逐项披露（`modelLimitations`/`quality`/图层/报告）；实测校准仍需 GPS 轨迹或现场计时数据，当前未做，不把经验参数宣传为实测步行时间。候选点为道路边/网格潜在位置，不代表可建设地块、产权或规划许可，不替代实地踏勘。
4. **旧网络能力未启用**：`capabilities.network_coverage` 仍 disabled（`/health` 中 `networkCoverageEnabled=false`），旧 `metrics.networkAccessibility` 仅为兼容诊断保留；欧氏面积覆盖仍保留为面积口径，不与路网覆盖混用。独立 p-Median/p-Center 求解器已实现并作为 `standaloneSolvers` 对照披露（时间上限默认 2 s，未证明最优时状态 `FEASIBLE`，超无解为 `TIMEOUT`）。
5. **需求代理非人口**：均匀网格或住宅类 POI 密度代理，不是人口/真实需求；UI/结果/图层处处标注；不使用“真实人口覆盖率”表述。
6. **数据不完整披露**：高德分页上限可能截断（DEGRADED 警告）；OSM 为 Overpass 实时拉取（公共镜像可能限流/延迟/超时；实时模式不提供 pyrosm 步行路网连通性诊断）；桥隧标签按 way 计数且缺失不等于现实无桥；道路数据为空时 REAL 显式退化（DEGRADED，不切 MOCK）；水系缺失时公园/湖泊 250 m 缓冲仅为近似排除并警告。
7. **MOCK 非现实**：仅用于演示流程与可复现测试；不能用于任何现实决策。
8. **LLM 解析歧义与在线质量**：2026-12-17 在线评估 55 条三字段精确一致 46/55（83.6%）；所有 LLM 值均被参数 Spec 与业务约束二次校验，LLM 从不生成覆盖率/距离/评分/优化解数字；解释润色仅接受证据中存在的数字。离线交互门禁验证的是确定性路由/状态契约/GIS 与前端，不构成对真实 DeepSeek 在线回答准确率的承诺。
9. **任务级澄清与恢复**：任务级澄清仍是同 `taskId` 重新入队重跑（非 LangGraph interrupt 就地恢复）；节点级 checkpoint 仅覆盖线性尾段且要求代码版本一致；对话澄清在创建任务前完成。`newFacilityCount=0` 仅现状覆盖完成时 `optimization` 为 `SKIPPED_COVERAGE_ONLY`，不提供候选推荐。
10. **会话/查询工具与数据删除**：`export_analysis_report` 写入 `backend/data/exports/{taskId}.md`，下载请用 `GET /tasks/{id}/export?format=md|docx|pdf|json`（Word/PDF 依赖 `python-docx` / `reportlab`，PDF 使用内置 CJK CID 字体，不依赖本机字体文件）；`GET /agent/sessions/{id}/audit` 只读最近 50 轮，`/history` 默认回填最近 20 条消息。尚无任务列表分页/清理 HTTP API 与数据保留 TTL；离线维护可用 `backend/scripts/sqlite_maintenance.py` 清理过期终态任务明细并 `VACUUM`（保留任务摘要与审计，支持 `--dry-run`）。
11. **测试依赖告警与非阻塞项**：pytest 的 warnings 来自第三方库 DeprecationWarning，非失败；默认跳过的 1 项实时 Overpass 集成测试需 `RUN_OSM_INTEGRATION=1` 单独运行。前端交互审计确认但未改造的架构项（地图绘制/搜索与 Agent 确认的完整 epoch 协调、`/workspace` 刷新重建草稿）见审计报告 §六。
12. **未实现/后续**：人口栅格、建筑/用地/规划/产权数据、OAuth/多租户、分布式限流与任务队列、跨厂商 verifier、容器化部署与 Nginx 生产反代实测。多行业已提供配置驱动策略框架（见 §5.5 与 `app/applications/_template/README.md`，默认只注册 `PHARMACY`；新增行业只需新增 `config.json`，个别前端固定文案与内部数据集键名仍按药店兼容口径保留）。
12.1 **任务内自主编排与代码沙箱边界**：节点级 LLM 编排只能在 DAG 合法后继中重排/延后节点，仅 `run_optimization` 在 `k=0` 时可跳过，失败重试仅限 `normalize_spatial_data` 的 `DATA_PROVIDER_ERROR` 且每节点默认 1 次并需切换数据源；不会让模型改写 GIS 节点内部算法或生成任意工作流。工具插件是**进程内受信代码**（与主程序同权限），不是安全沙箱；`run_code_sandbox` 采用 AST 白名单 + 子进程 + 干净环境 + 超时/资源上限的尽力隔离，不提供容器级网络/文件隔离，禁止用它执行不可信输入。
13. **缓存与维护边界**：OSM 落盘缓存按 bbox 精确命中，最多可能滞后一个 TTL（默认 15 分钟；`OSM_CACHE_TTL_SECONDS=0` 可关闭），失败/空结果不写缓存，删除 `backend/data/cache/osm/` 即可清空；`sqlite_maintenance.py` 清理后的任务仍保留任务记录与审计日志，但结果/候选/图层/事件接口对已清理明细返回空，执行 `VACUUM` 建议在低峰或离线窗口（需独占重写数据库，在线时可能因锁重试失败）。

## 9. 原始设计文档与专题报告

- 原始 14 个 Markdown 照原样保留在 [CityDomain-Brain-V3.0-完整开发文档](CityDomain-Brain-V3.0-完整开发文档/README.md)（另有同名 zip 备份）；规范补充/明确化（字段、错误码、SSE 关闭语义、澄清恢复方式、地图引擎双实现与回退策略等）统一记录在 [docs/implementation-notes.md](docs/implementation-notes.md)。
- V3.1 三份专题报告（建议优先阅读）：
  - [docs/agent-chat-final-report.md](docs/agent-chat-final-report.md) —— 对话式空间分析工作台重构阶段 1–16 交付总结
  - [docs/road-walking-multiobjective-upgrade.md](docs/road-walking-multiobjective-upgrade.md) —— 真实路网可达性与多目标空间优化升级（算法、数据质量、真实区域对比实验）
  - [docs/pending-location-disambiguation-upgrade.md](docs/pending-location-disambiguation-upgrade.md) —— 多轮地点消歧与上下文连续性
  - [docs/agent-interaction-quality-audit-report.md](docs/agent-interaction-quality-audit-report.md) —— 全链路交互质量审计与自动化回归体系（含意图矩阵 `agent-interaction-intent-matrix.json`）
  - [docs/walking-impedance-v3.2-and-standalone-solvers.md](docs/walking-impedance-v3.2-and-standalone-solvers.md) —— 2026-12-25 步行阻抗模型（过街等待/台阶/坡度/无障碍）、连通分量虚拟桥接与独立 p-Median/p-Center 求解器
  - [docs/walking-dem-and-realtime-traffic.md](docs/walking-dem-and-realtime-traffic.md) —— 2026-12-25 步行 DEM 坡度采样（Open-Meteo，缓存/采样上限/噪声剔除/降级）与高德交通态势实时路况（车行口径代理、空间+方向匹配、TTL 缓存与披露）
- 2026-12-26 代码审计、渐进式架构重构、GIS 深层治理、前端地图架构与生产化预验收：
  - [docs/code-audit-and-architecture-refactor-2026-12-26.md](docs/code-audit-and-architecture-refactor-2026-12-26.md) —— 依赖分层审计与第一轮重构（地图右键共享 composable、Domain 策略收口、任务历史读模型、状态映射统一）
  - [docs/architecture-refactor-round2-2026-12-26.md](docs/architecture-refactor-round2-2026-12-26.md) —— 优化节点/步行模块/报告导出拆分与行为等价验证
  - [docs/gis-deep-governance-round3-2026-12-26.md](docs/gis-deep-governance-round3-2026-12-26.md) —— 步行网络不变量修复（缺失边不再当 0 阻抗、阈值/吸附校验、求解结果校验）
  - [docs/frontend-map-architecture-round4-2026-12-26.md](docs/frontend-map-architecture-round4-2026-12-26.md) —— AMap 异步初始化/MouseTool 卸载竞争与地图生命周期治理
  - [docs/production-readiness-round5-2026-12-26.md](docs/production-readiness-round5-2026-12-26.md) —— 生产化预验收（有条件通过：本地通过，容器化/公网安全待补）
  - [docs/real-live-chain-verification-2026-12-26.md](docs/real-live-chain-verification-2026-12-26.md) —— 真实五源全链路任务验证记录（DeepSeek + 高德 POI/路况 + OSM + DEM 同任务）
- 其他阶段文档（`docs/agent-*.md`、`docs/agent-chat-phase*.md`）记录了阶段 17–31 与 2026-12-19～22 的每次修复/实验细节与局限说明。
