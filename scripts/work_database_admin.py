"""数据库 v2 运维脚本：查看状态、预迁移、启用、回退。

默认启动会自动迁移并启用 v2；本脚本用于查看状态、提前预迁移，或在应用
停止时手工 activate / rollback（启动时设置 MUJIAN_WORK_DB=rollback 也可回退）。

用法：
    python -X utf8 scripts/work_database_admin.py status   --data-dir <reader-data>
    python -X utf8 scripts/work_database_admin.py migrate  --data-dir <reader-data>
    python -X utf8 scripts/work_database_admin.py activate --data-dir <reader-data>
    python -X utf8 scripts/work_database_admin.py rollback --data-dir <reader-data>
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from mujian.server.db import init_db  # noqa: E402
from mujian.server.work_database import (  # noqa: E402
    activate_work_databases,
    is_work_database,
    migrate_all_work_databases,
    rollback_work_databases,
    storage_layout,
    work_database_path,
)


def _paths(args: argparse.Namespace) -> tuple[Path, Path]:
    data = Path(args.data_dir or os.environ.get("MUJIAN_DATA_DIR") or ROOT / "data").expanduser().resolve()
    db = Path(args.db).expanduser().resolve() if args.db else data / "mujian.sqlite3"
    library = Path(args.library).expanduser().resolve() if args.library else data / "library"
    return db, library


def _status(db: Path, library: Path) -> dict:
    conn = sqlite3.connect("file:" + db.as_posix() + "?mode=ro", uri=True)
    try:
        layout = storage_layout(conn)
        games = [str(r[0]) for r in conn.execute("SELECT id FROM games ORDER BY id").fetchall()]
        heavy = {}
        for table in ("lines", "lines_fts", "speaker_stats", "timeline_buckets", "analysis_cache"):
            try:
                heavy[table] = int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            except sqlite3.Error:
                heavy[table] = None
        directory = int(conn.execute("SELECT COUNT(*) FROM line_directory").fetchone()[0])
    finally:
        conn.close()
    valid = invalid = missing = 0
    bad_examples: list[str] = []
    for gid in games:
        target = work_database_path(library, gid)
        if not target.exists():
            missing += 1
        elif is_work_database(target):
            valid += 1
        else:
            invalid += 1
            if len(bad_examples) < 10:
                bad_examples.append(gid)
    return {
        "layout": layout,
        "games": len(games),
        "shared_heavy_rows": heavy,
        "line_directory_rows": directory,
        "work_databases": {"valid": valid, "missing": missing, "invalid": invalid, "invalid_examples": bad_examples},
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("status", "migrate", "activate", "rollback"):
        p = sub.add_parser(name)
        p.add_argument("--data-dir", help="reader-data 目录（含 mujian.sqlite3 与 library/）")
        p.add_argument("--db", help="显式指定共享库路径，默认 <data-dir>/mujian.sqlite3")
        p.add_argument("--library", help="显式指定 library 目录，默认 <data-dir>/library")
    args = parser.parse_args()
    db, library = _paths(args)
    if not db.exists():
        print(json.dumps({"error": f"数据库不存在：{db}"}, ensure_ascii=False))
        return 2

    if args.command == "status":
        print(json.dumps(_status(db, library), ensure_ascii=False, indent=2))
        return 0
    # 运维动作前先应用轻量 schema 升级（与 create_app 中的 init_db 相同）。
    init_db(db)
    if args.command == "migrate":
        results = migrate_all_work_databases(db, library)
        errors = [{"game_id": r.get("game_id"), "error": r.get("error")} for r in results if r.get("error")]
        print(json.dumps({
            "migrated": len(results) - len(errors), "failed": len(errors), "errors": errors[:20],
            "note": "仅生成工作库；旧共享库未被修改，尚未切换。",
        }, ensure_ascii=False, indent=2))
        return 1 if errors else 0
    if args.command == "activate":
        result = activate_work_databases(db, library)
        print(json.dumps({
            "activated": result.get("activated"), "layout": result.get("layout"),
            "games": result.get("games"), "removed_from_shared": result.get("removed_from_shared"),
            "already_active": result.get("already_active", False),
        }, ensure_ascii=False, indent=2))
        return 0
    # rollback
    result = rollback_work_databases(db, library)
    print(json.dumps({
        "rolled_back": result.get("rolled_back"), "layout": result.get("layout"),
        "games": result.get("games"), "reason": result.get("reason"),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
