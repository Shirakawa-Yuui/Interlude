"""SQLite schema 与连接工具。服务按请求打开短连接，写入使用事务。"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
from typing import Iterator, Optional


SCHEMA = """
CREATE TABLE IF NOT EXISTS games (
    id TEXT PRIMARY KEY,
    dir_path TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    slug TEXT,
    aliases TEXT NOT NULL DEFAULT '[]',
    developer TEXT NOT NULL DEFAULT '',
    protagonist_id TEXT,
    protagonist_name TEXT,
    source_dir TEXT,
    is_pinned INTEGER NOT NULL DEFAULT 0,
    pin_order INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    imported_at TEXT NOT NULL,
    manifest_json TEXT,
    -- v2 派生索引（custom_scene_index / bookmark_line_cache）的失效版本。
    content_revision INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS game_catalog (
    game_id TEXT PRIMARY KEY,
    line_count INTEGER NOT NULL DEFAULT 0,
    char_count INTEGER NOT NULL DEFAULT 0,
    chapter_count INTEGER NOT NULL DEFAULT 0,
    character_count INTEGER NOT NULL DEFAULT 0,
    dialogue_count INTEGER NOT NULL DEFAULT 0,
    narration_count INTEGER NOT NULL DEFAULT 0,
    review_count INTEGER NOT NULL DEFAULT 0,
    top_speakers TEXT NOT NULL DEFAULT '[]',
    exact INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT
);

-- 数据库 v2：全局唯一的 line_uid 不再由共享库的 lines 表保证，改由这张轻量目录表
-- 记录每句台词属于哪部作品，供 /api/lines/{line_uid} 等按行定位的接口路由到工作库。
-- 它只保存两个短标识，不保存正文，也不参与全文检索。
CREATE TABLE IF NOT EXISTS line_directory (
    line_uid TEXT PRIMARY KEY,
    game_id TEXT NOT NULL
) WITHOUT ROWID;

-- 原始上下文行：每个作品/源文件只存一份压缩后的「行号 → 原文」，
-- 单句详情按 source_line_start/end ±5 行重建，避免把窗口重复写进每条 lines。
CREATE TABLE IF NOT EXISTS line_raw_context_files (
    game_id TEXT NOT NULL,
    source_path TEXT NOT NULL,
    line_max INTEGER NOT NULL,
    lines_blob BLOB NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (game_id, source_path)
);

CREATE TABLE IF NOT EXISTS routes (
    id TEXT PRIMARY KEY,
    game_id TEXT NOT NULL REFERENCES games(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    ord INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS scenes (
    id TEXT PRIMARY KEY,
    game_id TEXT NOT NULL REFERENCES games(id) ON DELETE CASCADE,
    route_id TEXT NOT NULL,
    name TEXT NOT NULL,
    ord INTEGER NOT NULL DEFAULT 0,
    source_path TEXT NOT NULL,
    episode_index INTEGER NOT NULL DEFAULT 0,
    line_count INTEGER NOT NULL DEFAULT 0,
    char_count INTEGER NOT NULL DEFAULT 0,
    first_gidx INTEGER,
    last_gidx INTEGER,
    first_line_uid TEXT,
    last_line_uid TEXT,
    is_pinned INTEGER NOT NULL DEFAULT 0,
    pin_order INTEGER NOT NULL DEFAULT 0,
    created_at TEXT,
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_scenes_game ON scenes(game_id, ord);

CREATE TABLE IF NOT EXISTS characters (
    game_id TEXT NOT NULL REFERENCES games(id) ON DELETE CASCADE,
    id TEXT NOT NULL,
    canonical_name TEXT NOT NULL,
    avatar TEXT,
    is_protagonist INTEGER NOT NULL DEFAULT 0,
    is_builtin INTEGER NOT NULL DEFAULT 0,
    is_special INTEGER NOT NULL DEFAULT 0,
    description TEXT NOT NULL DEFAULT '',
    color TEXT NOT NULL DEFAULT '#7c8b82',
    custom_name TEXT,
    note TEXT,
    is_favorite INTEGER NOT NULL DEFAULT 0,
    is_pinned INTEGER NOT NULL DEFAULT 0,
    pin_order INTEGER NOT NULL DEFAULT 0,
    color_custom INTEGER NOT NULL DEFAULT 0,
    line_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (game_id, id)
);

CREATE TABLE IF NOT EXISTS character_aliases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    game_id TEXT NOT NULL,
    character_id TEXT NOT NULL,
    alias TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'user',
    confidence REAL NOT NULL DEFAULT 1.0,
    created_at TEXT NOT NULL,
    UNIQUE (game_id, character_id, alias)
);
CREATE INDEX IF NOT EXISTS idx_aliases_char ON character_aliases(game_id, character_id);

CREATE TABLE IF NOT EXISTS lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    line_uid TEXT NOT NULL UNIQUE,
    game_id TEXT NOT NULL REFERENCES games(id) ON DELETE CASCADE,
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
CREATE INDEX IF NOT EXISTS idx_lines_game_gidx ON lines(game_id, gidx);
CREATE INDEX IF NOT EXISTS idx_lines_scene ON lines(scene_id, gidx);
CREATE INDEX IF NOT EXISTS idx_lines_route ON lines(route_id, gidx);
CREATE INDEX IF NOT EXISTS idx_lines_speaker ON lines(game_id, speaker_id, gidx);
CREATE INDEX IF NOT EXISTS idx_lines_review ON lines(game_id, needs_review, gidx);

-- 中文采用 trigram；不足 3 字的查询在查询层回退到参数化 LIKE。
CREATE VIRTUAL TABLE IF NOT EXISTS lines_fts USING fts5(
    text,
    speaker_search,
    tokenize='trigram'
);

CREATE TABLE IF NOT EXISTS line_overrides (
    line_uid TEXT PRIMARY KEY,
    game_id TEXT NOT NULL,
    speaker_id TEXT NOT NULL,
    kind TEXT,
    note TEXT NOT NULL DEFAULT '',
    text TEXT,
    base_text TEXT,
    updated_at TEXT NOT NULL
);

-- 稀疏隐藏索引：只存被隐藏台词的 UID，不复制正文，也不重写 lines 行。
CREATE TABLE IF NOT EXISTS hidden_lines (
    line_uid TEXT PRIMARY KEY
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS bookmarks (
    id TEXT PRIMARY KEY,
    game_id TEXT NOT NULL,
    line_uid TEXT NOT NULL UNIQUE,
    folder TEXT NOT NULL DEFAULT '未分类',
    note TEXT NOT NULL DEFAULT '',
    tags TEXT NOT NULL DEFAULT '[]',
    fallback TEXT,
    anchor_status TEXT NOT NULL DEFAULT 'ok',
    pinned INTEGER NOT NULL DEFAULT 0,
    pin_order INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_bookmarks_folder ON bookmarks(folder);

CREATE TABLE IF NOT EXISTS reading_progress (
    game_id TEXT PRIMARY KEY,
    line_uid TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chapter_progress (
    game_id TEXT NOT NULL,
    scene_id TEXT NOT NULL,
    line_uid TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (game_id, scene_id)
);

CREATE TABLE IF NOT EXISTS reader_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    game_id TEXT NOT NULL,
    chapter_id TEXT,
    scroll_line_uid TEXT,
    scroll_line_ratio REAL NOT NULL DEFAULT 0.5,
    scroll_top REAL,
    cursor_line_uid TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS custom_scenes (
    id TEXT PRIMARY KEY,
    game_id TEXT NOT NULL,
    name TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    tags TEXT NOT NULL DEFAULT '[]',
    color TEXT NOT NULL DEFAULT '#c15f3f',
    start_line_uid TEXT NOT NULL,
    end_line_uid TEXT,
    end_scope TEXT NOT NULL DEFAULT 'scene' CHECK (end_scope IN ('scene', 'game')),
    start_fallback TEXT,
    end_fallback TEXT,
    pinned INTEGER NOT NULL DEFAULT 0,
    pin_order INTEGER NOT NULL DEFAULT 0,
    anchor_status TEXT NOT NULL DEFAULT 'ok',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS analysis_cache (
    cache_key TEXT PRIMARY KEY,
    fingerprint TEXT NOT NULL,
    payload TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_custom_scenes_game ON custom_scenes(game_id, pinned, updated_at);

-- v2 跨作品读模型：场景的几何/统计摘要。工作库里的 lines 仍是唯一事实来源，
-- 本表由 read_indexes 按 content_revision 懒刷新，供场景栏和 /api/overview 使用。
CREATE TABLE IF NOT EXISTS custom_scene_index (
    scene_id TEXT PRIMARY KEY,
    game_id TEXT NOT NULL,
    content_revision INTEGER NOT NULL DEFAULT 0,
    valid INTEGER NOT NULL DEFAULT 0,
    anchor_message TEXT NOT NULL DEFAULT '',
    start_gidx INTEGER,
    end_gidx INTEGER,
    start_scene_id TEXT,
    end_scene_id TEXT,
    detail_line_count INTEGER NOT NULL DEFAULT 0,
    char_count INTEGER NOT NULL DEFAULT 0,
    top_speakers TEXT NOT NULL DEFAULT '[]',
    start_line_json TEXT,
    end_line_json TEXT,
    total_lines INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_custom_scene_index_game ON custom_scene_index(game_id);

-- v2 跨作品收藏栏：被收藏台词的只读快照（line_json 为空表示锚点待确认）。
CREATE TABLE IF NOT EXISTS bookmark_line_cache (
    line_uid TEXT PRIMARY KEY,
    game_id TEXT NOT NULL,
    content_revision INTEGER NOT NULL DEFAULT 0,
    gidx INTEGER,
    text TEXT NOT NULL DEFAULT '',
    kind TEXT,
    speaker_id TEXT,
    raw_speaker TEXT,
    scene_id TEXT,
    line_json TEXT,
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_bookmark_line_cache_game ON bookmark_line_cache(game_id);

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

CREATE TABLE IF NOT EXISTS search_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    query TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'text',
    filters TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS saved_searches (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    params TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def connect(db_path: Path | str) -> sqlite3.Connection:
    # FastAPI 的同步生成器依赖可能在线程池的不同线程中进入/退出；连接仍只被
    # 单个请求顺序使用，因此关闭 sqlite3 的同线程检查。
    conn = sqlite3.connect(str(db_path), timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


def init_db(db_path: Path | str) -> None:
    p = Path(db_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = connect(p)
    try:
        conn.executescript(SCHEMA)
        # 旧库就地补列（保留已有用户数据）。
        scene_cols = {r[1] for r in conn.execute("PRAGMA table_info(scenes)").fetchall()}
        if "created_at" not in scene_cols:
            conn.execute("ALTER TABLE scenes ADD COLUMN created_at TEXT")
        if "updated_at" not in scene_cols:
            conn.execute("ALTER TABLE scenes ADD COLUMN updated_at TEXT")
        char_cols = {r[1] for r in conn.execute("PRAGMA table_info(characters)").fetchall()}
        if "is_pinned" not in char_cols:
            conn.execute("ALTER TABLE characters ADD COLUMN is_pinned INTEGER NOT NULL DEFAULT 0")
        if "color_custom" not in char_cols:
            conn.execute("ALTER TABLE characters ADD COLUMN color_custom INTEGER NOT NULL DEFAULT 0")
        game_cols = {r[1] for r in conn.execute("PRAGMA table_info(games)").fetchall()}
        if "is_pinned" not in game_cols:
            conn.execute("ALTER TABLE games ADD COLUMN is_pinned INTEGER NOT NULL DEFAULT 0")
        if "content_revision" not in game_cols:
            conn.execute("ALTER TABLE games ADD COLUMN content_revision INTEGER NOT NULL DEFAULT 0")
        # v2 的轻量作品摘要：让 /api/games、/api/overview 不再逐部打开工作库。
        # 旧目录行没有这些列，补列后标记为近似值，交给后台维护重新统计。
        catalog_cols = {r[1] for r in conn.execute("PRAGMA table_info(game_catalog)").fetchall()}
        catalog_upgraded = False
        for column, ddl in (
            ("dialogue_count", "INTEGER NOT NULL DEFAULT 0"),
            ("narration_count", "INTEGER NOT NULL DEFAULT 0"),
            ("review_count", "INTEGER NOT NULL DEFAULT 0"),
            ("top_speakers", "TEXT NOT NULL DEFAULT '[]'"),
        ):
            if column not in catalog_cols:
                conn.execute(f"ALTER TABLE game_catalog ADD COLUMN {column} {ddl}")
                catalog_upgraded = True
        if catalog_upgraded:
            conn.execute("UPDATE game_catalog SET exact=0")
        scene_cols2 = {r[1] for r in conn.execute("PRAGMA table_info(scenes)").fetchall()}
        if "is_pinned" not in scene_cols2:
            conn.execute("ALTER TABLE scenes ADD COLUMN is_pinned INTEGER NOT NULL DEFAULT 0")
        line_cols = {r[1] for r in conn.execute("PRAGMA table_info(lines)").fetchall()}
        if "raw_context" not in line_cols:
            conn.execute("ALTER TABLE lines ADD COLUMN raw_context TEXT NOT NULL DEFAULT '[]'")
        bookmark_cols = {r[1] for r in conn.execute("PRAGMA table_info(bookmarks)").fetchall()}
        if "pinned" not in bookmark_cols:
            conn.execute("ALTER TABLE bookmarks ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0")
        for pin_table in ("games", "scenes", "characters", "custom_scenes", "bookmarks"):
            pin_cols = {r[1] for r in conn.execute(f"PRAGMA table_info({pin_table})").fetchall()}
            if "pin_order" not in pin_cols:
                conn.execute(f"ALTER TABLE {pin_table} ADD COLUMN pin_order INTEGER NOT NULL DEFAULT 0")
        override_cols = {r[1] for r in conn.execute("PRAGMA table_info(line_overrides)").fetchall()}
        if "text" not in override_cols:
            conn.execute("ALTER TABLE line_overrides ADD COLUMN text TEXT")
        if "base_text" not in override_cols:
            conn.execute("ALTER TABLE line_overrides ADD COLUMN base_text TEXT")
        # V0.8：收藏分类（收藏夹）整体废弃，旧书签的分类数据一并清空。
        conn.execute("UPDATE bookmarks SET folder='' WHERE folder IS NOT NULL AND folder!=''")
        conn.commit()
    finally:
        conn.close()


@contextmanager
def db_session(db_path: Path | str) -> Iterator[sqlite3.Connection]:
    conn = connect(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
