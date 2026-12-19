# CityDomain Brain 对话式空间分析工作台重构 —— 最终交付总结（阶段 1–16）

> 本文件汇总本次长周期重构的交付状态、最终验证结果与剩余边界。各阶段细节见 `docs/agent-chat-phase1.md` … `docs/agent-chat-phase16-map-locate-skill.md`。

## 1. 交付状态总览

| 阶段 | 提交 | 主要内容 |
|---|---|---|
| 阶段 1 | `b6a2a54` | `POST /api/v1/agent/chat`、最小 LangGraph 对话图、白名单 SkillRegistry、3 个区域 Skill、`uiEvents`、草稿/澄清 |
| 阶段 2a | `a818ead` | 确认后 `task.create_analysis` → `TaskService.create_task`；Planner/execute_tools；`task_created` uiEvent；确认前不建任务 |
| 阶段 3a | `ea0c31e` | 前端迁移到对话接口；六类消息类型、`AgentTaskCard`、`uiEvents`、E2E 与截图 |
| 阶段 4 | `08b8ff9` | 任务审计日志（LLM 原始输出/模型/温度/seed/Prompt 版本/token/校验）、解析有限重试、`post_validate` 节点（含模板回退）、`GET /tasks/{id}/audit` |
| 阶段 5 | `71f2a6c` | `POST /agent/chat/stream` 逐节点 SSE（`agent_progress/agent_result/agent_error`）+ 前端流式消费/进度文案 + 契约测试 |
| 阶段 6 | `09bfb08` | 对话失败模式/预算：澄清轮次、Token、耗时、工具调用上限、非法 State、流式 `agent_error`、`budget` 响应字段 |
| 阶段 7 | `c811251` | 对话回合审计 `turnAudit`、会话 `turnAuditLog` + `GET /agent/sessions/{id}/audit`；前端「后置校验与任务审计」卡 + 对话轮审计行 |
| 阶段 8 | `0d0c040` | Registry 4→12：map.locate_region、data.fetch_*×3、spatial.normalize、coverage.euclidean、environment.detect、explanation.compose；`GET /agent/skills` 自描述 |
| 阶段 9 | `e310286` | Registry 补齐 14/14：candidate.generate_and_score、optimization.solve_mclp |
| 阶段 10 | `ce8065b` | Planner Registry 驱动 11 步工具计划（toolPlan）、缺工具时确认被 `CAPABILITY_PLAN_REJECTED` 拒绝、k=0 跳过候选/MCLP、前端摘要 |
| 阶段 11 | `eb35145` | 任务图 `detect_environment`、`generate_explanation` 两节点真正经 Registry 执行 |
| 阶段 12 | `22cd047` | 任务图 `run_coverage_analysis` 经 Registry 调 `coverage.euclidean`，includeGeometry 重建 `CoverageResult` |
| 阶段 13 | `5d8bd3f` | 任务图 `normalize_spatial_data` 经 Registry 调 `spatial.normalize`，输出重建 `UnifiedDataset` |
| 阶段 14 | `c94dbbe` | 任务图 `run_optimization` 主解/What-if 经 Registry 调 `optimization.solve_mclp`，重建 `McplpSolution` |
| 阶段 15 | `faa3427` | 任务审计追加 `skill_call`（5 个 Registry 节点，失败也记）；前端审计明细展示 SkillRegistry 行 |
| 阶段 16 | `31828ac` | 任务图 `acquire_region_data` 经 Registry 调 `map.locate_region`（center/bbox；失败显式） |
| 最终收尾 | 本次提交 | 全量回归 + REAL/地址/绘制 E2E + 最终交付总结；截图 19 刷新为 REAL 任务 11 条审计 |

更早提交：`8e00081` MVP 初始交付、`a15deaf` 文档截图、`0d8767e` 高德 JS API 2.0、`658534d` 对话主入口前端（当时 `/agent/parse`）。

## 2. 最终架构与行为（已验证）

- **对话入口**：前端主流程 `POST /api/v1/agent/chat/stream`（SSE `agent_progress` 逐节点 → `agent_result` 完整 `AgentChatResponse`；异常 `agent_error`）；同步 `/agent/chat` 保留兼容；旧 `/agent/parse` 仅后端兼容。
- **确认前不创建任务**：普通消息仅解析/区域定位/参数回显/澄清；用户点击开始分析（`confirm:true`）或确认文本且 `validate_parameters` 通过时才进入 `plan_capabilities → execute_tools`。
- **Planner（阶段 10）**：从 14 个白名单工具生成 11 步 `toolPlan`，逐项经 Registry `check`；计划内必需工具缺失/未启用 → `selected=[]`、`CAPABILITY_PLAN_REJECTED`、不建任务；k=0 时 `candidate.generate_and_score`/`optimization.solve_mclp` 标记 skipped。
- **白名单工具（14/14 注册，`GET /agent/skills` 自描述）**：
  - 区域 3：region.resolve_administrative/address_buffer/use_current_drawing
  - 任务 1：task.create_analysis（仅确认后调用 TaskService；实际执行仍为 TaskExecutor 17 节点）
  - 分析 10：map.locate_region、data.fetch_pharmacy_poi/roads/waterways、spatial.normalize、coverage.euclidean、environment.detect、candidate.generate_and_score、optimization.solve_mclp、explanation.compose
- **任务图 Registry 化进展**：6 个任务节点实际经 Registry 调用并写 `skill_call` 审计：
  `acquire_region_data→map.locate_region`、`normalize_spatial_data→spatial.normalize`、`run_coverage_analysis→coverage.euclidean`、`detect_environment→environment.detect`、`run_optimization→optimization.solve_mclp`（主解+What-if）、`generate_explanation→explanation.compose`；加上对话图的 `task.create_analysis` 共 **7/11 个计划步骤真正经 Registry**。其余 4 个 `task_executor_equivalent` 见 §5。
- **LLM 与审计**：DeepSeek 需求解析有限重试（默认 2 次）→ 规则回退；解释润色数字回查；任务审计（`/tasks/{id}/audit`、`result.audit`）含 `llm_parse/llm_explanation/deterministic_validation/skill_call`（典型完整 MOCK/REAL 任务 10–11 条：11 条为 llm_parse + map/spatial/env/coverage/opt×3/explanation skill_call + llm_explanation + post_validate）；会话回合审计 `turnAudit`/`GET /agent/sessions/{id}/audit`（最近 50 轮，内存）。
- **后置校验**：`post_validate` 节点（任务图 17 节点）做 schema、参数二次校验、解释数字回查、引用 ID 存在性、禁用表述；解释类失败回退模板并披露；结构/参数一致性问题显式 `POST_VALIDATION_FAILED`。
- **失败模式/预算**：耗时 `AGENT_TURN_TIMEOUT_SECONDS=60`、Token `AGENT_MAX_TOKENS_PER_TURN=8000`、工具调用 `AGENT_MAX_TOOL_CALLS=4`、澄清轮次 `AGENT_MAX_CLARIFICATION_ROUNDS=6`；同步 `error_card`/流式 `agent_error`；`budget` 摘要随响应；非法 State `AGENT_STATE_INVALID`；确认轮绕过澄清 precheck（可手动补齐后确认）。
- **前端**：左侧对话（流式阶段文案、本轮审计行、AgentTaskCard + Registry 工具计划摘要、区域/澄清卡）、地图区域联动（regionStore→AMap/Vector）、右侧结果（摘要/候选/方案对比/数据与口径）、数据与口径页「后置校验与任务审计」卡（5 项检查、回退提示、审计明细含 SkillRegistry·skill_call 行）；区县重名无上级城市必须澄清，绝不猜默认城市；仅现状 `newFacilityCount=0` 不生成候选/不跑 MCLP/What-if。

## 3. 最终验证（2026-12-17）

| 检查 | 结果 |
|---|---|
| 后端 Ruff | `All checks passed!` |
| 后端全量 pytest | **313 passed, 1 skipped, 2100 warnings**（含阶段 30 LLM 熔断/退避/fallback 3 项 + 阶段 29 API安全/限流/指标 3 项 + 阶段 28 语义 verifier/注入防护 4 项 + 阶段 27 checkpoint 恢复 1 项 + 长期记忆 2 项 + 阶段 26 任务租约/心跳测试 3 项 + 阶段 24–25 `test_agent_tool_loop_actions.py` 3 项 + 反思 verifier 1 项 + 阶段 19–23 `test_persistence.py` 3 项、`test_agent_tool_loop.py` 3 项、`test_network_accessibility.py` 4 项 + 后续修复 `test_agent_chat_small_talk.py` 3 项 + 阶段 17 `test_agent_auto_count.py` 5 项 + `test_osm_amap_real_fallbacks.py` 3 项 + 阶段 18 `test_agent_chat_conversation_gate.py` 10 项；1 skipped 为默认不跑的本地 PBF 集成测试） |
| 前端 typecheck / lint | 通过 / 0 warnings |
| 前端 `npm test` | 10 passed（SSE 解析 5 + GCJ/WGS 5） |
| 前端 `npm run build` | 通过；770 modules；dist JS 1,453.59 kB / gzip 494.95 kB；CSS 66.69 kB / gzip 12.28 kB |
| `e2e-mock.mjs`（阶段 16 后端 + 前端，Chrome/AMap） | **ALL GOOD**；流式解析 2635ms；`task_4eda47a2b3774b0f` COMPLETED（16 设施/65 候选/3 picked；count=LLM_PARSED(3)、radius=USER_EXPLICIT(1000)；What-if 3）；仅现状 `task_06e1667365654158` `SKIPPED_COVERAGE_ONLY`；刷新恢复；截图 01–10 |
| **`e2e-real-chat.mjs`（最终 REAL 复验）** | **ALL GOOD**；`task_f3c66c9aeed14074`，REAL；152 设施/80 候选/2 picked（cand_018、cand_038）/覆盖率 0.715263/OPTIMAL；地址+半径 500m；截图 17/18 刷新 |
| **`e2e-real-view.mjs`** | **ALL GOOD**（task_f3c66c9aeed14074）；AMap 2.0；REAL 徽标；10 个图层元数据；道路懒加载 5665 条；点击 cand_038 详情；截图 09-real-analysis/10-real-candidates 刷新 |
| **`e2e-chat-regions.mjs`** | **ALL GOOD**；A 地址澄清卡→文本确认 `task_1d525709c9114125`（count0 USER_EXPLICIT/radius 默认/无候选）；B 绘制自动同步→`task_e938f9bdd6cf4722`（GCJ02→WGS84、1.36 km²、无候选）；C 精确设置选区域自动回执未建任务；截图 11–16 刷新 |
| 最终审计 UI（REAL 任务 `task_f3c66c9aeed14074`，临时 Playwright 脚本已删除） | ALL GOOD；数据与口径→后置校验与任务审计卡：后置校验通过、5 项 ✓、解释 LLM 润色通过、任务审计日志 **11 条**；展开：`#1 llm_parse`、`#2 map.locate_region`、`#3 spatial.normalize`、`#4 environment.detect`、`#5 coverage.euclidean`、`#6–#8 optimization.solve_mclp`（主解+What-if）、`#9 explanation.compose`、`#10 llm_explanation`、`#11 deterministic_validation`；截图 `19-audit-postvalidation.png` 已刷新 |

最终服务已重启到阶段 16 代码及后续修复：后端 `http://127.0.0.1:8000`，前端 `http://127.0.0.1:5173/workspace`。

> OSM Overpass 实时拉取：本地 PBF 无覆盖时优先 POST Overpass API（默认 openstreetmap.fr 镜像）实时获取道路/水系/桥隧（`OSM_OVERPASS_LIVE`、内存缓存），失败再走 OSM API/显式道路缺失 degrade；新增 provider 测试；后端 **313 passed,1 skipped,2100 warnings**；真实新乡任务 `task_a15d77662fc04f1b` COMPLETED 约17.4s：REAL、ROAD39条/27.12km、WATERWAY4、BRIDGE2、候选22、OPTIMAL、选中 cand_018 `[114.0611881,35.304706]`，无道路/水系缺失告警。详见 [agent-overpass-realtime-osm.md](agent-overpass-realtime-osm.md)。
>
> 候选点合理标注：地图默认只显示 MCLP 选中推荐点（绿色编号）+ 真实药店，其余候选在右侧列表查看/点击高亮；后端 `maxCandidates` 80→24；OSM 水系缺失时用高德公园/湖泊 POI 250m 缓冲近似排除湖面/公园候选（近似非精确，显式 warning/limitation）；旧新乡任务 72 候选/选中 cand_028 湖面 → 新任务 `task_a635463615bf41d8` 20 候选/OPTIMAL/选中 cand_010 于陆地区域；UI 标记=1 picked/2 facilities；全量 312 passed；详见 [agent-candidate-marker-filtering.md](agent-candidate-marker-filtering.md)。
>
> OSM 道路缺失显式退化：新乡 REAL 任务曾因本地 PBF 仅广东 + 在线 OSM API ConnectTimeout 报 DATA_INSUFFICIENT；现道路为空不整体失败，显式 warning 并跳过道路密度/路网/道路评分，继续真实 POI 欧氏覆盖，结果 COMPLETED/REAL/DEGRADED 且 limitations 明示未用 MOCK；在线 OSM 超时 30→12s、重试3→2、失败冷却300s；新增 `test_osm_road_degradation.py`；全量 **312 passed,1 skipped,2100 warnings**；真实复验任务 `task_fc9e34156d9044e3` COMPLETED、OPTIMAL、面积覆盖约56.36%。详见 [agent-osm-road-degradation.md](agent-osm-road-degradation.md)。
>
> 当前位置区域解析修复：新增 USER_LOCATION 意图（前端 geolocation store 共享浏览器 WGS84 坐标并通过 `userLocation` 上送；后端 `region.resolve_user_location` Skill 构造当前位置缓冲区）；无定位返回 LOCATION_REQUIRED，不复用旧会话/默认深圳；“我当前位置1km”解析为范围半径 1000m；新增 `test_agent_user_location.py` 3 项；后端 **311 passed,1 skipped,2092 warnings**；Playwright 新乡定位任务 `task_f95de0fc30fe4bcf` 区域 centroid=[113.926,35.303]、radius=1000、sourceProvider=USER_LOCATION（截图 `00-location-analysis-result.png`）。详见 [agent-user-location-region-fix.md](agent-user-location-region-fix.md)。
>
> UI 精简第二轮（用户验收续）：删除快捷提示词、输入区底部「开始分析」按钮（保留 AI 确认卡按钮；文本确认命令兼容）、REAL 提示/流程提示、上下文数据模式 chip 与前端数据模式选择器；后端移除 AUTO 优先真实与自动降级（REAL/MOCK 保留，AUTO 请求 422）；新增 1 个 AUTO 拒绝用例、移除 2 个 AUTO fallback 用例；后端 **308 passed,1 skipped,2048 warnings**；前端 build JS 1,439.86 kB/gzip 491.12 kB；`e2e-mock.mjs` ALL GOOD（task_2326baaadfff4050 / 仅现状 task_049b614052c048df）。详见 [agent-ui-cleanup-precise-settings.md](agent-ui-cleanup-precise-settings.md)。
>
> UI 精简第一轮（用户验收，见 [agent-ui-cleanup-precise-settings.md](agent-ui-cleanup-precise-settings.md)）：删除前端本轮审计行、等待态只转圈、页头示范场景/MVP内存/后端在线徽标；删除精准设置抽屉/RegionSelector/设置状态与修改/重选按钮；后端删除 `/regions/geocode|administrative|address-buffer`（保留 `/regions/drawing` 与对话 Region Skill）；地图保留浏览/矩形/多边形并支持右键取消选中。后端 **309 passed,1 skipped,2088 warnings**；前端 build JS 1,439.65 kB / gzip 490.76 kB；`e2e-mock.mjs` ALL GOOD（含右键取消选中、对话改半径 LLM_PARSED、任务 task_1051a51c133749f7 / 仅现状 task_7d5f5ed5e5104d6f）。
>
> Agent 升级收尾（阶段 31，见 [agent-step31-prometheus-final-regression.md](agent-step31-prometheus-final-regression.md)）：`GET /metrics/prometheus` Prometheus text exposition（`/metrics` 及子路径在启用 auth 时 admin 角色；LLM failure/success/fallback/circuit_open 指标）；更新安全/指标测试断言；后端 **308 passed,1 skipped,2088 warnings**；真实 LLM 金标 **11/11 PASS，30.94s**；最新服务 E2E：`e2e-hello`/`e2e-mock` ALL GOOD；`e2e-henan-auto` 此次公共 OSM API 3 次 ConnectTimeout 显式 FAILED（task_387ef7dc136c4a15，未回退 MOCK；外部网络问题，此前成功 REAL 记录 task_a1f8a8da33264959 仍在 SQLite）。三步路线收尾；后续仅剩 OAuth/多租户、分布式限流/队列、CI/容器部署、跨厂商 verifier 等生产化增强。
>
> Agent 升级第 3 步续（阶段 30，见 [agent-step30-llm-resilience.md](agent-step30-llm-resilience.md)）：`LLMGuard` 每组件/每模型熔断（closed/open/half-open；阈值3/冷却30s）；`run_with_llm_fallback` 同 provider 可选 `DEEPSEEK_FALLBACK_MODEL`、每模型2次重试+指数退避；接入 ConversationalGate 与 AgentToolLoop，audit fallbackUsed/actual model；`/metrics` 增 `llmCircuit.chatGate/agentLoop` snapshot；新增3项韧性测试；后端 **308 passed,1 skipped,2088 warnings**；真实 LLM 金标 **11/11 PASS，32.11s**。未接入 RequestParser/Explanation/Verifier；未跨厂商路由/告警/CI/部署。
>
> Agent 升级第 3 步续（阶段 29，见 [agent-step29-api-security-metrics.md](agent-step29-api-security-metrics.md)）：可选 API Key/RBAC（`API_AUTH_ENABLED`，read/write/admin 静态 token；Bearer/X-API-Key；`/health` security 字段；前端 `VITE_API_TOKEN`）；进程内滑动窗口限流（默认600/min，429 Retry-After）；`MetricsRegistry` + `GET /metrics`（请求/状态/路径/耗时/鉴权失败/限流 + store/recovery 计数；启用 auth 时 admin）；新增 `test_api_security_metrics.py` 3 项；后端 **305 passed,1 skipped,2088 warnings**；前端 checks/build 通过（JS 1,454.61 kB/gzip 495.41 KB）；真实 LLM 金标 11/11 PASS，32.03s。注意认证默认关闭，生产需显式启用；限流/指标为进程内，未做分布式/告警/LLM熔断。
>
> Agent 升级第 3 步（阶段 28，见 [agent-step28-verifier-security-eval.md](agent-step28-verifier-security-eval.md)）：① `AnswerVerifier` 独立 LLM 语义校验（只依据 tool evidence；REJECTED→注入反思→最多2次，二次拒绝安全兜底；UNAVAILABLE 不阻断；verifier token 计入预算；turnAudit.agentLoop.verification）；② `screen_tool_output` 对工具输出注入模式 flags 并包裹 `[UNTRUSTED_TOOL_DATA]`（正常内容不变；trace.securityFlags；系统安全规则）；③ 金标集扩到 **11 项**（memory_remember/memory_recall + 查询类验证 PASSED），实时 **11/11 PASS，32.58s**；新增 `test_agent_verification_security.py` 4 项；后端 **302 passed,1 skipped,2086 warnings**。未完成：认证/RBAC、监控告警/LLM熔断、跨模型 verifier、生产部署。
>
> Agent 升级第 2 步续（阶段 27，见 [agent-step27-checkpoint-memory.md](agent-step27-checkpoint-memory.md)）：① 任务节点级 checkpoint（`app/agent/graph/checkpoint.py`；state JSON + TaskWorkspace pickle 保存于 `task_checkpoints`；`TaskExecutor._resume_from_checkpoint` 载入后从 run_optimization 等节点后的剩余线性节点继续；正常完成/失败/取消/重试清理，硬中断 RUNNING 保留；审计 `task_resume`；测试模拟 SystemExit 崩溃→重启 COMPLETED）；② 匿名长期用户记忆（`AgentChatRequest.userId`，前端 localStorage `cdb_agent_user_memory_v1`；SQLite `agent_memories`；工具 `remember_user_preference`（权限门）/`recall_user_preferences`（工具共 14 个）；loop system context 带 `longTermPreferences`；跨会话召回 + SQLite 重启持久化测试）；后端 **298 passed,1 skipped,2086 warnings**；前端 typecheck/lint/10 tests/build 通过（JS 1,454.47 kB / gzip 495.34 KB）；真实 LLM 金标 **9/9 PASS，26.68 s**。限制：记忆尚未自动作用于确定性参数解析；checkpoint 仅覆盖线性尾段/同版本。
>
> Agent 升级第 2 步（阶段 26，见 [agent-step26-task-leases.md](agent-step26-task-leases.md)）：任务租约/心跳（SQLite task_leases；claim 写 owner 租约；TaskExecutor owner_id+daemon 心跳续租、finally 释放；`requeue_interrupted_task` 仅回收无有效租约/已过期的 RUNNING；active lease 的 RUNNING 由 `recover_tasks` 跳过计入 `activeLeaseSkipped`，解决多实例误回收仍在执行任务）；`task_lease_seconds=60`/`task_heartbeat_seconds=15`；+3 项租约测试；后端 **295 passed,1 skipped,2046 warnings**。
>
> Agent 升级第 1 步（阶段 24–25，见 [agent-step24-25-direct-tools-actions-reflection.md](agent-step24-25-direct-tools-actions-reflection.md)）：工具从 6→12——新增直接 Region Skill 工具（`region_resolve_administrative/address_buffer`，成功后 regionId 可传给 `analysis_run_workflow.region_id`，经 `region_override_id` 走 `region.use_current_drawing` 复用不重复地理编码）；行动工具 `cancel_task/retry_task/export_analysis_report/get_task_audit_summary`（取消/重试有用户明确意图权限门，无意图返回 CONFIRMATION_REQUIRED；retry 支持 FAILED/CANCELLED + API `POST /tasks/{id}/retry`；导出 Markdown 到 `backend/data/exports/{taskId}.md`）；轻量自检 `_verify_final_text` 拒绝编造 taskId/隐瞒工具失败或确认要求，注入反思并在预算内纠正（trace.reflections）；金标集扩展 **9/9 PASS（27.69 s）**；后端 **292 passed,1 skipped,1968 warnings**；Ruff 通过。
>
> 阶段 19–23（三项缺口补齐，见 [agent-phase19-23-gap-closure.md](agent-phase19-23-gap-closure.md)）：① **LLM 自主 tool-calling 多步循环**（`app/agent/tool_loop.py`：真实 DeepSeek bind_tools，工具 `analysis_run_workflow` + 任务 `list_recent_tasks/get_task_status/get_task_result_summary/compare_analysis_tasks/compare_what_if_scenarios`；多步 ToolMessage 回灌/trace/预算/失败披露；金标集 7 项真实 LLM 评测 **7/7 PASS, passRate 1.0, 20.4s**，报告 `backend/eval/agent_loop_eval_report.json`）；② **SQLite 持久化**（默认 `backend/data/citydomain.sqlite3`；任务/事件/结果/图层/审计/会话记忆；RUNNING 重启恢复重排；多实例原子 `claim_queued_task`；`/health` 动态披露；3 项测试覆盖重启/双实例/并发 claim）；③ **真实可达性/需求/模型/评测**（真实 AMap 居住类 POI 多关键词合并 175 锚点；OSM 道路网络最短路径可达性；网络口径增量 MCLP 辅助对照；Agent 自动评测脚本/金标集）。后端 **288 passed,1 skipped,1771 warnings**；前端 typecheck/lint/test(10)/build 通过（JS 1,454.12 kB/gzip 495.18 KB）；E2E hello/chat-dialog/mock/chat-regions/henan-auto 全 ALL GOOD（REAL `task_a1f8a8da33264959`：40 药店/175 锚点/316 道路，网络覆盖率现状 67.16%→主解 77.49%、网络最优 81.63%）。
>
> 阶段 18（LLM 对话入口，见 [agent-chat-phase18-llm-conversation.md](agent-chat-phase18-llm-conversation.md)）：修复“你是谁”被当作区域解析失败——新增 `ConversationalGate`，对元问题/闲聊使用 DeepSeek 自然语言回复（带最近会话历史），实测 `你是谁/那你能做什么/谢谢，今天天气不错/你刚才说什么` 均 `parseSource=LLM_CHAT`、无区域解析/澄清/任务/草稿改动；无 LLM/失败亦有友好兜底。**必须明确：目前仍是确定性 LangGraph + SkillRegistry 编排分析（LLM 负责对话与参数解析），尚未实现严格的 LLM 自主多工具 ReAct 循环。** 新增 `e2e-chat-dialog.mjs` ALL GOOD（截图 25），OSM 在线 SSL 增加最多 3 次重试后用户原句 REAL `task_ea1c368bb571477f` 再次 COMPLETED；后端 278 passed,1 skipped,1491 warnings。
>
> 阶段 17 用户反馈修复（见 [agent-chat-phase17-auto-k-real-data.md](agent-chat-phase17-auto-k-real-data.md)）：未指定新增数量时按确定性 AREA_QUOTA_V1（面积×45%÷πr²，1–12）自动评估并标 `AUTO_ESTIMATED`；“分析…”指令（未给数量）自动开始分析并由前端自动进入任务页；AMap 粗粒度 geocode 改 POI 文本搜索纠正（河南师范大学→新乡市牧野区）；本地 OSM PBF 外走真实 OSM API 0.6 map 在线兜底（无 MOCK）。实测用户原句 REAL 任务 `task_a715061270184a5d` COMPLETED（AUTO_ESTIMATED 3；40 药店/79 锚点/316 道路/9 水系/10 桥隧；MCLP OPTIMAL；约 25s），新回归 `e2e-henan-auto.mjs` ALL GOOD，新截图 21–24；后端 267 passed,1 skipped,1448 warnings。
>
> 后续用户反馈修复（见 [agent-chat-greeting-enter-fix.md](agent-chat-greeting-enter-fix.md)）：输入 `hello` 后 Enter 原本不会发送（仅点击发送/Ctrl+Enter）；已改为 Enter 发送、Shift+Enter 换行，并为整句寒暄（hello/你好 等）增加不调用 LLM/不建任务/不改草稿的友好回复 `parseSource=SMALL_TALK`。新增后端 3 项测试 → 总数 **260 passed, 1 skipped, 1238 warnings**；前端 build JS 1,453.77 kB / gzip 495.01 kB；新增 `frontend/scripts/e2e-hello.mjs` ALL GOOD、截图 20-hello-response.png；`e2e-mock` 重跑 task_c4c2197c9386408b / task_f543c0ff567f4f36 ALL GOOD。阶段 1–16 的其他验证见上表（最终 REAL 任务 task_f3c66c9aeed14074 等）。

复现命令：

```powershell
cd backend
.\.venv\Scripts\python.exe -m ruff check app tests scripts\benchmark.py scripts\eval_agent_live.py
.\.venv\Scripts\python.exe -m pytest tests -q
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1
cd ..\frontend
npm run typecheck; npm run lint; npm test; npm run build; npm run dev
node scripts/e2e-mock.mjs
node scripts/e2e-chat-regions.mjs
node scripts/e2e-real-chat.mjs        # 需 backend/.env 有 DeepSeek/高德 Key 与本地 OSM PBF
$env:E2E_TASK_ID='task_f3c66c9aeed14074'; node scripts/e2e-real-view.mjs
```

## 4. 新增文档/截图（本轮长周期）

- 阶段文档：`docs/agent-chat-phase1.md` … `docs/agent-chat-phase16-map-locate-skill.md`（每阶段含 schema/改动文件/测试/未完成项）。
- 最终总结：本文件 `docs/agent-chat-final-report.md`。
- 截图：`docs/screenshots/01…18`（阶段 16/最终 E2E 刷新）、`19-audit-postvalidation.png`（最终 REAL 任务 11 条审计）。
- README / `docs/development-report.md` / `docs/test-report.md` / `docs/implementation-notes.md` 已随各阶段同步计数与说明（最终后端计数 **257**）。

## 5. 明确未完成 / 已知边界（非阻塞交付，但如实披露）

1. **任务图仍有 4 个工具是 `task_executor_equivalent`（未逐节点经 Registry）**：`data.fetch_pharmacy_poi`、`data.fetch_roads`、`data.fetch_waterways`（数据获取仍为合并 `MapDataService.acquire`，含全部分层/network_stats/fallback/timings）、`candidate.generate_and_score`（候选生成节点仍直接调 `generate_demand_grid`/`generate_candidates` 并用内部 `DemandGrid`/`CandidateGenerationResult` 对象）。它们已被 Planner 计划/Registry 核验，但实际执行绕过 Registry，也不产生 `skill_call` 审计。
2. `candidate.generate_and_score` 尚未输出 weights/covering 供 `optimization.solve_mclp` 自动串联；两个工具不能自动完成端到端选址；Planner 固定有序计划，无动态循环/重规划；`AGENT_MAX_TOOL_CALLS` 目前只统计 `task.create_analysis`。
3. **非 token 级流式**：`/agent/chat/stream` 是事件级流（逐节点 `agent_progress` + 最终完整 `agent_result`），不是逐 token 文本；流不可重放/不落库；确认轮在任务创建后断流可能拿不到 taskId（任务仍后台执行）。
4. 经 Registry 的节点有 JSON 序列化/反序列化开销（datasets/geometry/候选/求解结果重建）；覆盖/标准化/求解进行中的协作式取消延迟至 Skill 返回后检查；`McplpSolution.objective_weight` 由 summary（round 6）重建可能有末位精度差异；未做 REAL 大数据集性能基准。
5. 仍无统一序列化 `timeline: AgentUiMessage[]`（文本在 chat store，卡片由 draft/clarifications/latestTask 派生；`AgentUiMessageType` 六类已定义）。
6. 单 Worker 内存 MVP：TaskStore/任务审计/结果/区域/会话草稿/回合审计（最近 50）/toolbox 采集缓存均重启丢失；无多实例/多租户/RBAC/任务历史持久化。
7. 预算为协作式节点边界检查，不强行中断在途单次 LLM/高德 HTTP 调用；Token 预算只统计对话 `parse_intent`；`skill_call` 审计只记元数据（outputKeys），不记完整输入/输出；`task.create_analysis`/区域 Skills 不写入任务审计（只在对话 `turnAudit`/`skillCalls`）。
8. 未进行生产 Nginx SSE 反代实测/移动端真机 E2E；`AGENT_SEED`/`DEEPSEEK_SEED` 默认 null（Provider 默认）；LLM/高德真实在线行为依赖 Key 与配额。
