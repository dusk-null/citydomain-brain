# 实现说明与接口补充约定

本文记录 CityDomain Brain V3.0 实现相对原始设计文档（`CityDomain-Brain-V3.0-完整开发文档/`）的**补充字段、扩展枚举、明确化的实现语义与已知偏离**。原始文档仍是需求与验收基线；发生冲突时以更安全、更可追溯的一侧为准并在此披露。

## 1. 版本与环境事实

- 后端：Python 3.14.10 x64 / FastAPI 0.165.2 / Pydantic 2.14.4 / LangGraph 1.2.25 / LangChain 1.5.2 / OR-Tools 9.15.6755 / GeoPandas 1.2.1 / Shapely 2.2.0 / PyProj 3.8.0 / pyrosm 0.29.1（历史阶段依赖；阶段 33 起 OSM Provider 已改为全程实时 Overpass/OSM API，不再读取本地 PBF）。
- 前端：Vue 3.5 / TypeScript 5.9 / Vite 7.3 / Pinia 3 / Vue Router 4 / Axios 1 / ECharts 6 / ESLint 9 + Prettier 3；精确版本见 `frontend/package-lock.json`。
- 依赖锁定：`backend/requirements.txt` 维护直接依赖固定版本，`backend/requirements-lock.txt` 由 `pip freeze` 重新生成；`pip check` 无冲突。

## 2. 统一响应与错误码

- 所有接口（含 `/health`、`/api/v1/ping`）成功均返回 `{success:true, data, requestId}`，失败返回 `{success:false, code, message, details, requestId}`；响应头带 `X-Request-Id`，支持外部传入合法 requestId 回显（便于日志串联）。
- `POST /api/v1/analyses` 返回 **HTTP 202** 和创建时的 `QUEUED` 快照（后台线程可能已经进入 RUNNING，但创建响应契约保持 QUEUED）。
- 在文档建议错误码之外，实现补充了以下明确错误码（`backend/app/core/exceptions.py`）：

| 错误码 | HTTP | 语义 |
|---|---:|---|
| `UNSUPPORTED_APPLICATION` | 422 | `applicationType` 非 PHARMACY，或 userPrompt 明确请求医院/学校/便利店等不支持行业 |
| `CLARIFICATION_NOT_REQUIRED` | 409 | 任务不在 `WAITING_CLARIFICATION` 或没有待澄清字段时提交澄清 |
| `RESULT_NOT_READY` | 409 | 任务尚未完成/失败/取消，结果、候选点或图层尚不可取 |
| `LAYER_NOT_FOUND` | 404 | 图层 ID 不存在 |

- 终态取消固定返回 `TASK_NOT_CANCELLABLE`（409）；成功取消后状态为 `CANCELLED`。全仓不存在 `TASK_NOT_CANCELLED` 这一错误码。
- `/health` 返回版本、Python、非敏感能力布尔值（是否配置 Key）与运行限制（单 Worker、内存任务存储、重启丢失、网络覆盖未启用），不返回任何密钥。

## 3. 区域接口与坐标语义

- 区域输出在文档示例字段之外补充：`coordinateSystem:"WGS84"`、`internalCrs:"EPSG:4326"`、`metricCrs`、`centroid`、`bbox`、`vertexCount`、`transformationApplied`、`repairOperations`、`warnings`、`radiusMeters`、`sourceProvider`、`createdAt`。
- **几何输出的坐标语义统一为 WGS84**（GeoJSON `[longitude, latitude]`）；`sourceCoordinateSystem` / `sourceCrs` 保留原始输入或上游坐标系（AMAP 行政区/地址编码为 `GCJ02`，OSM 为 `WGS84`）。前端与调用方不得把 `sourceCoordinateSystem=GCJ02` 误当作输出几何仍是 GCJ-02。
- `Rectangle` 仅作为输入兼容：后端将其转换为闭合 `Polygon`，记录 `repairOperations:"Rectangle -> Polygon…"`；内部与输出只允许 `Polygon`/`MultiPolygon`。
- 无效自相交几何使用 `make_valid` 修复并把原原因写入 `repairOperations` 与 `warnings`；无法修复、空几何、越界坐标、面积过小（<10 m²）或过大、顶点数超过 20000 均返回 `INVALID_GEOMETRY`。
- 地址 + 半径：高德地理编码（GCJ-02）→ 专用偏移转换 WGS84 → 按点选 UTM 带（深圳一带 EPSG:32649）→ 米制投影中 `buffer(radiusMeters, quad_segs=32)` → 回投 WGS84 标准化；不预生成/缓存区域几何。
- 行政区：高德 `/v3/config/district?extensions=all` 边界 polyline；同名异地（如“南山区”）必须用 `city` 消歧，无法唯一确定时返回 `REGION_NOT_FOUND`（409）并列出候选；多段边界用 `|` 解析为 MultiPolygon。高德 fetch 实测：`深圳市 + 南山区` 匹配 adcode 440305，而非鹤岗市南山区。
- 区域存储为进程内内存；服务重启后 regionId 失效（`REGION_NOT_FOUND`）。

## 4. 数据接入与数据模式语义

### 4.1 REAL / MOCK / AUTO

- `REAL`：只调用真实 Provider。药店 POI、OSM 道路为核心依赖，任一失败即任务 `FAILED`（`DATA_PROVIDER_ERROR` / `DATA_INSUFFICIENT`），`effectiveDataMode=null`，不会发布 `data_mode_fallback` 或 `task_completed`。
- `MOCK`：不调用任何外部数据源；所有数据由确定性 `MockDataProvider` 生成（同区域相同结果），每个数据集 `provider=MOCK`、`dataMode=MOCK`、`qualityStatus=DEGRADED` 且带显式警告；事件、任务、结果、候选点、每个图层都携带 MOCK 标识；总结/解释首句标注模拟数据。
- `AUTO`：先走 REAL 整批获取；只有 `ALLOW_AUTO_MOCK_FALLBACK=true` 才允许降级为整批 MOCK。降级记录 `dataModeFallback={fallbackApplied, requestedDataMode:"AUTO", effectiveDataMode:"MOCK", reason, failedCode, occurredAt}`，依次发布 `data_acquisition_started → data_mode_fallback → data_acquisition_completed … → task_completed`；结果 `dataMode`、`dataQuality.isMock`、限制列表与摘要均披露。未允许降级时任务失败并在错误 details 中说明 `fallbackAllowed=false`。
- 需求锚点 POI（如住宅小区）属于**辅助数据**：REAL 中获取失败或为空只降级为均匀代理网格并写入警告，不切换数据模式；主流程仍全部为真实数据。真实实测中高德住宅小区检索 599 条、上限 4 页返回 100 条，因此标记 `DEGRADED` 并警告分页截断，这是如实披露数据不完整。

### 4.2 高德 Provider

- 阶段 0 探测发现 `/v3/place/text` 会混入同名异地 POI，因此正式实现改用 `/v3/place/polygon` 做矩形 bbox 检索（每页 25 条，按页顺序拉取），再由标准化阶段按真实区域几何 `covers` 精确过滤、按 `poiId` 去重。
- 药店 `AMAP_POI_MAX_PAGES` 默认 10 页；住宅小区需求锚点 `AMAP_DEMAND_POI_MAX_PAGES` 默认 4 页。达到上限且接口报告总数更大时 `qualityStatus=DEGRADED` 并警告“结果可能不完整”，不会把有限分页说成全量。
- 限流：免费 Key 实测出现过 `CUQPS_HAS_EXCEEDED_THE_LIMIT（infocode=10021）`。默认顺序请求间隔 `AMAP_REQUEST_INTERVAL_SECONDS=0.4`（约 2.5 QPS），对 `10004/10019/10020/10021/10022/10023` 做有限指数退避（`AMAP_MAX_RETRIES` 控制次数，默认 2），其余业务错误立即 `DATA_PROVIDER_ERROR`。
- 请求超时 `AMAP_TIMEOUT_SECONDS=15`；对网络/5xx/429 做有限重试；不打印或返回 Key；`raw_reference` 不包含 Key。
- 地理编码 `/geocode/geo` 取首条结果，空结果返回 `REGION_NOT_FOUND`。

### 4.3 OSM Provider 与路网诊断

- 阶段 33 起 OSM Provider 实时拉取：`fetch_bundle` 始终优先 Overpass API（默认 `https://overpass.openstreetmap.fr/api/interpreter`，`OSM_OVERPASS_LIVE`），失败再用 OSM API 0.6 备用，最终空结果走显式道路缺失 degrade；**已删除本地 PBF 文件与 `OSM_PBF_PATH` 配置**。
- 一次 `fetch_bundle` 提取：`highway` 道路、`natural=water` + `waterway` 水系、`bridge` / `tunnel` 标签要素；源坐标 WGS84；ODbL 署名写入每个数据集的 `licenseMetadata`。
- `NETWORK_DIAGNOSTICS_ENABLED=true` 时使用 pyrosm `get_network(network_type="walking")` + `to_graph(networkx)` 做**连通性诊断**：节点/边数、连通分量数、最大分量占比、悬挂节点占比、孤立节点数；真实运行失败仅降级为 `available=false` 警告，不阻断欧氏覆盖主流程。
- **网络距离覆盖没有启用**：能力注册表中 `network_coverage.enabled=false`，并有明确 `disabledReason`。覆盖指标始终是 `distanceType=EUCLIDEAN`；环境摘要与限制中给出“网络覆盖未启用”的显著说明。桥梁/隧道数为 OSM 带标签的 way 数，不是独立座数；缺失标签仅能说明证据不足。

## 5. 覆盖、需求代理、候选点与优化口径

### 5.1 欧氏覆盖

- 在区域 UTM 米制投影下对每家既有药店做服务半径缓冲（`quad_segs=16`，可配置），取并集后与区域求交；未覆盖区 = 区域 − 并集。
- 面积覆盖率 = 覆盖区面积 ÷ 分析区域面积（分母固定为区域；输出 `coveredAreaSquareMeters`、`uncoveredAreaSquareMeters`、`regionAreaSquareMeters`、`areaCoverageRatio`、`metricCrs`、算法名/版本/方法说明）。含 `covered+uncovered≈region` 的一致性设计。
- 不输出任何“真实人口覆盖率”；无可靠人口栅格/统计数据的检查项固定为 `NOT_AVAILABLE`。

### 5.2 需求代理网格

- 在区域内生成自适应间距网格（默认起始 250 m，上限 1800 点，超过自动放大间距，确定性）。每个网格点为 `DemandPoint`（权重、锚点数、WGS84 坐标）。
- 有真实需求锚点 POI（高德“住宅小区”检索，已过滤到区域）时：`weight = 0.25 + 0.75 × 锚点数 / 最大锚点数`，锚点影响半径默认 800 m；`basis=ANCHOR_POI_DENSITY_PROXY`。无锚点或获取失败时退化为均匀权重 `UNIFORM_GRID` 并明确声明“不代表真实人口分布”。
- 代理需求权重为无量纲相对值；结果与 UI 始终标 `isProxy=true`、`notPopulation=true`、`basisLabel` 与限制说明。

### 5.3 候选点与硬约束

- 仅从**现有覆盖未覆盖区**内生成候选（不把已覆盖区域作为新增候选来源）；起点间距自适应：取 `min(candidateGridMeters, max(40m, sqrt(uncoveredArea/maxCandidates)*0.95))`，再按 `maxCandidates`（默认 80）逐步放大/确定性截断，保证有限时间与可复现。候选兜底为最大未覆盖多边形的内部代表点。
- 硬约束：位于未覆盖区域内；排除水体缓冲（默认 30 m）；距最近既有药店不小于 `minDistanceToExistingMeters`（默认 80 m）；数量受 `maxCandidates` 限制。未生成候选时明确警告，不伪造候选。
- 单点评分（默认权重在 `backend/app/applications/pharmacy/config.json`，版本 1.0.0）：`demandDensity 0.45`（半径内全部代理需求权重/候选间最大值归一化）、`coverageGap 0.35`（到最近既有药店距离/(2×阈值) 截断 0–1）、`roadAccessibility 0.20`（exp(−最近道路距离/300 m)）。权重由行业配置注入，不硬编码在 `spatial/`。
- 缺失维度（如无道路数据、所有候选半径内无需求点）标 `available=false`、`weightApplied=0`，仅对有效维度重新归一化，并在候选与结果中披露；绝不把缺失值默认为 0 而不说明。
- 单点评分排序 `rank` 与 MCLP 选中集合严格分开：`selectedByOptimization`、`optimizationRank`（选中集合内的**标记序号，不是优先级**）、`selectionGroup`、`singlePointRank`。

### 5.4 MCLP 与 What-if

- 求解器：Google OR-Tools CP-SAT，`num_search_workers=1`、固定种子、默认时间限制 5 秒。模型：`max Σ w_i y_i`，`y_i ≤ Σ_{j covers i} x_j`，`Σ x_j ≤ k`，`x,y∈{0,1}`；`w_i` 仅取**尚未被既有药店覆盖**的代理需求权重（目标值为新增覆盖权重）。返回状态 `OPTIMAL / FEASIBLE / INFEASIBLE / TIMEOUT / MODEL_INVALID / NO_CANDIDATES / NO_UNMET_DEMAND / INVALID_INPUT` 及目标值、选中索引、耗时、gap、约束记录。
- 仅当状态为 `OPTIMAL` 或 `FEASIBLE` 才输出推荐集合，`selectionMethod="MCLP_CP_SAT"`；`FEASIBLE` 在警告与报告中标明“未证明最优”并给 gap。无可行解时 `selectedCandidateIds=[]`、`selectionMethod` 为 `SINGLE_POINT_SCORE_RANKING_NOT_OPTIMIZED`（或 `NONE_NO_CANDIDATES`），前端/报告明确说明候选列表只是单点评分排序、不得当作推荐方案。
- What-if 默认对 `[1,2,3]` 与本次 `k` 的并集逐一求解，使用同一数据快照、同一需求代理网格、同一候选集、同一服务半径与参数；每案记录 `facilityCount/selectedCandidateIds/status/objectiveValue/newlyCoveredWeight/baselineCoverageRatio/coverageRatioAfter/improvement/solveTimeMs/gap/assumption`。比较的是**代理需求覆盖率**（按权重），不是面积覆盖率或真实人口覆盖率。若 k 大于候选点数，受预算 ≤k 约束可少于 k 个选中，会给出警告。
- 未实现 p-median / p-center（列为后续迭代）。

## 6. Agent 工作流与解释约束

- LangGraph `StateGraph` **17 个节点**：`parse_intent → extract_parameters → resolve_parameters → validate_parameters → check_clarification →(clarify→END | continue)→ plan_capabilities → acquire_region_data → normalize_spatial_data → detect_environment → select_algorithm → run_coverage_analysis → generate_candidates → run_optimization → build_evidence → generate_explanation → post_validate → persist_result`。State 仅存可序列化数据；重几何/中间对象在工作线程 `TaskWorkspace` 中通过引用访问，不进入 State。`post_validate`（阶段 4）对最终证据/报告/解释执行 schema、ParameterSpec 二次校验、数值回查、引用 ID 存在性与禁用表述检查；解释问题回退模板，结构/参数一致性问题显式失败；结果与审计日志见 `docs/agent-chat-phase4-audit-postvalidation.md`。
- Capability Registry 登记名称、版本、输入输出摘要、前置条件、数据依赖、超时、重试、风险等级、权限、启用状态；`network_coverage` 注册但禁用；执行节点在运行前再次检查实际上下文条件。
- DeepSeek 解析：`ChatOpenAI.with_structured_output(ParsedRequest)`，仅输出 applicationType/goal/newFacilityCount/serviceThresholdMeters/unsupportedReason/confidence；LLM 未填的字段用确定性规则补全；未配置 Key / 关闭 / 调用失败时自动回退确定性中文规则解析并在 warnings 标注来源。LLM 输出一律经 `ParameterSpec.validate` 二次校验：LLM 非法值标 `NEEDS_CONFIRMATION` 并进入澄清，不会被默认值覆盖；用户显式非法值在创建/澄清接口直接 422 `ANALYSIS_CONFIG_INVALID`。
- 解释生成：主报告为**确定性证据模板**（`EVIDENCE_TEMPLATE` v1.0.0），所有数字来自结构化指标；可选 DeepSeek 语言润色输出到 `explanation.narration`，通过数字证据校验（正则提取所有数字必须在证据数字集合中）才保留，否则回退模板并记录 `validation=REJECTED_UNGROUNDED_NUMBERS` 或 `FALLBACK_TO_TEMPLATE`。真实任务实测 `llmUsed=true`、`PASSED_NUMBER_GROUNDING`。
- 不支持行业的 userPrompt（明确出现医院/学校/便利店等且无药店关键词）在 `parse_intent` 阶段抛 `UNSUPPORTED_APPLICATION`，任务 `FAILED`，不会运行参数/数据/空间节点。越权提示注入文本只被当作待解析数据，无法访问工具/文件/系统提示。
- 提示注入 / 无证据指令：规则解析器只返回固定结构字段；LLM 提示词明确拒绝越权要求；报告不会引用 LLM 生成的覆盖数字。

## 7. 澄清与恢复、任务状态机与取消

- 任务状态：`QUEUED/RUNNING/WAITING_CLARIFICATION/COMPLETED/FAILED/CANCELLED`，迁移表严格按 02 号文档；终态无出边，取消终态返回 `TASK_NOT_CANCELLABLE`。
- 缺少必填 `newFacilityCount`（无安全默认值）或 LLM 解析值未通过校验时：任务进入 `WAITING_CLARIFICATION`，`clarification={required, message, fields:[{parameterName, question, reason, suggestedValue, minimum, maximum, unit}]}`，发布 `clarification_required` 后本次 SSE 流由服务端结束（避免悬挂连接）；`GET result/candidates/layers/{id}` 返回 `RESULT_NOT_READY`。
- 澄清答案通过 `POST /tasks/{id}/clarifications` 提交：答案来源记 `USER_EXPLICIT`、`userConfirmed=true`；校验未知字段、类型、范围；仍缺失返回 422；合法后同一 `taskId` 以 `QUEUED` 重新入队并由执行器从图起点重新运行（读取合并后的显式配置），**不是 LangGraph interrupt/checkpoint 就地恢复**（MVP 未宣称该项）。事件流继续追加，前端保留已见 eventId 去重。
- 取消：取消 API 在同一存储锁内检查终态并原子置 `CANCELLED`、设协作式标志、写 `finishedAt`、发布 `task_cancelled`；执行器/节点在阶段入口与计算检查点读标志并抛 `TaskCancelledError`，不会覆盖终态、不会再发布后续阶段事件；取消 running 时可能需等当前 Provider/求解调用返回后于下一个检查点停止（不强杀线程）。
- 任务状态为权威来源；前端仅展示服务端状态。`progress` 恒为 `null`，不伪造百分比，用 `currentStage` + 事件表达阶段。

## 7.1 对话式预解析（`POST /api/v1/agent/parse`，不创建任务）

- **目的**：自然语言作为主入口时，在真正创建长耗时任务前完成「解析区域意图 → 解析/定位区域 → 回显参数 → 用户确认」。接口只返回草稿并可能调用 `RegionService` 落库区域，但**绝不创建任务 / 不触发执行器 / 不发任务 SSE**；用户确认后前端才调用 `POST /analyses`。
- **请求**：`{sessionId?, userPrompt, currentRegionId?, context?}`；`context` 可选（前端草稿回传）：`{regionId?, parameters: {name:{value,source}}, clarificationFields?: string[]}`。服务端按 `sessionId` 保存最近草稿（进程内，MVP）；不传 `context` 时沿用服务端草稿，传了 `context` 时以它为最新上下文（如抽屉/澄清卡手动改过的值）。
- **区域意图 `regionIntent`**：`{type: ADMINISTRATIVE|ADDRESS_BUFFER|DRAWING_REFERENCE|NONE, name?, city?, level?, address?, radiusMeters?, confidence}`。LLM `ParsedRequest` 新增该字段（DeepSeek structured output 的 system prompt 明确区分：地址周边的公里数是 `radiusMeters` 区域范围，不是 `serviceThresholdMeters` 药店服务半径）；未配置/失败自动回退确定性规则 `app/agent/region_parser.py`（支持“南山区/深圳市南山区/广东省”“深圳大学附近 3 公里/南山医院周边 1.5km/以…为中心 3000 米”“刚才画的/当前区域/我框的区域”）。LLM 返回有效区域意图优先，否则用规则结果补全。
- **区域解析**：`ADMINISTRATIVE` → `RegionService.create_administrative(name, city, level)`；`ADDRESS_BUFFER` → `RegionService.create_address_buffer(address, city, radiusMeters)`（缺半径不猜，返回 `REGION_RADIUS_REQUIRED` 提示）；`DRAWING_REFERENCE` → 取 `currentRegionId`/草稿 `regionId` 的区域（不存在则 `DRAWING_REGION_MISSING`）；`NONE` → 沿用当前/草稿区域。**行政区重名且未提供上级城市时必须澄清，绝不猜测默认城市**：如“南山区”在高德返回重名/不唯一时直接返回 `regionError{code:"REGION_NOT_FOUND",message}` 并请用户补充完整名称/上级城市（例如“深圳市南山区”）。区域解析失败时返回 HTTP 200 + 对话式 `reply`（便于 Agent 回问），不是 5xx。
- **响应**：`{sessionId, supported, reply, parseSource, warning?, updatedAt, regionIntent, regionResolved?, regionError?, needsRegion, parameters, parameterCatalog, clarifications, needsClarification, canConfirm, draft{regionId,regionIntent,parameters{value,source},updatedAt}}`。`supported=false`（如非药店行业）时不修改已有草稿，`reply` 说明原因。`parameters` 为与任务同构的 `ParameterValue`（`value/source/userConfirmed/validationStatus/effectiveValue/validationMessage`）；`clarifications` 复用 `ClarificationField` 结构；`canConfirm=true` 当且仅当区域已解析且无待澄清项、全部参数 VALID。
- **追问/修改**：同一 `sessionId` + 前端 `context` 保留上一轮区域/参数；本轮自然语言抽取值覆盖同名旧值，未提到的旧值沿用（保留来源）；`"改成只分析现状"` → `newFacilityCount=0`；`"把半径改成1000米"` → `serviceThresholdMeters=1000`；`"推荐 2 家"` → 2；针对缺数量澄清的裸回答如 `"2"` / `"两家"` 也能补 `newFacilityCount`。用户尚未确认时，任何草稿更新都不会创建任务。
- **参数来源在确认后仍保留**：`POST /analyses` 新增可选 `parsedParameters: {name: value}`（对话解析并确认的纯值，`LLM_PARSED`）；`analysisConfig` 继续表示 `USER_EXPLICIT`（抽屉/澄清卡/确认卡手动改过或用户显式输入）。`TaskService.create_task` 将两者分别存入内存 store（`get_parsed_config`）；`extract_parameters` 节点优先采用随任务携带的 `parsedParameters`，再合入对 `userPrompt` 的再次解析（无携带时仍保持原行为）；`resolve_parameters` 仍按 `USER_EXPLICIT > LLM_PARSED > APPLICATION_DEFAULT` 校验/合并，未知 `parsedParameters` 键在创建时 422，解析非法值仍进入 `NEEDS_CONFIRMATION` 澄清，不被默认值覆盖。`APPLICATION_DEFAULT` 不随请求发送，由后端按最新行业配置重算默认值。
- **仅现状（`newFacilityCount=0`）**：`applications/pharmacy/config.json` 中 `newFacilityCount.minimum` 由 1 调整为 0（`0` 表示只分析现状、不推荐新增；1–12 仍为选址推荐预算；缺省仍 `null` → 必须澄清）。`generate_candidates` 对 k=0 仍生成需求代理网格并计算既有药店加权覆盖基线，但跳过候选点生成/单点评分，写入空候选 payload（`selectionMethod:"NONE_COVERAGE_ONLY"`、`optimizationStatus:"SKIPPED_COVERAGE_ONLY"`、`coverageOnly:true`）；`run_optimization` 跳过 MCLP/What-if，仍发 `optimization_completed{skipped:true}`；`build_evidence` 不再要求最优解（`optimization.status=SKIPPED_COVERAGE_ONLY`、`hasSolution=false`、`selectedCandidateIds=[]`、`topCandidates=[]`、算法列表不含评分/优化）；`report_builder` 明确写“仅分析现状…未启用候选点生成、单点评分与 MCLP 组合优化”；图层不创建 `candidates`/`candidate_service_areas`，保留 `region/facilities/coverage/uncovered_areas/demand_proxy` 等；`/candidates` 返回空 items（`NONE_COVERAGE_ONLY`）。前端 `MetricSummary`/`CandidateList`/`WhatIfTable` 对覆盖-only 显示“未启用选址优化/未生成候选点”，不显示红色失败态。
- **前端对话主入口（阶段 3 迁移到 `/api/v1/agent/chat`；阶段 5 起流式 `/api/v1/agent/chat/stream`）**：`src/api/agent.ts` 新增 `chatWithAgent()`（同步兼容）与 `chatWithAgentStream()`（fetch+parseSseBuffer 消费 SSE `agent_progress/agent_result/agent_error`，`AGENT_CHAT_STREAM_EVENTS` 与后端契约测试同步）及 `AgentChatPayload/AgentChatResponse/AgentUiEvent/AgentTaskCreated`、`AgentUiMessageType = user|agent_text|region_card|clarification_card|task_card|error_card`；`stores/agent.ts` 普通轮发送 `POST /agent/chat/stream`（message/dataMode/context），确认轮 `startAnalysis()` 发送 `{sessionId, confirm:true, dataMode, context}` 流式请求，**不再前端拼 `/analyses` 或 analysisConfig/parsedParameters**，只认最终 `agent_result` 的 `resp.taskCreated` 才进入任务路由；`streamNode/streamStage` 记录逐节点进度并显示在 ChatPanel typing 气泡；`applyResponse` 写 `lastUiEvents`（来自 `uiEvents`）与 `latestTask`。消息类型映射：user→chat store 用户气泡；agent_text→assistant 气泡；region_card→`RegionConfirmCard.vue`；clarification_card→`AgentClarificationCard.vue`；task_card→**`AgentTaskCard.vue`**（显示 taskId/状态/数据模式/查看任务链接，`ChatPanel.vue` 嵌入对话流）+ 既有 `TaskProgress.vue`；error_card→assistant error 气泡/错误框。`ChatComposer.vue`（快捷提示词、输入框、数据模式、发送/开始分析）、`ContextStatusBar.vue`（区域/半径/新增/数据模式 chips → 精确设置）、`PreciseSettingsDrawer.vue`（默认收起，`RegionSelector embedded` 三种方式 + 参数/数据模式编辑）保持。`RegionSelector` 仅作为精确设置高级入口；地图左上绘制工具不变。`regionStore` 仍是地图区域真源：`/agent/chat` 返回 `regionResolved` → `regionStore.setCurrent` → `MapCanvas` 合成/更新 region 图层并自动 `fit`（`mapStore.requestFit()`）；手动绘制/抽屉选择 → `WorkspaceView` 监听 `regionStore.current.regionId` → `agentStore.syncCurrentRegion(region)` → `/agent/chat` 回执（绘制显示“已锁定你绘制的区域：…面积…顶点…”）。同区域追问修改参数时通过 `mapStore.requestFit()` 重新定位。详见 `docs/agent-chat-phase3-frontend.md`。

## 8. SSE 契约补充

- 事件 envelope 固定 `{eventId, taskId, eventType, timestamp, data}`；`eventId="evt_"+uuid hex`；17 个注册事件见 `backend/app/domain/events.py`，前端注册表 `frontend/src/api/events.ts` 有后端契约测试逐项比对。
- `GET /tasks/{id}/events` 为 `text/event-stream`，每事件 `id:`、`event:`、`data:` 三行；每 15s 发送 `: keepalive` 注释。支持 `Last-Event-ID` 请求头与 `?lastEventId=` 查询参数回放其后事件；未知 lastEventId 视为从头回放（客户端按 eventId 去重）。
- 流在 `task_completed/task_failed/task_cancelled` 或 `clarification_required` 后结束；若任务已是终态/等待澄清且没有后续事件，流立即正常结束。SSE 仅通知，不承载任务执行；客户端断开由服务端生成器感知并只结束本次推送，后台线程继续（E2E 验证）。
- 前端解析：手写 `parseSseBuffer` 支持任意事件名/多行 data/分块缓冲；对未知 `eventType` 忽略业务处理、记入诊断与 `unknownEvents`，不崩溃；对无效 JSON/缺字段/非本任务事件记诊断并忽略；按 `eventId` 去重（`Set`）。
- 重连：fetch 流异常/结束时进入 `reconnecting`（指数退避 1s/2s/4s/8s/10s 上限），重连前先 `GET /tasks/{id}` 查权威状态；若 COMPLETED 则拉取结果/候选点/图层元数据并按需拉图层，若 WAITING 停止重连，若仍在进行则带 `lastEventId` 重连；前端不因断线将任务标失败。`/workspace` 离开或刷新到 `/tasks/:id` 会重新 attach 并恢复终态任务结果（E2E 验证）。

## 9. 结果、候选点、图层响应字段（在文档示例之外）

- 任务详情 `GET /tasks/{id}` 在文档示例之外返回 `taskId/sessionId/threadId/applicationType/regionId/userPrompt/requestedDataMode/effectiveDataMode/createdAt/updatedAt/startedAt/finishedAt/error/clarification/parameters/dataModeFallback/warnings/currentStage/progress`。
- `GET /result` 返回 `summary/report`（`title/templateVersion/summary/sections/markdown`）、`explanation`（`summary/narration/llmUsed/validation/warning`）、`region`（不含 geometry 的摘要）、`parameters`、`parameterCatalog`、`metrics{coverage,demandProxy,optimization,whatIf}`、`environment`、`dataMode`、`dataQuality`、`datasets`、`algorithms`、`limitations`、`scoring`、`optimization`、`whatIf`、`selectedCandidateIds`、`evidence`。
- 候选点 `GET /candidates`：`coordinateSystem:"WGS84"`、`coordinateSemantic`、`items[]`（`candidateId/longitude/latitude/coordinateSystem/score/rank/singlePointRank/selectionGroup/selectedByOptimization/optimizationRank/scoreBreakdown/estimatedNewDemandWeight/estimatedNewDemandPoints/nearestExistingDistanceMeters/roadDistanceMeters/reasons/limitations`）、`selectionMethod`、`algorithmName/Version`、`optimizationStatus/Summary/Message`、`selectedCandidateIds`、`selectedCount`、`requestedFacilityCount`、`whatIf`、`scoring`、`demandGrid`、`baselineCoverageRatio`、`limitations`。坐标统一 WGS84，而非文档示例中的 GCJ02。
- `GET /layers` 返回 `{taskId,status,items,count}`，每个 meta 含 `layerId/layerType/title/source/featureCount/coordinateSystem/coordinateSemantic/qualityStatus/warnings/dataMode/updatedAt/url` 以及若干类型特有字段（`isProxy/basis/basisLabel/spacingMeters/totalWeight/anchorCount/thresholdMeters/selectionMethod/singlePointRankingOnly/provider/attribution`）。`GET /layers/{layerId}` 返回同 meta + `geojson` FeatureCollection（WGS84）。
- 图层 ID：`region`, `facilities`, `roads`, `waterways`, `bridges`, `coverage`, `uncovered_areas`, `demand_proxy`, `candidates`, 以及条件图层 `candidate_service_areas`（仅当 MCLP 有解时存在）。图层几何数据独立懒加载；`layer_ready` 事件只含 `layerId/layerType/title/featureCount/coordinateSystem/dataMode/url`，不推 GeoJSON。所有图层 meta 带 MOCK 标识当任务生效模式为 MOCK。

## 10. 前端地图双引擎实现（高德 JS API 2.0 + 内置 SVG 兜底）

- 三栏工作台：左侧 **Agent 对话主入口**（上下文状态 chips → 历史消息/区域确认卡/澄清卡 → 任务过程（有任务时）→ 快捷提示词+输入框+数据模式+发送/开始分析 → 默认收起的精确设置抽屉）；中间地图/绘制工具/图层控制/图例/坐标读数；右侧摘要/候选点/方案对比/数据与口径；窄屏（≤1100px）切换标签页布局，地图保留可操作高度。
- Pinia stores：`chat`（消息含 `region`/`clarification` 类型样式）、`agent`（对话草稿/待确认/澄清/精确设置状态）、`region`、`map`、`task`；SSE 用 fetch 流（而非 EventSource）以支持任意事件名与未知事件诊断；Axios 统一封装超时/错误/requestId。旧 `PromptInput.vue` 已移除；`RegionSelector` 仅作为精确设置抽屉内嵌高级入口。
- **对话主入口交互**：发送自然语言只做解析/地图定位/回显（`/agent/parse`），确认卡/输入框「开始分析」或文本“开始分析/确认/执行…”才调用 `/analyses` 并进入任务路由；缺参时显示 `AgentClarificationCard`（不用创建任务即可补充）；用户对区域/参数的抽屉或地图绘制修改自动同步回对话草稿并等待再次确认；“改成只分析现状”保留区域/半径、更新 count=0，确认后产生仅现状覆盖任务。数据模式选择在 composer 行与精确设置抽屉双向绑定。
- **引擎选择（`src/components/map/MapCanvas.vue`）**：`frontend/.env` 配置 `VITE_AMAP_JS_KEY` 与 `VITE_AMAP_SECURITY_CODE` 时先动态加载高德 JS API 2.0（`src/utils/amapLoader.ts`，加载脚本前设置 `window._AMapSecurityConfig.securityJsCode`）；加载成功使用 `AMapMapCanvas.vue`。Key 为空、脚本加载失败、Key/白名单无效或地图初始化异常时自动回退 `VectorMapCanvas.vue`（内置 WGS84 SVG 矢量地图，Web Mercator 投影、无在线底图，业务图层/绘制/图层控制/图例/tooltip/比例尺完整可用），地图顶部显示回退提示，悬停可查看原因。两种引擎均已实测（AMap：真实底图瓦片、矩形/多边形 MouseTool 绘制、图层叠加、候选点 marker 点击联动；Vector：留空 Key 的独立模式验证 `.map-svg` 渲染）。
- **AMap 坐标职责（`src/utils/amapCoords.ts`）**：内部区域/图层/候选点/需求网格均为 WGS84；渲染到高德底图前逐点 WGS84→GCJ-02 专用偏移转换，不调用 `to_crs`、不误标；`AMap.MouseTool` 返回 GCJ-02，绘制区域以 `coordinateSystem:"GCJ02"` 显式提交后端，由后端再次专用纠偏为内部 WGS84；光标读数将高德 GCJ-02 转回 WGS84 展示；`fitBounds` 将区域 WGS84 bbox 转 GCJ-02 后调用 `map.setBounds`。边界端点等控件不会重复施加偏移。
- **AMap 图层/交互实现**：`AMap.Polygon/Polyline` 渲染 region/coverage/uncovered_areas/waterways/roads/bridges/candidate_service_areas；`AMap.Marker` 渲染 facilities 与 candidates（绿色带数字为 MCLP 选中，橙色为未入选，用户点击加蓝环）；`AMap.CircleMarker` 渲染 demand_proxy；按 layerId 维护 overlay 组，支持显示/隐藏、懒加载、数据更新重建；候选 marker 支持悬停 tooltip、点击选中并联动右侧候选详情。真实任务实测 AMap 引擎渲染 152 个设施 marker、80 个候选、3 个 MCLP 选中、5665 条道路 overlay（按需加载）。
- **AMap 绘制**：`AMap.MouseTool` 矩形（按住拖拽释放）与多边形（单击加点、双击结束，至少 3 点）由高德原生交互完成；绘制后取 `getPath()` 的 GCJ-02 坐标闭合为 Polygon 提交后端。已实测：矩形（浏览器 E2E，约 37.30 km²，后端标准化为 WGS84 Polygon）与多边形（约 2.50 km²，sourceCoordinateSystem=GCJ02，转换链含 GCJ02→WGS84 专用偏移）均成功；`Esc`/取消按钮可关闭 MouseTool。
- **Key 配置与安全**：浏览器端使用 `frontend/.env`（已 Git 忽略）的 `VITE_AMAP_JS_KEY`、`VITE_AMAP_SECURITY_CODE`，并在高德控制台为 Web端(JS API) Key 配置域名白名单（本机 `127.0.0.1`/`localhost`，线上实际域名）；`VITE_*` 变量会进入前端构建产物，只允许放公开的 JS API Key 与安全密钥，绝不能放 DeepSeek/高德 Web 服务密钥。服务端 `.env` 的 `AMAP_WEB_SERVICE_KEY` 继续只用于后端数据接入；后端 Settings 中的 `amap_js_key/amap_security_code` 字段保留用于配置兼容，但当前浏览器地图配置来自 `frontend/.env`（未启用后端下发）。
- **测试**：`npm test` 运行 Node 原生 10 项测试（SSE 解析器 5 项 + 前端 GCJ/WGS 坐标转换 5 项）；`frontend/scripts/e2e-mock.mjs`（对话主流程+改参+仅现状+刷新）、`e2e-chat-regions.mjs`（地址+半径澄清卡/“开始分析”文本确认/绘制自动同步/精确设置手动选区域）、可选 `e2e-real-chat.mjs`（REAL 新对话流程）与 `e2e-real-view.mjs`（打开已有 REAL 任务截图）自动识别当前引擎（依赖实时服务/Chrome，不随 `npm test` 自动跑）。阶段 3 前端迁移后上述 E2E 全部在 `/agent/chat` 前端上重跑通过（截图 01–18 刷新）；轮询/依赖真实 Key 与 AMap 配额，按本机实测为准。

## 11. MVP 运行限制与未完成/后续项

- 单进程内存 `InMemoryStore`、内存任务执行器（`ThreadPoolExecutor`，默认 2 线程）、无 Redis/数据库：**只能单 Worker 运行**，进程重启丢失任务/区域/图层/事件/**Agent 会话草稿**；多实例不共享；无任务历史持久化（不提供 `/history`）。生产化需持久化 TaskStore、事件存储、结果存储、会话草稿与独立队列。
- 无用户认证/RBAC/多租户；CORS 允许本地开发源；部署时需置于受信网络/网关后。
- 未实现 p-median/p-center、人口栅格、建筑/用地/规划数据、网络距离覆盖（仅诊断）、实时交通、多行业策略（仅 PHARMACY）。`applications/pharmacy/config.json` 已把药店阈值/权重/标签外置，新增行业需新增策略与配置。**仅现状覆盖（newFacilityCount=0）**：不生成候选点、不做单点评分/组合优化/What-if，结果中优化状态 `SKIPPED_COVERAGE_ONLY`、候选为空；若要推荐，须显式改为 1–12 家重新确认。行政区名称若未给上级城市且跨市重名，会对话式要求用户补充城市/完整名称，绝不猜测默认城市（“深圳市南山区”等完整表达可直接解析）。
- 前端静态资源（含 ECharts 与地图双引擎）打包体积约 1.42 MB（gzip ~484 KB），未做路由级代码分割；真实图层 5665 条道路在 AMap 引擎以 Polyline overlay 懒加载可用（Vector 回退引擎以约 5724 条 SVG path 渲染），超大数据量后续可进一步换矢量瓦片/WebGL。
- 高德 JS API 2.0 依赖浏览器端 Key/安全密钥/域名白名单与公网脚本/瓦片服务；本机已验证，但部署域名变化时必须同步更新白名单；离线/无 Key 时自动回退内置矢量地图（已披露的设计行为，不是失败）。
- 真实数据受外部配额、许可与时效影响：高德 POI 分页上限可能截断，需求锚点可能不完整，OSM 为 Overpass 实时拉取（公共镜像可能限流/延迟；仅解析 way，大湖 relation 可能不完整）；所有限制均在结果 warnings/limitations 中显式可见。
- `/docs`（FastAPI OpenAPI）可直接查看接口 schema；生产部署不启用 `--reload`，Nginx 反代 SSE 必须 `proxy_buffering off`、`proxy_read_timeout` 足够长。
