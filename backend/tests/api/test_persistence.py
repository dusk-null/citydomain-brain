"""阶段 19：SQLite 持久化、重启恢复、多实例共享存储与原子 claim。"""

from __future__ import annotations

import sqlite3
import threading
import time

from app.domain.enums import DataMode, TaskStatus
from app.domain.events import utc_now_iso
from app.domain.task import TaskRecord
from app.infrastructure.sqlite_store import SqliteStore, sqlite_path_from_url
from tests.api.test_agent_chat import _fake_district
from tests.conftest import create_task, draw_region, make_client, make_settings, wait_task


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
        confirmed = _chat(c2, sessionId=sid, confirm=True, dataMode="MOCK", confirmationToken=first["confirmationToken"])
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
        # 一次性确认凭据不会随重启复用：旧确认被拒绝，但会话草稿仍持久化，可重新生成确认卡
        stale_confirm = _chat(c3, sessionId=sid, confirm=True, dataMode="MOCK", confirmationToken=first["confirmationToken"])
        assert stale_confirm["taskCreated"] is None
        assert any(event["type"] == "error_card" and event["data"]["code"] == "CONFIRMATION_REQUIRED" for event in stale_confirm["uiEvents"])
        reparsed = _chat(c3, sessionId=sid, message="分析当前区域药店覆盖，推荐 2 家，服务半径 800 米", currentRegionId=region_id, dataMode="MOCK")
        assert reparsed["canConfirm"] is True and reparsed["confirmationToken"].startswith("confirm_")
        again = _chat(c3, sessionId=sid, confirm=True, dataMode="MOCK", confirmationToken=reparsed["confirmationToken"])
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


def test_sqlite_lease_prevents_active_running_task_reclaim_until_expiry(tmp_path):
    store_a = SqliteStore(_db_url(tmp_path))
    store_b = SqliteStore(_db_url(tmp_path))
    task = TaskRecord(
        taskId="task_lease_guard",
        sessionId="lease_session",
        threadId="lease_thread",
        status=TaskStatus.QUEUED,
        regionId="region_x",
        userPrompt="lease test",
        requestedDataMode=DataMode.MOCK,
    )
    store_a.create_task(task, {}, {"newFacilityCount": 0}, {})
    claimed = store_a.claim_queued_task(task.taskId, utc_now_iso(), owner_id="old_worker", lease_seconds=30)
    assert claimed is not None
    lease = store_b.get_task_lease(task.taskId)
    assert lease and lease["ownerId"] == "old_worker" and lease["active"] is True
    # 另一实例启动恢复：旧实例心跳租约仍有效 → 不能回收 RUNNING
    assert store_b.requeue_interrupted_task(task.taskId) is False
    assert store_b.get_task(task.taskId).status == TaskStatus.RUNNING
    # 只有当前 owner 可以续租；续租后仍阻止回收
    assert store_b.heartbeat_task_lease(task.taskId, "wrong_owner") is False
    assert store_a.heartbeat_task_lease(task.taskId, "old_worker", 30) is True
    assert store_b.requeue_interrupted_task(task.taskId) is False

    # 模拟进程崩溃后心跳停止、租约过期：现在可以被新实例安全回收
    conn = sqlite3.connect(str(sqlite_path_from_url(_db_url(tmp_path))))
    conn.execute("UPDATE task_leases SET expires_at=? WHERE task_id=?", (time.time() - 1, task.taskId))
    conn.commit()
    conn.close()
    assert store_b.get_task_lease(task.taskId)["active"] is False
    assert store_b.requeue_interrupted_task(task.taskId) is True
    assert store_b.get_task(task.taskId).status == TaskStatus.QUEUED
    assert store_b.get_task_lease(task.taskId) is None


def test_startup_recovery_skips_running_task_with_active_lease_and_reclaims_after_expiry(tmp_path):
    settings = make_settings(database_url=_db_url(tmp_path), data_mode="MOCK")
    task_id = "task_active_lease_recovery"
    with make_client(settings) as c1:
        region_id = draw_region(c1)
        store = c1.app.state.container.store
        task = TaskRecord(
            taskId=task_id,
            sessionId="lease_recovery_session",
            threadId="lease_recovery_thread",
            status=TaskStatus.QUEUED,
            regionId=region_id,
            userPrompt="活跃租约恢复测试，推荐 1 家，半径 800 米",
            requestedDataMode=DataMode.MOCK,
        )
        store.create_task(task, {}, {"newFacilityCount": 1, "serviceThresholdMeters": 800}, {})
        claimed = store.claim_queued_task(task_id, utc_now_iso(), owner_id="live_worker_elsewhere", lease_seconds=300)
        assert claimed is not None
    with make_client(settings) as c2:
        assert c2.app.state.container.recovery["activeLeaseSkipped"] >= 1
        assert c2.app.state.container.store.get_task(task_id).status == TaskStatus.RUNNING
    # 租约过期后再启动：安全回收并重跑完成
    conn = sqlite3.connect(str(sqlite_path_from_url(_db_url(tmp_path))))
    conn.execute("UPDATE task_leases SET expires_at=? WHERE task_id=?", (time.time() - 1, task_id))
    conn.commit()
    conn.close()
    with make_client(settings) as c3:
        final = wait_task(c3, task_id, timeout=40)
        assert final["status"] == "COMPLETED", final.get("error")
        deadline = time.time() + 3
        while time.time() < deadline and c3.app.state.container.store.get_task_lease(task_id) is not None:
            time.sleep(0.05)
        assert c3.app.state.container.store.get_task_lease(task_id) is None


def test_executor_completion_releases_lease(tmp_path):
    settings = make_settings(database_url=_db_url(tmp_path), data_mode="MOCK")
    with make_client(settings) as client:
        region_id = draw_region(client)
        task_id = create_task(client, region_id, data_mode="MOCK", analysis_config={"newFacilityCount": {"value": 1, "source": "USER_EXPLICIT"}})
        assert wait_task(client, task_id, timeout=30)["status"] == "COMPLETED"
        store = client.app.state.container.store
        deadline = time.time() + 3
        while time.time() < deadline and store.get_task_lease(task_id) is not None:
            time.sleep(0.05)
        assert store.get_task_lease(task_id) is None


def test_agent_long_term_memory_persists_in_sqlite_across_restart(tmp_path):
    settings = make_settings(database_url=_db_url(tmp_path), data_mode="MOCK")

    def write_pref(memory: dict) -> None:
        memory["preferences"] = {"serviceThresholdMeters": {"key": "serviceThresholdMeters", "value": "1000", "note": "用户默认", "updatedAt": utc_now_iso()}}

    with make_client(settings) as c1:
        c1.app.state.container.store.mutate_agent_memory("anon_user_memory_persist", write_pref)
    with make_client(settings) as c2:
        memory = c2.app.state.container.store.get_agent_memory("anon_user_memory_persist")
        assert memory["preferences"]["serviceThresholdMeters"]["value"] == "1000"
        assert c2.app.state.container.store.get_agent_memory("other_user") == {}


def _run_two_concurrent_writers(store_a: SqliteStore, store_b: SqliteStore, session_id: str) -> list[Exception]:
    barrier = threading.Barrier(2)
    errors: list[Exception] = []

    def write(store: SqliteStore, label: str) -> None:
        barrier.wait(timeout=10)
        try:
            store.mutate_agent_session(session_id, lambda session: session.setdefault("writers", []).append(label))
        except Exception as exc:  # 收集线程异常，交给主线程断言
            errors.append(exc)

    threads = [
        threading.Thread(target=write, args=(store_a, "a")),
        threading.Thread(target=write, args=(store_b, "b")),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=15)
    return errors


def test_sqlite_wal_concurrent_first_writes_do_not_fail_with_readonly(tmp_path):
    """回归：Windows + WAL 下最后连接关闭会删 -wal/-shm，两个新实例同时首次写曾立即报 readonly。"""
    url = _db_url(tmp_path)
    for round_index in range(5):
        store_a = SqliteStore(url)
        store_b = SqliteStore(url)
        session_id = f"wal_race_{round_index}"
        store_a.mutate_agent_session(session_id, lambda session: session.setdefault("writers", []).append("seed"))
        assert _run_two_concurrent_writers(store_a, store_b, session_id) == []
        assert sorted(store_a.get_agent_session(session_id)["writers"]) == ["a", "b", "seed"]
