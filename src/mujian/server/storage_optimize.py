"""一次性存储优化：库内 JSONL 压缩 + 原始上下文窗口规范化。

两项都只在 ``work-v2`` 布局启用，首次在后台启动维护中运行一次，并用共享库
meta 标记完成状态。之后新导入的作品由 ``import_textpack`` 直接按新格式写入。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Dict, Optional

from ..package_files import compress_jsonl, jsonl_exists
from .store import LibraryStore, WorkDatabaseUnavailable
from .work_database import work_database_path

PACKAGE_GZIP_FLAG = "storage_package_gzip_v1"
RAW_CONTEXT_FLAG = "storage_raw_context_v1"
COMPACT_STORAGE_FLAG = "storage_compact_v2"


def _meta_get(conn: sqlite3.Connection, key: str) -> Optional[str]:
    try:
        row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    except sqlite3.Error:
        return None
    return str(row[0]) if row else None


def _meta_set(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )


def compress_library_packages(store: LibraryStore) -> Dict[str, Any]:
    """把已有库内标准包的 JSONL 压缩为 .gz，并同步轻量导入指纹。"""
    if not store.work_enabled or store.library_root is None:
        return {"skipped": True}
    from .importer import mark_package_imported

    library_root = store.library_root
    compressed = 0
    packages = 0
    for gid in store.game_ids():
        pkg = library_root / gid
        if not (pkg / "manifest.json").is_file():
            continue
        packages += 1
        changed_here = False
        for name in ("textpack.jsonl", "line_uid_map.jsonl"):
            path = pkg / name
            if path.is_file():
                try:
                    if compress_jsonl(path):
                        compressed += 1
                        changed_here = True
                except OSError:
                    continue
        # 压缩改变文件大小/mtime；重算指纹，避免下次启动误判为内容变更而重导。
        if jsonl_exists(pkg / "textpack.jsonl"):
            try:
                mark_package_imported(store.shared, pkg, gid)
            except Exception:
                # 指纹更新失败不影响压缩本身；下次启动最多多一次重导。
                pass
        if changed_here:
            store.commit()
    _meta_set(store.shared, PACKAGE_GZIP_FLAG, "1")
    store.commit()
    return {"packages": packages, "compressed_files": compressed}


def _vacuum_file(path: Path) -> int:
    """关闭该作品连接后调用：独立连接 VACUUM，返回回收的字节数。"""
    before = path.stat().st_size
    conn = sqlite3.connect(str(path), timeout=30.0)
    try:
        conn.execute("PRAGMA busy_timeout=10000")
        conn.execute("VACUUM")
        conn.commit()
    finally:
        conn.close()
    return max(0, before - path.stat().st_size)


def compact_raw_context(store: LibraryStore) -> Dict[str, Any]:
    """把已有 work.sqlite3 的每句 raw_context 窗口收拢为共享原文表并 VACUUM。"""
    if not store.work_enabled:
        return {"skipped": True}
    from .raw_context import save_context_sources

    games = 0
    rewritten_lines = 0
    reclaimed_bytes = 0
    for gid in store.game_ids():
        try:
            conn = store.for_game(gid)
        except WorkDatabaseUnavailable:
            continue
        rows = conn.execute(
            "SELECT line_uid, source_path, raw_context FROM lines "
            "WHERE raw_context IS NOT NULL AND raw_context NOT IN ('', '[]')"
        ).fetchall()
        if not rows:
            store.close_game(gid)
            continue
        save_context_sources(conn, gid, rows)
        conn.execute("UPDATE lines SET raw_context='[]' WHERE game_id=?", (gid,))
        store.commit()
        rewritten_lines += len(rows)
        games += 1
        path = work_database_path(store.library_root, gid)
        store.close_game(gid)
        try:
            reclaimed_bytes += _vacuum_file(path)
        except sqlite3.Error:
            pass
    _meta_set(store.shared, RAW_CONTEXT_FLAG, "1")
    store.commit()
    return {
        "games": games, "rewritten_lines": rewritten_lines,
        "reclaimed_bytes": reclaimed_bytes,
    }


def _optimize_fts(conn: sqlite3.Connection) -> None:
    """Merge/FTS segments and drop tombstones left by deleted chapters/imports."""
    try:
        conn.execute("INSERT INTO lines_fts(lines_fts) VALUES('optimize')")
    except sqlite3.OperationalError:
        pass


def _compact_lines_table(conn: sqlite3.Connection, *, work_db: bool) -> None:
    columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(lines)")}
    if "created_at" in columns:
        conn.execute("ALTER TABLE lines DROP COLUMN created_at")
    if work_db:
        # Each work database belongs to exactly one game, so the game_id prefix
        # in these three indexes is redundant. Keep scene/route indexes as-is.
        conn.execute("DROP INDEX IF EXISTS idx_lines_game_gidx")
        conn.execute("DROP INDEX IF EXISTS idx_lines_speaker")
        conn.execute("DROP INDEX IF EXISTS idx_lines_review")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_lines_game_gidx ON lines(gidx)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_lines_speaker ON lines(speaker_id, gidx)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_lines_review ON lines(needs_review, gidx)")


def _compact_line_directory(shared: sqlite3.Connection) -> None:
    row = shared.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='line_directory'"
    ).fetchone()
    if row and "WITHOUT ROWID" not in str(row[0]).upper():
        shared.execute("DROP TABLE IF EXISTS line_directory_compact_tmp")
        shared.execute(
            "CREATE TABLE line_directory_compact_tmp (line_uid TEXT PRIMARY KEY, game_id TEXT NOT NULL) WITHOUT ROWID"
        )
        shared.execute(
            "INSERT OR IGNORE INTO line_directory_compact_tmp(line_uid,game_id) "
            "SELECT line_uid,game_id FROM line_directory"
        )
        shared.execute("DROP TABLE line_directory")
        shared.execute("ALTER TABLE line_directory_compact_tmp RENAME TO line_directory")
    shared.execute("DROP INDEX IF EXISTS idx_line_directory_game")


def compact_library_storage(store: LibraryStore) -> Dict[str, Any]:
    """One-shot v1.1.7 cleanup: FTS optimize, compressed-cache reset, compact directory, vacuum."""
    if not store.work_enabled or store.library_root is None:
        return {"skipped": True, "reason": "not-work-v2"}
    shared = store.shared
    _optimize_fts(shared)
    _compact_line_directory(shared)
    _compact_lines_table(shared, work_db=False)
    # The cache format moved to zlib (CACHE_VERSION v4z); old v3 JSON rows are dead weight.
    shared.execute("DELETE FROM analysis_cache")
    store.commit()
    reclaimed = 0
    games = 0
    vacuum_errors: list[str] = []
    for gid in store.game_ids():
        try:
            conn = store.for_game(gid)
        except WorkDatabaseUnavailable:
            continue
        _optimize_fts(conn)
        _compact_lines_table(conn, work_db=True)
        conn.execute("DELETE FROM analysis_cache")
        store.commit()
        games += 1
        path = work_database_path(store.library_root, gid)
        store.close_game(gid)
        try:
            reclaimed += _vacuum_file(path)
        except sqlite3.Error as exc:
            vacuum_errors.append(f"{gid}: {exc}")
    try:
        shared.execute("VACUUM")
    except sqlite3.Error as exc:
        vacuum_errors.append(f"shared: {exc}")
    if vacuum_errors:
        raise RuntimeError("compact vacuum failed: " + "; ".join(vacuum_errors))
    _meta_set(shared, COMPACT_STORAGE_FLAG, "1")
    store.commit()
    return {"games": games, "reclaimed_bytes": reclaimed}


def optimize_library_storage(store: LibraryStore) -> Dict[str, Any]:
    """启动维护入口；两项各只执行一次，已完成后几乎零开销。"""
    if not store.work_enabled:
        return {"skipped": True, "reason": "not-work-v2"}
    out: Dict[str, Any] = {}
    if _meta_get(store.shared, PACKAGE_GZIP_FLAG) != "1":
        out["packages"] = compress_library_packages(store)
    if _meta_get(store.shared, RAW_CONTEXT_FLAG) != "1":
        out["raw_context"] = compact_raw_context(store)
    if _meta_get(store.shared, COMPACT_STORAGE_FLAG) != "1":
        out["compact"] = compact_library_storage(store)
    return out
