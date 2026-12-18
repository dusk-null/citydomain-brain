# Agent 升级第 2 步续（阶段 27）：任务中途 checkpoint 恢复 + 长期用户记忆

> 接阶段 26（租约/心跳，`49ebb6e`）。本轮补齐第 2 步剩余两项：
> 1) 任务节点级 checkpoint，崩溃重启后从最近完成的重节点继续（不再整任务从头重跑）；
> 2) 匿名长期用户记忆（跨会话/跨重启的用户偏好，Agent 工具可读写）。

## 一、任务节点级 checkpoint / 中途恢复

### 实现

新增 `backend/app/agent/graph/checkpoint.py`：

- `CHECKPOINT_NODE_NAMES = acquire_region_data, normalize_spatial_data, run_coverage_analysis, generate_candidates, run_optimization, build_evidence, generate_explanation, post_validate, persist_result`；
- `save_checkpoint_after_node(container, task_id, node, state_before, update)`：
  - 在选定重节点成功返回后保存：合并后的 state（JSON）+ `TaskWorkspace`（pickle BLOB，含 Region/UnifiedDataset/CoverageResult/DemandGrid/CandidateGenerationResult/McplpSolution/evidence/layers 等中间对象）；
  - checkpoint 失败只记录 warning，不阻断主任务（无 checkpoint 则恢复时从头重跑）；
  - 支持测试钩子 `container._checkpoint_hook(task_id, node)`（生产为空），用于模拟硬中断；
- `wrap_checkpoint_node` 在 `app/agent/graph/builder.py` 中包装上述节点；`container.restore_workspace(task_id, ws)` 用于恢复工作区。

### 存储

- SQLite 新增 `task_checkpoints(task_id PK, node, state_json, workspace_blob BLOB, created_at)`；
- InMemoryStore 同步实现 `save_task_checkpoint/get_task_checkpoint/delete_task_checkpoint`；
- `requeue_interrupted_task` **保留** checkpoint（只清旧 events/results/candidates/layers 与 lease）；`reset_task_for_retry`（显式重试）清掉 checkpoint（显式重试=按要求从头重来）。

### Executor 恢复

- `_run`：若 store 存在 checkpoint，则 `_resume_from_checkpoint(task_id, checkpoint)`；否则正常 `graph.invoke(initial_state)`；
- `_resume_from_checkpoint`：
  - `pickle.loads(workspaceBlob)` → `container.restore_workspace`；
  - state 取 checkpoint 的合并 state（含 task_id）；
  - 找到 checkpoint node 在 `NODE_NAMES` 的下一个位置，**直接顺序执行剩余线性节点**（checkpoint 只在 check_clarification 之后的线性段；不需要重放已完成的节点）；
  - checkpoint node 是 `persist_result` 时，由于 recovery 清过 results/layers，会重新执行 `persist_result` 持久化；
  - 每个继续节点成功后仍写 checkpoint；append 任务审计 `{kind:"task_resume", fromNode: ...}`；
- 清理策略：正常完成 / FAILED / 等待澄清 / 取消 / 显式重试都会删除 checkpoint；**只有任务仍为 RUNNING（硬中断如进程崩溃/SystemExit）才保留 checkpoint**；`_finish_success/_finish_failure` 在状态变更时同步删除，避免 test/客户端看到 COMPLETED 与残留 checkpoint 的竞态；
- 租约/心跳仍生效：硬中断线程 finally 释放 lease；新实例恢复发现 RUNNING 无有效 lease → requeue → 新 executor 领取 → 加载 checkpoint → 续跑。

### 验证

`tests/api/test_task_checkpoint_resume.py`：

- 用 SQLite app + MOCK 任务；设置 `container._checkpoint_hook`，当保存 `run_optimization` checkpoint 后抛 `SystemExit` 模拟进程硬崩溃；
- 断言 checkpoint node=run_optimization、state 有 optimization/coverage、lease 最终释放、任务仍 RUNNING；
- 关闭 app，启动新 app（同 SQLite）：启动恢复 requeue + submit；
- 恢复从 build_evidence 开始继续 → 任务 COMPLETED、result 可用、datasets 存在、checkpoint 已清理、审计含 `task_resume` fromNode=run_optimization；
- 全量回归中该测试通过。

限制：恢复仅支持上述 checkpoint 节点后的**线性尾段**；节点执行中途崩溃需要从头重跑该节点；workspace pickle 与业务 schema 版本暂未做跨版本迁移（同一代码版本内有效）；checkpoint 存于本地 SQLite，不适合跨机共享；大任务 workspace BLOB 可能较大（每个 checkpoint 覆盖保存最新一份，最多 9 次写入），后续可做压缩/增量/外部对象存储。

## 二、长期用户记忆（匿名 userId + 偏好）

### 身份键

- `AgentChatRequest` 新增可选 `user_id`（alias `userId`, max 128），缺省时回退到 `sessionId`（旧行为兼容）；
- 前端 `frontend/src/stores/agent.ts`：
  - 浏览器 localStorage 生成并持久化匿名键 `cdb_agent_user_memory_v1`（`anon_<uuid>`，不含个人信息）；
  - `parsePrompt` 与 `startAnalysis` 的 `AgentChatPayload` 都带 `userId`；
  - `frontend/src/api/agent.ts` `AgentChatPayload.userId?: string`。

### 存储与服务

- SQLite/InMemory 新增 `agent_memories(memory_key PK, payload, updated_at)`；结构：
  `{"preferences": {"<key>": {"key","value","note","updatedAt"}}, "updatedAt": ...}`；
- store 方法：`get_agent_memory(memory_key) -> dict`、`mutate_agent_memory(memory_key, mutator)`；
- `AgentChatService._prepare_turn` 返回 `memory_key = req.user_id or session_id`；
- `_try_agent_loop` 读取该用户长期记忆，若 preferences 非空，把 `longTermPreferences=<json>` 加到 LLM loop 的 `session_context`；
- loop `AgentToolLoop.run(..., memory_key=...)` 暴露两个新工具（工具总数 12→14）：
  - `remember_user_preference(key, value, note)`：**权限门**：仅当用户本轮 prompt 含“记住/以后/之后/默认/偏好/长期/习惯/下次/remember”等词才允许保存；否则返回 `CONFIRMATION_REQUIRED`，不写入；
  - `recall_user_preferences()`：读取当前 userId 的长期偏好（返回 key/value/note/updatedAt）。

### 验证

`tests/api/test_agent_tool_loop_actions.py::test_llm_long_term_memory_tools_and_user_id_context_across_sessions`：

- 假 LLM 调 `remember_user_preference(serviceThresholdMeters=1000, note=用户默认偏好)`（用户原话含“记住/以后/默认/半…1000米”，权限通过）→ 响应 `parseSource=LLM_AGENT`，memory 已写入指定 userId；
- **新 sessionId、同一 userId**：loop 的 system context 含 `longTermPreferences` 与 1000；假 LLM 调 `recall_user_preferences` 拿到同一偏好并回答；
- 无明确记忆意图（“随便聊聊”）调用 `_remember_preference` 被 `CONFIRMATION_REQUIRED` 拒绝，不写入。
- `tests/api/test_persistence.py::test_agent_long_term_memory_persists_in_sqlite_across_restart`：SQLite 写偏好，关闭 app、新 app 同 userId 读取仍存在；other_user 读不到（隔离）。

限制：长期记忆是“用户显式要求记住的偏好 + LLM 可 recall”；目前 `analysis_run_workflow` 的确定性参数解析不会自动套用记忆偏好（LLM 可把偏好作为对话内容/建议，但未直接改写参数）；无认证/加密/删除偏好/清理策略、无多用户权限；目标跟踪只覆盖偏好的 key/value，未做结构化目标状态机。匿名 localStorage 键可清除浏览器存储重置。

## 三、验证结果

- 后端 Ruff 通过；全量 pytest：**298 passed, 1 skipped, 2086 warnings（15.55 s）**
  - 较阶段 26 的 295 增加：checkpoint 恢复 1 项 + 长期记忆 loop 1 项 + memory SQLite 持久化 1 项。
- 前端：typecheck 通过、lint 0 warnings、`npm test` 10 passed、build 通过（JS **1,454.47 kB / gzip 495.34 kB**；CSS 66.69 kB / gzip 12.28 kB）。
- 真实 LLM 金标集：**9/9 PASS，passRate 1.0，26.68 s**（MOCK 数据模式）；报告 `backend/eval/agent_loop_eval_report.json`。
- 本步未重跑真实外网 E2E（公共 OSM API 上轮出现 ConnectTimeout；相关真实数据路径上一轮已验证）。

## 四、涉及文件

新增：
- `backend/app/agent/graph/checkpoint.py`
- `backend/tests/api/test_task_checkpoint_resume.py`
- `docs/agent-step27-checkpoint-memory.md`

修改：
- `backend/app/agent/graph/builder.py`：checkpoint 节点包装
- `backend/app/infrastructure/store.py` / `sqlite_store.py`：task_checkpoints、agent_memories、清理策略
- `backend/app/infrastructure/executor.py`：checkpoint 恢复 `_resume_from_checkpoint`、清理；成功/失败同步 cleanup
- `backend/app/infrastructure/container.py`：restore_workspace
- `backend/app/schemas/agent.py`：userId
- `backend/app/application/agent_chat_service.py`：memory_key、长期偏好上下文、loop memory_key
- `backend/app/agent/tool_loop.py`：remember_user_preference / recall_user_preferences、memory methods、权限门
- `frontend/src/api/agent.ts`、`frontend/src/stores/agent.ts`：userId 匿名键与载荷
- `backend/tests/api/test_agent_tool_loop_actions.py`、`backend/tests/api/test_persistence.py`
- README/开发/测试/最终报告：295→298、2086 warnings、阶段 27 说明；`backend/eval/agent_loop_eval_report.json` 更新

## 五、仍未完成（下一步路线）

- 长期记忆自动作用于确定性参数解析：需要带来源的 `USER_MEMORY` 参数来源 + 优先级/确认策略（目前仅 LLM 可见/可 recall，不自动覆盖本轮参数）；
- 独立语义 verifier、工具返回内容安全/提示词注入防护、认证/多租户/RBAC、监控告警/LLM 熔断；
- 更多 GIS Skill 直接工具化、更大规模/多轮/失败恢复评测；
- checkpoint 版本迁移/压缩/对象存储、跨机分布式队列等生产化项。
