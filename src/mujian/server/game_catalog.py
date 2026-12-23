"""轻量作品目录：主界面只读这里，避免启动时统计全部台词表。"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Dict, Optional

from .db import utcnow
from .line_visibility import not_hidden
from .store import LibraryStore, game_conn, shared_conn


def seed_game_catalog_from_manifests(conn: sqlite3.Connection) -> int:
    """为旧版本数据库补建目录行；先用清单计数，精确值稍后后台刷新。"""
    rows = conn.execute(
        """
        SELECT g.id, g.manifest_json FROM games g
        LEFT JOIN game_catalog c ON c.game_id=g.id
        WHERE c.game_id IS NULL
        """
    ).fetchall()
    added = 0
    for row in rows:
        try:
            manifest = json.loads(row["manifest_json"] or "{}")
        except (TypeError, ValueError):
            manifest = {}
        counts = manifest.get("counts") if isinstance(manifest, dict) else {}
        counts = counts if isinstance(counts, dict) else {}
        conn.execute(
            """
            INSERT OR IGNORE INTO game_catalog
              (game_id, line_count, char_count, chapter_count, character_count, exact, updated_at)
            VALUES (?,?,?,?,?,0,?)
            """,
            (
                str(row["id"]),
                int(counts.get("lines") or 0),
                int(counts.get("chars") or 0),
                int(counts.get("scenes") or 0),
                int(counts.get("characters") or 0),
                utcnow(),
            ),
        )
        added += 1
    return added


def refresh_game_catalog(source: Any, game_id: str) -> Optional[Dict[str, Any]]:
    """重新计算单部作品目录摘要（只扫描这一部作品的台词）。"""
    conn = game_conn(source, game_id)
    if not conn.execute("SELECT 1 FROM games WHERE id=?", (game_id,)).fetchone():
        return None
    line = conn.execute(
        f"""
        SELECT COUNT(*) AS n, COALESCE(SUM(char_count),0) AS chars,
               COALESCE(SUM(CASE WHEN kind='dialogue' THEN 1 ELSE 0 END),0) AS dialogue,
               COALESCE(SUM(CASE WHEN kind='narration' THEN 1 ELSE 0 END),0) AS narration,
               COALESCE(SUM(CASE WHEN needs_review=1 THEN 1 ELSE 0 END),0) AS review
        FROM lines WHERE game_id=? AND {not_hidden('lines')}
        """,
        (game_id,),
    ).fetchone()
    chapters = conn.execute("SELECT COUNT(*) FROM scenes WHERE game_id=?", (game_id,)).fetchone()[0]
    characters = conn.execute(
        "SELECT COUNT(*) FROM characters WHERE game_id=? AND is_builtin=0 AND line_count>0",
        (game_id,),
    ).fetchone()[0]
    top_rows = conn.execute(
        f"""
        SELECT c.id, COALESCE(NULLIF(c.custom_name,''), c.canonical_name) AS name, c.color, COUNT(*) AS line_count
        FROM lines l JOIN characters c ON c.game_id=l.game_id AND c.id=l.speaker_id
        WHERE l.game_id=? AND c.is_special=0 AND {not_hidden('l')}
        GROUP BY c.id ORDER BY line_count DESC LIMIT 4
        """,
        (game_id,),
    ).fetchall()
    top_speakers = [dict(r) for r in top_rows]
    summary = {
        "line_count": int(line["n"]), "char_count": int(line["chars"]),
        "chapter_count": int(chapters), "character_count": int(characters),
        "dialogue_lines": int(line["dialogue"]), "narration_lines": int(line["narration"]),
        "review_lines": int(line["review"]), "top_speakers": top_speakers,
    }
    conn.execute(
        """
        INSERT INTO game_catalog(game_id, line_count, char_count, chapter_count, character_count,
                                 dialogue_count, narration_count, review_count, top_speakers, exact, updated_at)
        VALUES (?,?,?,?,?,?,?,?,?,1,?)
        ON CONFLICT(game_id) DO UPDATE SET
          line_count=excluded.line_count, char_count=excluded.char_count,
          chapter_count=excluded.chapter_count, character_count=excluded.character_count,
          dialogue_count=excluded.dialogue_count, narration_count=excluded.narration_count,
          review_count=excluded.review_count, top_speakers=excluded.top_speakers,
          exact=1, updated_at=excluded.updated_at
        """,
        (
            game_id, summary["line_count"], summary["char_count"], summary["chapter_count"], summary["character_count"],
            summary["dialogue_lines"], summary["narration_lines"], summary["review_lines"],
            json.dumps(top_speakers, ensure_ascii=False), utcnow(),
        ),
    )
    return summary


def refresh_stale_game_catalogs(source: Any) -> int:
    """只在后台刷新仍为近似值（旧版本升级）的目录行。"""
    shared = shared_conn(source)
    rows = shared.execute(
        """
        SELECT g.id FROM games g
        LEFT JOIN game_catalog c ON c.game_id=g.id
        WHERE c.game_id IS NULL OR c.exact=0
        """
    ).fetchall()
    for row in rows:
        refresh_game_catalog(source, str(row["id"]))
        # 每部作品通过自己的工作库连接写回共享的 game_catalog；逐部提交避免
        # 两个工作库连接同时争用共享库写锁。
        if isinstance(source, LibraryStore):
            source.commit()
    return len(rows)
