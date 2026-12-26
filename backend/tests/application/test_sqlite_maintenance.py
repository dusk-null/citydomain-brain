"""SQLite 维护能力（历史任务明细清理 + 压缩）测试。"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from app.domain.enums import DataMode, TaskStatus
from app.domain.events import new_event
from app.domain.task import TaskRecord
from app.infrastructure.sqlite_store import SqliteStore
from scripts.sqlite_maintenance import main as maintenance_main


def _iso_days_ago(days: int) -> str:
    return (datetime.now(UTC) - timedelta(days=days)).isoformat().replace("+00:00", "Z")


def _make_store(tmp_path) -> SqliteStore:
    return SqliteStore(f"sqlite:///{(tmp_path / 'maint.sqlite3').as_posix()}")


def _seed_task(store: SqliteStore, task_id: str, status: TaskStatus, finished_at: str | None, updated_at: str) -> None:
    task = TaskRecord(
        taskId=task_id,
        sessionId=f"session_{task_id}",
        threadId=f"thread_{task_id}",
        status=status,
        applicationType="PHARMACY",
        regionId="region_maint",
        userPrompt="维护测试任务",
        requestedDataMode=DataMode.MOCK,
        finishedAt=finished_at,
        updatedAt=updated_at,
    )
    store.create_task(task, {"newFacilityCount": 1}, {"serviceThresholdMeters": 800}, {})
    store.set_result(task_id, {"summary": "result"})
    store.set_candidates(task_id, {"candidates": []})
    store.set_layers(task_id, [{"layerId": "coverage", "geojson": {"type": "FeatureCollection", "features": []}}])
    store.append_event(new_event(task_id, "task_started"))
    store.append_audit(task_id, {"kind": "preserved_audit", "note": "应保留"})
    store.save_task_checkpoint(task_id, "node_a", {"state": 1}, b"blob")


def test_purge_removes_old_terminal_details_and_keeps_summary_audit(tmp_path):
    store = _make_store(tmp_path)
    old_finished = _iso_days_ago(45)
    _seed_task(store, "task_old_done", TaskStatus.COMPLETED, old_finished, old_finished)
    recent_finished = _iso_days_ago(2)
    _seed_task(store, "task_recent_done", TaskStatus.COMPLETED, recent_finished, recent_finished)
    _seed_task(store, "task_old_failed", TaskStatus.FAILED, _iso_days_ago(40), _iso_days_ago(40))
    # 运行中任务即使时间很早也不能清理
    _seed_task(store, "task_still_running", TaskStatus.RUNNING, None, _iso_days_ago(60))

    cutoff = _iso_days_ago(30)

    preview = store.purge_task_details_before(cutoff, dry_run=True)
    assert preview["tasks"] == 2
    assert preview["rows"] == {"layers": 2, "candidates": 2, "results": 2, "events": 2, "task_checkpoints": 2, "task_leases": 0}
    assert store.get_result("task_old_done") is not None  # dry-run 不落盘

    outcome = store.purge_task_details_before(cutoff)
    assert outcome["tasks"] == 2
    assert outcome["rows"]["layers"] == 2 and outcome["rows"]["events"] == 2

    # 过期任务：重明细清空，摘要与审计保留
    assert store.get_task("task_old_done") is not None
    assert store.get_result("task_old_done") is None
    assert store.get_candidates("task_old_done") is None
    assert store.get_layer_payloads("task_old_done") == {}
    assert store.get_events("task_old_done") == []
    assert store.get_task_checkpoint("task_old_done") is None
    assert store.get_events("task_old_failed") == []
    audits = store.get_audit_log("task_old_done")
    assert any(entry.get("kind") == "preserved_audit" for entry in audits)

    # 近期与运行中任务完全不受影响
    assert store.get_result("task_recent_done") is not None
    assert len(store.get_layer_payloads("task_recent_done")) == 1
    assert store.get_result("task_still_running") is not None
    assert store.get_events("task_still_running")

    # 再次执行不重复计数
    again = store.purge_task_details_before(cutoff)
    assert again["tasks"] == 2 and sum(again["rows"].values()) == 0


def test_compact_returns_size_accounting_without_corrupting_data(tmp_path):
    store = _make_store(tmp_path)
    _seed_task(store, "task_compact", TaskStatus.COMPLETED, _iso_days_ago(1), _iso_days_ago(1))
    before = store.path.stat().st_size
    outcome = store.compact()
    assert outcome["sizeBeforeBytes"] == before
    assert outcome["sizeAfterBytes"] == store.path.stat().st_size
    assert outcome["reclaimedBytes"] == max(0, outcome["sizeBeforeBytes"] - outcome["sizeAfterBytes"])
    assert store.get_result("task_compact") is not None


def test_maintenance_cli_dry_run_and_vacuum_only(tmp_path, capsys):
    store = _make_store(tmp_path)
    _seed_task(store, "task_cli_old", TaskStatus.CANCELLED, _iso_days_ago(20), _iso_days_ago(20))
    url = store.database_url

    code = maintenance_main(["--database-url", url, "--days", "7", "--dry-run"])
    assert code == 0
    dry_report = json.loads(capsys.readouterr().out)
    assert dry_report["purge"]["dryRun"] is True and dry_report["purge"]["tasks"] == 1
    assert "compact" not in dry_report
    assert store.get_result("task_cli_old") is not None

    code = maintenance_main(["--database-url", url, "--days", "7"])
    assert code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["purge"]["tasks"] == 1
    assert "compact" in report
    assert store.get_result("task_cli_old") is None
    assert store.get_task("task_cli_old") is not None

    code = maintenance_main(["--database-url", url, "--vacuum-only"])
    assert code == 0
    vacuum_report = json.loads(capsys.readouterr().out)
    assert "purge" not in vacuum_report and "compact" in vacuum_report
