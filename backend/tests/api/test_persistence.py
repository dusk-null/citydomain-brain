"""阶段 19：SQLite 持久化、重启恢复、多实例共享存储与原子 claim。"""

from __future__ import annotations

import threading

from app.domain.enums import DataMode, TaskStatus
from app.domain.events import utc_now_iso
from app.domain.task import TaskRecord
from app.infrastructure.sqlite_store import SqliteStore
from tests.api.test_agent_chat import _fake_district
from tests.conftest import draw_region, make_client, make_settings, wait_task


def _db_url(tmp_path) -> str:
    return f"sqlite:///{(tmp_path / 'citydomain-test.sqlite3').as_posix()}"


def _chat(client, **body):
    resp = client.post("/api/v1/agent/chat", json=body)
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def test_sqlite_persists_sessions_tasks_results_audit_and_multi_instance_shared_reads(tmp_path):
    settings = make_settings(database_url=_db_url(tmp_path), data_mode="MOCK")
    sid = "persist_shared_session"
    with make_client(settings) as c1, make_client(settings) as c2:
        assert c1.get("/health").json()["data"]["runtimeLimits"]["taskStore"] == "sqlite"
        assert c1.get("/health").json()["data"]["runtimeLimits"]["restartLosesTasks"] is False
        _fake_district(c1.app.state.container)
        first = _chat(c1, sessionId=sid, message="分析深圳市南山区药店覆盖，推荐 2 家，服务半径 800 米", dataMode="MOCK")
        assert first["canConfirm"] is True and first["taskCreated"] is None and first["draft"]["regionId"]
        region_id = first["draft"]["regionId"]
        # 另一个实例（不同 Container/进程内对象）立即读到 SQLite 里的会话审计与草稿
        audit2 = c2.get(f"/api/v1/agent/sessions/{sid}/audit").json()["data"]
        assert audit2["count"] == 1 and audit2["turns"][0]["parseSource"]
        # 用第二个实例确认：读取 c1 写入的 region/draft，在自己的执行器创建并完成任务
        confirmed = _chat(c2, sessionId=sid, confirm=True, dataMode="MOCK")
        task_id = confirmed["taskCreated"]["taskId"]
        final = wait_task(c1, task_id, timeout=30)
        assert final["status"] == "COMPLETED", final.get("error")
        result = c1.get(f"/api/v1/tasks/{task_id}/result").json()["data"]
        assert result["parameters"]["newFacilityCount"]["effectiveValue"] == 2
        audit = c1.get(f"/api/v1/tasks/{task_id}/audit").json()["data"]
        assert audit["count"] > 0
        layers = c2.get(f"/api/v1/tasks/{task_id}/layers").json()["data"]
        assert layers["count"] > 0

    # 重启（全新 app/Container，新线程池）：已完成任务、结果、审计、会话草稿都在
    with make_client(settings) as c3:
        restored = c3.get(f"/api/v1/tasks/{task_id}").json()["data"]
        assert restored["status"] == "COMPLETED" and restored["regionId"] == region_id
        assert c3.get(f"/api/v1/tasks/{task_id}/result").json()["data"]["taskId"] == task_id
        assert c3.get(f"/api/v1/tasks/{task_id}/audit").json()["data"]["count"] == audit["count"]
        assert c3.get(f"/api/v1/tasks/{task_id}/layers").json()["data"]["count"] == layers["count"]
        session = c3.get(f"/api/v1/agent/sessions/{sid}/audit").json()["data"]
        assert session["turnCount"] >= 2 and session["lastTaskId"] == task_id
        # 会话草稿也持久化：新实例确认无需重新解析区域/参数
        again = _chat(c3, sessionId=sid, confirm=True, dataMode="MOCK")
        again_id = again["taskCreated"]["taskId"]
        assert wait_task(c3, again_id, timeout=30)["status"] == "COMPLETED"


def test_restart_requeues_interrupted_running_task_and_clears_stale_outputs(tmp_path):
    settings = make_settings(database_url=_db_url(tmp_path), data_mode="MOCK")
    task_id = "task_interrupted_restart"
    with make_client(settings) as c1:
        region_id = draw_region(c1)
        container = c1.app.state.container
        task = TaskRecord(
            taskId=task_id,
            sessionId="interrupted_session",
            threadId="thread_interrupted",
            status=TaskStatus.RUNNING,
            applicationType="PHARMACY",
            regionId=region_id,
            userPrompt="分析当前区域药店覆盖情况，推荐 1 家，服务半径 800 米",
            requestedDataMode=DataMode.MOCK,
            currentStage="GENERATING_CANDIDATES",
            progress=0.5,
            startedAt=utc_now_iso(),
        )
        container.store.create_task(task, {}, {"newFacilityCount": 1, "serviceThresholdMeters": 800}, {})
        container.store.set_result(task_id, {"stale": True})
        container.store.append_audit(task_id, {"kind": "before_crash", "note": "保留的审计"})

    with make_client(settings) as c2:
        assert c2.app.state.container.recovery["interruptedRequeued"] >= 1
        final = wait_task(c2, task_id, timeout=40)
        assert final["status"] == "COMPLETED", final.get("error")
        result = c2.get(f"/api/v1/tasks/{task_id}/result").json()["data"]
        assert result.get("taskId") == task_id and "stale" not in result
        audit = c2.get(f"/api/v1/tasks/{task_id}/audit").json()["data"]["entries"]
        assert any(e.get("kind") == "before_crash" for e in audit)  # 审计保留
        assert final["parameters"]["newFacilityCount"]["effectiveValue"] == 1
        events = c2.get(f"/api/v1/tasks/{task_id}/events").text
        assert "task_started" in events and "task_completed" in events


def test_sqlite_claim_queued_task_is_atomic_across_two_instances(tmp_path):
    store_a = SqliteStore(_db_url(tmp_path))
    store_b = SqliteStore(_db_url(tmp_path))
    task = TaskRecord(
        taskId="task_atomic_claim",
        sessionId="claim_session",
        threadId="claim_thread",
        status=TaskStatus.QUEUED,
        regionId="region_x",
        userPrompt="claim test",
        requestedDataMode=DataMode.MOCK,
    )
    store_a.create_task(task, {}, {"newFacilityCount": 0}, {})
    results: list[TaskRecord | None] = []
    barrier = threading.Barrier(2)

    def worker(store: SqliteStore) -> None:
        barrier.wait()
        results.append(store.claim_queued_task(task.taskId, utc_now_iso()))

    threads = [threading.Thread(target=worker, args=(store_a,)), threading.Thread(target=worker, args=(store_b,))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert sum(1 for item in results if item is not None) == 1
    assert store_b.get_task(task.taskId).status == TaskStatus.RUNNING
    # 同一任务再次 claim/不同实例重复提交都被拒绝
    assert store_a.claim_queued_task(task.taskId, utc_now_iso()) is None
    assert store_b.claim_queued_task(task.taskId, utc_now_iso()) is None
