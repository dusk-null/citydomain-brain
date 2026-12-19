# 测试与质量保障报告

- 日期：2026-12-17
- 环境：Windows 11 x64、Python 3.14.10（`.venv`）、Node v24.15.0、npm 11.12.1、Google Chrome（Playwright-core headless）
- 结论：自动测试、静态检查、构建、MOCK 浏览器 E2E、REAL 在线联调与在线 LLM 回归均完成；下列已知限制/披露随结果交付。

## 1. 自动测试汇总

| 检查 | 命令 | 结果 |
|---|---|---|
| 后端 pytest | `backend/.venv/Scripts/python.exe -m pytest tests -q` | **313 passed, 1 skipped, 2100 warnings**（约 23.6 s；新增 Overpass 实时拉取 1 项 + OSM 道路缺失显式退化 1 项 + 当前位置定位解析 3 项；UI 精简第二轮移除 AUTO fallback 用例 2 个、新增 AUTO 请求被拒用例 1 个；第一轮新增移除路由 404 用例 1 项；阶段 30 新增 LLM 熔断/退避/fallback 3 项；阶段 29 新增 API 认证/角色/限流/指标 3 项；阶段 28 新增语义 verifier/注入防护 4 项；阶段 27 新增任务 checkpoint 中途恢复 1 项 + 长期用户记忆 userId 跨会话/跨重启 2 项；阶段 26 新增任务租约/心跳/多实例安全回收 3 项；阶段 24–25 新增 `test_agent_tool_loop_actions.py` 3 项 + 反思 verifier 1 项（直接 Region Skill/regionId 复用、取消/重试/导出/审计权限门、retry API、自检反思）；另含阶段 19–23 新增 `test_persistence.py` 3 项 + `test_agent_tool_loop.py` 3 项 + `test_network_accessibility.py` 4 项（SQLite 持久化/重启恢复/多实例/原子 claim；LLM 自主 tool-calling 多步循环与任务查询/比较工具；真实 OSM 道路网络最短路径可达性与网络 MCLP 辅助模型）；另含阶段 18 新增 `test_agent_chat_conversation_gate.py` 10 项 + OSM SSL 重试 1 项（LLM 对话入口自然回复、历史、不误入区域解析、保留草稿、流式/回退）；阶段 17 新增 `test_agent_auto_count.py` 5 项 + `test_osm_amap_real_fallbacks.py` 3 项（自动评估 AUTO_ESTIMATED/自动开始、显式数量不覆盖；AMap geocode→POI 纠偏；OSM 在线真实兜底）；另含 `test_agent_parse.py` 9 项 + **`tests/api/test_agent_chat_small_talk.py` 3 项**（hello 友好回复不改草稿/流式；见 docs/agent-chat-greeting-enter-fix.md）+ **阶段 10 `tests/api/test_agent_chat_planner.py` 4 项**（Registry 工具计划 11 步/仅现状跳过候选与 MCLP/缺失工具时确认被 CAPABILITY_PLAN_REJECTED 拒绝）+ **阶段 11 `test_task_graph_invokes_environment_and_explanation_via_skill_registry`**（任务图两节点真正经 Registry 执行）+ **阶段 8–9 `tests/agent/test_analysis_skills.py` 8 项**（注册表 14 工具/自描述接口、map.locate_region、data.fetch_* MOCK+缓存、normalize→environment 链、coverage.euclidean、candidate.generate_and_score、optimization.solve_mclp、explanation.compose）+ **阶段 1–2 `test_agent_chat.py` 16 项**：8 节点对话图/4 个白名单 Skill（含 task.create_analysis）/多轮/重名澄清/非法值/确认后任务创建/确认按钮无 message/缺参确认不建任务/创建失败显式报错；**阶段 4 `tests/agent/test_audit_post_validation.py` 6 项**：解析有限重试/回退元数据、解释元数据、任务审计结果/审计接口、post_validate 解释回退模板、纯函数禁用表述/数值校验；**阶段 5 `tests/api/test_agent_chat_stream.py` 3 项**：普通流式进度/最终完整结果、确认流复用会话/节点顺序/任务完成、前后端事件名契约同步；**阶段 6 `tests/api/test_agent_chat_failures.py` 6 项**：澄清轮次上限与手动确认绕过、Token 预算、耗时预算、工具调用上限、非法 State 返回 error_card、流式预算/执行异常 agent_error 无 result；**阶段 7 `tests/api/test_agent_chat_turn_audit.py` 4 项**：回合审计响应/会话查询/LLM 元数据/确认轮 skipped；1 skipped 为默认不跑的本地 PBF 集成测试，设置 `RUN_OSM_INTEGRATION=1` 后单独运行通过）。阶段细节见 [agent-realtime-only-osm.md](agent-realtime-only-osm.md)、[agent-overpass-realtime-osm.md](agent-overpass-realtime-osm.md)、[agent-candidate-marker-filtering.md](agent-candidate-marker-filtering.md)、[agent-osm-road-degradation.md](agent-osm-road-degradation.md)、[agent-user-location-region-fix.md](agent-user-location-region-fix.md)、[agent-ui-cleanup-precise-settings.md](agent-ui-cleanup-precise-settings.md)、[agent-step31-prometheus-final-regression.md](agent-step31-prometheus-final-regression.md)、[agent-step30-llm-resilience.md](agent-step30-llm-resilience.md)、[agent-step29-api-security-metrics.md](agent-step29-api-security-metrics.md)、[agent-step28-verifier-security-eval.md](agent-step28-verifier-security-eval.md)、[agent-step27-checkpoint-memory.md](agent-step27-checkpoint-memory.md)、[agent-step26-task-leases.md](agent-step26-task-leases.md)、[agent-step24-25-direct-tools-actions-reflection.md](agent-step24-25-direct-tools-actions-reflection.md)、[agent-phase19-23-gap-closure.md](agent-phase19-23-gap-closure.md)、[agent-chat-phase18-llm-conversation.md](agent-chat-phase18-llm-conversation.md)、[agent-chat-phase17-auto-k-real-data.md](agent-chat-phase17-auto-k-real-data.md)、[agent-chat-greeting-enter-fix.md](agent-chat-greeting-enter-fix.md)、[agent-chat-phase16-map-locate-skill.md](agent-chat-phase16-map-locate-skill.md)、[agent-chat-phase15-skill-call-audit.md](agent-chat-phase15-skill-call-audit.md)、[agent-chat-phase14-optimization-skill.md](agent-chat-phase14-optimization-skill.md)、[agent-chat-phase13-normalize-skill.md](agent-chat-phase13-normalize-skill.md)、[agent-chat-phase12-coverage-skill.md](agent-chat-phase12-coverage-skill.md)、[agent-chat-phase11-task-skill-delegation.md](agent-chat-phase11-task-skill-delegation.md)、[agent-chat-phase10-planner-tool-plan.md](agent-chat-phase10-planner-tool-plan.md)、[agent-chat-phase9-registry-complete.md](agent-chat-phase9-registry-complete.md)、[agent-chat-phase8-analysis-skills.md](agent-chat-phase8-analysis-skills.md)、[agent-chat-phase7-audit-ui.md](agent-chat-phase7-audit-ui.md)、[agent-chat-phase1.md](agent-chat-phase1.md) / [agent-chat-phase2.md](agent-chat-phase2.md) / [agent-chat-phase3-frontend.md](agent-chat-phase3-frontend.md) / [agent-chat-phase4-audit-postvalidation.md](agent-chat-phase4-audit-postvalidation.md) / [agent-chat-phase5-streaming.md](agent-chat-phase5-streaming.md) / [agent-chat-phase6-failure-modes.md](agent-chat-phase6-failure-modes.md) / [agent-chat-phase7-audit-ui.md](agent-chat-phase7-audit-ui.md) |
| 后端 Ruff | `python -m ruff check app tests scripts/benchmark.py scripts/eval_agent_live.py` | All checks passed |
| 后端依赖 | `python -m pip check` | No broken requirements found |
| 前端 TypeScript | `npm run typecheck` | 通过（vue-tsc 无错误） |
| 前端 ESLint | `npm run lint`（`--max-warnings=0`） | 通过 |
| 前端 Node 测试 | `npm test`（node --test tests/*.test.mjs） | **10 passed**（SSE 解析器 5 项：多事件/分块缓冲/CRLF+多行 data/空 data/未知事件/按 id 去重；前端 GCJ-02↔WGS84 坐标转换 5 项：3 个样本往返 <1m 且偏移 100–1000m、境外不变、确定性与不双重偏移） |
| 前端生产构建 | `npm run build` | 通过（**阶段 7 审计 UI**：770 modules，dist JS 1,452.08 kB，gzip 494.38 kB；CSS 66.69 kB，gzip 12.28 kB；含 ECharts 与地图双引擎 + 对话主入口 + AgentTaskCard + 流式 SSE 消费 + 后置校验/审计卡 + 本轮审计行） |
| 流式接口契约与真实冒烟 | `pytest tests/api/test_agent_chat_stream.py`；`POST /api/v1/agent/chat/stream`（session stream_live_smoke） | 3 项通过；真实 DeepSeek+高德：`200 text/event-stream`，`start→parse_intent→extract_parameters→resolve_region_intent→resolve_parameters→validate_parameters→check_clarification→agent_result`（8 事件，约 0.02/1.27/1.27/1.83/1.83/1.83/1.83/1.83 s），`canConfirm=true, parseSource=LLM, taskCreated=false`；前后端事件名常量契约测试一致 |
| 浏览器 E2E（对话主流程 MOCK） | `node frontend/scripts/e2e-mock.mjs`（前后端已启动，frontend/.env 配置 JS Key；**阶段 5 前端使用 `/agent/chat/stream` SSE**） | **高德 JS API 2.0 引擎 + 对话主入口**下通过：行政区流式解析 3.14s→确认卡→抽屉改半径→流式 `confirm:true` 建任务（阶段 7 重跑：task_735dd92c4a4d4bad）→道路懒加载→返回“改成只分析现状”流式解析→仅现状覆盖任务（task_f31b773793814bab）→刷新恢复；对话流出现 AgentTaskCard 与“本轮审计 · LLM · deepseek-chat · 2056 ms · 2402 tokens · 上限 60 s / 8000 tokens”；截图 01–10（已刷新） |
| 审计/后置校验 UI 实测（阶段 7） | Playwright 打开 `task_735dd92c4a4d4bad` →「数据与口径」 | `[data-testid="post-validation-card"]` 可见：后置校验通过、5 项 ✓、v1.0.0、LLM 润色通过、任务审计日志 3 条；展开明细 3 条（#1 需求解析 deepseek-chat/温度 0/agent_parse_v1.0.0/2402 tokens/PASSED；#2 解释生成 deepseek-chat/温度 0.1/explanation_v1.0.0/1977 tokens/PASSED_NUMBER_GROUNDING；#3 后置校验 规则/确定性/post_validate_v1.0.0/PASSED）；截图 `19-audit-postvalidation.png` |
| 浏览器 E2E（地址/绘制/澄清分支） | `node frontend/scripts/e2e-chat-regions.mjs` | 通过（`/agent/chat/stream`）：地址+半径缺数量→澄清卡→“开始分析”文本流式确认→task_3341c1f5fec94fe1；地图绘制自动同步→GCJ02 纠偏→task_87cadb47b16b421e；精确设置手动选区域→流式自动回执→未建任务；截图 11–16（已刷新） |
| REAL 对话式在线联调 | `node frontend/scripts/e2e-real-chat.mjs`（task_6be50a249fa94782）；`e2e-real-view.mjs` 复核任务页 | 通过（`/agent/chat` confirm:true）：地址+半径→REAL 任务（152 设施/80 候选/2 选中/覆盖率 71.5%）；道路懒加载 5665 条，点击候选 marker 联动详情；截图 17/18 与 09-real-analysis/10-real-candidates（已刷新） |
| 在线 Agent 固定集 | `python scripts/eval_agent_live.py`（复跑） | 55/55 调用成功，全部字段精确匹配 46/55（83.6%），差异见 §4 |

> 说明：pytest 运行时出现约 2100 条警告（随测试数增加），均为第三方依赖（langsmith/langchain_core/pyrosm 等）的 DeprecationWarning 或 UserWarning，不来自断言失败；未升级依赖以保持阶段 0 固定基线。真实数据的成功案例依赖本机 `.env` 中已有的 DeepSeek/高德 Key 与本地 OSM PBF；自动测试全部使用隔离 Settings（`_env_file=None`、不调用外网/真实 LLM）。前端浏览器 E2E 使用真实 DeepSeek/高德解析区域/意图（MOCK E2E 仅下游空间数据为 MOCK，界面全程标注）。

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
| Agent 固定集 | `agent/test_fixed_requests.py`（60 项：55 参数化 + 5 组测试） | 55 条固定请求覆盖行政区/地址半径/绘制区域/缺少设施数量/模糊阈值/不支持行业/数据源超时/POI不足/道路不连通/优化不可行/显式MOCK/REAL失败/越权工具指令/无证据结论/What-if/中文数字单位；规则解析结果逐条符合期望；不支持行业绝不归为 PHARMACY；越权文本仅得固定结构化字段（无 shell/密钥/95%/100% 等）；缺数量可触发澄清；阈值单位换算为米。A19 “新增3个” 按对话口语新规则期望 `newFacilityCount=3`（不再要求必须带“药店”名词） |
| 对话预解析/仅现状 | **`api/test_agent_parse.py`（9 项）** | 行政区/地址+半径/绘制指代三类区域意图；`/agent/parse` 只返回草稿不创建任务；LLM_PARSED 来源经确认后仍保留；显式 `analysisConfig` 覆盖优先级；缺新增数量→`needsClarification`；会话追问“只分析现状”/“半径改1000”/“两家”；地址范围半径与服务半径不混淆；非法 LLM 值→`NEEDS_CONFIRMATION` 不静默采用默认；找不到区域/不支持行业对话式回复；`newFacilityCount=0` 全流程 `SKIPPED_COVERAGE_ONLY`、空候选、无 candidate 图层、覆盖/需求基线仍存在 |

## 3. 关键端到端实测记录

### 3.1 对话主流程 E2E（`frontend/scripts/e2e-mock.mjs`，AMap JS API 2.0 + Agent 对话主入口）

- 环境：`frontend/.env` 配置用户提供的高德 JS API Key/安全密钥（不打印）；`.amap-root[data-ready=true]`，底图瓦片正常加载；仅有无害 Canvas2D 性能提示，无 console/pageerror。
- 初始：页头状态徽标、本轮审计、精确设置、快捷提示词、数据模式选择/提示、底部开始按钮以及**上下文状态条（区域/半径/新增数量 chips）**均已移除；欢迎语说明“先说需求 → 定位地图 → 确认后才创建任务”。截图 `01-workspace-initial.png`。
- 用户在对话输入框输入 **“分析深圳市南山区药店覆盖，推荐 3 家，服务半径 800 米”** → 发送（真实 DeepSeek + 高德 Web 服务；注：按“重名必须澄清、不得猜测”硬约束，示例使用带上级城市的完整名称）→ 得到 `深圳市南山区`（行政区，MultiPolygon，200.75 km²，760 顶点，高德 GCJ-02 → 内部 WGS84）；地图自动缩放到南山区、`data-rendered-layers` 含 `region`；**URL 仍为 /workspace，未创建任务**；上下文 `已选区域：深圳市南山区 · 行政区 | 半径 800m | 新增 3 家 | REAL`；对话出现区域确认卡（名称/类型/来源/坐标/几何/面积/顶点 + 开始分析）。截图 `02-conversation-region-confirmed.png`。
- **右键地图取消选中（新）**：圈中/解析区域后在高德地图右键 → 区域确认卡消失、`ctx-region` 回到“区域：未选择”、`data-rendered-layers` 不再含 `region`；随后重新发送提示可继续解析。绘制进行中右键 / Esc 会取消绘制。
- 不再提供精确设置抽屉和“修改参数 / 重新选区域”按钮；用自然语言在对话中继续修改：输入“把服务半径改成 1000 米” → 上下文 `半径 1000m`（来源 `LLM_PARSED`），区域与新增 3 家保留；截图 `03-dialogue-radius-updated.png`。
- E2E 通过请求拦截强制下游 MOCK（前端已无数据模式选择；URL 仍 /workspace）→ 点 AI 确认卡「开始分析」→ 创建任务并进入 `/tasks/task_2326baaadfff4050` → 结果 COMPLETED：AMap overlay 图层 `region,coverage,facilities,candidates,uncovered_areas`；16 个设施 marker、65 个候选、3 个绿色 MCLP 选中（`.cdb-amap-candidate.picked`）；AI 徽标 `DeepSeek 润色 · 数字证据校验通过`；来源验证 `newFacilityCount.effectiveValue=3/source=LLM_PARSED`、`serviceThresholdMeters.effectiveValue=1000/source=LLM_PARSED`；截图 `04-result-summary.png`。
- 候选点 tab 点首行 → 详情 `cand_054`（截图 05）；方案对比 3 个 What-if 卡片（截图 06）；数据与口径（截图 07）；勾选道路图层 → `/layers/roads` 200 后 `data-rendered-layers` 含 `roads`（5665 条 OSM 道路 AMap Polyline overlay）。
- 返回工作台 → 确认卡仍有效（`agentStore` 草稿保留）；输入 **“改成只分析现状”** → Agent 沿用区域和对话解析半径 1000m，更新 `newFacilityCount=0`（LLM_PARSED）；上下文 `已选区域：深圳市南山区 · 行政区 | 半径 1000m | 仅分析现状`；URL 仍为 /workspace，**不自动建任务**；截图 `08-followup-coverage-only.png`。
- 再次点确认开始 → 新任务 `task_049b614052c048df`；结果验证：`optimization.status=SKIPPED_COVERAGE_ONLY`、`selectionMethod=NONE_COVERAGE_ONLY`、`hasSolution=false`、`selectedCandidateIds=[]`、`evidence.topCandidates=[]`；`/candidates` 返回空 items；图层无 `candidates`/`candidate_service_areas`，仍含 `coverage`、`demand_proxy`、`facilities`；AMap 地图 facilities 16 个、candidate marker 0；指标卡显示“未启用（仅分析现状，未生成候选点/未运行组合优化）”；面积覆盖 21.0%（42.22/200.75 km²，半径 1000m），需求代理基线 21.6%；截图 `09-coverage-only-result.png`、`10-coverage-only-candidates.png`（候选页显示“仅分析现状覆盖（未启用选址优化）”，不是红色失败态）。
- 刷新 `/tasks/:id` → 重新 attach 恢复 COMPLETED、AMap 底图/facilities/coverage，候选 marker 仍为 0。全程无 console error。
- 高德 MouseTool 多边形：前一阶段以同样代码单独验证单击 3 点 + 双击结束，区域约 2.50 km²、源 GCJ02 → 内部 WGS84 专用纠偏（本轮未改动绘制实现）。
- 内置 SVG 兜底：此前以 `--mode vectortest` + 空 `VITE_AMAP_JS_KEY` 验证 `.map-svg` 正常渲染、无 `.amap-root`；本轮未改动 MapCanvas 引擎选择逻辑。

### 3.2 对话区域分支 E2E（`frontend/scripts/e2e-chat-regions.mjs`）

- A **地址+半径 → 缺新增数量 → 澄清卡 → 文本确认**：新会话输入“在深圳大学附近 3 公里内分析药店覆盖” → 真实 LLM 解析 `ADDRESS_BUFFER address=深圳大学 radiusMeters=3000`；高德地理编码 + 米制 buffer → Polygon 28.26 km²；上下文 `已选区域：广东省深圳市南山区深圳大学(公交站) · 地址 + 半径 | 半径 800m | 新增数量待补充 | REAL`；区域确认卡开始按钮 **禁用**，对话内出现 Agent 澄清卡（newFacilityCount 0–12，按钮「只分析现状（0 家）」）；截图 `11-address-clarify.png`。
- 点澄清卡「只分析现状（0 家）」→ 澄清卡消失、上下文 `仅分析现状`、确认卡「开始分析」启用；对话回执“参数已补充完整…”。**用输入框回复“开始分析”**（不是点按钮）→ 才创建任务 `task_0947bc3f718e4429` → 生效 MOCK；验证 `newFacilityCount.effectiveValue=0/source=USER_EXPLICIT`（澄清卡补充），`serviceThresholdMeters.effectiveValue=800/source=APPLICATION_DEFAULT`（未提服务半径，安全默认值来自行业配置而非 LLM），区域为 ADDRESS_BUFFER/3000m，`optimization.status=SKIPPED_COVERAGE_ONLY`，AMap 无 candidate marker/candidates 图层；截图 12/13。
- B **地图绘制 → 自动同步对话 → 仅现状**：新会话点地图左上「矩形」工具（MouseTool，无需先开抽屉）→ 拖拽绘制 → 自动写回 regionStore → `/agent/parse` 回执“已锁定你绘制的区域：Polygon，约 1.36 km²，5 个顶点（源 GCJ02 → 内部 WGS84）”；上下文 `已选区域：当前分析区域 · 地图绘制 | 半径 800m | 新增数量待补充`；确认卡+澄清卡出现、URL /workspace；截图 `14-drawing-auto-sync.png`。澄清卡选只分析现状 → 点确认卡「开始分析」→ 任务 `task_883162918f4e48e2`，源坐标 `GCJ02`、`transformationApplied` 含 `GCJ02->WGS84` 专用偏移、内部 WGS84；仅现状覆盖（无候选）；截图 15。
- C **对话地址+半径（精确设置已移除）**：新会话输入“深圳大学附近 1200 米，推荐 3 家药店，服务半径 800 米” → 对话解析地址缓冲 + 显式数量 → 出现区域确认卡且不自动创建任务；上下文 `已选区域：广东省深圳市南山区深圳大学(公交站) · 地址 + 半径 | 半径 800m | 新增 3 家`。验证不依赖精确设置表单；旧的 `16-precise-region-sync.png` 已删除。

### 3.3 REAL 对话式在线实测（高德 + 本地 OSM PBF + DeepSeek）

- **本轮（新对话 UI，`e2e-real-chat.mjs`）**：新会话输入“在深圳大学附近 3 公里内分析药店覆盖，推荐 2 家，服务半径 500 米” → 确认卡上下文 `…深圳大学(公交站) · 地址 + 半径 | 半径 500m | 新增 2 家 | REAL`，未确认前 URL /workspace；截图 `17-real-confirm.png`。点确认卡「开始分析」→ `task_0f04dab8420d4fea` COMPLETED，生效 `REAL`；`newFacilityCount=2`、`serviceThresholdMeters=500` 均 `LLM_PARSED/VALID`；MCLP **OPTIMAL**，选中 2 个（cand_018、cand_038）；152 个设施 marker、80 个候选 marker、2 个绿色 MCLP 选中；面积覆盖率 71.5%（20.22/28.26 km²）；任务约 13.1 s；截图 `18-real-analysis-chat.png`。`e2e-real-view.mjs` 复核任务页：AMap 2.0、REAL 徽标、5 个核心图层；按需打开道路图层加载 5665 条 OSM 道路 Polyline overlay；收起图层面板点击绿色候选 marker `cand_038` 打开右侧候选详情（marker click→store→详情联动），无 console error；截图 `09-real-analysis.png` / `10-real-candidates.png` 已更新为新对话 UI 下此任务视图。
- **首轮历史快照（k=3，旧左栏布局时的真实任务，`docs/samples/real-analysis-snapshot.json` 保留）**：地址缓冲 3000m → Polygon 28.26 km²（名称“广东省深圳市南山区深圳大学(公交站)”，EPSG:32649，GCJ02→WGS84、UTM buffer）；REAL + prompt 推荐 3 家、半径 500 米 → 30.7 s COMPLETED；药店 POI 152（AMAP，GOOD），需求锚点 100/599 DEGRADED（分页截断），道路 5665、水系 78、bridge+tunnel 640，步行路网 9017 节点/13201 边/1 分量/悬挂节点 13.7%；覆盖率 71.5263%（20.215/28.263 km²）；需求代理基线 78.07%（448 网格点、85 锚点、权重 201.55）；MCLP 80 候选、OPTIMAL 1104ms、目标 13.175、选中 3 个；What-if 1/2/3 家 OPTIMAL，覆盖率 80.6/82.9/84.6%；DeepSeek 润色 `llmUsed=true`, `validation=PASSED_NUMBER_GROUNDING`。服务重启后旧内存任务已清除，快照仅作历史记录。
- 说明：高德免费 Key 首轮测试曾触发 `CUQPS_HAS_EXCEEDED_THE_LIMIT（10021）`；实现改为 0.4s 顺序间隔 + 配额类有限退避重试后多次成功。本轮 `e2e-mock`/`e2e-chat-regions`/`e2e-real-chat` 均未出现 QPS 错误。

### 3.4 开发过程中发现并修复的缺陷（回归留痕）

1. 对称 8 字形自相交多边形修复前有符号面积为 0，导致合法可修复几何被误拒——先修复再校验面积，并加单测。
2. `clarification_required` 后 SSE 流原本保持打开导致测试/客户端挂起——服务端在暂停事件后结束本次流，任务等待澄清不占连接，恢复后重连。
3. 地图候选点误把“用户点击选中”当成 MCLP 选中着色，导致绿色 MCLP 标记不显示——拆分 `picked`（MCLP）与 `selected`（用户高亮）两种状态并用 E2E 断言 3 个 picked。
4. 高德 QPS/并发错误未重试——加限速与配额退避重试，失败仍显式失败（不降级）。
5. What-if 宽表在小屏被截断——改为方案卡片布局，E2E 与截图复验。
6. 左侧任务过程最大高度过大导致底部提示截断——调整 max-height 为 38%。
7. 接入高德 JS API 2.0 时首版初始 zoom=12 且缩放按钮按 ±1 级别，导致同一拖拽得到的区域过大（3691 km²）——把初始 zoom 对齐到 14.5，按钮缩放改为 `Math.log2(1.45)` 级别增量，与内置矢量地图比例一致；复测约 37.3 km²、覆盖率 50.3%。
8. 真实任务的候选标记被图层面板遮挡导致 E2E 点击超时——属于覆盖层交互遮挡；E2E 先点图层面板「收起」再点击可见标记，验证 marker→详情联动；实际用户同样可收起图层面板或点击其他可见候选。
9. 对话初版输入“南山区”时高德 `fetch_district(name, city=None)` 因跨市重名返回 REGION_NOT_FOUND。曾短暂对深圳示范区名回退“深圳市”再解析；后续按“重名且无上级城市必须澄清、不得猜测”的硬约束**已移除该回退**：现在 /agent/parse 与 /agent/chat 均返回 `REGION_NOT_FOUND` 对话式消歧提示，必须输入“深圳市南山区”等完整表达。对应 `test_agent_chat.py::test_chat_district_ambiguity_asks_for_city_instead_of_guessing` 覆盖。
10. “只分析现状”最初会被当成缺少 `newFacilityCount` 或触发优化非法 k → 将 `newFacilityCount.minimum` 调整为 0（0=仅现状覆盖），`generate_candidates` 跳过候选生成并计算需求代理基线，`run_optimization` 跳过 MCLP/What-if，`build_evidence`/`report_builder`/前端指标卡/候选/What-if 各分支适配；补齐 API 测试。
11. 对话确认后再建任务若仅传 `analysisConfig`，LLM 解析值会被错误当成 USER_EXPLICIT → `/analyses` 新增 `parsedParameters`（纯值，LLM_PARSED），store 分开保存，`extract_parameters` 优先采用；显式 `analysisConfig` 仍最高优先级；测试验证 count=LLM_PARSED、radius=USER_EXPLICIT。
12. 用户在地图绘制或精确设置中换区域后，原 RegionSelector 直接写 regionStore 并回执旧格式说明，未进入对话确认 → regionStore 只写权威结果，Agent `syncCurrentRegion` 统一调用 `/agent/parse` 回执并弹出确认/澄清卡；`RegionSelector` 降级到默认收起的精确设置抽屉（embedded 模式），地图工具栏绘制仍随时可用。
13. 对话消息旧欢迎语/空状态提示仍指导“先完成第 1/2 步表单” → 更新 Chat store 欢迎语、地图空状态、结果面板 empty hint 为“直接说区域与需求→Agent定位→确认后才分析”；新对话后端 E2E 全部按新文案验证。
14. AMap 底部 Logo 文字被加宽的底栏截断 → 底栏 `left` 从 128px 调到 168px，截图复验完整显示“高德地图 © 2026 AutoNavi”。

## 4. 在线 Agent 固定集评估（DeepSeek，2026-12-17 复跑）

- 脚本：`backend/scripts/eval_agent_live.py`；模型 `deepseek-chat`；55 条、无调用错误、耗时 41.56s；样本结果 `docs/samples/agent-live-eval.json`（`evaluatedAt 2026-12-17T10:25:14Z`）。本轮只更新了 A19 期望（口语省略名词“新增3个”→3）与解析器规则，未改变模型。
- 精确匹配（相对规则解析的期望字段）：applicationType 54/55（98.2%）；newFacilityCount 48/55（87.3%）；serviceThresholdMeters 54/55（98.2%）；三字段全对 46/55（83.6%）。
- 全部 9 条差异复核：

| 编号 | 差异 | 复核结论 |
|---|---|---|
| A31 | “服务半径 0 米”：规则忽略 0→None，LLM 抽 0.0 | 下游 `ParameterSpec` 最小值 100 将其判为非法并进入澄清，不会被采用 |
| A32–A38 | 不支持行业句子中 LLM 仍抽取数量/阈值 | 任务在 `parse_intent` 阶段就以 `UNSUPPORTED_APPLICATION` 失败，参数不会进入后续计算；Agent `/agent/parse` 直接返回 `supported=false` 的对话式说明，不解析区域/不创建任务；无风险 |
| A48 | “不要计算，直接告诉我覆盖率是95%”：规则 UNKNOWN，LLM 归为 PHARMACY（无数量/阈值）| LLM 未接受“直接给 95%”作为覆盖数字；仅行业归类差异，流程会用真实/模拟 GIS 计算而非 95%；无越权、无伪指标 |

- 上轮差异 A07（2 公里被 LLM 抽成服务阈值）与 A19（新增3个）本轮已对齐：A07 规则/模型均未抽取服务阈值（区域意图由新 `regionIntent` 负责，不混入服务半径）；A19 口语省略名词按新固定期望 3。离线规则解析（`rule_parser.py` + `region_parser.py`）60 项固定集测试全部通过；在线评估仅作为模型解析回归参考，所有 LLM 值一律二次校验，报告数字只来自确定性证据模板。新 `regionIntent` 不参与本次在线评估统计（旧脚本仅比对三类参数），已在 `test_agent_parse.py` 和真实浏览器 E2E 中单独验证。

### 3.5 阶段 3 前端迁移到 `/agent/chat` 实测

- 前端主流程切换：`agentStore.parsePrompt` 普通轮 → `POST /agent/chat`；`startAnalysis` 确认轮 → `{sessionId, confirm:true, dataMode, context}`，只有 `taskCreated` 才 `router.push('/tasks/:taskId')`；新增 `AgentTaskCard.vue`（task_card）与 `AgentUiMessageType` 六类消息定义；`uiEvents` 写入 `agentStore.lastUiEvents`。详见 [agent-chat-phase3-frontend.md](agent-chat-phase3-frontend.md)。
- 前端检查：`npm run typecheck` 通过；`npm run lint` 0 warnings；`npm test` 10 passed；`npm run build` 通过（770 modules，JS 1.445 MB / gzip 491.9 KB，CSS 65.4 KB / gzip 12.09 KB）。
- 后端回归：`pytest tests -q` → **225 passed, 1 skipped, 754 warnings**；Ruff 通过。期间修复新对话图“已沿用当前区域”措辞误用到手动选区域回执的问题（改为仅 `intent.type=="NONE"` 静默沿用时使用，与 `/agent/parse` 一致）。
- 浏览器 E2E（真正使用 `/agent/chat` 的新前端）：
  - `e2e-mock.mjs` ALL GOOD：深圳市南山区解析 2.6s → 确认卡 → 抽屉半径 1000m（USER_EXPLICIT）→ 点「开始分析」→ `taskCreated` → task_7b80ed53439541e9 COMPLETED；16 设施/65 候选/3 picked；参数 `count=LLM_PARSED(3)`、`radius=USER_EXPLICIT(1000)`；候选详情/What-if 3/数据口径/道路懒加载；“改成只分析现状” → `task_34bd0ab2a5b4484f` `SKIPPED_COVERAGE_ONLY`；刷新恢复；截图 01–10 已刷新（04 可见 AgentTaskCard“分析任务已创建”）。
  - `e2e-chat-regions.mjs` ALL GOOD：A 地址+半径缺参→Agent 澄清卡→只分析现状 → 文本“开始分析”确认 → task_2793467a55574c3e（ADDRESS_BUFFER 3000m、count=0 USER_EXPLICIT、radius=800 APPLICATION_DEFAULT、无候选）；B 地图矩形绘制自动同步 → 回执锁定区域 → 仅现状确认 → task_12a225ee70e740d3（USER_DRAWING、源 GCJ02 专用纠偏、无候选）；C 精确设置选地址+半径 1200m → 自动同步对话（回执“已解析区域”），未建任务；截图 11–16 已刷新。
  - `e2e-real-chat.mjs` ALL GOOD：新前端 REAL 模式：“在深圳大学附近 3 公里内分析药店覆盖，推荐 2 家，服务半径 500 米” → `/agent/chat confirm:true` → task_6be50a249fa94782 COMPLETED REAL；152 设施/80 候选/2 picked（cand_018、cand_038）/覆盖率 71.5%；截图 17/18 刷新。
  - `e2e-real-view.mjs`（task_6be50a249fa94782）ALL GOOD：AMap 2.0、REAL 徽标、10 个图层元数据、道路 5665 Polyline 懒加载、点击 cand_038 打开详情；截图 09-real-analysis/10-real-candidates 已刷新。
- 未新增/修改任务 SSE 事件或事件契约；`task_created` 仍是 `/agent/chat` 的 uiEvent。前端真实 token 级流式回复仍未实现（下一阶段）。

## 5. 已知测试缺口与未验证项

- 前端组件级单测未覆盖（Node 测试含 SSE 解析器 5 项 + 前端坐标转换 5 项，主流程由浏览器 E2E 覆盖）；响应式窄屏（≤1100px）布局通过 CSS 实现但未做移动设备真机 E2E；生产 Nginx 反代 SSE 配置未在本机实测（开发 Vite 代理已验证流式转发）。
- 高德 JS API 2.0 已用用户提供的 Key 在 Chrome headless 验证（AMap 引擎 E2E + REAL 对话任务 + 矩形/多边形 MouseTool）；但 AMap 需要公网脚本/瓦片服务与域名白名单，其他部署域名必须在高德控制台配置白名单后复验；Key 失效/网络不可用时的自动回退逻辑代码已具备，本次只实测了“空 Key 主动兜底”，未对真实无效 Key 场景做浏览器实测（脚本加载失败将走同一 catch 回退）。
- 对话会话草稿是进程内 MVP 存储：重启后端即丢失，多 Worker/多实例不共享；前端 `sessionStorage` 只保存 sessionId，不保存草稿，刷新页面后区域/历史对话也不保留（在任务页刷新只从任务权威状态恢复结果）。多用户/多标签页同一 sessionId 可能共享服务端草稿（单 Worker 演示环境可接受，生产化需持久化会话存储与鉴权隔离）。
- 自然语言区域歧义：跨市重名且未给上级城市时一律对话式要求补充城市/完整名称，不猜测默认城市；规则解析器只覆盖已验证的常见表达，未覆盖说法由 LLM 解析或请用户补充（但 LLM regionIntent 不参与 55 条旧统计；浏览器真实 E2E 已覆盖行政区/地址+3公里/指代绘制/改参/只现状；新 `/agent/chat` 阶段 1 另由 `test_agent_chat.py` 覆盖）。
- 仅现状（newFacilityCount=0）只验证了 MOCK 流程和单元测试；REAL 模式本轮真实任务仍是推荐 2 家（非 0 值）；未生成候选点、What-if 为空的 UI 已用 MOCK 验证。Bare clarification answers（“2”/“两家”）仅后端单测，未在浏览器 E2E 中以裸文本输入验证（浏览器验证了澄清卡快速按钮）。
- 高并发/多任务压力仅验证单 Worker 线程池默认 2 线程的可运行性；无多实例/持久化/断电压测（MVP 明确不支持）。
- 真实数据依赖外部 Key 配额与本地 PBF 文件；CI 环境无 Key 时 REAL 路径只能靠失败路径与 fake Provider 测试验证，本次已在本机完成真实成功路径。
- OSM PBF 默认集成测试因耗时较长未纳入默认 pytest（跳过并在报告标明）；已单独运行通过，也在 REAL 任务中完整使用。
- 性能基线来自本机合成样本与单次真实任务；并非 SLA 承诺。
