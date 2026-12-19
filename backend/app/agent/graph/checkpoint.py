"""任务图节点级 checkpoint（崩溃/重启后从中断前最近的重节点继续）。

- 只依赖 Application 端口 TaskStorePort 与注入的 workspace/hook getter；不持有 Container、不访问具体数据库实现；
- 在选定重节点成功返回后，保存合并 state（JSON）+ TaskWorkspace（pickle BLOB）到 task_store；
- 只有硬中断（进程崩溃/SystemExit 等）时 checkpoint 才保留；正常成功/失败/取消/等待澄清/重试都会清理；
- 恢复由 TaskExecutor 调用 AnalysisWorkflow.node_callable() 顺序执行剩余线性节点；
- 不保存数据库/HTTP 客户端对象；TaskWorkspace 只含领域模型与 GIS 中间结果。
"""

from __future__ import annotations

import logging
import pickle
from collections.abc import Callable
from typing import Any

from app.application.ports import TaskStorePort

logger = logging.getLogger(__name__)

CHECKPOINT_NODE_NAMES: tuple[str, ...] = (
    "acquire_region_data",
    "normalize_spatial_data",
    "run_coverage_analysis",
    "generate_candidates",
    "run_optimization",
    "build_evidence",
    "generate_explanation",
    "post_validate",
    "persist_result",
)


def save_checkpoint_after_node(
    task_store: TaskStorePort,
    workspace_getter: Callable[[str], Any],
    checkpoint_hook_getter: Callable[[], Any] | None,
    task_id: str,
    node_name: str,
    state_before: dict[str, Any],
    update: dict[str, Any] | None,
) -> None:
    if node_name not in CHECKPOINT_NODE_NAMES:
        return
    try:
        workspace = workspace_getter(task_id)
        workspace_blob = pickle.dumps(workspace, protocol=pickle.HIGHEST_PROTOCOL)
        merged = dict(state_before)
        if isinstance(update, dict):
            merged.update(update)
        task_store.save_task_checkpoint(task_id, node_name, merged, workspace_blob)
        hook = checkpoint_hook_getter() if callable(checkpoint_hook_getter) else None
        if callable(hook):
            hook(task_id, node_name)
    except Exception:  # noqa: BLE001 - checkpoint 失败不阻断主任务，但记录 warning（无 checkpoint 则恢复时从头重跑）
        logger.warning("task checkpoint save failed task=%s node=%s", task_id, node_name, exc_info=True)


def wrap_checkpoint_node(
    node_name: str,
    fn: Callable[[dict[str, Any]], dict[str, Any]],
    *,
    task_store: TaskStorePort,
    workspace_getter: Callable[[str], Any],
    checkpoint_hook_getter: Callable[[], Any] | None,
):
    def wrapped(state: dict[str, Any]) -> dict[str, Any]:
        state_before = dict(state)
        update = fn(state)
        save_checkpoint_after_node(
            task_store,
            workspace_getter,
            checkpoint_hook_getter,
            str(state.get("task_id") or ""),
            node_name,
            state_before,
            update if isinstance(update, dict) else {},
        )
        return update

    wrapped.__name__ = getattr(fn, "__name__", node_name)
    return wrapped


__all__ = ["CHECKPOINT_NODE_NAMES", "save_checkpoint_after_node", "wrap_checkpoint_node"]
