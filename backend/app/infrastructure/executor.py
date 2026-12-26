"""后台任务执行器（进程内线程池，MVP 单 Worker 限制）。

- 协作式取消：取消接口置 CANCELLED 并设置标志；节点在安全检查点检查后抛出 TaskCancelledError。
- 终态不可改写：完成/失败状态迁移与取消接口用同一把存储锁做原子检查。
- 任务失败不伪装成功：任何未捕获错误都转为 FAILED 并发布 task_failed。
"""

from __future__ import annotations

import logging
import pickle
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from app.application.ports import AnalysisWorkflowPort, EventPublisherPort, TaskStorePort
from app.application.workspace_registry import WorkspaceRegistry
from app.core.exceptions import AppError, TaskCancelledError
from app.domain.enums import TaskStatus
from app.domain.events import utc_now_iso
from app.domain.task import TaskError

logger = logging.getLogger(__name__)


class TaskExecutor:
    def __init__(
        self,
        settings: Any,
        *,
        store: TaskStorePort,
        publisher: EventPublisherPort,
        workspaces: WorkspaceRegistry,
        workflow: AnalysisWorkflowPort,
    ) -> None:
        self.settings = settings
        self.store = store
        self.publisher = publisher
        self.workspaces = workspaces
        self.workflow = workflow
        self.graph = workflow.graph
        self.nodes = workflow.nodes
        self.node_names = workflow.node_names
        self._pool = ThreadPoolExecutor(
            max_workers=max(1, int(self.settings.task_max_workers)),
            thread_name_prefix="cdb-task",
        )
        self._shutdown = False
        self._state_lock = threading.Lock()
        self.owner_id = f"worker_{uuid.uuid4().hex[:12]}"
        self.lease_seconds = max(3.0, float(getattr(self.settings, "task_lease_seconds", 60.0)))
        self.heartbeat_interval = max(1.0, min(float(getattr(self.settings, "task_heartbeat_seconds", 15.0)), self.lease_seconds / 3.0))

    def submit(self, task_id: str) -> None:
        with self._state_lock:
            if self._shutdown:
                raise RuntimeError("task executor is shut down")
            self._pool.submit(self._run, task_id)

    def shutdown(self, wait: bool = False) -> None:
        with self._state_lock:
            if self._shutdown:
                return
            self._shutdown = True
        self._pool.shutdown(wait=wait, cancel_futures=True)

    def recover_tasks(self) -> dict[str, int]:
        """阶段 19：启动恢复。

        - QUEUED：重新提交执行；
        - RUNNING：上次进程中断，重置为 QUEUED（清理旧运行输出，保留配置/审计）并重新执行；
        - WAITING_CLARIFICATION/终态：不动（澄清恢复由用户提交 clarification 触发）。
        多实例同时启动时，各实例都可以 submit；真正执行由 store.claim_queued_task 原子领取保证唯一。
        """
        counts = {"queuedSubmitted": 0, "interruptedRequeued": 0, "activeLeaseSkipped": 0}
        for task in self.store.list_tasks():
            task_id = task.taskId
            if task.status == TaskStatus.RUNNING:
                if not self.store.requeue_interrupted_task(task_id):
                    lease = self.store.get_task_lease(task_id) if hasattr(self.store, "get_task_lease") else None
                    if lease and lease.get("active"):
                        counts["activeLeaseSkipped"] += 1
                    continue
                counts["interruptedRequeued"] += 1
                self.submit(task_id)
                counts["queuedSubmitted"] += 1
            elif task.status == TaskStatus.QUEUED:
                self.submit(task_id)
                counts["queuedSubmitted"] += 1
        if counts["queuedSubmitted"] or counts["interruptedRequeued"]:
            logger.warning("task executor recovery: %s", counts)
        return counts

    # ------------------------------------------------------------------ runner
    def _run(self, task_id: str) -> None:
        store = self.store
        started_monotonic = time.perf_counter()
        try:
            task = store.claim_queued_task(task_id, utc_now_iso(), owner_id=self.owner_id, lease_seconds=self.lease_seconds)
            if task is None:
                return
        except Exception:  # noqa: BLE001
            logger.exception("failed to start task %s", task_id)
            return

        stop_heartbeat = threading.Event()
        heartbeat_thread: threading.Thread | None = None

        def heartbeat_loop() -> None:
            while not stop_heartbeat.wait(self.heartbeat_interval):
                try:
                    if not store.heartbeat_task_lease(task_id, self.owner_id, self.lease_seconds):
                        logger.warning("task lease lost task=%s owner=%s；执行器将继续到检查点，但恢复可能被其他实例接管", task_id, self.owner_id)
                        return
                except Exception:  # noqa: BLE001 - 心跳失败记录但不直接杀业务任务
                    logger.warning("task lease heartbeat failed task=%s owner=%s", task_id, self.owner_id, exc_info=True)

        try:
            heartbeat_thread = threading.Thread(target=heartbeat_loop, name=f"cdb-heartbeat-{task_id}", daemon=True)
            heartbeat_thread.start()
        except Exception:  # noqa: BLE001
            logger.warning("failed to start lease heartbeat thread task=%s", task_id)

        try:
            self.publisher.publish(
                task_id,
                "task_started",
                {
                    "applicationType": task.applicationType,
                    "requestedDataMode": task.requestedDataMode.value,
                    "stage": "PARSING_INTENT",
                    "message": "任务已进入后台执行",
                },
            )
            self.workspaces.create(task_id)
            initial_state: dict[str, Any] = {
                "task_id": task.taskId,
                "session_id": task.sessionId,
                "thread_id": task.threadId,
                "user_prompt": task.userPrompt,
                "application_type": task.applicationType,
                "region_id": task.regionId,
                "requested_data_mode": task.requestedDataMode.value,
                "effective_data_mode": None,
                "warnings": [],
                "clarifications": [],
                "awaiting_clarification": False,
                "extracted_parameters": {},
                "parameters": {},
                "limitations": [],
                "error": None,
            }
            checkpoint = self.store.get_task_checkpoint(task_id) if hasattr(self.store, "get_task_checkpoint") else None
            final_state = self._resume_from_checkpoint(task_id, checkpoint) if checkpoint else None
            if final_state is None:
                final_state = self.workflow.invoke(initial_state)
            self._finish_success(task_id, final_state, started_monotonic)
        except TaskCancelledError:
            logger.info("task %s cancelled cooperatively at checkpoint", task_id)
        except AppError as exc:
            self._finish_failure(task_id, exc.code, exc.message, exc.details, started_monotonic)
        except Exception as exc:  # noqa: BLE001
            logger.exception("task %s failed unexpectedly: %s", task_id, exc)
            self._finish_failure(task_id, "INTERNAL_ERROR", "任务执行发生未预期错误", {}, started_monotonic)
        finally:
            stop_heartbeat.set()
            if heartbeat_thread is not None:
                heartbeat_thread.join(timeout=1.0)
            try:
                store.release_task_lease(task_id, self.owner_id)
            except Exception:  # noqa: BLE001
                logger.warning("failed to release task lease task=%s owner=%s", task_id, self.owner_id, exc_info=True)
            try:
                current = store.get_task(task_id)
                # 只有任务已结束/等待澄清（非 RUNNING）才清理 checkpoint；硬中断的 RUNNING 保留以便恢复。
                if current is None or current.status != TaskStatus.RUNNING:
                    store.delete_task_checkpoint(task_id)
            except Exception:  # noqa: BLE001
                logger.warning("failed to cleanup task checkpoint task=%s", task_id, exc_info=True)
            self.workspaces.remove(task_id)

    def _resume_from_checkpoint(self, task_id: str, checkpoint: dict[str, Any]) -> dict[str, Any] | None:
        """阶段 27：从最近 checkpoint 恢复——载入 workspace/state，按节点级编排中枢续跑剩余节点。"""
        node = str(checkpoint.get("node") or "")
        if node not in self.node_names:
            logger.warning("unknown checkpoint node task=%s node=%s; fallback to full rerun", task_id, node)
            return None
        try:
            workspace = pickle.loads(checkpoint["workspaceBlob"])
            self.workspaces.restore(task_id, workspace)
            state = dict(checkpoint.get("state") or {})
            state["task_id"] = task_id
        except Exception:  # noqa: BLE001
            logger.warning("checkpoint restore failed task=%s node=%s; fallback to full rerun", task_id, node, exc_info=True)
            return None
        if node == "persist_result":
            # requeue 清理了旧 results/layers，最后一步需要重新持久化
            start_node = "persist_result"
        else:
            advance_update = self._advance(node, state)
            if advance_update is None:
                return state
            state.update(advance_update)
            start_node = advance_update.get("orchestration_next")
        try:
            self.store.append_audit(task_id, {"stage": "resume", "kind": "task_resume", "fromNode": node, "nextNode": start_node or "END"})
        except Exception:  # noqa: BLE001
            logger.warning("failed to append resume audit task=%s", task_id, exc_info=True)
        logger.warning("task %s resuming from checkpoint node=%s next=%s", task_id, node, start_node or "END")
        current: str | None = str(start_node) if start_node else None
        guard = 0
        while current and current != "END" and guard <= len(self.node_names) + 4:
            guard += 1
            fn = self.workflow.node_callable(current)
            state_before = dict(state)
            update = fn(state_before)
            if isinstance(update, dict):
                state.update(update)
            self.workflow.save_checkpoint(task_id, current, state_before, update if isinstance(update, dict) else {})
            advance_update = self._advance(current, state)
            if advance_update is None:
                current = None
            else:
                state.update(advance_update)
                next_name = advance_update.get("orchestration_next")
                current = str(next_name) if next_name and next_name != "END" else None
        return state

    def _advance(self, node_name: str, state: dict[str, Any]) -> dict[str, Any] | None:
        """调用任务图的节点级编排中枢（兼容没有 advance 的旧 workflow 替身）。"""
        if hasattr(self.workflow, "advance"):
            return self.workflow.advance(node_name, state)  # type: ignore[no-any-return]
        if hasattr(self.workflow, "next_node"):
            return {"orchestration_next": self.workflow.next_node(node_name, state)}
        return {"orchestration_next": None}

    def _finish_success(self, task_id: str, final_state: dict[str, Any], started: float) -> None:
        store = self.store
        awaiting = bool(final_state.get("awaiting_clarification"))
        completed = False
        with store.lock:
            task = store.get_task(task_id)
            if task is None or task.status != TaskStatus.RUNNING:
                return
            if awaiting:
                store.set_task_status(
                    task_id,
                    TaskStatus.WAITING_CLARIFICATION,
                    currentStage="WAITING_CLARIFICATION",
                    progress=None,
                )
                store.delete_task_checkpoint(task_id)
                return
            store.set_task_status(task_id, TaskStatus.COMPLETED, currentStage="COMPLETED", progress=None)
            store.delete_task_checkpoint(task_id)
            completed = True
        if not completed:
            return
        state_after = store.get_task(task_id)
        summary = final_state.get("summary")
        coverage = final_state.get("coverage_metrics") or {}
        optimization = final_state.get("optimization_summary") or {}
        self.publisher.publish(
            task_id,
            "task_completed",
            {
                "status": "COMPLETED",
                "summary": summary,
                "metricsBrief": {
                    "areaCoverageRatio": coverage.get("areaCoverageRatio"),
                    "facilityCount": coverage.get("facilityCount"),
                    "optimizationStatus": optimization.get("status"),
                    "selectedCandidateIds": optimization.get("selectedCandidateIds", []),
                },
                "resultUrl": f"/api/v1/tasks/{task_id}/result",
                "effectiveDataMode": state_after.effectiveDataMode.value if state_after and state_after.effectiveDataMode else None,
                "durationMs": round((time.perf_counter() - started) * 1000, 2),
            },
        )

    def _finish_failure(self, task_id: str, code: str, message: str, details: dict[str, Any], started: float) -> None:
        store = self.store
        failed = False
        stage = None
        with store.lock:
            task = store.get_task(task_id)
            if task is None or task.status != TaskStatus.RUNNING:
                return
            stage = task.currentStage
            store.set_task_status(
                task_id,
                TaskStatus.FAILED,
                currentStage="FAILED",
                progress=None,
                error=TaskError(code=code, message=message, details=details or {}, stage=stage),
            )
            store.delete_task_checkpoint(task_id)
            failed = True
        if not failed:
            return
        self.publisher.publish(
            task_id,
            "task_failed",
            {
                "code": code,
                "message": message,
                "details": details or {},
                "stage": stage,
                "retryable": False,
                "durationMs": round((time.perf_counter() - started) * 1000, 2),
            },
        )
