"""阶段 27：任务图节点级 checkpoint（崩溃/重启后从中断前最近的重节点继续）。

- 在选定重节点成功返回后，保存合并 state（JSON）+ TaskWorkspace（pickle BLOB）到 store.task_checkpoints；
- 只有硬中断（进程崩溃/SystemExit 等）时 checkpoint 才保留；正常成功/失败/取消/等待澄清/重试都会清理；
- 恢复由 TaskExecutor._resume_from_checkpoint 完成：载入 workspace/state，直接顺序执行剩余线性节点；
- 不保存数据库/HTTP 客户端对象；TaskWorkspace 只含领域模型与 GIS 中间结果。
"""

from __future__ import annotations

import logging
import pickle
from collections.abc import Callable
from typing import Any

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


def save_checkpoint_after_node(container: Any, task_id: str, node_name: str, state_before: dict[str, Any], update: dict[str, Any] | None) -> None:
    if node_name not in CHECKPOINT_NODE_NAMES:
        return
    try:
        workspace = container.get_workspace(task_id)
        workspace_blob = pickle.dumps(workspace, protocol=pickle.HIGHEST_PROTOCOL)
        merged = dict(state_before)
        if isinstance(update, dict):
            merged.update(update)
        container.store.save_task_checkpoint(task_id, node_name, merged, workspace_blob)
        hook = getattr(container, "_checkpoint_hook", None)
        if callable(hook):
            hook(task_id, node_name)
    except Exception:  # noqa: BLE001 - checkpoint 失败不阻断主任务，但记录 warning（无 checkpoint 则恢复时从头重跑）
        logger.warning("task checkpoint save failed task=%s node=%s", task_id, node_name, exc_info=True)


def wrap_checkpoint_node(container: Any, node_name: str, fn: Callable[[dict[str, Any]], dict[str, Any]]):
    def wrapped(state: dict[str, Any]) -> dict[str, Any]:
        state_before = dict(state)
        update = fn(state)
        save_checkpoint_after_node(container, str(state.get("task_id") or ""), node_name, state_before, update if isinstance(update, dict) else {})
        return update

    wrapped.__name__ = getattr(fn, "__name__", node_name)
    return wrapped


__all__ = ["CHECKPOINT_NODE_NAMES", "save_checkpoint_after_node", "wrap_checkpoint_node"]
