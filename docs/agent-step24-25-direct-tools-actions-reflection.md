# Agent 升级第 1 步（阶段 24–25）：直接 Skill 工具、行动工具/权限门、失败重试与反思自检

> 用户要求“按照这个一步一步搞成 agent”。本文件记录路线图第 1 步：把 LLM 可自主调用的工具从 6 个扩到 12 个，
> 增加直接 Region Skill、任务行动工具、权限门、轻量自检/反思；并扩充金标评测。后续步骤仍在路线图中。

## 1. 新增的直接 Skill / 行动工具（`backend/app/agent/tool_loop.py`）

工具从 6 个增至 12 个（全部保留原 6 个）：

| 工具 | 类型 | 说明 |
|---|---|---|
| `region_resolve_administrative` | 直接 Skill | 直接调 `region.resolve_administrative`（白名单 SkillRegistry）；返回 regionId/面积/中心/类型，写入 Region Store |
| `region_resolve_address_buffer` | 直接 Skill | 直接调 `region.resolve_address_buffer`（真实 AMap geocode + POI 纠偏 + GCJ02→WGS84）；返回 regionId/面积/半径 |
| `cancel_task` | 破坏性行动 | 调 `TaskService.cancel_task`；**用户本轮必须明确说取消/停止/终止/不要了等**，否则工具返回 `CONFIRMATION_REQUIRED` 并拒绝执行 |
| `retry_task` | 行动 | 重试 FAILED/CANCELLED 任务；用户本轮须明确说“重试/重新执行/再跑/retry”等，否则拒绝；保留 taskId/配置/区域/审计，清理旧运行输出后重新排队 |
| `export_analysis_report` | 行动 | 把已完成任务结果导出为 Markdown 文件 `backend/data/exports/{taskId}.md`（已 gitignore），返回路径/字节数/内容预览 |
| `get_task_audit_summary` | 只读 | 任务审计摘要：skill 调用、阶段、LLM 回退/非 LLM 计数、最近条目；不返回巨型原始输出 |

原 6 个工具：`analysis_run_workflow`、`list_recent_tasks`、`get_task_status`、`get_task_result_summary`、`compare_analysis_tasks`、`compare_what_if_scenarios`。

### 1.1 Region Skill → 分析工作流的 regionId 复用

- `RunAnalysisArgs` 新增可选 `region_id`；
- LLM 可以先调 `region_resolve_*` 得到真实 regionId，再调 `analysis_run_workflow(region_id=...)`；
- `AgentChatService._try_agent_loop` 的 `run_workflow(region_id)` 会把 `region_override_id`/`base_region_id`/`context_region_id`/`current_region_id` 注入确定性工作流；
- `ConversationNodes.resolve_region_intent` 识别 `region_override_id` 后，强制走既有 `region.use_current_drawing` Skill（Registry 校验区域真实存在），**不重复地理编码/行政区解析**，同时仍执行原参数解析/自动评估/确认或自动开始规则；
- 测试验证：LLM 先调 `region_resolve_administrative`，再拿返回的 regionId 调 `analysis_run_workflow`；结果任务 regionId 与工具返回一致，skillCalls 含 `region.use_current_drawing`（未重复调行政区解析）。

### 1.2 权限门（写入工具的前置用户意图）

- `cancel_task` 仅在用户本轮 prompt 含 `取消/停止/终止/cancel/停掉/不要了/关掉/放弃` 时允许；
- `retry_task` 仅在含 `重试/重新执行/再跑/再试/retry/重新分析/重新跑` 时允许；
- 否则工具返回 `{ok:false,error:"CONFIRMATION_REQUIRED",permission:"DENIED_NEEDS_USER_CONFIRMATION"}`，LLM 必须向用户确认，不能假装执行；确定性自检还会检查最终回答是否披露了“需要确认”；
- 权限门是工具适配层的保守规则，不是完整 RBAC/租户权限模型；安全/多租户仍是后续路线。

### 1.3 重试能力（TaskService / Store / API）

- `TaskService.retry_task(task_id)`：仅 `FAILED`/`CANCELLED` 可重试（其他返回 `TASK_NOT_RETRYABLE` 409）；
- `InMemoryStore.reset_task_for_retry` / `SqliteStore.reset_task_for_retry`：重置 `QUEUED`、清旧 events/results/candidates/layers、保留 taskId/配置/区域/audit；
- API 新增 `POST /api/v1/tasks/{task_id}/retry`；
- 响应：原 taskId，状态 QUEUED；之后由既有 TaskExecutor 重新执行。
- 测试覆盖：Completed 任务拒绝重试（409）；手工置 FAILED 后 API retry → QUEUED → COMPLETED；Agent 工具无意图拒绝、有意图后重试 COMPLETED。

## 2. 轻量自检 / 反思重规划（stage 25）

`AgentToolLoop._verify_final_text` 在 LLM 给出无工具调用的最终回答时做确定性自检（只对只读工具循环；`analysis_run_workflow` 的 pipeline 响应仍直接返回确定性治理回复）：

- 回答中出现 `task_xxx` 形式的 ID 必须真实存在（store.get_task），否则视为编造 taskId；
- 有工具调用 status=FAILED 但最终回答没有披露失败/错误/无法/未完成 → 问题；
- 工具返回 `CONFIRMATION_REQUIRED` 但最终回答没说明需要用户确认 → 问题；
- 最终回答为空 → 问题。

发现问题时：往 messages 注入 SystemMessage（自检发现 + 问题列表 + 要求基于工具结果修正/继续调用允许的工具），在步数预算内重新调用 LLM；`turnAudit.agentLoop.reflections` 记录反思次数。

测试 `test_llm_loop_reflection_verifier_rejects_fabricated_task_id_and_gets_corrected`：
- 假 LLM 第一次回答编造 `task_fake999` → 自检拒绝 → 注入自检消息 → LLM 更正为“当前没有可引用的真实任务 ID”；
- 断言 `reflections=1`, `steps=3`, `toolCalls=1`，最终回复不含 fake task id。

限制：这是确定性轻量自检 + 一次 LLM 纠正机会，不是独立语义事实核验器；更深验证（数值对照/独立 verifier LLM/引用校验）仍属后续安全步骤。

## 3. Agent 自动评测扩展（真实 DeepSeek）

金标集新增 2 个行动工具 case（共 **9 个**）：
- `task_export_report`：prompt “把最近那个已完成任务的结果导出为 Markdown 报告文件。” → 实测工具序列 `list_recent_tasks → export_analysis_report`，PASS；
- `task_audit_summary`：prompt “查看最近那个已完成任务的审计摘要…” → `list_recent_tasks → get_task_audit_summary`，PASS。

**最终实测：9/9 PASS，passRate 1.0，27.69 s（MOCK 数据模式，真实 LLM）**。报告：`backend/eval/agent_loop_eval_report.json`。

## 4. 验证

- 后端 Ruff 通过；全量 pytest：**292 passed, 1 skipped, 1968 warnings**（22.28 s）
  - 新增 `tests/api/test_agent_tool_loop_actions.py` 3 项（直接 region Skill 复用、权限门/取消/重试/导出/审计、retry API）；
  - `test_agent_tool_loop.py` 新增 1 项反思 verifier 测试（共 4 项）。
- 真实 LLM 金标评测：**9/9 PASS**（27.69 s）。
- E2E 回归（新代码服务重启后）：`e2e-hello.mjs` ALL GOOD。`e2e-henan-auto.mjs` 本次尝试时公共 OSM API 发生 `ConnectTimeout`（3 次重试均超时，任务按设计显式 FAILED，没有回退 MOCK）；属于外部网络不可用而非本步代码回归。上一轮真实成功记录仍为 `task_a1f8a8da33264959`（SQLite 已持久化）。
- 前端代码本步无改动（仍通过上一步 typecheck/lint/test/build）。

## 5. 仍未完成 / 后续步骤

按先前路线图，下一步（第 2 步）应补：
1. 任务租约/心跳与多实例 RUNNING 安全回收（现在启动恢复会重排所有 RUNNING，假定旧实例已退出）；
2. 任务中途 checkpoint/断点续跑（现在重启是从头重跑）；
3. 长期记忆/用户偏好/目标跟踪（现在仅当前会话草稿 + 最近 12 条聊天）；
4. 把更底层 GIS Skill（coverage/candidate/optimization）以安全方式变成 LLM 可直接组合的工具，以及更强的反思/重规划（目前直接 Skill 工具是区域解析；分析仍走 `analysis_run_workflow` 复合工具 + 确定性 DAG）；
5. 独立语义 verifier / 安全（提示词注入、工具返回审查、多租户/RBAC）、监控告警/LLM 熔断、扩大评测集。

本步只是“一步一步搞成 agent”的第一步，未把上述后续项宣称为已完成。
