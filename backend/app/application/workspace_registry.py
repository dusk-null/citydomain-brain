"""分析任务运行时 Workspace 注册表（Application 层进程内状态；不持久化、不进入 State）。"""

from __future__ import annotations

import threading

from app.application.workspace import TaskWorkspace


class WorkspaceRegistry:
    def __init__(self) -> None:
        self.workspaces: dict[str, TaskWorkspace] = {}
        self._lock = threading.RLock()

    def create(self, task_id: str) -> TaskWorkspace:
        with self._lock:
            ws = TaskWorkspace(task_id=task_id)
            self.workspaces[task_id] = ws
            return ws

    def get(self, task_id: str) -> TaskWorkspace:
        with self._lock:
            return self.workspaces[task_id]

    def restore(self, task_id: str, workspace: TaskWorkspace) -> None:
        with self._lock:
            self.workspaces[task_id] = workspace

    def remove(self, task_id: str) -> None:
        with self._lock:
            self.workspaces.pop(task_id, None)


__all__ = ["WorkspaceRegistry"]
