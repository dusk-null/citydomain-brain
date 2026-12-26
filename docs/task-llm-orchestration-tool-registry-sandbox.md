# 任务内节点级自主编排 + 工具注册表 + 代码沙箱

日期：2026-12-26。本次在 L4 对话规划/重规划之上，把「任务内部执行」和「工具层」从固定实现推进到可自主决策、可插拔扩展。

## 1. 任务内节点级 LLM 自主编排

模块：`backend/app/agent/graph/llm_orchestrator.py`、`nodes.py`、`builder.py`、`orchestrator.py`、`infrastructure/executor.py`。

### 执行结构

- 任务图新增 **编排中枢节点 `orchestrate_next`**：`orchestrate_plan` 与每个 GIS 节点执行完成后都进入中枢，由中枢在合法 DAG 后继中决定下一步；`persist_result` 后直接 `END`。
- 节点 DAG（硬约束，来自 `PREREQUISITES`）：
  - `acquire_region_data → normalize_spatial_data`
  - `detect_environment`、`select_algorithm` 都只需 `normalize_spatial_data` 完成（因此可重排：先选算法、延迟环境诊断）
  - `run_coverage_analysis ← select_algorithm → generate_candidates`
  - `run_optimization ← generate_candidates`（仅 `newFacilityCount=0` 时可跳过）
  - `build_evidence ← detect_environment + generate_candidates`（且 `k>0` 时要求 `run_optimization` 已完成）
  - `generate_explanation → post_validate → persist_result`
- `allowed_next_nodes(current_node, state, completed_nodes)` 计算合法候选人；LLM 只能从中选择，输出非法节点名/异常/未配置 Key 时一律回退 `deterministic_next_node`（原确定性顺序与 `k=0` 跳过优化规则不变）。
- 当唯一合法后继且无需数据源偏好时不再调用 LLM（节省 token/延迟）；仅在有真实选择或规划阶段询问数据源偏好时调用。

### 三类自主决策

| 决策 | 触发点 | 约束 |
|---|---|---|
| 节点重排/延后 | 归一化后或算法选择后（多合法后继） | 只能选 `allowed_next_nodes` 中的节点；被延后的节点仍必须在后续执行（如环境诊断必须在构建证据前完成） |
| 数据源偏好 `AUTO / OSM / AMAP` | `orchestrate_plan` 之后 | 默认 `AUTO`；`OSM` 跳过高德药店 POI 直接用 OSM 备用真实源；`AMAP` 不自动切备用源；MOCK 模式忽略偏好 |
| 失败重试并切换数据源 | `normalize_spatial_data` 抛出 `DATA_PROVIDER_ERROR` | 每节点默认最多 `AGENT_TASK_ORCHESTRATION_MAX_RETRIES=1` 次；必须切换到不同的数据源偏好（如 `AUTO → OSM`）；否则保留原始错误 |

`MapDataService.acquire(..., prefer_poi_source=...)` 支持偏好：`OSM` 时跳过 AMap 药店检索循环直接走 `_try_secondary_facility_source(skip_primary=True)`，切换记录 `from=AMAP_POI_SKIPPED_BY_ORCHESTRATOR`；`AMAP` 时不尝试备用源。未指定偏好时保持旧行为（`AMAP → OSM` 自动回退）。

### 披露与回退

- 每次决策追加到 `task_plan.orchestration.decisions`（最多保留 40 条）：`afterNode / action / nextNode / deterministicNext / allowedNext / source(LLM|DETERMINISTIC) / reason / sourcePreference / promptVersion / model / tokenUsage / fallbackReason / elapsedMs`；失败重试额外记录 `errorCode / fromSource / toSource`。
- 偏离确定性路径、非 AUTO 数据源偏好、重试写入 `task_plan.revisions`（`STEP_REORDER` / `SOURCE_PREFERENCE` / `NODE_RETRY`）并发布既有 `task_plan_revised` SSE 事件；未新增事件类型，不污染任务 audit log 的 `llm_parse + skill_call + … + deterministic_validation` 契约。
- 检查点恢复：`TaskExecutor._resume_from_checkpoint` 改为调用 `AnalysisWorkflow.advance()`（与图中 `orchestrate_next` 同一逻辑），不再固定线性续跑；`next_node()` 保留确定性兼容入口。
- 失败重试外壳 `WorkflowNodes.wrap_retryable_node` 包在 GIS 节点外层、checkpoint 内层；重试成功正常保存检查点，最终失败保留原错误（含可行动诊断）。

### 配置

- `AGENT_TASK_DYNAMIC_ORCHESTRATION=true`
- `AGENT_TASK_ORCHESTRATION_MAX_RETRIES=1`

### 测试

`backend/tests/agent/test_task_llm_orchestration.py`：
- DAG 合法后继/跳过规则单测；
- `TaskOrchestrator` 决策校验（合法选择、非法节点回退、异常回退、无候选不调 LLM、源偏好、失败重试必须换源/上限/错误码白名单）；
- 集成：伪编排器让任务先 `select_algorithm` 后 `detect_environment`，验证事件顺序与 `STEP_REORDER` 修订；伪编排器选 `OSM` 偏好，验证高德药店 POI 零调用、`SOURCE_PREFERENCE` + `DATA_SOURCE_SWITCH` 记录；伪编排器在高德 `DATA_PROVIDER_ERROR` 后切换 `OSM` 重试，验证只调用一次高德且最终完成、`NODE_RETRY` 事件。

## 2. 工具注册表化（MCP 思路）

模块：`backend/app/agent/tools/{registry.py,builtin.py}`、`app/agent/tools/plugins/README.md`。

- 每个工具是自描述 `ToolSpec(name, description, args_schema, handler, permission[read|write|dangerous], source, category, gate_action, enabled)`；`ToolRuntime(loop, prompt, memory_key, state, run_workflow)` 为单回合上下文。
- `ToolRegistry`：`register / unregister / get / specs / names / catalog_text / build_langchain_tools`；启动时由 `build_default_tool_registry(settings)` 注册 16 个内置工具并自动扫描插件目录。
- 插件：`app/agent/tools/plugins/*.py`（或 `AGENT_TOOL_PLUGINS_DIR` 指定目录；`none/off/-` 关闭）。支持 `TOOL_SPECS = [ToolSpec(...)]` 或 `register(registry)`。重名拒绝（不覆盖已有/内置工具），单个插件加载失败写入 `plugin_errors` 不影响启动；插件来源自动标为 `source="plugin"`。
- 扩展工具自动出现在工具循环的 `tools` 列表、执行计划器的工具目录与系统提示的“动态注册扩展工具”段，无需改 `tool_loop.py` / `SYSTEM_PROMPT`。
- 权限门：`ToolSpec.gate_action` 指向 `app/agent/security.py` 中登记的动作键（如 `sandbox_execute`），工具循环在调用处理函数前用**用户原始消息**做确定性授权判断；`run_code_sandbox` 同时在内置处理函数里再校验一次。
- `tool_loop.py` 只保留编排、预算、规划/重规划、校验与权限门逻辑；原 15 个闭包工具迁移为 `_tool_*` 方法由注册表绑定；`AGENT_LOOP_PROMPT_VERSION` 升至 `agent_loop_v3.2.0`。

## 3. 受限代码沙箱

模块：`backend/app/agent/sandbox.py`；工具 `run_code_sandbox(RunCodeSandboxArgs{code, data?, timeout_seconds?})`。

- **静态 AST 校验**：代码 ≤ 8000 字符；只允许纯计算标准库白名单（`math, statistics, json, csv, datetime, collections, itertools, functools, re, decimal, fractions, random, hashlib, base64, bisect, heapq, operator, string, textwrap, typing, dataclasses, enum, time, io, numbers, unicodedata`）；禁止 `open/eval/exec/compile/__import__/input/globals/locals/getattr/setattr/...`、任何以 `__` 开头的名字/属性、以及 `system/popen/subprocess/socket/...` 等危险属性。
- **执行隔离**：独立子进程 `python -I -B -`（isolated、无 bytecode）、临时目录 cwd、只保留 `SYSTEMROOT/WINDIR/TEMP/TMP/PYTHON*` 的干净环境（不传递任何 API Key/DB 凭据）、输入 `data` 写入临时 `data.json` 并在代码中作为 `DATA` 读取、赋值 `result` 或 `print` 输出；超时强制终止（1–10 s，默认 5 s）；stdout/stderr 各截断 4000 字符；POSIX 下 `resource.setrlimit` 限制 CPU/内存/写入大小/文件描述符。
- **返回**：`ok / exitCode / stdout / stderr / result / timedOut / durationMs / error / message / sandbox{isolation,allowedImports,cleanEnv,timeoutSeconds,resourceLimits,note}`；错误码 `SANDBOX_CODE_REQUIRED / TOO_LONG / SYNTAX_ERROR / IMPORT_BLOCKED / NAME_BLOCKED / ATTRIBUTE_BLOCKED / CALL_BLOCKED / RUNTIME_ERROR / TIMEOUT / DATA_INVALID / DATA_TOO_LARGE`。
- **权限**：`permission="dangerous"`、`gate_action="sandbox_execute"`；仅当用户原始消息明确提到代码/脚本/Python/沙箱/计算（`derive_write_authorizations` 的 `sandbox_execute` 关键词，否定句与疑问句不授权）才允许执行，否则返回 `CONFIRMATION_REQUIRED`。
- **安全边界**：这是尽力而为的隔离（AST 白名单 + 子进程 + 干净环境 + 超时/资源限制），**不是对抗恶意代码的强安全边界**；没有 OS 级网络命名空间/只读挂载，不应执行不可信输入。

## 4. 前端

- `TaskPlanCard.vue` 新增「节点级自主编排」区块：徽标显示决策步数与其中 LLM 决策数；逐条展示来源（LLM/确定性）、动作（继续/跳过/重排/重试/不重试）、节点变化（原定 → 改选）、数据源偏好、失败错误码与回退原因；修订标签新增 `节点重排 / 失败重试 / 数据源偏好`。
- `src/api/types.ts` 增加 `TaskPlanOrchestrationDecision` / `TaskPlanOrchestration` 与修订字段（`fromNode/toNode/decidedBy/errorCode/sourcePreference/...`）；旧任务无 `orchestration` 字段时卡片刻意保持原样不渲染该区块。

## 5. 验证

- 后端 `pytest -q`：**689 passed, 1 skipped**；Ruff `All checks passed!`（新增 17 项：工具注册表与沙箱 10 项 + 任务 LLM 编排 7 项）。
- 前端 `typecheck / lint / npm test`：**66 passed**（新增任务计划卡编排决策展示 1 项）；构建通过；交互 E2E 回归。
- 服务重启后：`GET /health`、任务创建（无 LLM 的确定性回退路径）与新增接口可用；Live LLM 编排在配置 DeepSeek Key 时生效，决策全程可在 `result.taskPlan.orchestration.decisions` 与结果页计划卡查看。

## 6. 已知边界

- 任务内自主编排是**有界自主**：只能重排/延后合法节点、选择数据源偏好、对白名单错误做换源重试；不会让模型改写算法、跳过必做节点或凭空生成工作流。
- 任务内 LLM 决策不占用对话回合 `turnAudit` 预算，也不写入任务 audit log（保持审计契约），但记录在 `taskPlan.orchestration.decisions` 与 `task_plan_revised` 事件中。
- 工具插件是进程内受信代码（与后端同权限），不是沙箱；只有 `run_code_sandbox` 执行模型生成代码。
- 沙箱在 Windows 上仅有超时与输出限制（无 rlimit / 无 OS 网络隔离），仅在 AST + 干净环境层面限制；部署到生产如需执行不可信代码请改用容器/微虚拟机隔离。
