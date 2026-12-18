# 阶段 19–23：补齐三项 Agent 缺口

> 用户要求“把这三件事情给我先补了”：
> 1) LLM 自主 tool-calling 循环 + 任务查询/比较类工具；
> 2) 会话/任务/审计持久化，支持重启恢复和多实例；
> 3) 真实需求/可达性数据 + 更合理的优化模型 + Agent 自动评测。
>
> 本文如实记录已实现内容、实测证据和仍未解决的边界。

---

## 一、LLM 自主 tool-calling 多步循环（阶段 21）

### 实现

- 新增 `backend/app/agent/tool_loop.py::AgentToolLoop`：用 `ChatOpenAI.bind_tools(tools)` 进行真正的
  function-calling 循环：
  - LLM 自主输出 0..N 个 tool_calls → 工具执行 → 把结果作为 `ToolMessage` 回灌 → 再调用 LLM 决定下一步 → 最终回答；
  - 最多 `agent_loop_max_steps=6` 次 LLM 步、`agent_max_tool_calls=4` 次工具调用；到达预算显式回灌错误并停止；
  - 工具异常/未注册/预算超限作为 `ToolMessage {ok:false,error}` 回灌，不伪造成功；
  - 每轮 trace 写入 `turnAudit.agentLoop`（steps/toolCalls/status/calls：step/tool/arguments/status/error/elapsedMs/resultPreview + LLM 审计），
    顶层 budget 增加 `loopToolCalls`/`loopSteps`；
  - 只有 `agent_loop_enabled && agent_llm_enabled && deepseek_api_key` 时生效；测试默认关闭（`make_settings`），旧确定性测试保持全部通过。
- 工具（均为现有白名单能力的 Agent 适配层，不改业务真相）：
  1. `analysis_run_workflow`：调用原确定性 LangGraph 工作流（区域解析 Skill/参数治理/自动评估/自动开始/任务创建等），
     返回精简摘要给 LLM（不把大 Geometry 塞进上下文）；同一轮重复调用返回 `alreadyRan`，不重复建任务。
  2. `list_recent_tasks`：读取 SQLite 中最近任务摘要；
  3. `get_task_status`：任务状态/阶段/错误/结果是否就绪/事件数；
  4. `get_task_result_summary`：已完成任务的摘要、区域、参数、覆盖指标、`networkAccessibility`、优化状态、数据集、限制（不返回 GeoJSON）；
  5. `compare_analysis_tasks`：读取 2–5 个任务的结果做确定性对比（区域/覆盖/优化/参数/数据模式）；
  6. `compare_what_if_scenarios`：读取某任务持久化的 What-if 场景对比覆盖提升。
- `AgentChatService` 路由：
  - `_should_use_agent_loop`：分析线索（分析/覆盖/推荐/半径/区域/…）或任务查询线索（任务/结果/对比/比较/方案/进度/状态/…）或草稿短参修改（三家/只分析现状/改成1000米）且非确认请求 → 交给 `_try_agent_loop`；
  - `_try_agent_loop` 同步/流式均支持；`analysis_run_workflow` 工具返回的 pipeline 响应保留原字段，并附加 `turnAudit.agentLoop`；
  - 纯任务查询/比较的最终回答 `parseSource="LLM_AGENT"`，仅作为对话信息；前端 `parsePrompt` 与 `LLM_CHAT/SMALL_TALK` 一样不 applyResponse，不覆盖已有草稿；分析 pipeline 响应仍保留原 `parseSource`（LLM/RULE 等）供前端正常显示区域/参数/任务卡；
  - 循环失败/无结果交回原确定性流程兜底（不因 Agent 层异常丢任务或假成功）；闲聊/元问题仍走阶段 18 的 `ConversationalGate`。
- 明确边界：目前 LLM 直接自主选择的是 **适配层工具**（`analysis_run_workflow` 复合工具 + 任务查询/比较工具）；它不直接拿 coverage/optimization 的原始大数据参数去调用 GIS Skill，而是通过 `analysis_run_workflow` 进入确定性 LangGraph + SkillRegistry。这样既实现真实 tool-calling 循环，又保留已有数据校验/确认/审计/性能边界。任务查询/比较工具是只读 SQLite；分析工具会真实写区域/任务/审计。

### Agent 自动评测（阶段 23）

- 金标集：`backend/eval/agent_loop_golden.json`（7 个 case）：
  `meta_identity`、`meta_capabilities`、`analysis_current_auto`、`analysis_current_explicit`、
  `task_status_query`、`task_compare_whatif`、`task_compare_two`。
- 评测脚本：`backend/scripts/eval_agent_loop.py`（在 backend 目录运行 `.venv/Scripts/python.exe scripts/eval_agent_loop.py`）：
  - 使用真实 DeepSeek Key（缺失时明确 SKIP exit 2，不算 PASS）；
  - 在进程内 TestClient + 空 DATABASE_URL（不污染生产 SQLite）+ `dataMode=MOCK`（只评 Agent 路由/工具循环，不消耗高德/OSM 配额）；
  - 对每个 case 调真实 `/agent/chat`，检查 parseSource、`turnAudit.agentLoop` 的工具序列、工具全成功、
    taskCreated/canConfirm、新数量来源 AUTO_ESTIMATED、无区域解析误报、回复非空；
  - 输出 `backend/eval/agent_loop_eval_report.json`（含每 case 检查明细/耗时/工具调用）；passRate < min（默认 0.8）exit 1。
- **实测结果（2026-12-18，真实 DeepSeek，`deepseek-chat`）**：**7/7 PASS，passRate 1.0，耗时 20.4 s**：
  - `meta_identity` → LLM_CHAT，tools=[]（无工具、无任务、无区域错误）；
  - `meta_capabilities` → LLM_CHAT，tools=[]；
  - `analysis_current_auto` → LLM 自主调 `analysis_run_workflow`（1 次）→ LLM 管线返回任务；
    `task_created` 且任务 COMPLETED、`newFacilityCount.source=AUTO_ESTIMATED`；
  - `analysis_current_explicit` → LLM 自主调 `analysis_run_workflow`（1 次）→ `canConfirm=true` 草稿、不自动建任务；
  - `task_status_query` → LLM 依次调 `list_recent_tasks` → `get_task_result_summary`（并再次查询摘要）→ 基于工具结果回答；
  - `task_compare_whatif` → `list_recent_tasks` → `compare_what_if_scenarios`；
  - `task_compare_two` → `list_recent_tasks` → `compare_analysis_tasks`。
  - 这些 case 证明 LLM 能自主选择工具、观察 ToolMessage 再选下一步、串行调用多个工具；不是预先写死的固定序列。
- 测试补充：`tests/api/test_agent_tool_loop.py`（3 项，离线 stub LLM）：
  - LLM 链式 `list_recent_tasks → get_task_result_summary`（验证 `ToolMessage` 回灌与 trace）；
  - LLM 调 `analysis_run_workflow` 真正创建任务并 COMPLETED（AUTO_ESTIMATED 2）；
  - 查询/比较/What-if 工具读取 SQLite 持久化结果的确定性证据，缺失任务/结果未就绪返回 `ok:false`。
- 局限：评测为 MOCK 数据模式，仅衡量 Agent 路由/工具循环，不代表 GIS/真实数据质量；真实数据由 E2E（`e2e-henan-auto.mjs` 等）单独验证。循环最多 6 步/4 次工具调用（预算可配），复杂任务如需更多步需调整配置并重新评测。

---

## 二、SQLite 持久化、重启恢复、多实例（阶段 19）

### 实现

- 新增 `backend/app/infrastructure/sqlite_store.py::SqliteStore`：
  - WAL + `busy_timeout=30000`；每实例直接读写同一 SQLite 文件（无进程内缓存依赖）；
  - 持久化表：regions、tasks、task_configs(explicit/parsed/auto)、events、results、candidates、layers、audit_logs、agent_sessions；
  - 会话记忆（draft/chatHistory/turnAuditLog/lastTaskId/clarificationFields）统一改由 store 持久化：
    `AgentChatService._get_session/_save_session/_append_chat_history/get_session_audit` 不再用私有 `_sessions` 字典；
  - `mutate_agent_session` 在 SQLite `BEGIN IMMEDIATE` 事务中读-改-写，跨实例可共享草稿/历史/审计。
- 默认配置：`Settings.database_url = sqlite:///backend/data/citydomain.sqlite3`（未设置 `DATABASE_URL` 时）；
  `.env` 或 `DATABASE_URL` 可覆盖；`database_url=""` 显式切回进程内存（测试设置使用空串，旧测试全部使用 InMemoryStore）；
  运行时 SQLite 文件、WAL/SHM 已加入 `.gitignore`，不提交数据库数据。
- 执行器：
  - `TaskExecutor.recover_tasks()`（Container 初始化时调用）：QUEUED 重新提交；RUNNING（上次进程中断）重置为 QUEUED
    （清旧 events/results/candidates/layers、保留配置和 audit）并重新执行；WAITING_CLARIFICATION/终态不动；
  - `store.claim_queued_task(task_id, started_at)`：InMemory 用 RLock，SQLite 用 `BEGIN IMMEDIATE` 原子
    QUEUED→RUNNING；多个实例同时 submit/恢复同一任务时只有一个 claim 成功，避免重复执行；
  - `TaskExecutor._run` 改为先 claim；SSE 轮询 store（SQLite 每次读取），另一实例写入的事件/结果能被当前实例看到；
    cancel 在 SQLite 里读任务状态（跨实例协作取消）；
  - `/health` runtimeLimits 动态：SQLite 时 `taskStore=sqlite`, `restartLosesTasks=false`, `persistentSessions=true`,
    `multiInstanceSafeClaim=true`, `singleWorkerOnly=false`；内存模式仍为旧值（测试默认内存，旧 health 断言通过）。
- 测试 `tests/api/test_persistence.py`（3 项）：
  1. 两个同时运行的 app/TestClient（两个 Container）共享 SQLite：c1 解析草稿/会话，c2 立即读到审计并用该草稿确认创建任务，
     c1 轮询看到 COMPLETED；关闭后全新 app c3 恢复任务/结果/审计/图层/会话草稿，并可再次确认；
  2. 手工留下 RUNNING + 旧 stale result + before_crash audit 的任务，新 app 启动恢复重跑 COMPLETED，
     stale result 被清掉、旧 audit 保留、events 有 task_started/task_completed；
  3. 同任务双 SqliteStore 实例并发 `claim_queued_task` 仅一个成功，重复 claim 均拒绝。
- 明确边界：这是 SQLite 持久化 + 多实例安全 claim/共享读写，不是完整高可用分布式队列：无租约超时回收/队列中间件/Redis；
  若一个实例在任务 RUNNING 中途崩溃，需该实例退出后由新实例启动恢复；同一 SQLite 文件适合单机多进程/多实例共享，
  不适合跨机网络文件系统高并发；SQLite 写入串行吞吐有限。

---

## 三、真实需求/可达性数据 + 更合理优化 + Agent 评测（阶段 22/23）

### 3.1 真实需求锚点：扩大 AMap 居住类 POI 多关键词合并

- `backend/app/applications/pharmacy/config.json`：`demandAnchorKeywords` 从 `["住宅小区"]` 扩为
  `["住宅小区", "住宅区", "公寓"]`；
- `MapDataService._acquire_real`：逐关键词真实调用 AMap POI（仍为 REAL，失败/为空显式 warning，不 MOCK），
  按 `(name, round(lng,6), round(lat,6))` 去重合并为 `DEMAND_ANCHOR_POI`；空/部分失败披露；
- 需求代理标签更新为“真实 AMap 居住类 POI 密度代理（住宅小区/住宅区/公寓等，非人口数据）”。
- 实测河南师范大学原句 REAL 任务：`DEMAND_ANCHOR_POI` 从之前 79 条增至 **175 条真实 AMap 居住类 POI**
  （`PHARMACY_POI=40`, `DEMAND_ANCHOR_POI=175`, `ROAD=316`, `WATERWAY=9`, `BRIDGE_TUNNEL=10`；全部 REAL/AMAP/OSM）。
- 边界：仍是 POI 代理需求，不是人口/购买力/真实消费数据；没有接入需 Key/网络受限的 WorldPop 等人口栅格（本环境 WorldPop 连接被重置，未假装接入）。

### 3.2 真实 OSM 道路网络最短路径可达性

新增 `backend/app/spatial/accessibility/network.py`：
- 把道路 LineString/MultiLineString（WGS84）投影到区域 UTM EPSG（与区域 metric CRS 一致）→ 构无向加权图
  （节点取 0.01m 舍入后的坐标，边权=道路几何长度米）；
- 用 `cKDTree` 将需求网格点/现有药店/候选点吸附到最近道路节点（默认 `max_snap_meters=500`，可配置）；
- 对现有药店、选中候选分别做 Dijkstra cutoff=服务半径（真实道路最短路径长度），计算：
  - `metrics.networkAccessibility`：available/status/method=OSM_ROAD_NETWORK_SHORTEST_PATH/version=1.0.0、
    nodeCount/edgeCount、demandSnappedCount/demandSnapRatio、facilitySnapRatio、candidateSnapRatio、
    baselineNetworkCoverageRatio、selectedNetworkCoverageRatio、selectedAddedRatio、networkImprovement、
    warnings（连通分量/吸附不足/MOCK 等）、note/distanceBasis；
  - 使用真实道路几何但明确不是驾车/步行时间（未建模等级限速、单行、拥堵、红绿灯）；不替换欧氏覆盖率主口径；
  - 主流程异常不影响主任务（辅助指标失败会记录 warning/limitation 并 `available=false`）。
- 河南原句 REAL 任务记录：
  - graph nodes=1394, edges=1673；需求点 208/208 全部吸附；药店 40/40 吸附；
  - 现状网络覆盖率 67.16%；欧氏主解（cand_011,cand_019,cand_040）网络覆盖率 77.49%；
  - 网络状态 DEGRADED（5 个连通分量，最大 1368/1394 节点），已披露。

### 3.3 更合理的优化模型：网络最短路径口径增量 MCLP 辅助模型

- 新增 `build_network_covering_matrix`：把道路网络最短路径≤服务半径作为候选→需求覆盖关系；
- `WorkflowNodes._solve_network_mclp`：
  - 候选池取单点评分前 40 个 + 保证欧氏主解选中候选入池（`candidatePoolLimit=40`，披露）；
  - 需求权重按现状网络覆盖基线置零（只优化现状未覆盖的代理需求增量，与欧氏主解的增量口径一致）；
  - 通过白名单 Skill `optimization.solve_mclp`（Registry 审计 stage `run_optimization_network`）求 k 个网络可达候选；
  - 结果存 `metrics.networkAccessibility.optimization`：
    status/selectedCandidateIds/selectedCount/objectiveValue/candidatePoolCount/baselineNetworkCoverageRatio/
    networkCoverageRatio/networkImprovement/note/model=NETWORK_INCREMENTAL_MCLP_CP_SAT 等；
  - **欧氏主解仍为推荐主解**（保持既有 API/E2E/语义兼容）；网络 MCLP 作为真实可达性辅助对照与备选方案披露。
- 河南原句 REAL 结果：网络 MCLP OPTIMAL，选中 `cand_011,cand_042,cand_045`，网络覆盖率 81.63%（现状 67.16%，提升 14.47 个百分点）；
  欧氏主解 `cand_011,cand_019,cand_040` 网络覆盖率 77.49%（提升 10.34 个百分点）。
  两个模型给出不同的选址组合，说明只按欧氏距离选址会遗漏道路连通性差异；当前结果同时披露两个模型，供决策参考。
- 模型限制：需求权重仍是代理权重；未建模道路等级/单行/拥堵/步行时间/容量/成本/竞争；候选池上限 40（非全部候选）；网络 MCLP 不能替代实地踏勘/商业论证。

### 3.4 Agent 自动评测

- 已在 §一 记录：金标集 7 项真实 LLM 评测 **7/7 PASS**（20.4 s），报告 `backend/eval/agent_loop_eval_report.json`；
- 另有离线 pytest 覆盖工具循环、持久化恢复、网络可达性/网络 MCLP 的确定性证据。

---

## 四、最终验证（2026-12-18）

- 后端 Ruff：通过；全量 pytest：**288 passed, 1 skipped, 1771 warnings**（约 13.8 s）
  - 新增测试：`tests/api/test_persistence.py` 3 项、`tests/api/test_agent_tool_loop.py` 3 项、`tests/spatial/test_network_accessibility.py` 4 项（较上轮 278 增加 10 项）。
- 前端：typecheck 通过、lint 0 warnings、`npm test` 10 passed、build 通过
  （JS **1,454.12 kB / gzip 495.18 kB**；CSS 66.69 kB / gzip 12.28 kB）。
- 真实 LLM Agent 金标集：**7/7 PASS，passRate 1.0**；报告 `backend/eval/agent_loop_eval_report.json`。
- E2E（新后端 SQLite + LLM 工具循环 + 新网络模型，全部 ALL GOOD）：
  - `e2e-hello.mjs`：Enter 寒暄回归通过；
  - `e2e-chat-dialog.mjs`：“你是谁 / 那你能做什么”自然回复通过（截图 25）；
  - `e2e-henan-auto.mjs`：用户原句 REAL `task_a1f8a8da33264959` COMPLETED；区域新乡市河南师范大学主校区 12.56 km²；AUTO_ESTIMATED=3；
    数据集 40 药店 / 175 需求锚点 / 316 道路 / 9 水系 / 10 桥隧（全部 REAL）；欧氏 MCLP OPTIMAL；网络可达性+网络 MCLP 证据已产出（截图 24 更新）；
  - `e2e-mock.mjs`：显式数量确认流程 `task_960f68b3200649a4` COMPLETED（16 设施/65 候选/3 选中，来源 LLM_PARSED 3 + USER_EXPLICIT 1000），
    仅现状 `task_0d28f5bbca174f2d` SKIPPED_COVERAGE_ONLY，刷新恢复通过；
  - `e2e-chat-regions.mjs`：地址 AUTO_ESTIMATED k=7 自动开始 REAL `task_fb4532c937ee4f53`、绘制自动同步+快捷仅现状 `task_7c84d424fb874f36`、精确设置同步通过。
- 运行中服务：后端 `http://127.0.0.1:8000`（最终 job `pwsh-7572079da4634caa`；默认 SQLite `backend/data/citydomain.sqlite3`，`/health` 显示 taskStore=sqlite/restartLosesTasks=false/multiInstanceSafeClaim=true）；前端 Vite `http://127.0.0.1:5173/workspace`（job `pwsh-4ec538e8da0a49e3`）。已真实重启后端验证：`task_a1f8a8da33264959` 仍为 COMPLETED/REAL，结果接口 200 返回同一 taskId。

## 五、本阶段改动文件

新增：
- `backend/app/agent/tool_loop.py`（LLM function-calling 多步循环 + 6 个适配层工具）
- `backend/app/infrastructure/sqlite_store.py`（SQLite 持久化 store）
- `backend/app/spatial/accessibility/__init__.py`、`backend/app/spatial/accessibility/network.py`（道路网络可达性 + 网络覆盖矩阵）
- `backend/tests/api/test_persistence.py`、`backend/tests/api/test_agent_tool_loop.py`、`backend/tests/spatial/test_network_accessibility.py`
- `backend/eval/agent_loop_golden.json`、`backend/eval/agent_loop_eval_report.json`
- `backend/scripts/eval_agent_loop.py`
- `docs/agent-phase19-23-gap-closure.md`（本文件）

修改：
- `backend/app/application/agent_chat_service.py`：LLM 工具循环接入、_should_use_agent_loop/_try_agent_loop/_run_deterministic_chat、会话持久化 store 访问、LLM_AGENT 来源、trace 附加
- `backend/app/infrastructure/container.py`：SQLite/内存 store 选择、启动恢复 recover_tasks、持久化标记
- `backend/app/infrastructure/store.py`：InMemoryStore 补齐 claim_queued_task/list_tasks/requeue_interrupted_task/get_agent_session/mutate_agent_session
- `backend/app/infrastructure/executor.py`：recover_tasks + claim_queued_task 启动领取
- `backend/app/core/config.py`：database_url 默认 SQLite、agent_loop_enabled/agent_loop_max_steps
- `backend/app/main.py`：描述与 health runtimeLimits 动态化（SQLite）
- `backend/app/spatial/demand/proxy.py`、`backend/app/application/map_data_service.py`、`backend/app/applications/pharmacy/config.json`：多关键词真实 AMap 居住类 POI 合并去重与标签
- `backend/app/application/workspace.py`：network_access 工作区字段
- `backend/app/agent/graph/nodes.py`：_compute_network_access、_solve_network_mclp、build_evidence 的 metrics.networkAccessibility/limitations、run_optimization 接入
- `backend/tests/conftest.py`：database_url="" 与 agent_loop_enabled=False 测试默认
- `frontend/src/stores/agent.ts`：`LLM_AGENT` 与 LLM_CHAT/SMALL_TALK 同样仅对话不覆盖草稿
- `.gitignore`：忽略 SQLite 运行时文件
- README / 开发报告 / 测试报告 / 最终报告：计数 278→288、本阶段说明与文档链接
- E2E 截图 01–10、16、20–25 因重跑刷新

## 六、仍未补齐 / 明确边界（不夸大）

- LLM 直接工具循环目前挂接的是 `analysis_run_workflow` 复合工具 + 任务查询/比较工具；原始 GIS 计算 Skill 仍由确定性 LangGraph/TaskExecutor 在复合工具内部调用（不是 LLM 直接给 coverage.euclidean/optimization.solve_mclp 传大参数）。这是有意的安全/性能边界，但若要求“LLM 直接逐一手动调用每个 GIS Skill”，还需进一步把 GIS Skill 适配成工具并做数据/性能治理。
- SQLite 多实例是单机共享文件 + 原子 claim，不是 Redis/消息队列高可用；无租约回收、跨机共享、水平扩展吞吐保证。
- 真实需求仍为 AMap 居住类 POI 代理（已扩为 175 个锚点），不是人口普查/购买力；WorldPop 在环境网络连接被重置，未接入、未伪造。
- 网络可达性为 OSM 道路几何最短路径长度（无等级限速/单行/拥堵/步行时间），有连通分量/吸附缺陷；网络 MCLP 仅辅助对照，候选池 40，主解仍为欧氏 MCLP。
- Agent 评测 MOCK 数据模式只评路由/工具循环/安全披露 7 case，不代表全部真实数据/业务质量；E2E 覆盖真实数据主路径。
- 更早阶段的边界仍在（单机高可用、复杂多轮泛化、其他 4 个 task_executor_equivalent 工具未全部走 Registry 等）。
