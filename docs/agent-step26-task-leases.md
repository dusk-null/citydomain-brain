# Agent 升级第 2 步（阶段 26）：任务租约 / 心跳与多实例 RUNNING 安全回收

> 接上一轮 `799d89c`（第 1 步：直接 Skill/行动工具/权限/反思）。本轮先补“多实例下 RUNNING 安全回收”：
> 之前 `recover_tasks()` 会把所有 RUNNING 都重置重跑，如果旧实例其实还活着会导致重复执行；现在用租约/心跳区分
> “崩溃的 RUNNING”与“另一个实例仍在执行的 RUNNING”。

## 1. SQLite 任务租约

`SqliteStore` 新增表：

```sql
CREATE TABLE IF NOT EXISTS task_leases (
    task_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    expires_at REAL NOT NULL,
    heartbeat_at TEXT NOT NULL
);
```

新增/修改方法：

- `claim_queued_task(task_id, started_at, *, owner_id="local", lease_seconds=60.0)`：
  `BEGIN IMMEDIATE` 原子 QUEUED→RUNNING，同时写入/覆盖该任务的 lease owner 与 `expires_at=now+lease_seconds`；
- `heartbeat_task_lease(task_id, owner_id, lease_seconds=60.0) -> bool`：
  仅当前 lease owner 能续租，更新 expires_at/heartbeat_at；owner 不匹配返回 False；
- `get_task_lease(task_id)`：返回 taskId/ownerId/expiresAt/heartbeatAt/active；
- `release_task_lease(task_id, owner_id)`：仅 owner 可释放；
- `requeue_interrupted_task(task_id)`：**只有 RUNNING 任务没有有效租约（缺失或 expires_at 已过期）时**才重置为 QUEUED、清旧输出并删除租约；若 lease 仍 active → 返回 False、不动任务；
- `reset_task_for_retry`（重试）也会清掉 lease。

`InMemoryStore` 同步实现相同方法语义（本地 RLock dict），保持旧测试/内存演示兼容；
`claim_queued_task` 签名新增 keyword-only 参数带默认值，旧调用不变。

## 2. TaskExecutor 心跳线程与释放

`TaskExecutor`：

- 每个实例生成 `owner_id = worker_<12hex>`（uuid）；
- 设置（`Settings`）：
  - `task_lease_seconds: float = 60.0`
  - `task_heartbeat_seconds: float = 15.0`（实际 interval 取 min(配置, lease/3)，下限 1s）
- `_run` 先 `claim_queued_task(..., owner_id=self.owner_id, lease_seconds=...)`；领取成功才启动 daemon 心跳线程，
  每 `heartbeat_interval` 续租一次；续租失败/异常只记录 warning，不直接把业务任务杀掉；
- `finally`：停止心跳线程 → join ≤1s → `release_task_lease(task_id, self.owner_id)` 释放租约 → 移除 workspace；
- 完成/失败/取消/等待澄清均会释放（或任务已不再 RUNNING，recovery 也不会回收 WAITING_CLARIFICATION/终态）；
- `recover_tasks()`：
  - QUEUED：重新 submit；
  - RUNNING：调用 `requeue_interrupted_task`，只有租约已过期/缺失才 requeue 并 submit；有 active lease 的记录到 `recovery["activeLeaseSkipped"]` 并跳过；
  - 多实例同时启动：都可 submit，真正执行仍由原子 claim 保证唯一；旧实例持有 active lease 的任务不会被新实例抢走。

## 3. 验证（新增 3 项租约测试）

`tests/api/test_persistence.py` 新增：

1. `test_sqlite_lease_prevents_active_running_task_reclaim_until_expiry`：
   - store_a 以 owner `old_worker`(lease 30s) claim；store_b 直接 `get_task_lease` 看到 active；
   - store_b `requeue_interrupted_task` 返回 False、任务保持 RUNNING（旧实例还在执行，不能抢）；
   - 错误 owner 续租 False、当前 owner 续租 True；续租后仍不能回收；
   - 模拟租约到期后，store_b requeue True → QUEUED、lease 清空。
2. `test_startup_recovery_skips_running_task_with_active_lease_and_reclaims_after_expiry`：
   - app c1 手工创建 QUEUED 任务并由 `live_worker_elsewhere` claim（lease 300s），关闭 c1；
   - 新 app c2 启动：`recovery.activeLeaseSkipped>=1`，任务仍 RUNNING（不会误重跑）；
   - 把 lease 置过期后新 app c3 启动：安全回收并重跑 COMPLETED，lease 最终清空。
3. `test_executor_completion_releases_lease`：
   - SQLite + MOCK 任务 API 创建 → executor 领租约、心跳、完成；完成后 lease 被释放（None）。

**全量测试：295 passed, 1 skipped, 2046 warnings（24.35 s）；Ruff 通过**（上轮 292 → +3 项租约测试）。

## 4. 本轮没有完成的后续项

- **中途 checkpoint/断点续跑**：仍未实现；现在崩溃恢复仍是任务从头重跑（清旧输出，保留配置/审计）；LangGraph 节点级 workspace 状态未持久化。
- **长期记忆/用户偏好/目标跟踪**：未实现；目前仍为会话草稿 + 最近 12 条聊天持久化（跨重启保留但跨会话不共享）。
- 更深 GIS 直接工具、独立语义 verifier、安全/监控/更大评测等见上一份路线文档。
- 租约 TTL=60s：实例硬崩溃后，新实例/恢复需要等最多约 60s 才能回收该 RUNNING；这是安全优先的取舍；如需更快可调小 TTL/心跳并复测。

## 5. 涉及文件

- `backend/app/infrastructure/sqlite_store.py`：task_leases 表 + claim 写租约/续租/查询/释放/过期回收 guard/reset 清理；
- `backend/app/infrastructure/store.py`：InMemory 租约语义；
- `backend/app/infrastructure/executor.py`：owner_id、心跳线程、release、recovery activeLeaseSkipped；
- `backend/app/core/config.py`：task_lease_seconds/task_heartbeat_seconds；
- `backend/tests/api/test_persistence.py`：+3 项测试；
- README/测试/开发/最终报告计数 292→295、2046 warnings；
- `docs/agent-step26-task-leases.md`（本文件）。
