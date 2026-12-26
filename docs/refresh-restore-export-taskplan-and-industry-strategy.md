# 刷新恢复、报告导出、任务编排可视化与通用行业策略框架（2026-12-26）

本轮四项完善全部落地，后端 `672 passed, 1 skipped`、Ruff 通过；前端 `typecheck` / `ESLint` / `npm test 65 passed` / `build` 通过，交互 E2E `32/32`。

## 1. 刷新后会话恢复

**后端**
- `AgentSessionService.get_session_history(session_id, limit=20)`：从持久化 `chatHistory` 读取最近对话（过滤空/非法角色，按 `limit` 截断，返回 `messageCount/totalMessages/truncated`），并返回最近一轮 `latestTurnAudit`（来自 `turnAuditLog`）、`lastTaskId/turnCount/updatedAt/chatSummary`；未知会话返回空结构而不报错。
- `AgentSessionService.save_turn_audit(session_id, turn_audit)`：按 `turnId` 合并/追加回合审计；`AgentChatService._try_agent_loop` 在附加 `turnAudit.agentLoop`（plan/replans）后调用，保证 L4 计划与重规划也随会话持久化（此前只保存在本次响应体里）。
- 路由：`GET /api/v1/agent/sessions/{session_id}/history?limit=20`（`AgentChatService.get_session_history`）。
- 测试：`tests/api/test_agent_history.py`（多轮历史/limit/未知会话/agentLoop 合并）。

**前端**
- `api/agent.ts`：新增 `AgentSessionMessage`、`AgentSessionHistory`、`getAgentSessionHistory()`。
- `stores/chat.ts`：新增 `restore(history)`，用历史替换欢迎消息；空历史保持欢迎页。
- `stores/agent.ts`：新增 `restoreSessionHistory()`（工作区挂载时调用）：回填消息与 `lastTurnAudit`；解析/启动中或恢复期间用户已发起新对话时不覆盖；接口失败静默忽略。
- `views/WorkspaceView.vue`：`onMounted` 调用 `restoreSessionHistory()`；刷新后 `AgentLoopPlanCard` 仍展示最近一轮 L4 计划/重规划。
- 安全边界：未确认草稿与 `confirmationToken` 不从历史恢复。
- 测试：`tests/unit/sessionRestore.test.ts`（回填含 agentLoop、空历史、失败、解析中守卫）。

## 2. 报告导出（下载 + Word/PDF）

**后端**
- 新增依赖：`python-docx==1.2.0`、`reportlab==5.2.0`（已写入 `backend/requirements.txt` 并安装）。
- 新增 `app/application/report_export.py`：
  - `render_markdown(task, result)`：统一报告正文（摘要/参数/覆盖指标/组合优化/网络辅助/限制与披露），`agent.tool_loop._export_report` 也改为复用；
  - `render_docx(markdown)`：python-docx 生成标题/列表/段落，设置中文字体名（不可用时由 Word 替换）；
  - `render_pdf(markdown)`：reportlab A4 + 中文内置 CID 字体 `STSong-Light`（不依赖本机字体文件），带标题/正文/项目样式；
  - `normalize_format()` / `export_task_report()`：支持 `md|docx|pdf|json`，返回文件名、content-type 与字节内容；非法格式 422 `EXPORT_FORMAT_INVALID`。
- `TaskService.export_report(task_id, fmt)`：复用 `require_task` + `get_result`（未就绪 409 `RESULT_NOT_READY`）。
- 路由：`GET /api/v1/tasks/{task_id}/export?format=md|docx|pdf|json`，返回附件（`Content-Disposition: attachment; filename="{taskId}-report.{ext}"`）。
- Agent 工具 `export_analysis_report` 仍写 `backend/data/exports/{taskId}.md`，并返回 `downloadUrl` 与 `availableFormats`。
- 测试：`tests/api/test_export_report.py`（Markdown 默认/标题、docx 可被 python-docx 打开且含标题与列表、pdf `%PDF`/EOF、json 含完整结果与 `taskPlan`、非法格式 422、未知任务 404）。

**前端**
- `api/tasks.ts`：`downloadTaskReport(taskId, format)`（fetch + 鉴权头，解析 `Content-Disposition` 文件名，错误转为 `ApiError`）。
- `components/analysis/ResultPanel.vue`：头部新增“导出报告”按钮组 Markdown / Word / PDF，导出中禁用、失败展示 `apiErrorMessage`，Blob 触发浏览器下载。
- 测试：`tests/unit/exportDownload.test.ts`（成功/默认文件名/错误 envelope/网络错误）。

## 3. 任务页展示 taskPlan

- `api/types.ts`：新增 `TaskPlanStep / TaskPlanRevision / TaskPlanLayerPlan / TaskPlan`，`AnalysisResult.taskPlan`。
- 新增 `components/analysis/TaskPlanCard.vue` 并挂载在 `ResultPanel` 摘要页：
  - 标题、版本、`仅分析现状 · 跳过组合优化` 徽标、运行期修订次数；
  - 11 个执行节点卡片：序号、标题、节点名、模式（执行 / 仅基线 / 跳过）、理由；跳过节点虚线弱化；
  - 数据源与切换策略：请求模式、主 POI 源、备用真实源、环境源、尝试顺序 chips、策略说明；
  - 运行期修订：`#n 数据源切换 AMAP_POI → OSM_OVERPASS_PHARMACY（N 个设施）：原因`、`图层顺序 ...；未生成：...`；
  - 图层生成顺序 chips 与未生成图层（删除线）。
- 测试：`tests/unit/TaskPlanCard.test.ts`（覆盖-only 计划与 k>0 无修订两种场景）。

## 4. 通用行业策略框架（配置驱动）

**核心重构**
- 新增 `app/applications/base.py`：`GenericApplicationStrategy`（参数规格/默认值/校验/解析/权重/内部配置/披露/`aliases`/`poi_keywords`/`diagnostic_keywords`/`osm_fallback`/`describe()`）与 `validate_application_config()`（缺字段、非法 `applicationType`、重复参数、权重非数字等抛出 `ApplicationConfigError`）。
- `app/applications/pharmacy/strategy.py`：`PharmacyStrategy` 改为 `GenericApplicationStrategy` 子类（向后兼容 `get_pharmacy_strategy()`）；药店规则仍在 `pharmacy/config.json`。
- `app/applications/registry.py`：`ApplicationRegistry` 自动加载 `applications/*/config.json`（忽略 `_` 目录）；提供 `register_config()` / `register()` / `unregister()` / `default_type()` / `aliases_map()` / `supported_summary()` / `describe()`；未知行业错误列出当前支持。
- `pharmacy/config.json` 增加 `aliases`、`diagnosticKeywords`、`osmFallback`（`amenity=pharmacy`）。
- 新增模板：`app/applications/_template/config.example.json` 与 `_template/README.md`（新增行业步骤、字段说明、兼容边界）。

**解析与对话动态化**
- `domain/parsing.py`：`ParsedRequest.applicationType` 从 Literal 改为 `str`（说明来自系统支持列表）。
- `agent/rule_parser.py`：`rule_parse(prompt, applications=...)` 从注册表读取行业别名动态匹配（最长别名优先）；支持新行业数量模式（动态别名/排除词）；未注册设施仍返回 `UNSUPPORTED` 并保留“仅支持药店（PHARMACY）”既有措辞。
- `agent/llm.py`：`RequestParser(settings, applications=...)`；仅药店时保持原提示词，多行业时按注册表动态生成解析系统提示；LLM 返回未注册类型归一为 `UNSUPPORTED`；`container` 注入共享 `ApplicationRegistry`。
- `application/agent_parse_service.py`、`agent/conversation/nodes.py`：默认行业/参数策略/文案均来自注册表与策略（`facilityLabel`），草稿保存 `applicationType`，确认回合沿用；`AgentChatService._prepare_turn` 从上一轮草稿恢复 `application_type`。
- `application/agent_formatting.py` / `region_stage.py`：区域回执与半径说明、参数/澄清文案支持 `facility_label`（默认药店）。

**任务执行与工具层泛化**
- 任务图与 mixin 全部改用 `state.get("application_type") or applications.default_type()`；`task_skills.CreateAnalysisTaskInput.applicationType` 改为字符串由注册表校验。
- 数据/诊断/备用源：`MapDataService` 按 `strategy.poi_keywords / diagnostic_keywords` 检索与诊断；`diagnose_nearby_pharmacies` 支持 `keywords` 与 `facility_label`；`OsmProvider.fetch_facilities(bbox, osm_key, osm_value, dataset_type, facility_label)` 由 `strategy.osm_fallback` 驱动（`fetch_pharmacies` 保留兼容包装）；数据源切换告警/语义使用设施称谓。
- 文案：`layer_builder.build_layers(..., facility_label)` 标题“现有{label} POI”；证据包写入 `facilityLabel`；`report_builder` 摘要/数据来源/覆盖说明/组合优化文案按 `facilityLabel` 渲染；`evidence_nodes` / `optimization_nodes` / `nodes` 对应文案泛化；Mock 设施命名按 `facilityLabel`（`模拟{label}`）；`analysis_toolbox` 采集/候选按行业类型取策略。

**验收**
- `tests/application/test_application_registry.py`（6 项）：默认注册表、临时目录自动发现（忽略 `_template`）、配置校验、动态规则识别（注册 `CHARGING_STATION`/`HOSPITAL` 后识别、未注册仍不支持）、对话确认全流程（`分析当前位置500米内的充电站，推荐 2 家` → 草稿 `applicationType=CHARGING_STATION` → 确认 → 任务完成 & 图层“现有充电站 POI”）、`/analyses` MOCK 端到端（`result.applicationType/displayName/summary/report/taskPlan` 均按新行业，未注册行业 422）。

## 已知边界
- 行业内部主数据层键仍为 `pharmacies`、数据集类型 `PHARMACY_POI`（兼容标识）；前端少量静态说明文字（如指标卡中的“药店”）仍按药店口径，可后续按 `facilityLabel` 做纯文案适配。
- PDF 使用内置 CID 字体 `STSong-Light`（依赖阅读器自带/替代字体映射），Word 字体名称在缺失时由 Office 替换。
- 刷新恢复不恢复未确认草稿/确认凭据，仅恢复已持久化的对话消息与最近回合审计；历史最多回填 20 条（可 `limit` 1–50）。
