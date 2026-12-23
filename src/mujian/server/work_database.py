"""数据库 v2：把单部作品的重数据迁到 library/<gid>/work.sqlite3。

共享库继续保存作品目录、章节、角色、收藏、进度、自定义场景、台词修改等轻量
数据与用户状态。工作库只保存 lines / lines_fts / speaker_stats /
timeline_buckets / analysis_cache，并且不建立指向共享表的 FOREIGN KEY——
连接工作库时共享库会以 ``shared`` 名称 ATTACH 进来，未限定 schema 的共享表
会从附加库解析。
"""

from __future__ import annotations

import os
from pathlib import Path
import sqlite3
from typing import Any, Dict, List, Optional

from .db import utcnow
from .line_schema import LINE_V3_SCHEMA, migrate_lines_to_v3

WORK_DB_NAME = "work.sqlite3"
# v2：工作库只建重表；v1 旧工作库（复制了整份 SCHEMA）需要重新迁移。
WORK_DB_SCHEMA_VERSION = 3
SUPPORTED_WORK_DB_VERSIONS = (2, 3)

STORAGE_LAYOUT_KEY = "storage_layout"
AUTO_DISABLED_KEY = "work_db_auto_disabled"
LEGACY_LAYOUT = "shared-v1"
WORK_LAYOUT = "work-v2"


def _safe_game_id(game_id: str) -> str:
    gid = str(game_id or "")
    if not gid or gid in (".", "..") or any(ch in gid for ch in "/\\\x00:"):
        raise ValueError("不安全的作品 ID")
    return gid


def work_database_path(library_root: Path | str, game_id: str) -> Path:
    return Path(library_root).expanduser().resolve() / _safe_game_id(game_id) / WORK_DB_NAME


# 只包含重表。与 db.py 的 SCHEMA 保持列顺序一致（tests 里有列对照测试）。
# 注意：这里不能有 REFERENCES games(id)——工作库里没有 games 表，共享表通过
# ATTACH 的 shared schema 访问，而 SQLite 的外键不能跨 schema 解析。
WORK_SCHEMA = """
CREATE TABLE IF NOT EXISTS lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    line_uid TEXT NOT NULL UNIQUE,
    game_id TEXT NOT NULL,
    route_id TEXT NOT NULL,
    scene_id TEXT NOT NULL,
    order_in_scene INTEGER NOT NULL,
    order_in_file INTEGER NOT NULL,
    gidx INTEGER NOT NULL,
    speaker_id TEXT NOT NULL,
    raw_speaker TEXT,
    text TEXT NOT NULL,
    raw_text TEXT NOT NULL,
    raw_context TEXT NOT NULL DEFAULT '[]',
    ruby TEXT NOT NULL DEFAULT '[]',
    char_count INTEGER NOT NULL DEFAULT 0,
    sentence_count INTEGER NOT NULL DEFAULT 0,
    kind TEXT NOT NULL DEFAULT 'dialogue',
    confidence REAL NOT NULL DEFAULT 0.0,
    source_rule TEXT NOT NULL DEFAULT '',
    source_path TEXT NOT NULL DEFAULT '',
    episode_index INTEGER NOT NULL DEFAULT 0,
    source_line_start INTEGER NOT NULL DEFAULT 0,
    source_line_end INTEGER NOT NULL DEFAULT 0,
    needs_review INTEGER NOT NULL DEFAULT 0,
    review_reasons TEXT NOT NULL DEFAULT '[]',
    removed_tags TEXT NOT NULL DEFAULT '[]',
    chapter_title TEXT,
    anchor_status TEXT NOT NULL DEFAULT 'new',
    overridden INTEGER NOT NULL DEFAULT 0,
    override_note TEXT
);
CREATE INDEX IF NOT EXISTS idx_lines_game_gidx ON lines(gidx);
CREATE INDEX IF NOT EXISTS idx_lines_scene ON lines(scene_id, gidx);
CREATE INDEX IF NOT EXISTS idx_lines_route ON lines(route_id, gidx);
CREATE INDEX IF NOT EXISTS idx_lines_speaker ON lines(speaker_id, gidx);
CREATE INDEX IF NOT EXISTS idx_lines_review ON lines(needs_review, gidx);

-- 中文采用 trigram；不足 3 字的查询在查询层回退到参数化 LIKE。
CREATE VIRTUAL TABLE IF NOT EXISTS lines_fts USING fts5(
    text,
    speaker_search,
    tokenize='trigram'
);

CREATE TABLE IF NOT EXISTS analysis_cache (
    cache_key TEXT PRIMARY KEY,
    fingerprint TEXT NOT NULL,
    payload TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS speaker_stats (
    game_id TEXT NOT NULL,
    scope_type TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    character_id TEXT NOT NULL,
    line_count INTEGER NOT NULL DEFAULT 0,
    char_count INTEGER NOT NULL DEFAULT 0,
    turn_count INTEGER NOT NULL DEFAULT 0,
    first_line_uid TEXT,
    last_line_uid TEXT,
    first_gidx INTEGER,
    last_gidx INTEGER,
    PRIMARY KEY (game_id, scope_type, scope_id, character_id)
);

CREATE TABLE IF NOT EXISTS timeline_buckets (
    game_id TEXT NOT NULL,
    scope_type TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    bucket_count INTEGER NOT NULL,
    bucket_index INTEGER NOT NULL,
    character_id TEXT NOT NULL,
    line_count INTEGER NOT NULL DEFAULT 0,
    char_count INTEGER NOT NULL DEFAULT 0,
    first_line_uid TEXT,
    last_line_uid TEXT,
    PRIMARY KEY (game_id, scope_type, scope_id, bucket_count, bucket_index, character_id)
);
"""

# Replace the old v2 `lines` table definitions with the normalized v3
# tables/view/triggers.  The remaining work tables are unchanged.
_old_lines_schema = WORK_SCHEMA[
    WORK_SCHEMA.index("CREATE TABLE IF NOT EXISTS lines ("):WORK_SCHEMA.index("-- 中文采用 trigram")
]
WORK_SCHEMA = WORK_SCHEMA.replace(_old_lines_schema, LINE_V3_SCHEMA + "\n\n", 1)

# 除 FTS 虚表外，其余工作表都按 game_id 整表复制（analysis_cache 例外，按 key 前缀）。
_WORK_TABLES = ("lines", "speaker_stats", "timeline_buckets", "analysis_cache")


def storage_layout(conn: sqlite3.Connection) -> str:
    """读取共享库的存储布局；没有标记时按 v1 共享布局处理。"""
    try:
        row = conn.execute("SELECT value FROM meta WHERE key=?", (STORAGE_LAYOUT_KEY,)).fetchone()
    except sqlite3.Error:
        return LEGACY_LAYOUT
    return WORK_LAYOUT if row and str(row[0]) == WORK_LAYOUT else LEGACY_LAYOUT


def work_database_auto_disabled(conn: sqlite3.Connection) -> bool:
    """回退过的数据库默认不再自动激活，需显式 MUJIAN_WORK_DB=1 再次启用。"""
    try:
        row = conn.execute("SELECT value FROM meta WHERE key=?", (AUTO_DISABLED_KEY,)).fetchone()
    except sqlite3.Error:
        return False
    return bool(row and str(row[0]) == "1")


def _work_tables_present(conn: sqlite3.Connection) -> bool:
    names = {
        str(r[0])
        for r in conn.execute("SELECT name FROM main.sqlite_master WHERE type IN ('table','view')").fetchall()
    }
    return {"lines", "lines_fts", "speaker_stats", "timeline_buckets", "analysis_cache"} <= names


def is_work_database(path: Path | str) -> bool:
    p = Path(path)
    if not p.is_file():
        return False
    try:
        conn = sqlite3.connect("file:" + p.as_posix() + "?mode=ro", uri=True)
        try:
            version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            return version in SUPPORTED_WORK_DB_VERSIONS and _work_tables_present(conn)
        finally:
            conn.close()
    except (sqlite3.Error, ValueError, TypeError):
        return False


def open_work_database(
    library_root: Path | str, game_id: str, shared_db: Optional[Path | str] = None
) -> sqlite3.Connection:
    """打开一部作品自己的工作库；只有校验通过的 work.sqlite3 才可被路由层使用。

    传入 shared_db 时把共享库附加为 ``shared``。调用方可以继续用未限定 schema 的
    SQL 访问共享表（characters/scenes/bookmarks/…），SQLite 会在主库找不到时
    自动去附加库解析；跨库 JOIN 也可以正常工作。
    """
    target = work_database_path(library_root, game_id)
    try:
        return open_work_database_at(target, shared_db=shared_db)
    except FileNotFoundError:
        raise FileNotFoundError(f"作品工作库不存在或未完成迁移：{game_id}") from None


def open_work_database_at(target: Path | str, shared_db: Optional[Path | str] = None) -> sqlite3.Connection:
    """一次打开+校验工作库；路由层高频调用时不再做第二遍 open/validate。"""
    target = Path(target)
    if not target.is_file():
        raise FileNotFoundError(f"作品工作库不存在：{target}")
    conn = sqlite3.connect(str(target), timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if version not in SUPPORTED_WORK_DB_VERSIONS or not _work_tables_present(conn):
            raise FileNotFoundError(f"作品工作库未完成迁移或版本过旧：{target}")
        conn.execute("PRAGMA foreign_keys = ON")
        # 新迁移/新建的工作库已是 WAL；旧工作库只在首次需要时切一次，避免每次 open
        # 都执行写 journal_mode 的开销。
        mode_row = conn.execute("PRAGMA journal_mode").fetchone()
        if not mode_row or str(mode_row[0]).lower() != "wal":
            conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        if shared_db is not None:
            shared_path = str(Path(shared_db).expanduser().resolve())
            conn.execute("ATTACH DATABASE ? AS shared", (shared_path,))
        return conn
    except Exception:
        conn.close()
        raise


def _columns(conn: sqlite3.Connection, schema: str, table: str) -> List[str]:
    return [str(r[1]) for r in conn.execute(f"PRAGMA {schema}.table_info({table})").fetchall()]


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _column_sql(columns: List[str]) -> str:
    return ", ".join(_quote_ident(c) for c in columns)


def _work_counts(conn: sqlite3.Connection) -> Dict[str, int]:
    return {
        "lines": int(conn.execute("SELECT COUNT(*) FROM main.lines").fetchone()[0]),
        "lines_fts": int(conn.execute("SELECT COUNT(*) FROM main.lines_fts").fetchone()[0]),
        "speaker_stats": int(conn.execute("SELECT COUNT(*) FROM main.speaker_stats").fetchone()[0]),
        "timeline_buckets": int(conn.execute("SELECT COUNT(*) FROM main.timeline_buckets").fetchone()[0]),
        "analysis_cache": int(conn.execute("SELECT COUNT(*) FROM main.analysis_cache").fetchone()[0]),
    }


def _legacy_counts(conn: sqlite3.Connection, game_id: str, schema: str = "legacy") -> Dict[str, int]:
    prefix = game_id + "|"
    q = _quote_ident(schema)
    return {
        "lines": int(conn.execute(f"SELECT COUNT(*) FROM {q}.lines WHERE game_id=?", (game_id,)).fetchone()[0]),
        "lines_fts": int(conn.execute(
            f"SELECT COUNT(*) FROM {q}.lines_fts f JOIN {q}.lines l ON l.id=f.rowid WHERE l.game_id=?",
            (game_id,),
        ).fetchone()[0]),
        "speaker_stats": int(conn.execute(f"SELECT COUNT(*) FROM {q}.speaker_stats WHERE game_id=?", (game_id,)).fetchone()[0]),
        "timeline_buckets": int(conn.execute(f"SELECT COUNT(*) FROM {q}.timeline_buckets WHERE game_id=?", (game_id,)).fetchone()[0]),
        "analysis_cache": int(conn.execute(
            f"SELECT COUNT(*) FROM {q}.analysis_cache WHERE substr(cache_key,1,length(?))=?",
            (prefix, prefix),
        ).fetchone()[0]),
    }


def _verify_work_fts(conn: sqlite3.Connection) -> None:
    """逐条核对 FTS rowid 与 lines.id 的关联，避免迁移后搜索漏行。"""
    missing = int(conn.execute(
        "SELECT COUNT(*) FROM main.lines l WHERE NOT EXISTS (SELECT 1 FROM main.lines_fts f WHERE f.rowid=l.id)"
    ).fetchone()[0])
    extra = int(conn.execute(
        "SELECT COUNT(*) FROM main.lines_fts f WHERE NOT EXISTS (SELECT 1 FROM main.lines l WHERE l.id=f.rowid)"
    ).fetchone()[0])
    if missing or extra:
        raise ValueError(f"迁移后 FTS 与台词关联不一致（缺失 {missing}，多出 {extra}）")
    # FTS5 自带的完整性检查；发现问题会抛 sqlite3.DatabaseError。
    conn.execute("INSERT INTO main.lines_fts(lines_fts) VALUES('integrity-check')")
    check = conn.execute("PRAGMA main.quick_check").fetchone()
    if not check or str(check[0]).lower() != "ok":
        raise ValueError(f"工作库完整性检查失败：{check[0] if check else 'unknown'}")


def _copy_game(global_db: Path, game_id: str, target: Path) -> Dict[str, Any]:
    tmp = target.with_name(target.name + f".migrating-{os.getpid()}")
    tmp.unlink(missing_ok=True)
    conn = sqlite3.connect(tmp)
    try:
        conn.executescript(WORK_SCHEMA)
        conn.execute("PRAGMA journal_mode=WAL")
        # 迁移期间按 FTS 原 rowid 复制，保证全文搜索与 line id 的关联不变。
        conn.execute("ATTACH DATABASE ? AS legacy", (global_db.as_posix(),))
        for table in ("lines", "speaker_stats", "timeline_buckets"):
            cols = _columns(conn, "main", table)
            legacy_cols = _columns(conn, "legacy", table)
            if table == "lines":
                # v1.1.7 drops the unused per-line created_at; older v1 shared
                # databases still have it and must remain migratable.
                legacy_cols = [c for c in legacy_cols if c != "created_at"]
            if cols != legacy_cols:
                raise ValueError(f"工作库 {table} 列结构已与共享库不一致，请更新迁移代码")
            conn.execute(
                f"INSERT INTO main.{table} ({_column_sql(cols)}) "
                f"SELECT {_column_sql(cols)} FROM legacy.{table} WHERE game_id=?",
                (game_id,),
            )
        cache_cols = _columns(conn, "main", "analysis_cache")
        if cache_cols != _columns(conn, "legacy", "analysis_cache"):
            raise ValueError("工作库 analysis_cache 列结构已与共享库不一致")
        prefix = game_id + "|"
        conn.execute(
            f"INSERT INTO main.analysis_cache ({_column_sql(cache_cols)}) "
            "SELECT " + _column_sql(cache_cols) + " FROM legacy.analysis_cache "
            "WHERE substr(cache_key,1,length(?))=?",
            (prefix, prefix),
        )
        conn.execute(
            "INSERT INTO main.lines_fts(rowid,text,speaker_search) "
            "SELECT rowid,text,speaker_search FROM legacy.lines_fts "
            "WHERE rowid IN (SELECT id FROM legacy.lines WHERE game_id=?)",
            (game_id,),
        )
        expected = _legacy_counts(conn, game_id)
        actual = _work_counts(conn)
        if expected != actual:
            raise ValueError(f"迁移后行数校验失败：期望 {expected}，实际 {actual}")
        _verify_work_fts(conn)
        conn.execute(f"PRAGMA main.user_version={int(WORK_DB_SCHEMA_VERSION)}")
        conn.commit()
        conn.execute("DETACH DATABASE legacy")
        counts = actual
        conn.close()
        tmp.replace(target)
        return {
            "game_id": game_id, "path": str(target), "lines": counts["lines"], "fts": counts["lines_fts"],
            "counts": counts,
        }
    except Exception:
        conn.close()
        tmp.unlink(missing_ok=True)
        raise


def create_empty_work_database(library_root: Path | str, game_id: str) -> Path:
    """为导入的新作品创建一个只含重表结构的工作库。"""
    target = work_database_path(library_root, game_id)
    if is_work_database(target):
        return target
    if target.exists():
        raise ValueError(f"作品工作库已存在但不是有效文件：{target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + f".creating-{os.getpid()}")
    tmp.unlink(missing_ok=True)
    conn = sqlite3.connect(tmp)
    try:
        conn.executescript(WORK_SCHEMA)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(f"PRAGMA user_version={int(WORK_DB_SCHEMA_VERSION)}")
        conn.commit()
    except Exception:
        conn.close()
        tmp.unlink(missing_ok=True)
        raise
    conn.close()
    tmp.replace(target)
    return target


def migrate_game_work_database(
    global_db: Path | str, library_root: Path | str, game_id: str, *, force: bool = False
) -> Dict[str, Any]:
    """迁移一部作品。已存在有效工作库且未要求强制重建时跳过，不覆盖。"""
    global_path = Path(global_db).expanduser().resolve()
    target = work_database_path(library_root, game_id)
    if not force and is_work_database(target):
        return {"game_id": game_id, "path": str(target), "skipped": True}
    target.parent.mkdir(parents=True, exist_ok=True)
    return _copy_game(global_path, game_id, target)


def migrate_all_work_databases(
    global_db: Path | str, library_root: Path | str, *, force: bool = False
) -> List[Dict[str, Any]]:
    """只创建工作库文件，不删除旧库；调用方验证后才能切换。"""
    gconn = sqlite3.connect("file:" + Path(global_db).expanduser().resolve().as_posix() + "?mode=ro", uri=True)
    try:
        ids = [str(r[0]) for r in gconn.execute("SELECT id FROM games ORDER BY id")]
    finally:
        gconn.close()
    results = []
    for gid in ids:
        try:
            results.append(migrate_game_work_database(global_db, library_root, gid, force=force))
        except Exception as exc:
            results.append({"game_id": gid, "error": str(exc)})
    return results


def validate_work_database(global_db: Path | str, library_root: Path | str, game_id: str) -> Dict[str, int]:
    """校验工作库自身完整，并逐表对照共享库（仅在切换前调用，此时旧库仍是真相）。"""
    target = work_database_path(library_root, game_id)
    if not is_work_database(target):
        raise ValueError(f"作品工作库不存在、未完成迁移或版本过旧：{game_id}")
    # FTS5 的 integrity-check 是一条特殊 INSERT，需要可写连接。
    work = sqlite3.connect(target)
    try:
        actual = _work_counts(work)
        _verify_work_fts(work)
    finally:
        work.close()
    gconn = sqlite3.connect("file:" + Path(global_db).expanduser().resolve().as_posix() + "?mode=ro", uri=True)
    try:
        expected = _legacy_counts(gconn, game_id, "main")
    finally:
        gconn.close()
    if expected != actual:
        raise ValueError(f"工作库与共享库行数不一致：期望 {expected}，实际 {actual}")
    return actual


def activate_work_databases(global_db: Path | str, library_root: Path | str) -> Dict[str, Any]:
    """校验并切换到 v2：重建全部工作库、回填行目录、清空共享重表、写入布局标记。

    切换前共享库仍是唯一真相，因此这里强制从共享库重迁（也覆盖上次回退后遗留的
    旧工作库）。任何一步失败都会回滚，不写布局标记，旧库保持原样。
    """
    global_path = Path(global_db).expanduser().resolve()
    conn = sqlite3.connect(global_path)
    conn.row_factory = sqlite3.Row
    try:
        if storage_layout(conn) == WORK_LAYOUT:
            return {"activated": True, "already_active": True, "layout": WORK_LAYOUT}
        ids = [str(r["id"]) for r in conn.execute("SELECT id FROM games ORDER BY id").fetchall()]
        migrated = [migrate_game_work_database(global_path, library_root, gid, force=True) for gid in ids]
        validated = {gid: validate_work_database(global_path, library_root, gid) for gid in ids}
        removed = {
            "lines": int(conn.execute("SELECT COUNT(*) FROM lines").fetchone()[0]),
            "lines_fts": int(conn.execute("SELECT COUNT(*) FROM lines_fts").fetchone()[0]),
            "speaker_stats": int(conn.execute("SELECT COUNT(*) FROM speaker_stats").fetchone()[0]),
            "timeline_buckets": int(conn.execute("SELECT COUNT(*) FROM timeline_buckets").fetchone()[0]),
            "analysis_cache": int(conn.execute("SELECT COUNT(*) FROM analysis_cache").fetchone()[0]),
        }
        conn.commit()
        conn.execute("BEGIN IMMEDIATE")
        # 目录先由共享旧表回填，之后每次导入/章节删除都会同步维护。
        conn.execute("DELETE FROM line_directory")
        conn.execute("INSERT OR IGNORE INTO line_directory(line_uid,game_id) SELECT line_uid,game_id FROM lines")
        conn.execute("DELETE FROM lines_fts")
        conn.execute("DELETE FROM lines")
        conn.execute("DELETE FROM speaker_stats")
        conn.execute("DELETE FROM timeline_buckets")
        conn.execute("DELETE FROM analysis_cache")
        now = utcnow()
        conn.execute(
            "INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (STORAGE_LAYOUT_KEY, WORK_LAYOUT),
        )
        conn.execute(
            "INSERT INTO meta(key,value) VALUES('work_db_activated_at',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (now,),
        )
        conn.execute(
            "INSERT INTO meta(key,value) VALUES('work_db_schema_version',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(WORK_DB_SCHEMA_VERSION),),
        )
        conn.execute("DELETE FROM meta WHERE key=?", (AUTO_DISABLED_KEY,))
        conn.commit()
        return {
            "activated": True, "layout": WORK_LAYOUT, "games": len(ids), "migrated": migrated,
            "validated": validated, "removed_from_shared": removed, "activated_at": now,
        }
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def rollback_work_databases(global_db: Path | str, library_root: Path | str) -> Dict[str, Any]:
    """从工作库把重数据合并回共享库并切回 v1；保留回退后工作库文件不删。"""
    global_path = Path(global_db).expanduser().resolve()
    conn = sqlite3.connect(global_path)
    conn.row_factory = sqlite3.Row
    try:
        if storage_layout(conn) != WORK_LAYOUT:
            return {"rolled_back": False, "layout": LEGACY_LAYOUT, "reason": "not_active"}
        ids = [str(r["id"]) for r in conn.execute("SELECT id FROM games ORDER BY id").fetchall()]
        for gid in ids:
            if not is_work_database(work_database_path(library_root, gid)):
                raise ValueError(f"工作库缺失或损坏，无法回退：{gid}")
        conn.commit()
        conn.execute("BEGIN IMMEDIATE")
        restored: Dict[str, Dict[str, int]] = {}
        for gid in ids:
            target = work_database_path(library_root, gid)
            work = sqlite3.connect(target)
            try:
                line_cols = [c for c in _columns(conn, "main", "lines") if c != "id"]
                work_line_cols = _columns(work, "main", "lines")
                if any(c not in work_line_cols for c in line_cols):
                    raise ValueError(f"回退时发现工作库缺少共享库的 lines 列：{gid}")
                conn.execute("DELETE FROM lines_fts WHERE rowid IN (SELECT id FROM lines WHERE game_id=?)", (gid,))
                conn.execute("DELETE FROM lines WHERE game_id=?", (gid,))
                # 工作库连接与共享库连接各自独立，避免 SQLite 不允许在事务内 DETACH。
                col_sql = _column_sql(line_cols)
                marks = ",".join("?" for _ in line_cols)
                cursor = work.execute(f"SELECT {col_sql} FROM lines WHERE game_id=? ORDER BY id", (gid,))
                while True:
                    batch = cursor.fetchmany(2000)
                    if not batch:
                        break
                    conn.executemany(
                        f"INSERT INTO main.lines ({col_sql}) VALUES ({marks})",
                        [tuple(r) for r in batch],
                    )
                # id 重新由共享库 AUTOINCREMENT 分配；以 line_uid 为稳定键，随后重建 FTS。
                for table in ("speaker_stats", "timeline_buckets"):
                    cols = [c for c in _columns(conn, "main", table) if c in _columns(work, "main", table)]
                    qcols = _column_sql(cols)
                    qmarks = ",".join("?" for _ in cols)
                    conn.execute(f"DELETE FROM main.{table} WHERE game_id=?", (gid,))
                    rows = work.execute(f"SELECT {qcols} FROM {table} WHERE game_id=?", (gid,)).fetchall()
                    conn.executemany(
                        f"INSERT INTO main.{table} ({qcols}) VALUES ({qmarks})",
                        [tuple(r) for r in rows],
                    )
                prefix = gid + "|"
                conn.execute(
                    "DELETE FROM analysis_cache WHERE substr(cache_key,1,length(?))=?", (prefix, prefix)
                )
                cache_cols = _columns(conn, "main", "analysis_cache")
                cache_sql = _column_sql(cache_cols)
                cache_marks = ",".join("?" for _ in cache_cols)
                conn.executemany(
                    f"INSERT INTO analysis_cache ({cache_sql}) VALUES ({cache_marks})",
                    [tuple(r) for r in work.execute(f"SELECT {cache_sql} FROM analysis_cache").fetchall()],
                )
                conn.execute("DELETE FROM line_directory WHERE game_id=?", (gid,))
                conn.executemany(
                    "INSERT OR IGNORE INTO line_directory(line_uid,game_id) VALUES (?,?)",
                    [tuple(r) for r in work.execute("SELECT line_uid,game_id FROM lines").fetchall()],
                )
                restored[gid] = {"lines": int(work.execute("SELECT COUNT(*) FROM lines").fetchone()[0])}
            finally:
                work.close()
            # 行 id 已重新分配，按共享库当前数据重建这部作品的 FTS。
            from .importer import rebuild_fts_for_game
            rebuild_fts_for_game(conn, gid)
        conn.execute(
            "INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (STORAGE_LAYOUT_KEY, LEGACY_LAYOUT),
        )
        conn.execute(
            "INSERT INTO meta(key,value) VALUES('work_db_rolled_back_at',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (utcnow(),),
        )
        conn.execute(
            "INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (AUTO_DISABLED_KEY, "1"),
        )
        conn.commit()
        return {"rolled_back": True, "layout": LEGACY_LAYOUT, "games": len(ids), "restored": restored}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def remove_work_database(library_root: Path | str, game_id: str) -> bool:
    """回退/删除作品库；旧共享库不受影响。同时清理 WAL/SHM 边车文件。"""
    target = work_database_path(library_root, game_id)
    if not target.exists():
        return False
    if not is_work_database(target):
        raise ValueError("目标不是可识别的作品工作库，拒绝删除")
    for suffix in ("", "-wal", "-shm", "-journal"):
        Path(str(target) + suffix).unlink(missing_ok=True)
    return True
