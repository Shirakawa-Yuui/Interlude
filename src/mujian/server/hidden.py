"""Sparse hidden-line state and its derived statistics."""

from __future__ import annotations

import sqlite3
from typing import Any, Dict, Iterable, List, Sequence

from .line_visibility import not_hidden


class HiddenLinesError(ValueError):
    pass


def _chunks(values: Sequence[str], size: int = 500) -> Iterable[Sequence[str]]:
    for i in range(0, len(values), size):
        yield values[i:i + size]


def _clean_uids(values: Any) -> List[str]:
    if not isinstance(values, (list, tuple)):
        raise HiddenLinesError("line_uids 必须是数组")
    out: List[str] = []
    seen = set()
    for raw in values:
        uid = str(raw or "").strip()
        if not uid or uid in seen:
            continue
        seen.add(uid)
        out.append(uid)
    return out


def hidden_uid_set(conn: sqlite3.Connection, uids: Sequence[str]) -> set[str]:
    out: set[str] = set()
    for chunk in _chunks(list(dict.fromkeys(str(x) for x in uids if x))):
        marks = ",".join("?" for _ in chunk)
        for row in conn.execute(f"SELECT line_uid FROM hidden_lines WHERE line_uid IN ({marks})", chunk).fetchall():
            out.add(str(row[0]))
    return out


def _validate_uids(conn: sqlite3.Connection, game_id: str, uids: Sequence[str]) -> None:
    for chunk in _chunks(uids):
        marks = ",".join("?" for _ in chunk)
        found = {
            str(row[0]) for row in conn.execute(
                f"SELECT line_uid FROM lines WHERE game_id=? AND line_uid IN ({marks})",
                [game_id, *chunk],
            ).fetchall()
        }
        if len(found) != len(chunk):
            raise HiddenLinesError("部分台词不存在或不属于该作品")


def _refresh_hidden_derived(conn: sqlite3.Connection, game_id: str) -> None:
    """Recompute every persisted count/cache that excludes hidden lines."""
    from .game_catalog import refresh_game_catalog
    from .read_indexes import bump_game_revision

    visible = not_hidden("l")
    char_rows = conn.execute(
        f"SELECT l.speaker_id AS id, COUNT(*) AS n FROM lines l "
        f"WHERE l.game_id=? AND {visible} GROUP BY l.speaker_id",
        (game_id,),
    ).fetchall()
    conn.execute("UPDATE characters SET line_count=0 WHERE game_id=?", (game_id,))
    conn.executemany(
        "UPDATE characters SET line_count=? WHERE game_id=? AND id=?",
        [(int(row["n"]), game_id, str(row["id"])) for row in char_rows],
    )
    scene_rows = conn.execute(
        f"SELECT l.scene_id AS id, COUNT(*) AS n, COALESCE(SUM(l.char_count),0) AS chars FROM lines l "
        f"WHERE l.game_id=? AND {visible} GROUP BY l.scene_id",
        (game_id,),
    ).fetchall()
    conn.execute("UPDATE scenes SET line_count=0, char_count=0 WHERE game_id=?", (game_id,))
    conn.executemany(
        "UPDATE scenes SET line_count=?, char_count=? WHERE game_id=? AND id=?",
        [(int(row["n"]), int(row["chars"] or 0), game_id, str(row["id"])) for row in scene_rows],
    )
    # Preaggregates depend on a line sequence (turns, buckets, shares).
    # Invalidate them; the next analysis recomputes from visible lines and
    # caches the result. This keeps a hide/unhide action to a few milliseconds.
    conn.execute("DELETE FROM speaker_stats WHERE game_id=?", (game_id,))
    conn.execute("DELETE FROM timeline_buckets WHERE game_id=?", (game_id,))
    refresh_game_catalog(conn, game_id)
    bump_game_revision(conn, game_id)


def hide_line_uids(store: Any, game_id: str, values: Any) -> Dict[str, Any]:
    uids = _clean_uids(values)
    if not uids:
        return {"requested": 0, "changed": 0}
    conn = store.for_game(game_id)
    _validate_uids(conn, game_id, uids)
    before = hidden_uid_set(conn, uids)
    fresh = [uid for uid in uids if uid not in before]
    if not fresh:
        return {"requested": len(uids), "changed": 0}
    conn.executemany("INSERT OR IGNORE INTO hidden_lines(line_uid) VALUES (?)", [(uid,) for uid in fresh])
    _refresh_hidden_derived(conn, game_id)
    return {"requested": len(uids), "changed": len(fresh)}


def unhide_line_uids(store: Any, game_id: str, values: Any) -> Dict[str, Any]:
    uids = _clean_uids(values)
    if not uids:
        return {"requested": 0, "changed": 0}
    conn = store.for_game(game_id)
    _validate_uids(conn, game_id, uids)
    before = hidden_uid_set(conn, uids)
    if not before:
        return {"requested": len(uids), "changed": 0}
    conn.executemany("DELETE FROM hidden_lines WHERE line_uid=?", [(uid,) for uid in sorted(before)])
    _refresh_hidden_derived(conn, game_id)
    return {"requested": len(uids), "changed": len(before)}


def show_all_hidden(store: Any, game_id: str, chapter_id: str | None = None) -> Dict[str, Any]:
    conn = store.for_game(game_id)
    where = "l.game_id=?"
    params: List[Any] = [game_id]
    if chapter_id:
        where += " AND l.scene_id=?"
        params.append(chapter_id)
    rows = conn.execute(
        f"""SELECT l.line_uid FROM lines l
            JOIN hidden_lines h ON h.line_uid=l.line_uid
            WHERE {where} ORDER BY l.gidx, l.id""",
        params,
    ).fetchall()
    uids = [str(row[0]) for row in rows]
    if not uids:
        return {"shown": 0}
    conn.executemany("DELETE FROM hidden_lines WHERE line_uid=?", [(uid,) for uid in uids])
    _refresh_hidden_derived(conn, game_id)
    return {"shown": len(uids)}


def chapter_hidden_blocks(conn: sqlite3.Connection, game_id: str, chapter_id: str) -> List[Dict[str, Any]]:
    rows = conn.execute(
        """SELECT l.line_uid, l.gidx, (h.line_uid IS NOT NULL) AS hidden
           FROM lines l LEFT JOIN hidden_lines h ON h.line_uid=l.line_uid
           WHERE l.game_id=? AND l.scene_id=? ORDER BY l.gidx ASC, l.id ASC""",
        (game_id, chapter_id),
    ).fetchall()
    blocks: List[Dict[str, Any]] = []
    current: Dict[str, Any] | None = None
    for row in rows:
        if row["hidden"]:
            if current is None:
                current = {
                    "first_line_uid": str(row["line_uid"]),
                    "last_line_uid": str(row["line_uid"]),
                    "first_gidx": int(row["gidx"]),
                    "last_gidx": int(row["gidx"]),
                    "count": 0,
                    "line_uids": [],
                }
            current["last_line_uid"] = str(row["line_uid"])
            current["last_gidx"] = int(row["gidx"])
            current["count"] += 1
            current["line_uids"].append(str(row["line_uid"]))
        elif current is not None:
            blocks.append(current)
            current = None
    if current is not None:
        blocks.append(current)
    return blocks
