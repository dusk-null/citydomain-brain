"""阶段 27：任务节点级 checkpoint 崩溃/重启恢复（从最近完成的重节点继续，而不是整任务从头重跑）。"""

from __future__ import annotations

import time

from app.domain.enums import TaskStatus
from tests.conftest import create_task, draw_region, make_client, make_settings, wait_task


def test_interrupted_task_resumes_from_checkpoint_after_restart(tmp_path):
    db_url = f"sqlite:///{(tmp_path / 'checkpoint.sqlite3').as_posix()}"
    settings = make_settings(database_url=db_url, data_mode="MOCK", task_max_workers=1)
    hit: list[str] = []
    with make_client(settings) as c1:
        region_id = draw_region(c1)
        container = c1.app.state.container

        def simulated_crash(task_id: str, node: str) -> None:
            if node == "run_optimization":
                hit.append(task_id)
                raise SystemExit("simulated power loss after checkpoint")

        container._checkpoint_hook = simulated_crash  # noqa: SLF001 - test-only crash injection hook
        task_id = create_task(
            c1,
            region_id,
            data_mode="MOCK",
            analysis_config={"newFacilityCount": {"value": 2, "source": "USER_EXPLICIT"}},
        )
        deadline = time.time() + 30
        while time.time() < deadline and not hit:
            time.sleep(0.02)
        assert hit == [task_id]
        cp = container.store.get_task_checkpoint(task_id)
        assert cp is not None and cp["node"] == "run_optimization"
        assert cp["state"].get("optimization_summary") or cp["state"].get("coverage_metrics")
        # 线程 finally 释放租约后，任务仍 RUNNING（硬中断）
        deadline = time.time() + 5
        while time.time() < deadline and container.store.get_task_lease(task_id) is not None:
            time.sleep(0.05)
        assert container.store.get_task_lease(task_id) is None
        assert container.store.get_task(task_id).status == TaskStatus.RUNNING

    with make_client(settings) as c2:
        assert c2.app.state.container.recovery["interruptedRequeued"] >= 1
        final = wait_task(c2, task_id, timeout=45)
        assert final["status"] == "COMPLETED", final.get("error")
        result = c2.get(f"/api/v1/tasks/{task_id}/result").json()["data"]
        assert result["taskId"] == task_id
        assert result["optimization"]["hasSolution"] is True
        assert len(result["datasets"]) >= 1
        assert c2.app.state.container.store.get_task_checkpoint(task_id) is None
        audit = c2.get(f"/api/v1/tasks/{task_id}/audit").json()["data"]["entries"]
        resumes = [entry for entry in audit if entry.get("kind") == "task_resume"]
        assert resumes and resumes[-1].get("fromNode") == "run_optimization"
