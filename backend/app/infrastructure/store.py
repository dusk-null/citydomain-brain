"""进程内存储（MVP 限制：单 Worker、重启丢失状态）。

线程安全：所有读写经 RLock；任务状态记录为权威来源，事件仅追加。
"""

from __future__ import annotations

import copy
import threading
import time
from collections.abc import Callable
from typing import Any

from app.domain.enums import TaskStatus, can_transition
from app.domain.events import EventEnvelope, utc_now_iso
from app.domain.region import RegionRecord
from app.domain.task import TaskRecord


class InMemoryStore:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self._regions: dict[str, RegionRecord] = {}
        self._tasks: dict[str, TaskRecord] = {}
        self._events: dict[str, list[EventEnvelope]] = {}
        self._results: dict[str, dict[str, Any]] = {}
        self._candidates: dict[str, dict[str, Any]] = {}
        self._layers: dict[str, dict[str, dict[str, Any]]] = {}
        self._input_configs: dict[str, dict[str, Any]] = {}
        self._parsed_configs: dict[str, dict[str, Any]] = {}
        self._auto_configs: dict[str, dict[str, Any]] = {}
        self._audit_logs: dict[str, list[dict[str, Any]]] = {}
        self.cancel_flags: set[str] = set()
        self._agent_sessions: dict[str, dict[str, Any]] = {}
        self._leases: dict[str, dict[str, Any]] = {}
        self._task_checkpoints: dict[str, dict[str, Any]] = {}
        self._agent_memories: dict[str, dict[str, Any]] = {}

    # ---------------------------------------------------------------- regions
    def add_region(self, region: RegionRecord) -> None:
        with self.lock:
            self._regions[region.regionId] = region.model_copy(deep=True)

    def get_region(self, region_id: str) -> RegionRecord | None:
        with self.lock:
            region = self._regions.get(region_id)
            return region.model_copy(deep=True) if region is not None else None

    # ------------------------------------------------------------------ tasks
    def create_task(
        self,
        task: TaskRecord,
        explicit_config: dict[str, Any],
        parsed_config: dict[str, Any] | None = None,
        auto_config: dict[str, Any] | None = None,
    ) -> None:
        with self.lock:
            if task.taskId in self._tasks:
                raise ValueError(f"task already exists: {task.taskId}")
            self._tasks[task.taskId] = task.model_copy(deep=True)
            self._events[task.taskId] = []
            self._input_configs[task.taskId] = copy.deepcopy(explicit_config)
            self._parsed_configs[task.taskId] = copy.deepcopy(parsed_config or {})
            self._auto_configs[task.taskId] = copy.deepcopy(auto_config or {})
            self._audit_logs[task.taskId] = []

    def get_task(self, task_id: str) -> TaskRecord | None:
        with self.lock:
            task = self._tasks.get(task_id)
            return task.model_copy(deep=True) if task is not None else None

    def get_explicit_config(self, task_id: str) -> dict[str, Any]:
        with self.lock:
            return copy.deepcopy(self._input_configs.get(task_id, {}))

    def set_explicit_config(self, task_id: str, config: dict[str, Any]) -> None:
        with self.lock:
            self._input_configs[task_id] = copy.deepcopy(config)

    def get_parsed_config(self, task_id: str) -> dict[str, Any]:
        with self.lock:
            return copy.deepcopy(self._parsed_configs.get(task_id, {}))

    def get_auto_config(self, task_id: str) -> dict[str, Any]:
        with self.lock:
            return copy.deepcopy(self._auto_configs.get(task_id, {}))

    def claim_queued_task(self, task_id: str, started_at: str, *, owner_id: str = "local", lease_seconds: float = 60.0) -> TaskRecord | None:
        """原子领取 QUEUED 任务并置 RUNNING；多实例/多线程下只有一个执行者能领取成功。"""
        with self.lock:
            task = self._tasks.get(task_id)
            if task is None or task.status != TaskStatus.QUEUED:
                return None
            task = self.set_task_status(
                task_id,
                TaskStatus.RUNNING,
                startedAt=started_at,
                finishedAt=None,
                currentStage="PARSING_INTENT",
                progress=None,
                error=None,
                clarification=None,
                warnings=[],
                dataModeFallback=None,
                effectiveDataMode=None,
            )
            self._leases[task_id] = {"ownerId": owner_id, "expiresAt": time.time() + max(1.0, float(lease_seconds)), "heartbeatAt": started_at}
            return task

    def heartbeat_task_lease(self, task_id: str, owner_id: str, lease_seconds: float = 60.0) -> bool:
        with self.lock:
            lease = self._leases.get(task_id)
            if lease is None or lease.get("ownerId") != owner_id:
                return False
            lease["expiresAt"] = time.time() + max(1.0, float(lease_seconds))
            lease["heartbeatAt"] = utc_now_iso()
            return True

    def get_task_lease(self, task_id: str) -> dict[str, Any] | None:
        with self.lock:
            lease = self._leases.get(task_id)
            if lease is None:
                return None
            out = copy.deepcopy(lease)
            out["taskId"] = task_id
            out["active"] = float(out.get("expiresAt") or 0.0) > time.time()
            return out

    def release_task_lease(self, task_id: str, owner_id: str) -> bool:
        with self.lock:
            lease = self._leases.get(task_id)
            if lease is None or lease.get("ownerId") != owner_id:
                return False
            self._leases.pop(task_id, None)
            return True

    # ----------------------------------------------------- task resume checkpoints
    def save_task_checkpoint(self, task_id: str, node: str, state: dict[str, Any], workspace_blob: bytes) -> None:
        with self.lock:
            self._task_checkpoints[task_id] = {
                "node": node,
                "state": copy.deepcopy(state),
                "workspaceBlob": bytes(workspace_blob),
                "createdAt": utc_now_iso(),
            }

    def get_task_checkpoint(self, task_id: str) -> dict[str, Any] | None:
        with self.lock:
            checkpoint = self._task_checkpoints.get(task_id)
            if checkpoint is None:
                return None
            out = copy.deepcopy(checkpoint)
            out["workspaceBlob"] = bytes(checkpoint["workspaceBlob"])
            return out

    def delete_task_checkpoint(self, task_id: str) -> None:
        with self.lock:
            self._task_checkpoints.pop(task_id, None)

    def list_tasks(self) -> list[TaskRecord]:
        with self.lock:
            return [task.model_copy(deep=True) for task in self._tasks.values()]

    def requeue_interrupted_task(self, task_id: str) -> bool:
        """重启恢复：把上次进程中断时仍为 RUNNING 的任务重置为 QUEUED，清理旧运行输出，保留审计/配置。"""
        with self.lock:
            task = self._tasks.get(task_id)
            if task is None or task.status != TaskStatus.RUNNING:
                return False
            lease = self._leases.get(task_id)
            if lease is not None and float(lease.get("expiresAt") or 0.0) > time.time():
                return False
            task.status = TaskStatus.QUEUED
            task.currentStage = "QUEUED"
            task.progress = None
            task.error = None
            task.startedAt = None
            task.finishedAt = None
            task.effectiveDataMode = None
            task.dataModeFallback = None
            task.warnings = []
            task.updatedAt = utc_now_iso()
            self._events[task_id] = []
            self._results.pop(task_id, None)
            self._candidates.pop(task_id, None)
            self._layers.pop(task_id, None)
            self._leases.pop(task_id, None)
            self.cancel_flags.discard(task_id)
            return True

    def reset_task_for_retry(self, task_id: str) -> TaskRecord | None:
        """任务重试：仅 FAILED/CANCELLED 可重置为 QUEUED，清理旧运行输出，保留配置与审计。"""
        with self.lock:
            task = self._tasks.get(task_id)
            if task is None or task.status not in (TaskStatus.FAILED, TaskStatus.CANCELLED):
                return None
            task.status = TaskStatus.QUEUED
            task.currentStage = "QUEUED"
            task.progress = None
            task.error = None
            task.startedAt = None
            task.finishedAt = None
            task.clarification = None
            task.effectiveDataMode = None
            task.dataModeFallback = None
            task.warnings = []
            task.updatedAt = utc_now_iso()
            self._events[task_id] = []
            self._results.pop(task_id, None)
            self._candidates.pop(task_id, None)
            self._layers.pop(task_id, None)
            self._leases.pop(task_id, None)
            self._task_checkpoints.pop(task_id, None)
            self.cancel_flags.discard(task_id)
            return task.model_copy(deep=True)

    # ---------------------------------------------------------------- audit log
    def append_audit(self, task_id: str, entry: dict[str, Any]) -> dict[str, Any]:
        """追加一条任务审计记录（LLM 原始输出/模型参数/token/校验结果）；只追加不覆盖。"""
        with self.lock:
            if task_id not in self._tasks:
                raise KeyError(task_id)
            log = self._audit_logs.setdefault(task_id, [])
            record = copy.deepcopy(entry)
            record.setdefault("taskId", task_id)
            record.setdefault("at", utc_now_iso())
            record["seq"] = len(log) + 1
            log.append(record)
            return copy.deepcopy(record)

    def get_audit_log(self, task_id: str) -> list[dict[str, Any]]:
        with self.lock:
            return copy.deepcopy(self._audit_logs.get(task_id, []))

    def update_task(self, task_id: str, mutator: Callable[[TaskRecord], None]) -> TaskRecord:
        with self.lock:
            task = self._tasks.get(task_id)
            if task is None:
                raise KeyError(task_id)
            mutator(task)
            task.updatedAt = utc_now_iso()
            return task.model_copy(deep=True)

    def set_task_status(self, task_id: str, target: TaskStatus, **fields: Any) -> TaskRecord:
        with self.lock:
            task = self._tasks.get(task_id)
            if task is None:
                raise KeyError(task_id)
            if not can_transition(task.status, target):
                raise ValueError(f"illegal task transition: {task.status} -> {target}")
            task.status = target
            for key, value in fields.items():
                setattr(task, key, value)
            if target in (TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED):
                task.finishedAt = task.finishedAt or utc_now_iso()
            task.updatedAt = utc_now_iso()
            return task.model_copy(deep=True)

    def is_cancel_requested(self, task_id: str) -> bool:
        with self.lock:
            return task_id in self.cancel_flags or (task_id in self._tasks and self._tasks[task_id].status == TaskStatus.CANCELLED)

    def request_cancel(self, task_id: str) -> tuple[TaskRecord | None, TaskStatus | None]:
        """原子置为 CANCELLED 并加取消标志；返回 (新任务, 之前状态)。"""
        with self.lock:
            task = self._tasks.get(task_id)
            if task is None:
                return None, None
            previous = task.status
            # 终态不可被后来请求改写；校验和迁移必须在同一把锁/事务内完成。
            if not can_transition(previous, TaskStatus.CANCELLED):
                return None, previous
            self.cancel_flags.add(task_id)
            task.status = TaskStatus.CANCELLED
            task.currentStage = "CANCELLED"
            task.finishedAt = task.finishedAt or utc_now_iso()
            task.updatedAt = utc_now_iso()
            return task.model_copy(deep=True), previous

    # ----------------------------------------------------------------- events
    def append_event(self, event: EventEnvelope) -> None:
        with self.lock:
            if event.taskId not in self._events:
                raise KeyError(event.taskId)
            self._events[event.taskId].append(event.model_copy(deep=True))

    def get_events(self, task_id: str) -> list[EventEnvelope]:
        with self.lock:
            return [e.model_copy(deep=True) for e in self._events.get(task_id, [])]

    def event_index(self, task_id: str, last_event_id: str | None) -> int:
        with self.lock:
            events = self._events.get(task_id, [])
            if not last_event_id:
                return 0
            for idx, evt in enumerate(events):
                if evt.eventId == last_event_id:
                    return idx + 1
            return 0

    # ---------------------------------------------------------------- results
    def set_result(self, task_id: str, result: dict[str, Any]) -> None:
        with self.lock:
            self._results[task_id] = copy.deepcopy(result)

    def get_result(self, task_id: str) -> dict[str, Any] | None:
        with self.lock:
            result = self._results.get(task_id)
            return copy.deepcopy(result) if result is not None else None

    def set_candidates(self, task_id: str, payload: dict[str, Any]) -> None:
        with self.lock:
            self._candidates[task_id] = copy.deepcopy(payload)

    def get_candidates(self, task_id: str) -> dict[str, Any] | None:
        with self.lock:
            payload = self._candidates.get(task_id)
            return copy.deepcopy(payload) if payload is not None else None

    # ----------------------------------------------------------------- layers
    def set_layers(self, task_id: str, layers: list[dict[str, Any]]) -> None:
        with self.lock:
            self._layers[task_id] = {layer["layerId"]: copy.deepcopy(layer) for layer in layers}

    def get_layer_payloads(self, task_id: str) -> dict[str, dict[str, Any]]:
        with self.lock:
            return copy.deepcopy(self._layers.get(task_id, {}))

    def get_layer(self, task_id: str, layer_id: str) -> dict[str, Any] | None:
        with self.lock:
            layer = self._layers.get(task_id, {}).get(layer_id)
            return copy.deepcopy(layer) if layer is not None else None

    # --------------------------------------------------------- agent sessions
    def get_agent_session(self, session_id: str) -> dict[str, Any] | None:
        with self.lock:
            session = self._agent_sessions.get(session_id)
            return copy.deepcopy(session) if session is not None else None

    def mutate_agent_session(self, session_id: str, mutator: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
        """在存储锁内读-改-写整个会话记忆（草稿、聊天历史、审计）；返回修改后的副本。"""
        with self.lock:
            session = copy.deepcopy(self._agent_sessions.get(session_id) or {})
            mutator(session)
            self._agent_sessions[session_id] = copy.deepcopy(session)
            return copy.deepcopy(session)

    # ---------------------------------------------------- long-term user memory
    def get_agent_memory(self, memory_key: str) -> dict[str, Any]:
        with self.lock:
            return copy.deepcopy(self._agent_memories.get(memory_key) or {})

    def mutate_agent_memory(self, memory_key: str, mutator: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
        with self.lock:
            memory = copy.deepcopy(self._agent_memories.get(memory_key) or {})
            mutator(memory)
            self._agent_memories[memory_key] = copy.deepcopy(memory)
            return copy.deepcopy(memory)

    # ------------------------------------------------------------ introspection
    def stats(self) -> dict[str, int]:
        with self.lock:
            return {
                "regions": len(self._regions),
                "tasks": len(self._tasks),
                "events": sum(len(v) for v in self._events.values()),
            }
