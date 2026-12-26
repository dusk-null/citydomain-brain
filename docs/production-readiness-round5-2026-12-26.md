# CityDomain Brain V3.1 — 第五阶段全项目生产化验收与稳定性治理报告

日期：2026-12-26  
当前分支：`main`  
HEAD：`1860eb4 feat: complete analysis workflow, reports and history UX`  
结论性质：**有条件通过（本地生产化预验收通过；未完成容器化/公网安全/真实全链路部署验收）**

## 1. 项目总体验收结论

本轮以当前本地工作区作为唯一代码基准，未使用旧 ZIP，未提交 Git。

- 架构分层复核通过：Domain/Application 违规依赖 0，模块级循环依赖 0；
- 后端全量 pytest：**719 passed, 1 skipped**；
- 前端 typecheck、ESLint、Vitest **37 项**、Node 测试、build、确定性交互 E2E **59/59** 全部通过；
- 真实 Provider 小规模冒烟通过：AMap、DeepSeek、OSM、DEM、实时路况均配置可用并返回有效数据；
- SQLite WAL、备份到临时副本、恢复完整性校验通过；
- 但仓库**没有 Dockerfile / Docker Compose**，Docker daemon 当前不可连接，容器构建/启动/重启验证未执行；
- 生效配置是 `app_env=development`、`API_AUTH_ENABLED=false`，不适合直接暴露到公网；
- 本轮未执行真实 Provider 全链路任务（只做有界真实接口冒烟和确定性 Mock E2E），不能宣称全部生产化完成。

生产化等级建议：**本地验证通过 / 生产部署待补条件**。不建议以当前配置直接对外生产上线。

## 2. Git 工作区保护情况

执行了只读检查，未执行 reset / checkout / clean / add / commit，未切换分支：

```text
branch: main
HEAD: 1860eb4 feat: complete analysis workflow, reports and history UX

已修改的已跟踪文件：13
未跟踪文件：见 `git ls-files --others --exclude-standard`
```

关键保护事实：

- 第一至第四阶段未提交修改全部保留；
- `backend/.env` 与 `frontend/.env` 均未被 Git 跟踪且被 `.gitignore` 忽略；
- 未删除本地 SQLite、缓存、导出报告、历史记录或用户配置；
- 第五阶段只新增本报告，未覆盖任何源代码文件；
- 旧 ZIP 没有参与本轮验收。

### 工作区资产清单

**已提交代码**：当前 HEAD `1860eb4` 所包含的全部已跟踪文件。

**已修改跟踪文件**：

- 后端：`optimization_nodes.py`、`report_export.py`、`task_service.py`、`facility_count.py`、`walking.py`、`road_multiobjective.py`、`tests/api/test_agent_auto_count.py`
- 前端：`TaskProgress.vue`、`TaskHistoryPanel.vue`、`AMapMapCanvas.vue`、`MapCanvas.vue`、`VectorMapCanvas.vue`、`format.ts`

**未跟踪新增**（前四阶段产生、本轮保留）：

- 后端：`optimization_euclidean.py`、`optimization_payloads.py`、`optimization_scenarios.py`、`optimization_selection.py`、`task_history.py`、`optimization_recommendation.py`、`walking_access.py`、`walking_builder.py`、`walking_evaluation.py`、`walking_geometry.py`、`walking_impedance.py`、`walking_model.py`、`solver_validation.py`
- 测试：`test_optimization_recommendation.py`、`test_walking_governance.py`、`mapLifecycle.test.ts`、`mapUtilities.test.ts`
- 前端：`useMapContextMenu.ts`、`amapOverlayStyles.ts`、`vectorMapProjection.ts`
- 文档：第三、四阶段及本报告

**配置文件**：

- `backend/.env`（未跟踪、忽略）：DeepSeek、AMap Web Service 等配置存在；不在报告中输出值；
- `frontend/.env`（未跟踪、忽略）：`VITE_AMAP_JS_KEY`、`VITE_AMAP_SECURITY_CODE` 存在；浏览器端变量按 Vite 规则进入前端 bundle；
- `backend/.env.example` 与 `frontend/.env.example` 已跟踪，密钥字段为空占位；
- `backend/pyproject.toml`、`backend/requirements*.txt`、`frontend/package*.json` 存在。

**本地数据库**：`backend/data/citydomain.sqlite3`，66,572,288 bytes，12 张表。

**测试数据与缓存**：`backend/data/cache/osm`、`elevation` 缓存，`backend/data/exports/*.md`，`backend/eval/*.json`，`docs/samples/*` 均保留。

**项目报告**：`docs/` 下前四阶段报告与本报告。

## 3. 架构复核结果

本轮重新执行 AST 依赖检查，而不是引用历史数字：

```text
Domain 违规依赖：0
Application → Infrastructure / Providers / API：0
模块级循环依赖：0
OR-Tools importers：
  spatial.optimization.mclp
  spatial.optimization.p_median_p_center
  spatial.optimization.road_multiobjective
```

复核结论：

- API → Application → Domain 分层保持；
- Domain 不依赖 FastAPI / LangChain / LangGraph / OR-Tools / 地图 SDK；
- Provider 通过接口进入 Application，GIS 计算由后端确定性代码完成；
- Agent 负责意图、规划、工具调用和解释；空间计算仍在 GIS/application 层；
- 前端地图组件通过 Pinia Store 与 API Client 交互；地图 SDK 对象只存在组件本地；
- 地图两套引擎底层 API 未被强行统一；
- 没有新增架构违规或循环依赖。

## 4. 后端治理结果

后端全量验证命令：

```text
cd backend
.\.venv\Scripts\python.exe -m ruff check app tests --output-format concise
.\.venv\Scripts\python.exe -m pytest tests -q --disable-warnings -p no:cacheprovider --tb=short
```

结果：

```text
Ruff: All checks passed
pytest: 719 passed, 1 skipped
```

跳过项：`test_osm_realtime_overpass_integration_small_bbox` 默认跳过（需要 `RUN_OSM_INTEGRATION=1`）。本轮另外显式设置该环境变量单独执行，**1 passed**，验证了实时 OSM 数据源、WGS84 来源、ODbL 元数据与实时统计空结果语义。

后端未新增业务规则或修复代码；第五阶段没有修改后端逻辑。

## 5. 前端治理结果

复跑命令：

```text
cd frontend
npm run typecheck
npm run lint
npm test
npm run build
npm run test:e2e:interaction
```

结果：

```text
typecheck: 通过
ESLint: 通过
Vitest: 8 files / 37 tests passed
Node tests: 通过
build: 通过
确定性交互 E2E: 59/59 checks, pageErrors=[]
```

第四阶段地图生命周期修复保持有效：

- AMap 卸载时清理 timer、map 事件、MouseTool draw 事件、destroy 地图；
- Vector 与 MapCanvas 异步回调有卸载保护；
- Pinia 唯一所有者：mapStore / taskStore / regionStore / geolocationStore；
- 组件不直接调用 HTTP/SSE。

## 6. Provider 真实服务验证

### 配置与网络验证原则

- 只读取真实配置的存在性和长度，不输出 API Key、Authorization 或请求头；
- 只执行少量有界真实请求，不改变用户配置；
- 所有故障注入均在隔离测试环境/测试替身中执行，不向真实服务做负载压测。

### 6.1 生效配置（不输出密钥）

| 配置 | 生效值/状态 |
|---|---|
| `APP_ENV` | `development`（来自默认值） |
| `DATA_MODE` | `REAL` |
| DeepSeek API Key | 已配置（`.env` 未跟踪） |
| AMap Web Service Key | 已配置（`.env` 未跟踪） |
| 前端 AMap JS Key / Security Code | 已配置（`frontend/.env` 未跟踪；Vite 浏览器端变量） |
| `OSM_ENABLED` / Overpass / online fallback | true / true / true |
| `WALKING_DEM_ENABLED` | true |
| `WALKING_REALTIME_TRAFFIC_ENABLED` | true |
| `API_AUTH_ENABLED` | **false** |
| `rate_limit_per_minute` | 600 |
| `CORS_ORIGINS` | 仅本地 5173 两个 origin |
| `DATABASE_URL` | 本地 SQLite 文件 |
| `TASK_MAX_WORKERS` | 2 |
| `TASK_LEASE_SECONDS` | 60.0 |

### 6.2 真实接口冒烟结果

执行时间：2026-12-26，脚本为一次性只读 smoke，不打印密钥和完整响应。

| Provider/能力 | 配置 | 网络与请求 | 返回有效数据 | 数据来源/坐标 | 参与业务计算 |
|---|---|---|---|---|---|
| AMap 地理编码 | 有 Key | HTTP 成功 | 深圳大学 GCJ-02 坐标；经专用 `gcj02_to_wgs84` 得 WGS84 `(113.935671, 22.542394)` | provider=AMAP；原始坐标 GCJ02，转换后 WGS84 | 已由 Provider 输出验证；全链路真实验证未执行 |
| AMap POI 文本 | 有 Key | HTTP 成功 | `药店` 深圳前 3 条 | provider=AMAP；POI 字段 `coordinate_system=GCJ02`（模型定义） | 未执行真实全任务 |
| AMap 行政区 | 有 Key | HTTP 成功 | 南山区，adcode `440305`，MultiPolygon | provider=AMAP；coordinateSystem=GCJ02 | 同上 |
| AMap 实时路况 | 有 Key | HTTP 成功 | available=true，18 条道路/18 segments | provider=AMAP；机动车口径代理、GCJ02 | 未执行真实步行全任务 |
| DeepSeek Chat | 有 Key | HTTP 200 | choices=1，finish_reason=stop，model=`deepseek-flash` | OpenAI 兼容接口 | 未执行真实 Agent 全链路 |
| OSM Overpass bundle | 在线启用 | 成功，约 3.42s | 365 roads、5 waterways、46 bridges、9 barriers、21 crossings | WGS84；来源标记与 ODbL 通过可选集成测试 | 未执行真实全任务 |
| DEM Elevation | 在线启用 | 成功，约 1.68s | 两点高程 `[15.0, 2.0]`；1 次请求、2 live points | Open-Meteo Elevation，WGS84 坐标（按接口约定） | 未执行真实全任务 |

真实接口调用均为小规模、有界调用；未验证限流极值、长时间稳定性、API 配额耗尽与真实全流程。

## 7. GIS 可信度验收

### 7.1 坐标与单位

- 内部 WGS84 与 EPSG:4326 经度/纬度顺序通过 `always_xy=True` 与专用转换代码处理；
- AMap 输入为 GCJ-02，必须通过 `gcj02_to_wgs84`/`transform_gcj02_to_wgs84` 专用转换；本轮真实 geocode 结果已验证 GCJ→WGS 转换后的落点；
- OSM 数据保持 WGS84，不进行二次 GCJ 偏移；可选集成测试验证 `source_coordinate_system == WGS84` 与 ODbL；
- 区域面积/距离计算使用投影米制坐标（投影 CRS 由区域确定）；
- 本轮未发现坐标混用或单位混用新问题；历史关于 WGS84/GCJ-02 的专用转换测试仍全部通过。

### 7.2 覆盖率语义

复核确认：

- 欧氏缓冲覆盖与步行路网可达覆盖使用不同结果字段和算法；
- 需求代理保留 `isProxy=true`、`notPopulation=true`；
- 网格/锚点为代理需求，不是真实人口；
- Mock 模式带 `MOCK` 警告，欧氏降级带显式 `EUCLIDEAN_FALLBACK` 语义；
- 不能把欧氏覆盖解释为真实步行可达，也不能把代理需求解释为人口覆盖；
- 报告与导出继续基于后端确定性结果字段，不依赖 LLM 编造数字。

### 7.3 步行网络与需求

已复核第三阶段修复仍在当前工作区：

- 缺失图边不再返回 0 阻抗、无效部分边不再回退为假成本；
- 非法阈值/最大吸附距离显式 `ValueError`；
- 未吸附候选通过 `eligibleCandidates` 约束，结果校验器拒绝不可用候选；
- 路网覆盖、桥梁/隧道/跨河、DEM 坡度、过街/路况因子相关测试通过；
- 路网经验参数（坡度、过街等待、路面因子、交通因子）没有实测校准证据，**不能宣传为实测步行时间模型**；
- 虚拟桥接、DEM、交通等仍在报告中保留数据质量/警告披露。

### 7.4 优化算法

复核确认：

- OR-Tools 只在 `spatial.optimization` 模块使用；
- MCLP、p-Median、p-Center、路网多目标现有测试全部通过；
- 求解结果校验器检查索引、预算、状态、目标值、重复索引和候选可用性；
- 时间限制/可行解/无解/预算不足/候选不足状态由求解器明确返回；
- 未验证不可行优化的所有边界组合，但现有状态与异常测试通过；
- 零预算、空需求、完整覆盖、无候选点等语义仍按既有业务规则保留。

## 8. 优化算法验收

本轮全量测试覆盖了 MCLP/路网多目标/p-Median/p-Center 及其状态；没有改变目标函数、约束、权重或结果字段。

生产化仍存在的限制：

- 求解器结果是基于当前输入快照的确定性结果，不代表存在真实可行建设用地或投资决策；
- 大规模候选/需求的实际最坏求解时间仍取决于 CP-SAT，大范围生产上限未做压测；
- 真实全任务中 solver 输出到报告的证据链未在真实 Provider 组合下单独验收。

## 9. Task 生命周期验收

全量测试中包含并验证了以下场景（均通过）：

- 任务创建、执行、完成、失败、取消、澄清等待；
- `test_cancel_running_task_is_cooperative_and_terminal_state_is_kept`；
- `test_cancel_completed_task_returns_TASK_NOT_CANCELLABLE`；
- SQLite 跨实例取消不能覆盖终态：`test_sqlite_cancel_cannot_overwrite_terminal_state_across_instances`；
- 终态任务不可重复取消：`test_terminal_tasks_are_never_recancelled`；
- 重启后 checkpoint 恢复与运行任务回收；
- 任务租约、多实例领取与过期回收测试。

结论：当前自动化测试未发现新的非法状态覆盖；本轮未修改状态机/取消代码。

## 10. SQLite 并发与恢复验收

### 当前状态

- SQLite 数据库：66,572,288 bytes；
- `PRAGMA journal_mode`：`wal`；
- 数据库连接/读写测试及跨实例并发测试包含在全量测试；
- 现有测试通过：原子任务领取、租约阻止活跃任务回收、过期回收、WAL 首次并发写、取消与完成终态竞争保护。

### 备份恢复验证（隔离副本）

没有覆盖用户数据库，只从原库以只读连接 `backup()` 到临时目录：

```text
source integrity_check: ok
backup_size: 66,572,288 bytes
restored integrity_check: ok
table_counts_equal: true
12 tables counts unchanged
```

未执行破坏性恢复、未删除 history、未清理数据库；临时备份位于系统 temp 目录，不覆盖原始数据。

## 11. SSE 验收

全量测试通过：

- `test_sse_events_contract_order_and_replay`：事件顺序、重放与契约；
- `test_sse_client_disconnect_does_not_stop_background_task`：客户端断开不终止后台任务；
- SSE gzip 排除、鉴权 SSE 测试通过；
- 前端 E2E 59/59 覆盖 SSE 驱动的进度/展示链路（确定性环境）。

本轮未修改 SSE 协议、事件名或轮询/心跳配置。生产公网部署下 SSE 代理超时、断线重连压力仍未做真实环境压测。

## 12. 安全检查结果

- 仓库跟踪文件扫描：未发现疑似 DeepSeek/AMap 硬编码 Key；
- `backend/.env` / `frontend/.env` 均未跟踪并被 `.gitignore` 忽略；
- 本轮真实冒烟不打印 Key、Authorization 或完整响应；
- 工作区文本/导出扫描：除 `frontend/dist` 构建产物包含 Vite 公共客户端环境变量外，未发现配置密钥散落代码/文档/导出；AMap JS API Key/Security Code 按 Web SDK 设计要求下发到浏览器，不能当作服务器密钥；
- 当前 `API_AUTH_ENABLED=false`（默认关闭），`rate_limit_per_minute=600`，CORS 仅本地 origin；
- 当前 `APP_ENV=development`；
- 生产部署前必须启用/配置鉴权 token/RBAC、收紧 CORS、配置反向代理 TLS/限流和密钥管理；
- 未发现文件上传/路径遍历新问题证据；现有参数校验/异常映射测试通过。

## 13. 配置治理结果

- 当前有效配置为 REAL，未自动使用 MOCK；
- `.env.example` 中密钥为空占位，实际 `.env` 提供本地真实 Key；
- 配置校验：`database_url` 只接受 SQLite 或显式 `memory://`，非法值抛错，不会静默回退内存；
- `data_mode`、`OSM_ENABLED`、`OSM_ONLINE_FALLBACK_ENABLED` 等默认值已在 Settings 中明确；
- `DEM`、实时路况默认开启但失败会带 warning/降级披露；
- **风险**：默认 `api_auth_enabled` 与 `app_env=development` 适合本地单机，不适合直接公网；生产环境必须显式覆盖配置与启动校验。
- 本轮未修改或覆盖任何用户环境变量。

## 14. Docker 部署验证

检查结果：

```text
仓库内 Dockerfile / *.Dockerfile / docker-compose*.yml / compose*.yml：0
Docker CLI：已安装
Docker daemon：当前不可连接（npipe:////./pipe/dockerDesktopLinuxEngine 不存在）
```

因此本轮**未执行**：

- `docker build`；
- 容器启动；
- 容器 healthcheck；
- 容器重启保留数据；
- 容器关闭数据完整性；
- volume 备份恢复；
- 容器日志采集。

这是生产化验收的明确缺口，而不是通过项。当前只能确认本地进程/测试环境可用，不能宣称部署完成。

## 15. 数据备份与恢复验证

已执行隔离副本备份恢复（见第 10 节）：

- 原库只读连接；
- SQLite `backup()` 到临时副本；
- `PRAGMA integrity_check` = ok；
- 12 张表行数逐一比较完全一致；
- 原数据库、WAL/SHM 未被改写。

未验证容器 volume 场景的备份恢复；不存在 Docker 部署清单，无法执行该项。

## 16. 性能测试结果

执行 `backend/scripts/benchmark.py` 的 `run_case` 只读基准（合成区域、500m 阈值、k=3，无道路图层），不写回现有 benchmark 文件：

| 场景 | 面积 km² | 需求点 | 候选点 | coverage ms | demandGrid ms | candidate ms | MCLP ms | peak MB | 状态 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| small | 4.014 | 64 | 20 | 2.6 | 2.41 | 10.0 | 654.37 | 33.01 | OPTIMAL, 3 selected |
| medium | 64.221 | 1030 | 22 | 12.94 | 30.69 | 29.07 | 9.03 | 5.5 | OPTIMAL, 3 selected |
| large | 256.884 | 1733 | 24 | 55.47 | 53.9 | 106.86 | 5.12 | 34.7 | OPTIMAL, 3 selected |

结论：

- 小型 MCLP 的 654ms 含首次 OR-Tools 导入/预热，不能当作稳态延迟；
- 本轮数据只证明这些合成场景可运行，没有历史基线/生产 SLA，不宣称性能提升；
- 未压测真实大范围 OSM、DEM、路网最短路、大量候选/需求、多任务并发与内存长期曲线。

## 17. 故障注入结果

现有自动化测试已覆盖并通过：

- AMap 缺 Key/失败时不静默 Mock；
- DeepSeek 调用失败、超时/解析失败、tool loop 失败有错误/回退披露；
- OSM 不可用/超时/空路网/在线 fallback 失败；
- SQLite 并发锁/租约/取消竞争；
- SSE 断开不终止任务；
- GIS 无效输入、不可达、候选不可用、求解失败状态；
- 地图生命周期竞态（第四阶段 `mapLifecycle.test.ts` 3 项）。

本轮未进行真实网络拔线、真实 AMap/DeepSeek 服务不可用的在线故障注入，也未对真实数据库执行破坏性故障；这些属于**未验证项**，不能将测试替身通过等同于真实故障演练。

## 18. 前后端全链路测试

- 前端确定性交互 E2E：**59/59 checks**，`pageErrors=[]`；
- 后端全量测试覆盖任务创建、澄清、确认、执行、取消、结果、报告、历史；
- 真实 Provider 已做独立小规模冒烟；
- **未执行**真实 AMap + OSM + DEM + 路况 + DeepSeek 联动的完整新任务到地图/报告全链路（避免消耗真实配额、污染用户历史数据库且当前未建立生产部署隔离环境）。因此真实全链路结果标记为“未验证”，不能以 Mock E2E 替代。

## 19. 全量测试结果

```text
后端 Ruff：All checks passed
后端 pytest：719 passed, 1 skipped（跳过项为默认关闭的实时 OSM 可选集成测试）
可选实时 OSM 测试（RUN_OSM_INTEGRATION=1）：1 passed
后端架构 AST：Domain 违规 0；Application 违规 0；循环依赖 0

前端 typecheck：通过
前端 ESLint：通过
前端 Vitest：8 files / 37 tests passed
前端 Node tests：通过
前端 build：通过
确定性交互 E2E：59/59 checks passed

真实 Provider 冒烟：AMap（geocode/POI/district/traffic）、DeepSeek、OSM、DEM 均成功
Docker build/启动/重启：未执行（无清单且 daemon 不可用）
SQLite 备份恢复：临时副本通过
性能：合成基准已执行，无生产 SLA 基线
```

## 20. 新增和修改文件

### 第五阶段新增

- `docs/production-readiness-round5-2026-12-26.md`（本报告）

### 第五阶段修改

- 无源代码修改；本轮为只读验收与报告。

### 保留的前四阶段文件

见第 2 节资产清单；所有修改和未跟踪文件都保持原样。

## 21. 遗留风险

1. **部署缺口（高）**：无 Dockerfile/Compose，Docker daemon 不可用，容器化未验证；
2. **安全缺口（高，若公网部署）**：API Auth 关闭、APP_ENV=development、只适合本地；
3. **真实全链路未验证（中高）**：真实 Provider 仅独立冒烟，未做真实五源联动全任务；
4. **阻抗参数未实测校准（中）**：坡度/过街/路面/交通系数是经验假设，不能宣传为实测步行时间；
5. **性能覆盖有限（中）**：只跑合成 small/medium/large，无生产 SLA 与大范围真实数据基准；
6. **故障注入有限（中）**：自动测试替身通过，但没有真实外部服务中断/恢复演练；
7. **Docker volume 备份恢复未验证（中）**：只验证本地 SQLite 临时副本备份恢复；
8. **浏览器端 AMap JS Key/Security Code 出现在构建 bundle（低/按约定）**：Web JS SDK 需要客户端下发，需配置域名白名单并区分服务端 Key；
9. 历史数据中部分表为空/数据量较大（`agent_memories=0`、`task_checkpoints=0`、`task_leases=0`）属于当前库真实状态，未清理或修改。

## 22. 生产环境尚未验证的事项

- Docker image build、container start、restart、healthcheck、volume 持久化；
- 生产反向代理下 SSE 长连接/代理超时/重连；
- TLS、真实公网鉴权、RBAC、限流、CORS 收紧；
- 真实 DeepSeek 多轮 Agent + Tool Calling + 真实任务中断恢复；
- 真实 AMap + OSM + DEM + 实时路况 + 步行网络 + 优化 + 报告的完整端到端任务；
- 真实 API 失败/超时/限流/配额耗尽下的用户可见错误与恢复；
- 大范围真实路网/POI/需求网格的性能、内存、并发任务上限；
- 容器/进程异常崩溃后的数据库恢复、备份自动化与监控告警。

## 23. 最终生产化等级判断

**有条件通过 / 本地生产化预验收通过。**

可以确认：

- 代码架构边界、主要业务测试、GIS 正确性保护、任务终态保护、SQLite WAL/备份恢复、前端地图生命周期、真实 Provider 基础连通性达到可继续生产化准备的水平；
- 真实外部服务不是仅靠 Mock 判定，AMap/DeepSeek/OSM/DEM/实时路况均已进行有界真实调用。

不能确认：

- 容器化可部署性；
- 公网安全配置；
- 真实全链路稳定运行；
- 真实故障演练和高负载性能；
- 生产 SLA/监控/持续运维能力。

因此不得将本报告解释为“全部生产化验收通过”或“可直接上线”；应完成以下阻断项后再复验。

## 24. 后续改进建议

**上线阻断项（优先）**

1. 增加并验证 Dockerfile、Compose、healthcheck、reload/restart、volume 持久化；在隔离卷验证备份恢复；
2. 生产配置显式开启 `API_AUTH_ENABLED`，配置 read/write/admin token、收紧 CORS、设置 `APP_ENV=production`，增加启动配置校验；
3. 在隔离数据库/测试 Key 或受控真实配额下执行一次完整真实 Provider 全链路任务，并检查证据链字段。

**高优先级**

4. 对真实 AMap/DeepSeek/OSM 失败、超时、限流、配额耗尽做受控故障注入；
5. 建立大范围基准与资源基线，覆盖路网构建、最短路、候选/需求规模、多任务并发和 SSE 长期连接；
6. 为 DEM/实时路况/阻抗参数补充校准证据或继续明确标为经验假设。

**持续改进**

7. 继续保留现有架构边界检查并纳入 CI；
8. 增加生产监控/日志追踪字段（task/session/provider/status/duration）与告警；
9. 所有新功能保持“真实数据优先、显式降级、可追溯证据链”原则。
