"""SQLite 历史数据维护：清理过期任务明细并压缩数据库文件。

用法（在 backend 目录）：
    ./.venv/Scripts/python scripts/sqlite_maintenance.py --days 30 --dry-run
    ./.venv/Scripts/python scripts/sqlite_maintenance.py --days 30
    ./.venv/Scripts/python scripts/sqlite_maintenance.py --vacuum-only

- 仅清理终态（COMPLETED / FAILED / CANCELLED）且结束时间早于 N 天前的任务明细：
  图层（体积最大）、结果、候选点、事件、检查点、租约；任务摘要与审计日志保留。
- 默认清理后执行 WAL checkpoint + VACUUM 回收磁盘空间；建议在应用空闲或离线窗口执行。
- 数据库地址优先级：--database-url > 环境变量 DATABASE_URL > 默认 SQLite 路径。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import DEFAULT_DATABASE_URL  # noqa: E402
from app.infrastructure.sqlite_store import SqliteStore, sqlite_path_from_url  # noqa: E402


def _resolve_database_url(cli_value: str | None) -> str:
    raw = (cli_value or os.environ.get("DATABASE_URL") or DEFAULT_DATABASE_URL).strip()
    if raw.lower() in {"memory", "memory://", "in-memory", "inmemory"}:
        raise SystemExit("SQLite 维护脚本不支持内存数据库，请提供 DATABASE_URL 或 --database-url")
    if not raw.startswith("sqlite:///"):
        raise SystemExit(f"仅支持 sqlite:/// 形式的数据库地址：{raw}")
    return raw


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="清理过期任务明细并压缩 SQLite 数据库")
    parser.add_argument("--database-url", default=None, help="sqlite:/// 路径；默认读取 DATABASE_URL 或使用默认库")
    parser.add_argument("--days", type=int, default=30, help="保留最近 N 天的终态任务明细（默认 30）")
    parser.add_argument("--dry-run", action="store_true", help="只统计将清理的任务与行数，不写入")
    parser.add_argument("--vacuum-only", action="store_true", help="不清理任务，只执行 WAL checkpoint + VACUUM")
    parser.add_argument("--no-vacuum", action="store_true", help="清理后不执行 VACUUM")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.days < 0:
        raise SystemExit("--days 必须 >= 0")
    url = _resolve_database_url(args.database_url)
    db_path = sqlite_path_from_url(url)
    if not db_path.exists():
        raise SystemExit(f"数据库文件不存在：{db_path}")

    store = SqliteStore(url)
    report: dict[str, object] = {"database": str(db_path)}
    size_before = db_path.stat().st_size

    if not args.vacuum_only:
        cutoff = (datetime.now(UTC) - timedelta(days=args.days)).isoformat().replace("+00:00", "Z")
        report["purge"] = store.purge_task_details_before(cutoff, dry_run=args.dry_run)
    if not args.dry_run and not args.no_vacuum:
        report["compact"] = store.compact()
    report["sizeBeforeBytes"] = size_before
    report["sizeAfterBytes"] = db_path.stat().st_size
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
