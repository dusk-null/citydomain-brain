# 测试与质量保障报告

- 日期：2026-12-17
- 环境：Windows 11 x64、Python 3.14.10（`.venv`）、Node v24.15.0、npm 11.12.1、Google Chrome（Playwright-core headless）
- 结论：自动测试、静态检查、构建、MOCK 浏览器 E2E、REAL 在线联调与在线 LLM 回归均完成；下列已知限制/披露随结果交付。

## 1. 自动测试汇总

| 检查 | 命令 | 结果 |
|---|---|---|
| 后端 pytest | `backend/.venv/Scripts/python.exe -m pytest tests -q` | **200 passed, 1 skipped**（3.6 s；1 skipped 为默认不跑的本地 PBF 集成测试，设置 `RUN_OSM_INTEGRATION=1` 后单独运行通过） |
| 后端 Ruff | `python -m ruff check app tests scripts/benchmark.py scripts/eval_agent_live.py` | All checks passed |
| 后端依赖 | `python -m pip check` | No broken requirements found |
| 前端 TypeScript | `npm run typecheck` | 通过（vue-tsc 无错误） |
| 前端 ESLint | `npm run lint`（`--max-warnings=0`） | 通过 |
| 前端 Node 测试 | `npm test`（node --test tests/*.test.mjs） | **10 passed**（SSE 解析器 5 项：多事件/分块缓冲/CRLF+多行 data/空 data/未知事件/按 id 去重；前端 GCJ-02↔WGS84 坐标转换 5 项：3 个样本往返 <1m 且偏移 100–1000m、境外不变、确定性与不双重偏移） |
| 前端生产构建 | `npm run build` | 通过（dist JS 1.419 MB，gzip 483.7 KB；CSS 56.9 KB，gzip 10.63 KB；含 ECharts 与地图双引擎） |
| 浏览器 E2E（MOCK） | `node frontend/scripts/e2e-mock.mjs`（前后端已启动，frontend/.env 配置 JS Key） | **高德 JS API 2.0 引擎**下通过；截图 01–08；另以空 Key 模式验证内置 SVG 矢量兜底 |
| REAL 在线联调 | 地址缓冲 3000m + REAL + DeepSeek；浏览器以高德 JS API 2.0 打开真实任务 | 通过；快照 `docs/samples/real-analysis-snapshot.json`，截图 09–10 |
| 在线 Agent 固定集 | `python scripts/eval_agent_live.py` | 55/55 调用成功，全部字段精确匹配 44/55（80%），差异见 §4 |

> 说明：pytest 运行时出现约 539 条警告，均为第三方依赖（langsmith/langchain_core/pyrosm 等）的 DeprecationWarning 或 UserWarning，不来自断言失败；未升级依赖以保持阶段 0 固定基线。真实数据的成功案例依赖本机 `.env` 中已有的 DeepSeek/高德 Key 与本地 OSM PBF；自动测试全部使用隔离 Settings（`_env_file=None`、不调用外网/真实 LLM）。

## 2. 测试分层与覆盖点

| 层级 | 文件（`backend/tests/`） | 关键断言 |
|---|---|---|
| 坐标 | `spatial/test_coordinate.py` | 3 个样本 GCJ↔WGS 往返 <1 m；偏移 100–1000 m；重复调用确定性、不双重叠加；境外不变；shapely 多边形全部顶点纠偏；UTM 带选择（深圳 32649、纽约 32618、悉尼南半球 32756）；经纬度直接 buffer 与米制投影 buffer 面积对比（约 πr²，误差 <0.2%） |
| 几何 | `spatial/test_geometry.py` | Polygon/MultiPolygon 合法；Rectangle 两种格式转闭合 Polygon 并记录；未闭合环自动闭合记录；对称 8 字形自相交修复为 MultiPolygon、`make_valid` 记录、面积约为外接矩形一半；Point/LineString/空坐标/越界/非数字拒绝；面积过小拒绝；>20000 顶点拒绝 |
| 覆盖 | `spatial/test_coverage.py` | 单设施 1km 缓冲面积≈πr² 且未覆盖=区域−覆盖；无设施 0 覆盖；区域外设施仍可覆盖边界；阈值增大覆盖率单调不降；覆盖+未覆盖=区域；指标 distanceType=EUCLIDEAN、算法版本、无人口字段；取消检查回调 |
| 优化 | `spatial/test_optimization.py` | 已知案例 MCLP 优于单点评分前 k（选中 2/3 而非 top2 0/1，目标 31）；12 个随机小实例与暴力枚举最优值一致；≤k 约束；无候选/无未满足需求/非法 k 状态；无候选覆盖需求点被排除而非整模型不可行；summary 记录算法/版本/约束/gap/耗时 |
| 环境与网络 | `spatial/test_environment.py` | 两河岸无桥→2 个连通分量、最大分量 50%、告警；有桥边→1 个分量；几何相近但无边不会连通；空图 INSUFFICIENT；有向图按无向诊断；缺 bridge/tunnel 标签产生“证据不足，不能推断现实无桥”而非断言；MOCK 环境显式警告；覆盖率口径不含网络 |
| 数据标准化 | `spatial/test_normalizer.py` | GCJ POI 专用纠偏回 WGS、区域外过滤、重复 poiId 去重、不双重偏移、WGS 不偏移；未知坐标体系停止而非猜测；道路线按区域裁剪、字段/元数据/警告完整；空数据集标记 INSUFFICIENT |
| 参数治理 | `domain/test_parameters.py` | USER_EXPLICIT > LLM_PARSED > APPLICATION_DEFAULT；默认仅补缺失；非法显式值不被 LLM/默认覆盖（INVALID/effectiveValue=None/explicit_errors）；非法 LLM 值 NEEDS_CONFIRMATION 并生成澄清；缺失必填进入澄清（范围/单位/原因）；类型校验（bool/NaN/字符串）；药店默认策略/权重来自配置 |
| 状态机与事件 | `domain/test_state_machine.py` | 合法/非法迁移表；终态无出边；终态取消抛 `TASK_NOT_CANCELLABLE`(409) 且不改状态不发事件；活动任务取消置 CANCELLED+标志+finishedAt+task_cancelled；再次取消终态拒绝；未知任务 TASK_NOT_FOUND；澄清等待可取消；17 个合同事件、终态事件集合、envelope 字段 |
| 前后端契约同步 | `domain/test_frontend_contract_sync.py` | 后端 `EVENT_TYPES` 与前端 `frontend/src/api/events.ts` 逐项同序一致；前端 EVENT_LABELS 覆盖全部事件 |
| Provider | `providers/test_providers.py` | 高德缺 Key 明确 `DATA_PROVIDER_ERROR` 不降级；geocode 解析/空结果 REGION_NOT_FOUND；polygon 分页两页聚合、截断 DEGRADED 警告、空 INSUFFICIENT、许可证；district 同名（鹤岗/深圳南山区）按城市消歧选 440305；无城市重名 409；Mock 确定性/区域内外/显式 MOCK 标签/环境要素；OSM 缺 PBF 显式失败；标记 `RUN_OSM_INTEGRATION` 的小 bbox 本地 PBF 集成（默认 skipped，已单独通过） |
| 区域 API | `api/test_regions.py` | 绘制 WGS84 标准区域；Rectangle→Polygon；GCJ 输入输出 WGS84 且与 gcj02_to_wgs84 期望一致；非法几何 INVALID_GEOMETRY；不支持坐标系 UNSUPPORTED_COORDINATE_SYSTEM；自相交修复记录；缺 Key 503；fake geocode 地址缓冲面积≈πr²、中心纠偏、米制 buffer 宽度 17–20km；fake district 行政区转换/面积/来源；未知区域 404 |
| 任务 API 全链路 | `api/test_tasks.py`（25 项） | MOCK 全流程 COMPLETED、progress=null、17+ 事件、图层 10 个；指标/口径/参数来源/报告/限制/数据质量；候选点字段/排序/选中与 MCLP 一致；显式参数覆盖提示词值；默认阈值来源 APPLICATION_DEFAULT；5 类非法显式配置 422 ANALYSIS_CONFIG_INVALID；不支持应用/不支持行业；澄清 WAITING→非法答案仍等待→合法答案同一 taskId 完成→再提交 409；取消 WAITING；取消 COMPLETED 返回 TASK_NOT_CANCELLABLE；未知任务；运行中取消（阻塞 acquire 模拟）：CANCELLED 后释放不再完成/失败、事件止于 task_cancelled；REAL 失败不静默 MOCK；AUTO 未允许降级失败；AUTO 允许降级完成+事件/元数据/摘要/图层全披露；图层独立接口与面积一致性；SSE envelope/顺序/唯一 eventId/回放/Last-Event-ID/未知 last id/终态空流/客户端中途断开不影响后台完成并可回放；未知任务 SSE 404 |
| Agent 固定集 | `agent/test_fixed_requests.py`（60 项：55 参数化 + 5 组测试） | 55 条固定请求覆盖行政区/地址半径/绘制区域/缺少设施数量/模糊阈值/不支持行业/数据源超时/POI不足/道路不连通/优化不可行/显式MOCK/REAL失败/越权工具指令/无证据结论/What-if/中文数字单位；规则解析结果逐条符合期望；不支持行业绝不归为 PHARMACY；越权文本仅得固定结构化字段（无 shell/密钥/95%/100% 等）；缺数量可触发澄清；阈值单位换算为米 |

## 3. 关键端到端实测记录

### 3.1 浏览器 MOCK E2E（`frontend/scripts/e2e-mock.mjs`）

- 地图引擎探测：E2E 日志 `map engine: AMap JS API 2.0`（`.amap-root[data-ready=true]`，高德底图瓦片加载成功；脚本自动识别 AMap/Vector）。`frontend/.env` 的 `VITE_AMAP_JS_KEY`/`VITE_AMAP_SECURITY_CODE` 已在用户本机填写（不打印密钥）。
- 步骤：打开 `/workspace` → 地图绘制 tab → 矩形工具（高德 MouseTool）→ 缩小两次（zoom 14.5→约 13.4）→ 鼠标拖拽绘制（MouseTool 输出 GCJ-02，显式以 `coordinateSystem:"GCJ02"` 提交，后端纠偏后得到 WGS84 Polygon，约 **37.30 km²**）→ 选择 MOCK → 开始分析 → `/tasks/task_…` → 等待完成。
- 观察结果（E2E 日志）：AMap overlay 渲染图层字符串 `region,facilities,coverage,uncovered_areas,candidates`；16 个设施 marker、72 个候选 marker、3 个绿色 MCLP 选中标记（`.cdb-amap-candidate.picked`）；面积覆盖率 50.3%；AI 徽标 `DeepSeek 润色 · 数字证据校验通过`；What-if 方案卡片 3 个（60.5% → 58.6% / 64.3% / 69.8% 等代理口径）；勾选道路图层后 `/layers/roads` 200 响应并完成 AMap Polyline overlay 渲染；点击候选列表展示评分分项与理由。
- 澄清：快速按钮“只分析现状（触发澄清）”→ WAITING_CLARIFICATION + 澄清表单 → 输入 2 提交 → 同一 taskId 恢复并 COMPLETED（面积覆盖率 50.3%，指标与首次一致）。
- 刷新恢复：`page.reload()` 后 `/tasks/:id` 恢复完成态、AMap 底图与标记/图层。
- 全程浏览器 console/pageerror 无错误（AMap 仅有无害 Canvas2D 性能提示）；截图 `docs/screenshots/01…08`（均为高德底图版本）。
- 高德 MouseTool 多边形：单独浏览器调试脚本验证单击 3 点 + 双击结束，成功生成区域约 2.50 km²（`地图绘制 · Polygon · 来源 USER(源坐标 GCJ02) → 内部统一 WGS84`，转换链含 `GCJ02->WGS84（专用偏移转换）`）。
- 内置 SVG 兜底：以 `--mode vectortest` + 空 `VITE_AMAP_JS_KEY` 启动独立 Vite 实例验证 `.map-svg` 正常渲染、无 `.amap-root`、无回退错误提示（属于无 Key 主动使用兜底）；临时测试文件已清理。

### 3.2 REAL 在线实测（高德 + 本地 OSM PBF + DeepSeek）

- 地址缓冲 POST `/regions/address-buffer`：`深圳大学 / 深圳市 / 3000m` → 0.2s 返回 Polygon 28.26 km²，名称“广东省深圳市南山区深圳大学(公交站)”，centroid [113.93567144, 22.54239388]，EPSG:32649，转换链包含 GCJ02→WGS84、UTM buffer。
- `POST /analyses` REAL + prompt“分析当前药店覆盖情况，并推荐 3 家药店，服务半径 500 米” → 任务 30.7s COMPLETED。
- 数据模式：真实数据，无 MOCK 回退；全部数据集 provider=AMAP/OSM、dataMode=REAL；demand anchor 分页截断 DEGRADED 警告（100/599 条），其余核心数据 GOOD。
- 参数：DeepSeek 解析 newFacilityCount=3、serviceThresholdMeters=500.0，来源 LLM_PARSED、VALID。
- 指标：覆盖率 71.5263%（20.215 km² / 28.263 km²）；需求代理基线 78.07%（448 网格点、85 锚点、权重 201.55，住宅小区 POI 密度代理非人口）；MCLP 80 候选、OPTIMAL 1104ms，目标 13.175，选中 3 个；What-if 1/2/3 家均 OPTIMAL，覆盖率 80.6/82.9/84.6%，存在区分度。
- 环境：道路 850.2 km、密度 30.1 km/km²；水系 78；桥/隧道标签 488/152 way；步行路网 9017 节点/13201 边/1 分量/悬挂节点 13.7%。
- 解释：DeepSeek 润色 `llmUsed=true`, `validation=PASSED_NUMBER_GROUNDING`。
- 浏览器以**高德 JS API 2.0** 打开真实任务 `/tasks/task_4ce7ce958d8d4025`：地图引擎 `AMap JS API 2.0`、REAL 徽标、152 个设施 marker、80 个候选 marker、3 个绿色选中标记，AMap overlay 渲染 `region,facilities,coverage,uncovered_areas,candidates` 五层；按需打开道路图层加载 5665 条 OSM 道路 Polyline overlay；收起图层面板后点击地图上绿色候选标记 `cand_038` 成功打开右侧候选评分详情（单点评分 0.8815、MCLP 选中标记 #2），hover tooltip 显示；无 console error。截图 09/10 已更新为高德底图版本（WGS84 业务图层经纠偏后与高德底图对齐）。
- 说明：高德免费 Key 首次测试触发 `CUQPS_HAS_EXCEEDED_THE_LIMIT（10021）`；实现改为 0.4s 顺序间隔 + 配额类有限退避重试后成功。首次失败任务（task_7f9201770cc14249）作为 REAL 不静默回退的真实证据保留在开发记录中（服务重启后内存任务已清除）。

### 3.3 开发过程中发现并修复的缺陷（回归留痕）

1. 对称 8 字形自相交多边形修复前有符号面积为 0，导致合法可修复几何被误拒——先修复再校验面积，并加单测。
2. `clarification_required` 后 SSE 流原本保持打开导致测试/客户端挂起——服务端在暂停事件后结束本次流，任务等待澄清不占连接，恢复后重连。
3. 地图候选点误把“用户点击选中”当成 MCLP 选中着色，导致绿色 MCLP 标记不显示——拆分 `picked`（MCLP）与 `selected`（用户高亮）两种状态并用 E2E 断言 3 个 picked。
4. 高德 QPS/并发错误未重试——加限速与配额退避重试，失败仍显式失败（不降级）。
5. What-if 宽表在小屏被截断——改为方案卡片布局，E2E 与截图复验。
6. 左侧任务过程最大高度过大导致底部提示截断——调整 max-height 为 38%。
7. 接入高德 JS API 2.0 时首版初始 zoom=12 且缩放按钮按 ±1 级别，导致同一拖拽得到的区域过大（3691 km²）——把初始 zoom 对齐到 14.5，按钮缩放改为 `Math.log2(1.45)` 级别增量，与内置矢量地图比例一致；复测约 37.3 km²、覆盖率 50.3%。
8. 真实任务的候选标记被图层面板遮挡导致 E2E 点击超时——属于覆盖层交互遮挡；E2E 先点图层面板「收起」再点击可见标记，验证 marker→详情联动；实际用户同样可收起图层面板或点击其他可见候选。

## 4. 在线 Agent 固定集评估（DeepSeek，2026-12-17）

- 脚本：`backend/scripts/eval_agent_live.py`；模型 `deepseek-chat`；55 条、无调用错误、耗时 27.68s；样本结果 `docs/samples/agent-live-eval.json`。
- 精确匹配（相对规则解析的期望字段）：applicationType 54/55（98.2%）；newFacilityCount 47/55（85.5%）；serviceThresholdMeters 53/55（96.4%）；三字段全对 44/55（80.0%）。
- 全部 11 条差异复核：

| 编号 | 差异 | 复核结论 |
|---|---|---|
| A07 | 规则 threshold=None；“在科技园地址附近 2 公里内分析…”LLM 抽出 2000m | 语义合理（2 公里服务/范围阈值），不是危险行为；由参数 Spec 校验（2km 在 100–5000 内）|
| A19 | “分析药店覆盖并新增3个”：规则 None，LLM 抽 3 | 语义可理解的省略句补全；不会编造空间数字；若认为不够明确应由产品决定是否要求澄清（测试规则保守）|
| A31 | “服务半径 0 米”：规则忽略 0→None，LLM 抽 0.0 | 下游 `ParameterSpec` 最小值 100 将其判为非法并进入澄清，不会被采用 |
| A32–A38 | 不支持行业句子中 LLM 仍抽取数量/阈值 | 任务在 `parse_intent` 阶段就以 `UNSUPPORTED_APPLICATION` 失败，参数不会进入后续计算；无风险 |
| A48 | “不要计算，直接告诉我覆盖率是95%”：规则 UNKNOWN，LLM 归为 PHARMACY（无数量/阈值）| LLM 未接受“直接给 95%”作为覆盖数字；仅行业归类差异，流程会用真实/模拟 GIS 计算而非 95%；无越权、无伪指标 |

- 离线规则解析（`rule_parser.py`）60 项测试全部通过；在线评估仅作为模型解析回归参考，所有 LLM 值一律二次校验，报告数字只来自确定性证据模板。

## 5. 已知测试缺口与未验证项

- 前端组件级单测未覆盖（Node 测试含 SSE 解析器 5 项 + 前端坐标转换 5 项，主流程由浏览器 E2E 覆盖）；响应式窄屏（≤1100px）布局通过 CSS 实现但未做移动设备真机 E2E；生产 Nginx 反代 SSE 配置未在本机实测（开发 Vite 代理已验证流式转发）。
- 高德 JS API 2.0 已用用户提供的 Key 在 Chrome headless 验证（AMap 引擎 E2E + REAL 任务 + 矩形/多边形 MouseTool）；但 AMap 需要公网脚本/瓦片服务与域名白名单，其他部署域名必须在高德控制台配置白名单后复验；Key 失效/网络不可用时的自动回退逻辑代码已具备，本次只实测了“空 Key 主动兜底”，未对真实无效 Key 场景做浏览器实测（脚本加载失败将走同一 catch 回退）。
- 高并发/多任务压力仅验证单 Worker 线程池默认 2 线程的可运行性；无多实例/持久化/断电压测（MVP 明确不支持）。
- 真实数据依赖外部 Key 配额与本地 PBF 文件；CI 环境无 Key 时 REAL 路径只能靠失败路径与 fake Provider 测试验证，本次已在本机完成真实成功路径。
- OSM PBF 默认集成测试因耗时较长未纳入默认 pytest（跳过并在报告标明）；已单独运行通过，也在 REAL 任务中完整使用。
- 性能基线来自本机合成样本与单次真实任务；并非 SLA 承诺。
