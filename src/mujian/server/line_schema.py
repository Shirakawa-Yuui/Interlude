"""Normalized work-database lines storage (schema v3).

The public logical table is a VIEW named ``lines`` with the exact old column
names and order.  SELECT statements throughout the server therefore stay
unchanged; a handful of INSERT/UPDATE/DELETE statements use INSTEAD OF triggers
which intern text values into tiny dictionary tables and write integer codes to
``line_rows``.
"""

from __future__ import annotations

import sqlite3

# (public text column, internal integer column, dictionary table)
FIELDS = [
    ("game_id", "game_code", "line_games"),
    ("route_id", "route_code", "line_routes"),
    ("scene_id", "scene_code", "line_scenes"),
    ("speaker_id", "speaker_code", "line_speakers"),
    ("kind", "kind_code", "line_kinds"),
    ("source_rule", "source_rule_code", "line_source_rules"),
    ("source_path", "source_path_code", "line_source_paths"),
    ("chapter_title", "chapter_title_code", "line_chapter_titles"),
    ("anchor_status", "anchor_status_code", "line_anchor_statuses"),
]

# Text columns in the public view order (id/line_uid and normalized fields are
# listed explicitly where they occur in the view below).
VIEW_COLUMNS = [
    "id", "line_uid", "game_id", "route_id", "scene_id", "order_in_scene",
    "order_in_file", "gidx", "speaker_id", "raw_speaker", "text", "raw_text",
    "raw_context", "ruby", "char_count", "sentence_count", "kind", "confidence",
    "source_rule", "source_path", "episode_index", "source_line_start",
    "source_line_end", "needs_review", "review_reasons", "removed_tags",
    "chapter_title", "anchor_status", "overridden", "override_note",
]

_PLAIN_COLUMNS = [
    "id", "line_uid", "order_in_scene", "order_in_file", "gidx",
    "raw_speaker", "text", "raw_text", "raw_context", "ruby", "char_count",
    "sentence_count", "confidence", "episode_index", "source_line_start",
    "source_line_end", "needs_review", "review_reasons", "removed_tags",
    "overridden", "override_note",
]

# column order for line_rows INSERT
BASE_COLUMNS = [
    "id", "line_uid", "game_code", "route_code", "scene_code", "order_in_scene",
    "order_in_file", "gidx", "speaker_code", "raw_speaker", "text", "raw_text",
    "raw_context", "ruby", "char_count", "sentence_count", "kind_code",
    "confidence", "source_rule_code", "source_path_code", "episode_index",
    "source_line_start", "source_line_end", "needs_review", "review_reasons",
    "removed_tags", "chapter_title_code", "anchor_status_code", "overridden",
    "override_note",
]

_BASE_DDL = [
    "CREATE TABLE IF NOT EXISTS line_rows (",
    "    id INTEGER PRIMARY KEY AUTOINCREMENT,",
    "    line_uid TEXT NOT NULL UNIQUE,",
    "    game_code INTEGER NOT NULL,",
    "    route_code INTEGER NOT NULL,",
    "    scene_code INTEGER NOT NULL,",
    "    order_in_scene INTEGER NOT NULL,",
    "    order_in_file INTEGER NOT NULL,",
    "    gidx INTEGER NOT NULL,",
    "    speaker_code INTEGER NOT NULL,",
    "    raw_speaker TEXT,",
    "    text TEXT NOT NULL,",
    "    raw_text TEXT NOT NULL,",
    "    raw_context TEXT NOT NULL DEFAULT '[]',",
    "    ruby TEXT NOT NULL DEFAULT '[]',",
    "    char_count INTEGER NOT NULL DEFAULT 0,",
    "    sentence_count INTEGER NOT NULL DEFAULT 0,",
    "    kind_code INTEGER NOT NULL,",
    "    confidence REAL NOT NULL DEFAULT 0.0,",
    "    source_rule_code INTEGER NOT NULL,",
    "    source_path_code INTEGER NOT NULL,",
    "    episode_index INTEGER NOT NULL DEFAULT 0,",
    "    source_line_start INTEGER NOT NULL DEFAULT 0,",
    "    source_line_end INTEGER NOT NULL DEFAULT 0,",
    "    needs_review INTEGER NOT NULL DEFAULT 0,",
    "    review_reasons TEXT NOT NULL DEFAULT '[]',",
    "    removed_tags TEXT NOT NULL DEFAULT '[]',",
    "    chapter_title_code INTEGER,",
    "    anchor_status_code INTEGER NOT NULL,",
    "    overridden INTEGER NOT NULL DEFAULT 0,",
    "    override_note TEXT",
    ");",
]


INSERT_DEFAULTS = {
    "raw_context": "'[]'", "ruby": "'[]'", "char_count": "0", "sentence_count": "0",
    "kind": "'dialogue'", "confidence": "0.0", "source_rule": "''", "source_path": "''",
    "episode_index": "0", "source_line_start": "0", "source_line_end": "0",
    "needs_review": "0", "review_reasons": "'[]'", "removed_tags": "'[]'",
    "anchor_status": "'new'", "overridden": "0",
}


def _new_expr(column: str, insert: bool) -> str:
    default = INSERT_DEFAULTS.get(column)
    return f"COALESCE(NEW.{column},{default})" if insert and default is not None else f"NEW.{column}"


def _code(table: str, column: str, expr: str | None = None) -> str:
    return f'(SELECT code FROM {table} WHERE value={expr or ("NEW." + column)})'


def _intern(column: str, table: str, expr: str | None = None) -> str:
    value = expr or f"NEW.{column}"
    if column == "chapter_title":
        return f"INSERT OR IGNORE INTO {table}(value) SELECT {value} WHERE {value} IS NOT NULL;"
    return f"INSERT OR IGNORE INTO {table}(value) VALUES ({value});"


def build_schema() -> str:
    parts: list[str] = []
    for _, _, table in FIELDS:
        parts.append(
            f"CREATE TABLE IF NOT EXISTS {table} (\n"
            "    code INTEGER PRIMARY KEY,\n"
            "    value TEXT NOT NULL UNIQUE\n"
            ");"
        )
    parts.extend(_BASE_DDL)
    view_exprs: list[str] = []
    by_public = {pub: (code, table) for pub, code, table in FIELDS}
    for col in VIEW_COLUMNS:
        if col in by_public:
            code, table = by_public[col]
            view_exprs.append(f"{table}.value AS {col}")
        elif col in _PLAIN_COLUMNS:
            view_exprs.append(f"r.{col} AS {col}" if col != "id" and col != "line_uid" else f"r.{col}")
    joins = "\n".join(
        f"LEFT JOIN {table} ON {table}.code=r.{code}" if public == "chapter_title"
        else f"JOIN {table} ON {table}.code=r.{code}"
        for public, code, table in FIELDS
    )
    parts.append("CREATE VIEW lines AS SELECT\n    " + ",\n    ".join(view_exprs) + "\nFROM line_rows r\n" + joins + ";")
    parts.extend([
        "CREATE INDEX IF NOT EXISTS idx_lines_game_gidx ON line_rows(gidx);",
        "CREATE INDEX IF NOT EXISTS idx_lines_scene ON line_rows(scene_code, gidx);",
        "CREATE INDEX IF NOT EXISTS idx_lines_route ON line_rows(route_code, gidx);",
        "CREATE INDEX IF NOT EXISTS idx_lines_speaker ON line_rows(speaker_code, gidx);",
        "CREATE INDEX IF NOT EXISTS idx_lines_review ON line_rows(needs_review, gidx);",
    ])

    insert_cols = ["id", "line_uid"]
    insert_vals = ["NEW.id", "NEW.line_uid"]
    for pub, code, table in FIELDS:
        insert_cols.append(code)
        insert_vals.append(_code(table, pub, _new_expr(pub, True)))
    for col in ("order_in_scene", "order_in_file", "gidx", "raw_speaker", "text",
                "raw_text", "raw_context", "ruby", "char_count", "sentence_count",
                "confidence", "episode_index", "source_line_start", "source_line_end",
                "needs_review", "review_reasons", "removed_tags", "overridden", "override_note"):
        insert_cols.append(col)
        insert_vals.append(_new_expr(col, True))
    # Keep the INSERT column order consistent with the base-table declaration.
    order_map = {c: i for i, c in enumerate(BASE_COLUMNS)}
    pairs = sorted(zip(insert_cols, insert_vals), key=lambda pair: order_map[pair[0]])
    parts.append(
        "CREATE TRIGGER IF NOT EXISTS lines_insert INSTEAD OF INSERT ON lines\nBEGIN\n  "
        + "\n  ".join(_intern(pub, table, _new_expr(pub, True)) for pub, _, table in FIELDS) + "\n"
        + "  INSERT INTO line_rows (" + ", ".join(BASE_COLUMNS) + ") VALUES ("
        + ", ".join(v for _, v in pairs) + ");\nEND;"
    )
    set_parts = []
    by_code = {code: (pub, table) for pub, code, table in FIELDS}
    for col in BASE_COLUMNS:
        if col == "id":
            continue
        if col in by_code:
            pub, table = by_code[col]
            set_parts.append(f"{col}={_code(table, pub)}")
        else:
            set_parts.append(f"{col}=NEW.{col}")
    parts.append(
        "CREATE TRIGGER IF NOT EXISTS lines_update INSTEAD OF UPDATE ON lines\nBEGIN\n  "
        + "\n  ".join(_intern(pub, table) for pub, _, table in FIELDS) + "\n"
        + "  UPDATE line_rows SET " + ", ".join(set_parts) + " WHERE id=OLD.id;\nEND;"
    )
    parts.append(
        "CREATE TRIGGER IF NOT EXISTS lines_delete INSTEAD OF DELETE ON lines\nBEGIN\n"
        "  DELETE FROM line_rows WHERE id=OLD.id;\nEND;"
    )
    return "\n".join(parts)


LINE_V3_SCHEMA = build_schema()


def is_normalized_lines(conn: sqlite3.Connection, schema: str = "main") -> bool:
    try:
        row = conn.execute(
            f"SELECT type FROM {schema}.sqlite_master WHERE name='lines'"
        ).fetchone()
    except sqlite3.Error:
        return False
    return bool(row and str(row[0]).lower() == "view")


def migrate_lines_to_v3(conn: sqlite3.Connection) -> bool:
    """Rewrite a v2 ``lines`` table into normalized v3 tables + view.

    Returns True when a migration was performed.  Row ids are copied verbatim so
    existing FTS5 rowids stay valid.
    """
    if is_normalized_lines(conn):
        return False
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(lines)")}
    if "scene_id" not in cols:
        raise RuntimeError("无法识别旧 lines 表结构，不能迁移到 schema v3")
    conn.execute("ALTER TABLE lines RENAME TO lines_legacy_v2")
    for idx in ("idx_lines_game_gidx", "idx_lines_scene", "idx_lines_route",
                "idx_lines_speaker", "idx_lines_review"):
        conn.execute(f"DROP INDEX IF EXISTS {idx}")
    conn.executescript(LINE_V3_SCHEMA)
    for pub, _, table in FIELDS:
        conn.execute(
            f"INSERT OR IGNORE INTO {table}(value) SELECT DISTINCT {pub} FROM lines_legacy_v2 WHERE {pub} IS NOT NULL"
        )
    select_cols = ["id", "line_uid"]
    for pub, _, table in FIELDS:
        select_cols.append(f"(SELECT code FROM {table} WHERE value=l.{pub})")
    for col in BASE_COLUMNS[2:]:
        if col.endswith("_code"):
            continue
        select_cols.append("l." + col)
    # BASE_COLUMNS order is authoritative; build a map by re-selecting in order.
    select_map = {
        "id": "l.id", "line_uid": "l.line_uid",
        **{code: f"(SELECT code FROM {table} WHERE value=l.{pub})" for pub, code, table in FIELDS},
        **{c: "l." + c for c in _PLAIN_COLUMNS if c not in ("id", "line_uid")},
    }
    conn.execute(
        "INSERT INTO line_rows (" + ", ".join(BASE_COLUMNS) + ") SELECT "
        + ", ".join(select_map[c] for c in BASE_COLUMNS)
        + " FROM lines_legacy_v2 l ORDER BY l.id"
    )
    conn.execute("DROP TABLE lines_legacy_v2")
    conn.execute("PRAGMA user_version=3")
    return True
