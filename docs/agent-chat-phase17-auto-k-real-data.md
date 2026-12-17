# 阶段 17：无新增数量自动评估 + 自动开始分析 + 河南地址真实地理编码/OSM 在线真实数据兜底

> 回应用户反馈：输入“分析河南师范大学附近2km的药店”后，不应再追问“新增几家”，应直接开始分析；并且只接受真实数据（不接受 MOCK）。本次同时修复了三个独立问题：**自动评估新增数量**、**AMap geocode 把“河南师范大学”误定位到“河南省”**、**本地 OSM PBF 只覆盖广东导致河南任务 OSM 道路缺失**。

## 1. 用户场景与修复前后

用户原句：`分析河南师范大学附近2km的药店`（REAL）。

**修复前**
- AMap `geocode("河南师范大学")` 返回省级粗点“河南省”（约 113.753,34.767，郑州方向），区域名称变成“河南省”，缓冲区错误；
- `newFacilityCount` 缺失 → 返回澄清卡/追问“请补充推荐新增的药店数量（0–12 家）”；
- 需要用户补充并确认“开始分析”后才创建任务；
- 进入任务后：本地 OSM PBF 仅 `guangdong-261207.osm.pbf`，河南省无 OSM 道路 → 失败 `DATA_INSUFFICIENT: OSM 在分析区域内未返回道路数据，无法进行环境感知；未使用模拟数据替代`。

**修复后（已实测）**
- 高德 geocode 粗粒度结果经 **POI 文本搜索**纠正为：`河南省新乡市牧野区建设东路46号河南师范大学`（GCJ02 `113.915524,35.327753`，2km 缓冲区面积约 12.56 km²）；
- 新增数量由系统按 **`AREA_QUOTA_V1` 区域面积配额法**自动评估：`k = 3`，参数来源 `AUTO_ESTIMATED`，不再询问用户；
- 因为用户明确说“分析…”且新增数量为系统自动评估 → **后端直接开始分析**（同一次 `/agent/chat` / `/agent/chat/stream` 响应返回 `taskCreated`），前端自动进入 `/tasks/:taskId` 任务页，用户无需再点「开始分析」；
- 任务数据全部为 REAL：`PHARMACY_POI` 40（AMap）、`DEMAND_ANCHOR_POI` 79（AMap）、`ROAD` 316（OSM，在线真实 API 兜底）、`WATERWAY` 9（OSM）、`BRIDGE_TUNNEL` 10（OSM）；**无任何 MOCK 数据**；
- 任务 **COMPLETED**（约 25 s，首次含 OSM 在线 API 请求）：现状 800m 欧氏面积覆盖率 82.2%（覆盖 10.33 km² / 未覆盖 2.23 km²）；需求代理覆盖基线 88.7%；候选 64；MCLP 状态 **OPTIMAL**，在自动评估 k=3 下选出 3 家候选（selectedIndices [10,18,39]）。

> 实测任务：API `task_3deed8059f814ac5`、浏览器 UI `task_a715061270184a5d`（见 §4）。

## 2. 自动评估新增数量：`AUTO_ESTIMATED`（`app/agent/facility_count_planner.py`）

### 2.1 规则 `AREA_QUOTA_V1`（确定性，非 LLM）

- 目标新增覆盖配额 = 区域面积 `A` × **45%**
- 单店服务圆面积 = `π × r²`（r = `serviceThresholdMeters`，默认 800m）
- `k = clamp(ceil(0.45 × A / (π × r²)), 1, 12)`
- 版本 `1.0.0`；结果带 `validationMessage` 完整说明依据（区域面积、服务半径、目标配额、原始值、取整/限幅、非用户指定/非 LLM 猜测/非人口最优），并带 `autoRule="AREA_QUOTA_V1"`、`autoRuleVersion="1.0.0"`。
- 例子：2km 地址缓冲区面积 12.56 km²、服务半径 800m → `12.56×0.45÷(π×0.8²)=2.81 → k=3`。
- **边界**：这是规划默认配额（后续 MCLP 在给定 k 下选最优组合），不是通过遍历 k 求全局最优、也不是人口/真实需求模型；用户可显式指定 0–12 家覆盖它。

### 2.2 参数来源与优先级（新增 `ParameterSource.AUTO_ESTIMATED`）

- 优先级：`USER_EXPLICIT > LLM_PARSED > AUTO_ESTIMATED > APPLICATION_DEFAULT`（`SOURCE_PRIORITY` 相应调整为 4/3/2/1）。
- `resolve_parameters(specs, explicit, parsed, defaults=None, *, auto=None)` 新增关键字参数 `auto`；`Strategy.resolve(explicit, parsed, auto=None)` 透传。
- 自动评估**只在用户/LLM 都没给出 `newFacilityCount` 时补缺**（`resolve_parameters` 中 `not count_supplied and not count_valid`）；用户/LLM 给出非法值时仍显式澄清/报错，**不静默覆盖**。
- `validate_parameters` 会把 `AUTO_ESTIMATED` 写进草稿 `draft.parameters`（`value/source`）并用于回复；`buildContext`（前端）只跳过 `APPLICATION_DEFAULT`，所以自动评估值随 `context` 在后续轮次保留。
- **自动评估值进入任务**：
  - 对话 `execute_tools` 将 `AUTO_ESTIMATED` 参数单独放 `autoParameters`；
  - `CreateAnalysisTaskInput.autoParameters` → `TaskService.create_task(..., auto_parameters=...)` → `InMemoryStore._auto_configs`（`get_auto_config`）；
  - 任务图 `resolve_parameters` 读取 `auto` 并传给 `strategy.resolve(explicit, parsed, auto=auto)`；`result.parameters.newFacilityCount.source == "AUTO_ESTIMATED"` 保留来源（已实测）。
  - `TaskService.create_task` 校验 `autoParameters` 未知参数报 `ANALYSIS_CONFIG_INVALID`；优先级低于 USER_EXPLICIT/LLM_PARSED。
- 前端 `ParameterSource`、`SOURCE_TEXT/SOURCE_COLOR` 新增 `AUTO_ESTIMATED`（显示“自动评估·面积配额法”，青色）。

### 2.3 自动开始分析

- 在 `ConversationNodes.resolve_parameters`：若自动评估填充了 `newFacilityCount`，且本轮用户消息包含分析动作词（`分析/评估/选址/覆盖/推荐/测算/规划/看看/帮我`）→ `auto_start_requested=True`。
- `check_clarification`：当 `can_confirm && validation_passed && (confirmation_requested || auto_start_requested)` → 直接 `next_action="execute"`，进入 `plan_capabilities → execute_tools`，同一次请求/流中返回 `taskCreated`；`plannedSkills=["task.create_analysis"]`、`capabilityPlan` 正常生成。
- **不会自动开始的情况**：
  - 用户/LLM 显式给出新增数量（如“推荐 3 家”）→ 仍是原确认流程（需点击开始/确认；既有 E2E/测试保持通过）；
  - 只是手动选区域/绘制区域触发的静默同步消息“使用当前选中的区域”（无分析动作词）→ 自动评估 k 但保留确认卡，不直接建任务；可点开始或快捷“只分析现状”等覆盖；
  - 有澄清/缺区域时优先 `needs_clarification`，不会绕过校验。
- 前端：
  - `parsePrompt` 若普通轮收到 `taskCreated`：写 `latestTask`、`draft.startedTaskId`，对话气泡显示任务创建结果（`chat.addAssistant` kind=result）并保留本轮流式审计信息；
  - `ChatComposer.send()` 在 `parsePrompt` 返回后若 `agent.draft?.startedTaskId` 存在 → `router.push({name:'task', params:{taskId}})` 自动进入任务页；
  - 用户手动输入仍可 `Enter` 发送（阶段 16 后的修复仍保留）；如想查看确认卡再点开始，只需不写分析动作词/显式给出数量。
- 流式 `/agent/chat/stream` 同样适用：`agent_progress` → `agent_result` 中直接带 `taskCreated`；无需第二次确认请求。

## 3. 真实数据的两个修复（不引入 MOCK）

### 3.1 AMap geocode 粗粒度 → POI 文本搜索纠偏（`app/providers/amap/client.py`）

- 之前 `AmapProvider.geocode("河南师范大学")` 直接取高德 geocode 第一条，结果 `level="省"`、`formatted_address="河南省"`，坐标落在省中心附近（错误）。
- 现在 `geocode()` 得到结果后调用 `_refine_coarse_geocode(address, city, result)`：
  - 仅当 geocode 级别为 `省/市/区县/乡镇/开发区` 且地址含具体地物关键词（大学/学院/学校/医院/站/机场/公园/广场/大厦/中心/酒店/小区/社区/村/校区/馆/园/路/街/巷/号/桥/市场/商场/银行）时触发；
  - 调用高德 `/place/text`（`keywords=address, offset=10, page=1, extensions=base`，有 city 时加 city/citylimit），取第一条有合法 location 的 POI（优先名称完全匹配）；重新组装 `pname+cityname+adname+address+name`、adcode、city、district；
  - 返回 `provider="AMAP_POI_TEXT"`、`level="兴趣点（POI 文本搜索纠偏）"`；坐标仍是 GCJ02，由既有 `create_address_buffer` 做专用 GCJ02→WGS84 + UTM 米制缓冲。
  - POI 搜索失败/无结果 → 保留原 geocode 结果并记录日志；纯行政区名（如“南山区”，无具体地物关键词）不改变 geocode 行为。
- 实测：`geocode("河南师范大学")` → `AMAP_POI_TEXT`，`新乡市 牧野区`，`河南省新乡市牧野区建设东路46号河南师范大学`，`113.915524,35.327753`。
- 注意：高德 POI 文本搜索按相关度排序，默认取第一条（主校区）；若用户想去“河南师范大学平原湖校区”需在地址中明确写该校区（该校区有独立 POI，中心约 114.0689,35.2967）。

### 3.2 本地 PBF 外区域：真实 OSM API 0.6 map 在线兜底（`app/providers/osm/client.py`）

- 现有本地 PBF `backend/data/osm/guangdong-261207.osm.pbf` 仅含广东省；河南省无道路 → 以前 `DATA_INSUFFICIENT`。
- 新设置（`Settings`，`.env` 可覆盖）：
  - `OSM_ONLINE_FALLBACK_ENABLED` 默认 `True`（测试 make_settings 默认 False，避免联网）
  - `OSM_ONLINE_API_URL` 默认 `https://api.openstreetmap.org/api/0.6/map`
  - `OSM_ONLINE_TIMEOUT_SECONDS` 默认 `30.0`
  - `OSM_ONLINE_MAX_BBOX_AREA_DEGREES` 默认 `0.2`（平方度；2km 半径约 0.0016）
- 逻辑：
  1. 仍优先读取本地 PBF（广东及小范围正常走本地，零额外网络）；
  2. 仅当本地 roads 要素数为 0 且在线兜底启用时，请求真实 `api.openstreetmap.org/api/0.6/map?bbox=minLon,minLat,maxLon,maxLat`（带 User-Agent，超时）；
  3. 解析 OSM XML：`node` 坐标 + `way` 的 `nd` refs/tags → 与本地 PBF 同 schema 的 `UnifiedDataset`：
     - 道路：带 `highway` 要素（含带 highway 的桥/隧道 way，与 pyrosm highway 过滤一致）；
     - 水系：`waterway` 线 + `natural=water` 闭合面（kind `water_area`/`waterway`）；
     - 桥隧：`bridge`/`tunnel` 标签（排除 `no/false/0`）；
     - ODbL 许可元数据（© OpenStreetMap contributors）；`meta.retrievalMethod="OSM_API_MAP_FALLBACK"`、`bbox`；`raw_reference` 记录 API URL/bbox；`data_mode="REAL"`、`provider="OSM"`；
  4. 同 bbox 内存缓存，避免重复请求公共 API；bbox 面积 > 上限 → 显式 `DATA_PROVIDER_ERROR`（不请求）；HTTP 非 200/XML 解析失败/网络异常 → 保留本地空结果并追加 warning，最终由 `MapDataService` 显式 `DATA_INSUFFICIENT` 失败（**绝不切 MOCK**）；
  5. 在线兜底不计算步行路网连通性诊断（`fetch_walking_network_stats` 仍走本地 PBF；该诊断非阻断，环境摘要会披露不可用）。
- 实测（用户场景）：bbox 区域 OSM API 返回 roads 316 / waterways 9 / bridges+tunnels 10（真实）；任务全部数据集 `dataMode=REAL`、`provider` 为 AMAP/OSM，无 MOCK。
- 限制：依赖公共 OSM API 可用性/限流（无 SLA，遵循其使用政策、带 UA、缓存）；bbox 过大或节点超过 API 上限会显式失败，需缩小范围或本地 PBF 覆盖；覆盖范围外的大型行政区离线不可用。

## 4. 验证（2026-12-17）

```powershell
cd backend
.\.venv\Scripts\python.exe -m ruff check app tests scripts\benchmark.py scripts\eval_agent_live.py
.\.venv\Scripts\python.exe -m pytest tests -q
cd ..\frontend
npm run typecheck && npm run lint && npm test && npm run build
node scripts/e2e-hello.mjs
node scripts/e2e-mock.mjs
node scripts/e2e-chat-regions.mjs
node scripts/e2e-henan-auto.mjs   # 用户原句 REAL 场景
```

- **后端全量：267 passed, 1 skipped, 1448 warnings**（Ruff 通过）。新增/更新测试：
  - `tests/api/test_agent_auto_count.py`（5 项）：规则确定性（12.56 km²/800m→3；上下限）；缺数量自动评估 AUTO_ESTIMATED + 自动开始任务并 COMPLETED、任务结果参数来源保持 AUTO_ESTIMATED、`optimization.k==2`；显式“推荐3家”不被覆盖且仍走确认；无分析动作词只自动评估不自动建任务、确认后仍保留 AUTO_ESTIMATED；河南师范大学原句（fake geocode）走自动开始；
  - `tests/providers/test_osm_amap_real_fallbacks.py`（2 项）：AMap 粗粒度 geocode→POI 文本搜索纠偏（并验证纯行政区不触发）；OSM API XML 解析 roads/waterways/bridges/tunnels、ODbL/retrievalMethod/raw_reference、bbox/UA/缓存、超大 bbox 拒绝；
  - 既有 `test_agent_chat.py`/`test_agent_chat_failures.py` 更新了旧“缺数量澄清”断言为 AUTO_ESTIMATED/自动开始新语义（非法显式半径仍会澄清；澄清轮次上限/手动确认绕过仍测试）。
- **前端**：typecheck 通过、lint 0 warnings、npm test 10 passed、build 通过（770 modules；JS **1,454.06 kB / gzip 495.17 kB**；CSS 66.69 kB / gzip 12.28 kB）。
- **`e2e-hello.mjs` ALL GOOD**（Enter 发送/寒暄回归未受影响）。
- **`e2e-mock.mjs` ALL GOOD**（显式数量的原确认流程保持）：解析 2195ms → 确认卡 → 改半径 1000m → 确认 → `task_5d6576698d654fbd` COMPLETED（16/65/3；LLM_PARSED 3、USER_EXPLICIT 1000）→ 仅现状 `task_d736b58e20d544b3` SKIPPED_COVERAGE_ONLY → 刷新恢复；截图 01–10 刷新。
- **`e2e-chat-regions.mjs` ALL GOOD（已按新行为更新）**：
  - A 地址+3km 分析（未给数量）→ 自动评估 `AUTO_ESTIMATED k=7` + 自动开始（无需确认）→ `task_b9d8cce5b6cf4f44` REAL：ADDRESS_BUFFER 3000m、AUTO_ESTIMATED 7、服务半径 800 APPLICATION_DEFAULT、MCLP OPTIMAL；截图 `21-address-auto-analysis.png`；
  - B 绘制自动同步 → 自动评估 k=1（不追问、不自动建任务，确认卡开始按钮可用；对话框说明自动评估）→ 快捷“只分析现状”覆盖为 `LLM_PARSED 0` → 点击开始 → `task_28686b6cde984bd0`：USER_DRAWING、GCJ02→WGS84、1.36 km²、SKIPPED_COVERAGE_ONLY；截图 `22-drawing-auto-count.png`、`23-drawing-coverage-only-result.png`；
  - C 精确设置选地址+半径 → 自动同步、自动评估 k=2、不自动建任务；截图 16 刷新。
  - 旧截图 11–15 为修复前“缺数量澄清”流程的历史记录，新行为截图用 21–23。
- **`e2e-henan-auto.mjs`（用户原句 REAL 浏览器完整回归）→ ALL GOOD**：
  - 在 `/workspace` 输入“分析河南师范大学附近2km的药店”并按 Enter → **自动跳转 `/tasks/task_a715061270184a5d`**（无需确认）→ REAL 结果：
    - 区域：河南省新乡市牧野区建设东路46号河南师范大学（2km 地址缓冲区，约 12.56 km²）
    - 新增数量：`AUTO_ESTIMATED = 3`
    - 数据：PHARMACY_POI 40/AMAP/REAL、DEMAND_ANCHOR_POI 79/AMAP/REAL、ROAD 316/OSM/REAL、WATERWAY 9/OSM/REAL、BRIDGE_TUNNEL 10/OSM/REAL
    - MCLP：OPTIMAL（k=3，64 候选）
    - 上下文条：`已选区域：河南省新乡市牧野区建设东路46号河南师范大学 · 地址 + 半径 | 半径 800m | 新增 3 家 | REAL`
  - 截图 `24-henan-real-auto.png`。
- API 实测（修复后后端）：同样 prompt `dataMode:"REAL"` → `parseSource=LLM`、`needsClarification=false`、`taskCreated` 直接返回；任务 `task_3deed8059f814ac5` COMPLETED（约 25.3 s 含首次 OSM 在线请求）；结果参数 `newFacilityCount AUTO_ESTIMATED 3`；`effectiveDataMode=REAL`。
- 服务已重启到本阶段：后端 `http://127.0.0.1:8000`、前端 `http://127.0.0.1:5173/workspace`。

## 5. 改动文件（Stage 17）

新增：
- `backend/app/agent/facility_count_planner.py`（AREA_QUOTA_V1 规则）
- `backend/tests/api/test_agent_auto_count.py`（5 项）
- `backend/tests/providers/test_osm_amap_real_fallbacks.py`（2 项）
- `frontend/scripts/e2e-henan-auto.mjs`（用户原句 REAL 回归）
- 截图 `21-address-auto-analysis.png`、`22-drawing-auto-count.png`、`23-drawing-coverage-only-result.png`、`24-henan-real-auto.png`
- `docs/agent-chat-phase17-auto-k-real-data.md`（本文件）

修改：
- `backend/app/domain/enums.py`：`ParameterSource.AUTO_ESTIMATED`
- `backend/app/domain/parameter.py`：优先级（USER_EXPLICIT 4 > LLM_PARSED 3 > AUTO_ESTIMATED 2 > APPLICATION_DEFAULT 1）、`resolve_parameters(..., auto=...)`
- `backend/app/applications/pharmacy/strategy.py`：`resolve(..., auto=None)`
- `backend/app/infrastructure/store.py`：`_auto_configs`/`get_auto_config`/`create_task(auto_config)`
- `backend/app/application/task_service.py`：`create_task(auto_parameters)` 校验并传递
- `backend/app/agent/skills/task_skills.py`：`CreateAnalysisTaskInput.autoParameters`
- `backend/app/agent/conversation/nodes.py`：resolve_parameters AUTO_ESTIMATED + AREA_QUOTA 默认 + auto_start_requested + 自动开始 + autoParameters 透传 + 回复说明 + 纯数量短回答可覆盖 AUTO_ESTIMATED
- `backend/app/agent/conversation/state.py`：`auto_start_requested`
- `backend/app/application/agent_chat_service.py`：initial_state `auto_start_requested=False`
- `backend/app/agent/graph/nodes.py`：任务图 resolve_parameters 带 `auto`；precedence 文案更新
- `backend/app/providers/amap/client.py`：粗粒度 geocode→POI 文本搜索纠偏
- `backend/app/providers/osm/client.py`：真实 OSM API 在线兜底（解析/缓存/bbox 限制/许可/字段）；local error handling
- `backend/app/core/config.py`：OSM 在线兜底配置
- `backend/tests/conftest.py`：测试默认关闭在线 OSM 兜底（避免联网）
- `frontend/src/api/types.ts`、`frontend/src/utils/format.ts`：AUTO_ESTIMATED 类型/标签/颜色
- `frontend/src/stores/agent.ts`：普通轮接受 taskCreated（latestTask/startedTaskId）、消息类型 result
- `frontend/src/components/chat/ChatComposer.vue`：自动开始后自动 router.push 到任务页；保留 Enter 发送
- `frontend/scripts/e2e-chat-regions.mjs`：适配自动评估/自动开始新行为（A/B 分支）
- README / 测试/开发报告：计数 260→267、本阶段说明；截图 01–10、16、21–24

## 6. 已知限制（如实披露）

- `AREA_QUOTA_V1` 是**确定性面积配额默认值**（区域面积×45%÷πr²，向上取整 1–12），不是通过遍历 k 求全局最优，也不是真实人口/需求模型；MCLP 只在给定 k 下选最优站点；可在参数设置中改为 0–12 家覆盖默认。
- 自动开始仅针对“未指定新增数量 → 自动评估 + 消息含分析动作词”的首轮/普通轮；**显式指定数量的请求仍保留确认流程**，仅手动选区域/绘制的静默同步不会自动建任务（保持既有安全与 E2E 流程）。若希望所有“分析…”指令一律无需确认，可进一步调整（会改变既有确认 UX 与测试/E2E）。
- AMap POI 文本纠偏只对含具体地物关键词且 geocode 为粗粒度的地址生效；按高德 POI 相关度取第一条（默认主校区），多校区需在地址中明确校区名；POI 搜索失败会保留原 geocode 结果（不会捏造坐标）。
- OSM 在线兜底依赖公共 `api.openstreetmap.org` 可用性/限流/配额（无 SLA）；仅用于本地 PBF 无道路的 bbox，受 bbox 面积（0.2 平方度）与 OSM API 节点上限约束；不提供在线步行网络诊断；在线失败时显式 `DATA_INSUFFICIENT`/`DATA_PROVIDER_ERROR`，绝不回退 MOCK。
- 其它阶段边界仍适用（单 Worker 内存、事件级流式非 token 级、4 个 task_executor_equivalent 工具等，见 `docs/agent-chat-final-report.md` §5）。
