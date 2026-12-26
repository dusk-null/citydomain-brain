"""SQLite 持久化存储（阶段 19）：任务/区域/事件/结果/审计/会话记忆跨进程共享。

- WAL + busy_timeout；每个实例直接读写同一 SQLite 文件，不依赖进程内缓存；
- 支持多实例读取与 SSE 轮询（store 每次读取 SQLite）；
- 任务执行通过 ``claim_queued_task`` 的 BEGIN IMMEDIATE 原子领取，多个实例只有一个能执行同一任务；
- 重启恢复：Container 初始化后调用 ``TaskExecutor.recover_tasks``，RUNNING 中断任务重置为 QUEUED 并重跑；
- 只持久化可序列化的领域模型/JSON（不持久化地图/LLM 客户端对象）。
"""

from __future__ import annotations

import copy
import json
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.domain.enums import TaskStatus, can_transition
from app.domain.events import EventEnvelope, utc_now_iso
from app.domain.region import RegionRecord
from app.domain.task import TaskRecord

_WRITE_RETRY_ATTEMPTS = 8
_WRITE_RETRY_BASE_DELAY_SECONDS = 0.01
_WRITE_RETRY_MAX_DELAY_SECONDS = 0.25


def _is_retryable_sqlite_error(exc: sqlite3.OperationalError) -> bool:
    """SQLITE_BUSY / SQLITE_LOCKED / SQLITE_READONLY 视为可重试的瞬时锁竞争。"""
    code = getattr(exc, "sqlite_errorcode", None)
    if isinstance(code, int) and code > 0 and (code & 0xFF) in (5, 6, 8):
        return True
    text = str(exc).lower()
    return "readonly" in text or "database is locked" in text or "database table is locked" in text


def _parse_iso_datetime(value: str) -> datetime:
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def _loads(value: str | None) -> Any:
    if value is None or value == "":
        return None
    return json.loads(value)


def sqlite_path_from_url(database_url: str) -> Path:
    url = (database_url or "").strip()
    if not url.startswith("sqlite:///"):
        raise ValueError("仅支持 sqlite:/// 路径形式的 DATABASE_URL")
    raw = url[len("sqlite:///") :]
    if raw.startswith("/") and len(raw) > 3 and raw[2] == ":":
        raw = raw[1:]  # Windows: sqlite:////D:/... 的绝对路径
    return Path(raw)


_SCHEMA = """
CREATE TABLE IF NOT EXISTS regions (
    region_id TEXT PRIMARY KEY,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks (
    task_id TEXT PRIMARY KEY,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS task_configs (
    task_id TEXT PRIMARY KEY,
    explicit_config TEXT NOT NULL,
    parsed_config TEXT NOT NULL,
    auto_config TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    task_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    event_id TEXT NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (task_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_events_task_seq ON events(task_id, seq);
CREATE TABLE IF NOT EXISTS results (
    task_id TEXT PRIMARY KEY,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS candidates (
    task_id TEXT PRIMARY KEY,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS layers (
    task_id TEXT NOT NULL,
    layer_id TEXT NOT NULL,
    ord INTEGER NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (task_id, layer_id)
);
CREATE TABLE IF NOT EXISTS audit_logs (
    task_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (task_id, seq)
);
CREATE TABLE IF NOT EXISTS agent_sessions (
    session_id TEXT PRIMARY KEY,
    payload TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS task_leases (
    task_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    expires_at REAL NOT NULL,
    heartbeat_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS task_checkpoints (
    task_id TEXT PRIMARY KEY,
    node TEXT NOT NULL,
    state_json TEXT NOT NULL,
    workspace_blob BLOB NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS agent_memories (
    memory_key TEXT PRIMARY KEY,
    payload TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


class SqliteStore:
    def __init__(self, database_url: str) -> None:
        self.database_url = database_url
        self.path = sqlite_path_from_url(database_url)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        with self.lock:
            self._initialize()

    # ------------------------------------------------------------- low level
    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=30000")
        return conn

    @staticmethod
    def _retry_delay(attempt: int) -> float:
        return min(_WRITE_RETRY_MAX_DELAY_SECONDS, _WRITE_RETRY_BASE_DELAY_SECONDS * (2 ** (attempt - 1)))

    def _initialize(self) -> None:
        # 并发首次建连时 WAL/-shm 文件可能正被另一个连接创建/删除，短暂重试即可恢复。
        attempt = 0
        while True:
            conn: sqlite3.Connection | None = None
            try:
                conn = self._connect()
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
                conn.executescript(_SCHEMA)
                conn.commit()
                return
            except sqlite3.OperationalError as exc:
                attempt += 1
                if not _is_retryable_sqlite_error(exc) or attempt >= _WRITE_RETRY_ATTEMPTS:
                    raise
                time.sleep(self._retry_delay(attempt))
            finally:
                if conn is not None:
                    conn.close()

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        with self.lock:
            attempt = 0
            while True:
                conn: sqlite3.Connection | None = None
                try:
                    conn = self._connect()
                    conn.execute("BEGIN IMMEDIATE")
                    break
                except sqlite3.OperationalError as exc:
                    if conn is not None:
                        conn.close()
                    attempt += 1
                    # Windows + WAL：最后一个连接关闭后 -wal/-shm 被删除；两个新连接同时首次写时，
                    # 其中一个会立刻报 SQLITE_READONLY（不会等待 busy_timeout）。换新连接短暂退避重试即可。
                    if not _is_retryable_sqlite_error(exc) or attempt >= _WRITE_RETRY_ATTEMPTS:
                        raise
                    time.sleep(self._retry_delay(attempt))
            assert conn is not None
            try:
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
            finally:
                conn.close()

    @contextmanager
    def _read(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    # --------------------------------------------------------------- regions
    def add_region(self, region: RegionRecord) -> None:
        with self._write() as conn:
            conn.execute(
                "INSERT INTO regions(region_id, payload) VALUES (?, ?) ON CONFLICT(region_id) DO UPDATE SET payload=excluded.payload",
                (region.regionId, _dumps(region.model_dump(mode="json"))),
            )

    def get_region(self, region_id: str) -> RegionRecord | None:
        with self.lock, closing(self._connect()) as conn:
            row = conn.execute("SELECT payload FROM regions WHERE region_id=?", (region_id,)).fetchone()
            return RegionRecord.model_validate(_loads(row["payload"])) if row is not None else None

    # ----------------------------------------------------------------- tasks
    def create_task(
        self,
        task: TaskRecord,
        explicit_config: dict[str, Any],
        parsed_config: dict[str, Any] | None = None,
        auto_config: dict[str, Any] | None = None,
    ) -> None:
        with self._write() as conn:
            exists = conn.execute("SELECT 1 FROM tasks WHERE task_id=?", (task.taskId,)).fetchone()
            if exists is not None:
                raise ValueError(f"task already exists: {task.taskId}")
            conn.execute("INSERT INTO tasks(task_id, payload) VALUES (?, ?)", (task.taskId, _dumps(task.model_dump(mode="json"))))
            conn.execute(
                "INSERT INTO task_configs(task_id, explicit_config, parsed_config, auto_config) VALUES (?, ?, ?, ?)",
                (
                    task.taskId,
                    _dumps(explicit_config or {}),
                    _dumps(parsed_config or {}),
                    _dumps(auto_config or {}),
                ),
            )
            conn.execute("DELETE FROM events WHERE task_id=?", (task.taskId,))
            conn.execute("DELETE FROM audit_logs WHERE task_id=?", (task.taskId,))
            conn.execute("DELETE FROM results WHERE task_id=?", (task.taskId,))
            conn.execute("DELETE FROM candidates WHERE task_id=?", (task.taskId,))
            conn.execute("DELETE FROM layers WHERE task_id=?", (task.taskId,))

    def get_task(self, task_id: str) -> TaskRecord | None:
        with self.lock, closing(self._connect()) as conn:
            row = conn.execute("SELECT payload FROM tasks WHERE task_id=?", (task_id,)).fetchone()
            if row is None:
                return None
            return TaskRecord.model_validate(_loads(row["payload"]))

    def list_tasks(self) -> list[TaskRecord]:
        with self.lock, closing(self._connect()) as conn:
            rows = conn.execute("SELECT payload FROM tasks ORDER BY rowid").fetchall()
            return [TaskRecord.model_validate(_loads(row["payload"])) for row in rows]

    def _configs(self, task_id: str) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        with self.lock, closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT explicit_config, parsed_config, auto_config FROM task_configs WHERE task_id=?", (task_id,)
            ).fetchone()
            if row is None:
                return {}, {}, {}
            return _loads(row["explicit_config"]) or {}, _loads(row["parsed_config"]) or {}, _loads(row["auto_config"]) or {}

    def get_explicit_config(self, task_id: str) -> dict[str, Any]:
        return copy.deepcopy(self._configs(task_id)[0])

    def set_explicit_config(self, task_id: str, config: dict[str, Any]) -> None:
        with self._write() as conn:
            conn.execute(
                "INSERT INTO task_configs(task_id, explicit_config, parsed_config, auto_config) VALUES (?, ?, '{}', '{}') "
                "ON CONFLICT(task_id) DO UPDATE SET explicit_config=excluded.explicit_config",
                (task_id, _dumps(config or {})),
            )

    def get_parsed_config(self, task_id: str) -> dict[str, Any]:
        return copy.deepcopy(self._configs(task_id)[1])

    def get_auto_config(self, task_id: str) -> dict[str, Any]:
        return copy.deepcopy(self._configs(task_id)[2])

    # ---------------------------------------------------------------- audit
    def append_audit(self, task_id: str, entry: dict[str, Any]) -> dict[str, Any]:
        with self._write() as conn:
            if conn.execute("SELECT 1 FROM tasks WHERE task_id=?", (task_id,)).fetchone() is None:
                raise KeyError(task_id)
            row = conn.execute("SELECT COALESCE(MAX(seq), 0) AS m FROM audit_logs WHERE task_id=?", (task_id,)).fetchone()
            seq = int(row["m"]) + 1
            record = copy.deepcopy(entry)
            record.setdefault("taskId", task_id)
            record.setdefault("at", utc_now_iso())
            record["seq"] = seq
            conn.execute("INSERT INTO audit_logs(task_id, seq, payload) VALUES (?, ?, ?)", (task_id, seq, _dumps(record)))
            return copy.deepcopy(record)

    def get_audit_log(self, task_id: str) -> list[dict[str, Any]]:
        with self.lock, closing(self._connect()) as conn:
            rows = conn.execute("SELECT payload FROM audit_logs WHERE task_id=? ORDER BY seq", (task_id,)).fetchall()
            return [_loads(row["payload"]) for row in rows]

    def update_task(self, task_id: str, mutator: Callable[[TaskRecord], None]) -> TaskRecord:
        with self._write() as conn:
            row = conn.execute("SELECT payload FROM tasks WHERE task_id=?", (task_id,)).fetchone()
            if row is None:
                raise KeyError(task_id)
            task = TaskRecord.model_validate(_loads(row["payload"]))
            mutator(task)
            task.updatedAt = utc_now_iso()
            conn.execute("UPDATE tasks SET payload=? WHERE task_id=?", (_dumps(task.model_dump(mode="json")), task_id))
            return task.model_copy(deep=True)

    def set_task_status(self, task_id: str, target: TaskStatus, **fields: Any) -> TaskRecord:
        with self._write() as conn:
            row = conn.execute("SELECT payload FROM tasks WHERE task_id=?", (task_id,)).fetchone()
            if row is None:
                raise KeyError(task_id)
            task = TaskRecord.model_validate(_loads(row["payload"]))
            if not can_transition(task.status, target):
                raise ValueError(f"illegal task transition: {task.status} -> {target}")
            task.status = target
            for key, value in fields.items():
                setattr(task, key, value)
            if target in (TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED):
                task.finishedAt = task.finishedAt or utc_now_iso()
            task.updatedAt = utc_now_iso()
            conn.execute("UPDATE tasks SET payload=? WHERE task_id=?", (_dumps(task.model_dump(mode="json")), task_id))
            return task.model_copy(deep=True)

    def claim_queued_task(self, task_id: str, started_at: str, *, owner_id: str = "local", lease_seconds: float = 60.0) -> TaskRecord | None:
        """BEGIN IMMEDIATE 原子领取；跨实例只有一个能成功。"""
        with self._write() as conn:
            row = conn.execute("SELECT payload FROM tasks WHERE task_id=?", (task_id,)).fetchone()
            if row is None:
                return None
            task = TaskRecord.model_validate(_loads(row["payload"]))
            if task.status != TaskStatus.QUEUED:
                return None
            task.status = TaskStatus.RUNNING
            task.startedAt = started_at
            task.finishedAt = None
            task.currentStage = "PARSING_INTENT"
            task.progress = None
            task.error = None
            task.clarification = None
            task.warnings = []
            task.dataModeFallback = None
            task.effectiveDataMode = None
            task.updatedAt = utc_now_iso()
            conn.execute("UPDATE tasks SET payload=? WHERE task_id=?", (_dumps(task.model_dump(mode="json")), task_id))
            now = time.time()
            conn.execute(
                "INSERT INTO task_leases(task_id, owner_id, expires_at, heartbeat_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(task_id) DO UPDATE SET owner_id=excluded.owner_id, expires_at=excluded.expires_at, heartbeat_at=excluded.heartbeat_at",
                (task_id, owner_id, now + max(1.0, float(lease_seconds)), utc_now_iso()),
            )
            return task.model_copy(deep=True)

    def heartbeat_task_lease(self, task_id: str, owner_id: str, lease_seconds: float = 60.0) -> bool:
        """续租：只有当前 lease owner 能续租；租约已过期但 owner 仍相同的进程只要还活着也允许续上。"""
        with self._write() as conn:
            row = conn.execute("SELECT owner_id FROM task_leases WHERE task_id=?", (task_id,)).fetchone()
            if row is None or row["owner_id"] != owner_id:
                return False
            conn.execute(
                "UPDATE task_leases SET expires_at=?, heartbeat_at=? WHERE task_id=? AND owner_id=?",
                (time.time() + max(1.0, float(lease_seconds)), utc_now_iso(), task_id, owner_id),
            )
            return True

    def get_task_lease(self, task_id: str) -> dict[str, Any] | None:
        with self.lock, closing(self._connect()) as conn:
            row = conn.execute("SELECT task_id, owner_id, expires_at, heartbeat_at FROM task_leases WHERE task_id=?", (task_id,)).fetchone()
            if row is None:
                return None
            return {"taskId": row["task_id"], "ownerId": row["owner_id"], "expiresAt": float(row["expires_at"]), "heartbeatAt": row["heartbeat_at"], "active": float(row["expires_at"]) > time.time()}

    # ----------------------------------------------------- task resume checkpoints
    def save_task_checkpoint(self, task_id: str, node: str, state: dict[str, Any], workspace_blob: bytes) -> None:
        with self._write() as conn:
            conn.execute(
                "INSERT INTO task_checkpoints(task_id, node, state_json, workspace_blob, created_at) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(task_id) DO UPDATE SET node=excluded.node, state_json=excluded.state_json, workspace_blob=excluded.workspace_blob, created_at=excluded.created_at",
                (task_id, node, _dumps(state), sqlite3.Binary(workspace_blob), utc_now_iso()),
            )

    def get_task_checkpoint(self, task_id: str) -> dict[str, Any] | None:
        with self.lock, closing(self._connect()) as conn:
            row = conn.execute("SELECT node, state_json, workspace_blob, created_at FROM task_checkpoints WHERE task_id=?", (task_id,)).fetchone()
            if row is None:
                return None
            return {"node": row["node"], "state": _loads(row["state_json"]), "workspaceBlob": bytes(row["workspace_blob"]), "createdAt": row["created_at"]}

    def delete_task_checkpoint(self, task_id: str) -> None:
        with self._write() as conn:
            conn.execute("DELETE FROM task_checkpoints WHERE task_id=?", (task_id,))

    def release_task_lease(self, task_id: str, owner_id: str) -> bool:
        with self._write() as conn:
            cur = conn.execute("DELETE FROM task_leases WHERE task_id=? AND owner_id=?", (task_id, owner_id))
            return cur.rowcount > 0

    def requeue_interrupted_task(self, task_id: str) -> bool:
        """重启恢复：仅当 RUNNING 任务没有有效租约（崩溃/租约过期）时重置为 QUEUED 并清旧输出。"""
        with self._write() as conn:
            row = conn.execute("SELECT payload FROM tasks WHERE task_id=?", (task_id,)).fetchone()
            if row is None:
                return False
            task = TaskRecord.model_validate(_loads(row["payload"]))
            if task.status != TaskStatus.RUNNING:
                return False
            lease = conn.execute("SELECT owner_id, expires_at FROM task_leases WHERE task_id=?", (task_id,)).fetchone()
            if lease is not None and float(lease["expires_at"]) > time.time():
                # 另一个实例的 executor 仍在心跳持有该任务：不能重置，避免重复执行。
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
            conn.execute("UPDATE tasks SET payload=? WHERE task_id=?", (_dumps(task.model_dump(mode="json")), task_id))
            conn.execute("DELETE FROM events WHERE task_id=?", (task_id,))
            conn.execute("DELETE FROM results WHERE task_id=?", (task_id,))
            conn.execute("DELETE FROM candidates WHERE task_id=?", (task_id,))
            conn.execute("DELETE FROM layers WHERE task_id=?", (task_id,))
            conn.execute("DELETE FROM task_leases WHERE task_id=?", (task_id,))
            return True

    def reset_task_for_retry(self, task_id: str) -> TaskRecord | None:
        """任务重试：仅 FAILED/CANCELLED 可重置为 QUEUED，清理旧运行输出，保留配置与审计。"""
        with self._write() as conn:
            row = conn.execute("SELECT payload FROM tasks WHERE task_id=?", (task_id,)).fetchone()
            if row is None:
                return None
            task = TaskRecord.model_validate(_loads(row["payload"]))
            if task.status not in (TaskStatus.FAILED, TaskStatus.CANCELLED):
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
            conn.execute("UPDATE tasks SET payload=? WHERE task_id=?", (_dumps(task.model_dump(mode="json")), task_id))
            conn.execute("DELETE FROM events WHERE task_id=?", (task_id,))
            conn.execute("DELETE FROM results WHERE task_id=?", (task_id,))
            conn.execute("DELETE FROM candidates WHERE task_id=?", (task_id,))
            conn.execute("DELETE FROM layers WHERE task_id=?", (task_id,))
            conn.execute("DELETE FROM task_leases WHERE task_id=?", (task_id,))
            conn.execute("DELETE FROM task_checkpoints WHERE task_id=?", (task_id,))
            return task.model_copy(deep=True)

    def is_cancel_requested(self, task_id: str) -> bool:
        with self.lock, closing(self._connect()) as conn:
            row = conn.execute("SELECT payload FROM tasks WHERE task_id=?", (task_id,)).fetchone()
            if row is None:
                return False
            task = TaskRecord.model_validate(_loads(row["payload"]))
            return task.status == TaskStatus.CANCELLED

    def request_cancel(self, task_id: str) -> tuple[TaskRecord | None, TaskStatus | None]:
        with self._write() as conn:
            row = conn.execute("SELECT payload FROM tasks WHERE task_id=?", (task_id,)).fetchone()
            if row is None:
                return None, None
            task = TaskRecord.model_validate(_loads(row["payload"]))
            previous = task.status
            # BEGIN IMMEDIATE 内原子检查：COMPLETED/FAILED/CANCELLED 等终态不可被取消请求覆盖。
            if not can_transition(previous, TaskStatus.CANCELLED):
                return None, previous
            task.status = TaskStatus.CANCELLED
            task.currentStage = "CANCELLED"
            task.finishedAt = task.finishedAt or utc_now_iso()
            task.updatedAt = utc_now_iso()
            conn.execute("UPDATE tasks SET payload=? WHERE task_id=?", (_dumps(task.model_dump(mode="json")), task_id))
            return task.model_copy(deep=True), previous

    # ----------------------------------------------------------------- events
    def append_event(self, event: EventEnvelope) -> None:
        with self._write() as conn:
            if conn.execute("SELECT 1 FROM tasks WHERE task_id=?", (event.taskId,)).fetchone() is None:
                raise KeyError(event.taskId)
            row = conn.execute("SELECT COALESCE(MAX(seq), 0) AS m FROM events WHERE task_id=?", (event.taskId,)).fetchone()
            seq = int(row["m"]) + 1
            conn.execute(
                "INSERT INTO events(task_id, seq, event_id, payload) VALUES (?, ?, ?, ?)",
                (event.taskId, seq, event.eventId, _dumps(event.model_dump(mode="json"))),
            )

    def get_events(self, task_id: str) -> list[EventEnvelope]:
        with self.lock, closing(self._connect()) as conn:
            rows = conn.execute("SELECT payload FROM events WHERE task_id=? ORDER BY seq", (task_id,)).fetchall()
            return [EventEnvelope.model_validate(_loads(row["payload"])) for row in rows]

    def event_index(self, task_id: str, last_event_id: str | None) -> int:
        if not last_event_id:
            return 0
        with self.lock, closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT seq FROM events WHERE task_id=? AND event_id=?", (task_id, last_event_id)
            ).fetchone()
            return int(row["seq"]) if row is not None else 0

    # ---------------------------------------------------------------- results
    def set_result(self, task_id: str, result: dict[str, Any]) -> None:
        with self._write() as conn:
            conn.execute(
                "INSERT INTO results(task_id, payload) VALUES (?, ?) ON CONFLICT(task_id) DO UPDATE SET payload=excluded.payload",
                (task_id, _dumps(result)),
            )

    def get_result(self, task_id: str) -> dict[str, Any] | None:
        with self.lock, closing(self._connect()) as conn:
            row = conn.execute("SELECT payload FROM results WHERE task_id=?", (task_id,)).fetchone()
            return _loads(row["payload"]) if row is not None else None

    def set_candidates(self, task_id: str, payload: dict[str, Any]) -> None:
        with self._write() as conn:
            conn.execute(
                "INSERT INTO candidates(task_id, payload) VALUES (?, ?) ON CONFLICT(task_id) DO UPDATE SET payload=excluded.payload",
                (task_id, _dumps(payload)),
            )

    def get_candidates(self, task_id: str) -> dict[str, Any] | None:
        with self.lock, closing(self._connect()) as conn:
            row = conn.execute("SELECT payload FROM candidates WHERE task_id=?", (task_id,)).fetchone()
            return _loads(row["payload"]) if row is not None else None

    # ----------------------------------------------------------------- layers
    def set_layers(self, task_id: str, layers: list[dict[str, Any]]) -> None:
        with self._write() as conn:
            conn.execute("DELETE FROM layers WHERE task_id=?", (task_id,))
            for idx, layer in enumerate(layers):
                conn.execute(
                    "INSERT INTO layers(task_id, layer_id, ord, payload) VALUES (?, ?, ?, ?)",
                    (task_id, str(layer["layerId"]), idx, _dumps(layer)),
                )

    def get_layer_payloads(self, task_id: str) -> dict[str, dict[str, Any]]:
        with self.lock, closing(self._connect()) as conn:
            rows = conn.execute("SELECT payload FROM layers WHERE task_id=? ORDER BY ord", (task_id,)).fetchall()
            return {_loads(row["payload"])["layerId"]: _loads(row["payload"]) for row in rows}

    def get_layer(self, task_id: str, layer_id: str) -> dict[str, Any] | None:
        with self.lock, closing(self._connect()) as conn:
            row = conn.execute("SELECT payload FROM layers WHERE task_id=? AND layer_id=?", (task_id, layer_id)).fetchone()
            return _loads(row["payload"]) if row is not None else None

    # --------------------------------------------------------- agent sessions
    def get_agent_session(self, session_id: str) -> dict[str, Any] | None:
        with self.lock, closing(self._connect()) as conn:
            row = conn.execute("SELECT payload FROM agent_sessions WHERE session_id=?", (session_id,)).fetchone()
            return _loads(row["payload"]) if row is not None else None

    def mutate_agent_session(self, session_id: str, mutator: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
        with self._write() as conn:
            row = conn.execute("SELECT payload FROM agent_sessions WHERE session_id=?", (session_id,)).fetchone()
            session = copy.deepcopy(_loads(row["payload"])) if row is not None else {}
            mutator(session)
            conn.execute(
                "INSERT INTO agent_sessions(session_id, payload, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(session_id) DO UPDATE SET payload=excluded.payload, updated_at=excluded.updated_at",
                (session_id, _dumps(session), utc_now_iso()),
            )
            return copy.deepcopy(session)

    # ---------------------------------------------------- long-term user memory
    def get_agent_memory(self, memory_key: str) -> dict[str, Any]:
        with self.lock, closing(self._connect()) as conn:
            row = conn.execute("SELECT payload FROM agent_memories WHERE memory_key=?", (memory_key,)).fetchone()
            return _loads(row["payload"]) if row is not None else {}

    def mutate_agent_memory(self, memory_key: str, mutator: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
        with self._write() as conn:
            row = conn.execute("SELECT payload FROM agent_memories WHERE memory_key=?", (memory_key,)).fetchone()
            memory = copy.deepcopy(_loads(row["payload"])) if row is not None else {}
            mutator(memory)
            conn.execute(
                "INSERT INTO agent_memories(memory_key, payload, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(memory_key) DO UPDATE SET payload=excluded.payload, updated_at=excluded.updated_at",
                (memory_key, _dumps(memory), utc_now_iso()),
            )
            return copy.deepcopy(memory)

    # -------------------------------------------------------------- maintenance
    def purge_task_details_before(self, cutoff_iso: str, *, dry_run: bool = False) -> dict[str, Any]:
        """清理终态任务的历史明细（结果/候选/图层/事件/检查点/租约），保留任务摘要与审计日志。

        仅处理 COMPLETED / FAILED / CANCELLED 且 finishedAt（缺省取 updatedAt/createdAt）早于 cutoff 的任务；
        运行中/排队中任务永不清理。``dry_run=True`` 只统计将删除的行数，不修改数据。
        """
        cutoff = _parse_iso_datetime(cutoff_iso)
        tables = ("layers", "candidates", "results", "events", "task_checkpoints", "task_leases")
        counts = {table: 0 for table in tables}
        context = self._read() if dry_run else self._write()
        with context as conn:
            rows = conn.execute("SELECT task_id, payload FROM tasks").fetchall()
            targets: list[str] = []
            for row in rows:
                payload = _loads(row["payload"]) or {}
                if payload.get("status") not in {"COMPLETED", "FAILED", "CANCELLED"}:
                    continue
                stamp = payload.get("finishedAt") or payload.get("updatedAt") or payload.get("createdAt")
                if not stamp:
                    continue
                try:
                    when = _parse_iso_datetime(str(stamp))
                except ValueError:
                    continue
                if when < cutoff:
                    targets.append(str(row["task_id"]))
            for start in range(0, len(targets), 400):
                chunk = targets[start : start + 400]
                placeholders = ",".join("?" for _ in chunk)
                for table in tables:
                    if dry_run:
                        row = conn.execute(f"SELECT COUNT(*) AS c FROM {table} WHERE task_id IN ({placeholders})", chunk).fetchone()
                        counts[table] += int(row["c"] or 0)
                    else:
                        cur = conn.execute(f"DELETE FROM {table} WHERE task_id IN ({placeholders})", chunk)
                        counts[table] += max(0, int(cur.rowcount or 0))
        return {"cutoff": cutoff_iso, "dryRun": dry_run, "tasks": len(targets), "rows": counts}

    def compact(self) -> dict[str, int]:
        """合并 WAL 并 VACUUM 回收磁盘空间；建议在无写入/离线窗口执行（VACUUM 需要独占重写数据库）。"""
        before = self.path.stat().st_size if self.path.exists() else 0
        with self.lock:
            attempt = 0
            while True:
                conn: sqlite3.Connection | None = None
                try:
                    conn = sqlite3.connect(str(self.path), timeout=30.0, isolation_level=None)
                    conn.execute("PRAGMA busy_timeout=30000")
                    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
                    conn.execute("VACUUM")
                    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
                    break
                except sqlite3.OperationalError as exc:
                    attempt += 1
                    if not _is_retryable_sqlite_error(exc) or attempt >= _WRITE_RETRY_ATTEMPTS:
                        raise
                    time.sleep(self._retry_delay(attempt))
                finally:
                    if conn is not None:
                        conn.close()
        after = self.path.stat().st_size if self.path.exists() else 0
        return {"sizeBeforeBytes": before, "sizeAfterBytes": after, "reclaimedBytes": max(0, before - after)}

    # ------------------------------------------------------------ introspection
    def stats(self) -> dict[str, int]:
        with self.lock, closing(self._connect()) as conn:
            return {
                "regions": int(conn.execute("SELECT COUNT(*) AS c FROM regions").fetchone()["c"]),
                "tasks": int(conn.execute("SELECT COUNT(*) AS c FROM tasks").fetchone()["c"]),
                "events": int(conn.execute("SELECT COUNT(*) AS c FROM events").fetchone()["c"]),
                "agentSessions": int(conn.execute("SELECT COUNT(*) AS c FROM agent_sessions").fetchone()["c"]),
            }


__all__ = ["SqliteStore", "sqlite_path_from_url"]
