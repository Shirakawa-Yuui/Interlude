"""数据库 v2：把单部作品的台词/索引/统计迁到 library/<gid>/work.sqlite。"""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3
from typing import Any, Dict, List

from .db import SCHEMA, utcnow

WORK_DB_NAME = "work.sqlite3"
WORK_DB_SCHEMA_VERSION = 1


def _safe_game_id(game_id: str) -> str:
    gid = str(game_id or "")
    if not gid or gid in (".", "..") or any(ch in gid for ch in "/\\\x00:"):
        raise ValueError("不安全的作品 ID")
    return gid


def work_database_path(library_root: Path | str, game_id: str) -> Path:
    return Path(library_root).expanduser().resolve() / _safe_game_id(game_id) / WORK_DB_NAME


_GAME_TABLES = (
    "routes", "scenes", "characters", "character_aliases", "lines", "line_overrides",
    "bookmarks", "reading_progress", "chapter_progress", "custom_scenes",
    "speaker_stats", "timeline_buckets",
)


def is_work_database(path: Path | str) -> bool:
    p = Path(path)
    if not p.is_file():
        return False
    try:
        conn = sqlite3.connect("file:" + p.as_posix() + "?mode=ro", uri=True)
        try:
            row = conn.execute("SELECT value FROM meta WHERE key='work_db_schema'").fetchone()
            return bool(row and int(row[0]) == WORK_DB_SCHEMA_VERSION)
        finally:
            conn.close()
    except (sqlite3.Error, ValueError, TypeError):
        return False


def open_work_database(library_root: Path | str, game_id: str) -> sqlite3.Connection:
    """打开一部作品自己的 SQLite；只有校验通过的 work.sqlite3 才可被路由层使用。"""
    target = work_database_path(library_root, game_id)
    if not is_work_database(target):
        raise FileNotFoundError(f"作品工作库不存在或未完成迁移：{game_id}")
    conn = sqlite3.connect(target, timeout=10.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


def _copy_game(global_db: Path, game_id: str, target: Path) -> Dict[str, Any]:
    tmp = target.with_name(target.name + f".migrating-{__import__('os').getpid()}")
    tmp.unlink(missing_ok=True)
    conn = sqlite3.connect(tmp)
    try:
        conn.executescript(SCHEMA)
        # 迁移期间按 FTS 原 rowid 复制，保证全文搜索与 line id 的关联不变。
        conn.execute("ATTACH DATABASE ? AS legacy", (global_db.as_posix(),))
        conn.execute("INSERT INTO main.games SELECT * FROM legacy.games WHERE id=?", (game_id,))
        conn.execute("INSERT OR IGNORE INTO main.game_catalog SELECT * FROM legacy.game_catalog WHERE game_id=?", (game_id,))
        for table in _GAME_TABLES:
            conn.execute(f"INSERT INTO main.{table} SELECT * FROM legacy.{table} WHERE game_id=?", (game_id,))
        conn.execute(
            "INSERT INTO main.lines_fts(rowid,text,speaker_search) "
            "SELECT rowid,text,speaker_search FROM legacy.lines_fts "
            "WHERE rowid IN (SELECT id FROM legacy.lines WHERE game_id=?)", (game_id,)
        )
        conn.execute(
            "INSERT INTO main.analysis_cache SELECT * FROM legacy.analysis_cache "
            "WHERE substr(cache_key,1,length(?))=?", (game_id + "|", game_id + "|"),
        )
        conn.execute(
            "INSERT OR REPLACE INTO main.meta SELECT * FROM legacy.meta WHERE key=? OR key='last_rebind_report'",
            ("library_import_stamp:" + game_id,),
        )
        conn.execute("INSERT OR REPLACE INTO main.meta(key,value) VALUES('work_db_schema',?)", (str(WORK_DB_SCHEMA_VERSION),))
        conn.execute("INSERT OR REPLACE INTO main.meta(key,value) VALUES('work_db_game_id',?)", (game_id,))
        conn.execute("INSERT OR REPLACE INTO main.meta(key,value) VALUES('work_db_migrated_at',?)", (utcnow(),))
        conn.commit()
        conn.execute("DETACH DATABASE legacy")
        counts = {
            table: int(conn.execute(f"SELECT COUNT(*) FROM main.{table}").fetchone()[0])
            for table in _GAME_TABLES
        }
        lines = int(conn.execute("SELECT COUNT(*) FROM main.lines").fetchone()[0])
        fts = int(conn.execute("SELECT COUNT(*) FROM main.lines_fts").fetchone()[0])
        if lines != fts:
            raise ValueError("迁移后 FTS 行数与台词数不一致")
        if not conn.execute("SELECT 1 FROM main.games WHERE id=?", (game_id,)).fetchone():
            raise ValueError("迁移后缺少作品记录")
        conn.close()
        tmp.replace(target)
        return {"game_id": game_id, "path": str(target), "lines": lines, "fts": fts, "counts": counts}
    except Exception:
        conn.close()
        tmp.unlink(missing_ok=True)
        raise


def migrate_game_work_database(global_db: Path | str, library_root: Path | str, game_id: str) -> Dict[str, Any]:
    global_path = Path(global_db).expanduser().resolve()
    target = work_database_path(library_root, game_id)
    if is_work_database(target):
        return {"game_id": game_id, "path": str(target), "skipped": True}
    target.parent.mkdir(parents=True, exist_ok=True)
    return _copy_game(global_path, game_id, target)


def migrate_all_work_databases(global_db: Path | str, library_root: Path | str) -> List[Dict[str, Any]]:
    """只创建文件，不删除旧库；调用方验证后才能切换。"""
    gconn = sqlite3.connect("file:" + Path(global_db).expanduser().resolve().as_posix() + "?mode=ro", uri=True)
    try:
        ids = [str(r[0]) for r in gconn.execute("SELECT id FROM games ORDER BY id")]
    finally:
        gconn.close()
    results = []
    for gid in ids:
        try:
            results.append(migrate_game_work_database(global_db, library_root, gid))
        except Exception as exc:
            results.append({"game_id": gid, "error": str(exc)})
    return results


def remove_work_database(library_root: Path | str, game_id: str) -> bool:
    """回退/删除作品库；旧共享库不受影响。"""
    target = work_database_path(library_root, game_id)
    if not target.exists():
        return False
    if not is_work_database(target):
        raise ValueError("目标不是可识别的作品工作库，拒绝删除")
    target.unlink()
    return True
