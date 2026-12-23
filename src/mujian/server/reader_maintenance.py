"""Clean user reader references left behind by a changed textpack."""

from __future__ import annotations

from typing import Any, Dict


def cleanup_stale_game_reader_data(conn: Any, game_id: str) -> Dict[str, int]:
    """Drop progress pointing at lines that no longer exist in this game."""
    removed: Dict[str, int] = {}
    removed["chapter_progress"] = conn.execute(
        """
        DELETE FROM chapter_progress
        WHERE game_id=? AND NOT EXISTS (
          SELECT 1 FROM lines l
          WHERE l.game_id=chapter_progress.game_id
            AND l.scene_id=chapter_progress.scene_id
            AND l.line_uid=chapter_progress.line_uid
        )
        """,
        (game_id,),
    ).rowcount
    removed["reading_progress"] = conn.execute(
        """
        DELETE FROM reading_progress
        WHERE game_id=? AND NOT EXISTS (
          SELECT 1 FROM lines l
          WHERE l.game_id=reading_progress.game_id AND l.line_uid=reading_progress.line_uid
        )
        """,
        (game_id,),
    ).rowcount
    return removed


def prune_orphan_hidden_lines(shared: Any, work_enabled: bool) -> int:
    """Remove hidden marks whose line UIDs no longer exist anywhere."""
    if work_enabled:
        sql = """
          DELETE FROM hidden_lines
          WHERE NOT EXISTS (SELECT 1 FROM line_directory d WHERE d.line_uid=hidden_lines.line_uid)
        """
    else:
        sql = """
          DELETE FROM hidden_lines
          WHERE NOT EXISTS (SELECT 1 FROM lines l WHERE l.line_uid=hidden_lines.line_uid)
        """
    return shared.execute(sql).rowcount


def cleanup_stale_reader_data(store: Any) -> Dict[str, int]:
    """Startup/import maintenance for progress and hidden-line references."""
    totals = {"chapter_progress": 0, "reading_progress": 0, "hidden_lines": 0}
    shared = store.shared
    game_ids = [str(row[0]) for row in shared.execute("SELECT id FROM games ORDER BY id").fetchall()]
    for game_id in game_ids:
        result = cleanup_stale_game_reader_data(store.for_game(game_id), game_id)
        for key, value in result.items():
            totals[key] += int(value or 0)
        # Each work connection writes the attached shared tables. Release that
        # write transaction before opening the next work connection, otherwise
        # SQLite reports "database is locked" in the same process.
        store.commit()
    totals["hidden_lines"] = int(prune_orphan_hidden_lines(shared, bool(store.work_enabled)) or 0)
    return totals
