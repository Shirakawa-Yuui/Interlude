"""阅读器核心区内嵌搜索：按台词（多词 AND）与按角色（多角色 OR）。"""

from __future__ import annotations

import sqlite3
from typing import Any, Dict, List

from .service import fetch_lines_public
from .line_visibility import not_hidden


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _character_ids_for_tokens(conn: sqlite3.Connection, game_id: str, tokens: List[str]) -> List[str]:
    chars = conn.execute("SELECT * FROM characters WHERE game_id=?", (game_id,)).fetchall()
    aliases: Dict[str, List[str]] = {}
    for a in conn.execute("SELECT character_id, alias FROM character_aliases WHERE game_id=?", (game_id,)).fetchall():
        aliases.setdefault(str(a["character_id"]), []).append(str(a["alias"]))
    low_tokens = [t.casefold() for t in tokens]
    matched: List[str] = []
    for c in chars:
        cid = str(c["id"])
        names = [str(c["canonical_name"] or "")]
        if c["custom_name"]:
            names.append(str(c["custom_name"]))
        names.extend(aliases.get(cid, []))
        blob = "\n".join(names).casefold()
        if any(tok in blob for tok in low_tokens):
            matched.append(cid)
    return matched


def reader_search(
    conn: sqlite3.Connection,
    *,
    game_id: str,
    q: str,
    search_by: str = "text",
    scene_id: str | None = None,
    limit: int = 1000,
) -> Dict[str, Any]:
    raw = (q or "").strip()
    tokens = [t for t in raw.split() if t]
    if not tokens:
        return {"tokens": [], "items": [], "total": 0, "truncated": False, "search_by": search_by}
    if not conn.execute("SELECT 1 FROM games WHERE id=?", (game_id,)).fetchone():
        return {"tokens": tokens, "items": [], "total": 0, "truncated": False, "search_by": search_by}
    scope = f"game_id=? AND {not_hidden('lines')}"
    params: List[Any] = [game_id]
    if scene_id:
        scope += " AND scene_id=?"
        params.append(scene_id)
    if search_by == "character":
        cids = _character_ids_for_tokens(conn, game_id, tokens)
        if not cids:
            return {"tokens": tokens, "items": [], "total": 0, "truncated": False, "search_by": search_by, "matched_character_ids": []}
        marks = ",".join("?" for _ in cids)
        rows = conn.execute(
            f"SELECT * FROM lines WHERE {scope} AND speaker_id IN ({marks}) ORDER BY gidx",
            [*params, *cids],
        ).fetchall()
        total = len(rows)
        return {
            "tokens": tokens,
            "items": fetch_lines_public(conn, rows[:limit]),
            "total": total,
            "truncated": total > limit,
            "search_by": "character",
            "matched_character_ids": cids,
        }
    # 按台词：同一句必须包含全部关键词（AND）；短词/长词都以参数化 LIKE 预筛，再按 casefold 核准。
    clauses = [scope]
    qparams: List[Any] = list(params)
    for tok in tokens:
        clauses.append("text LIKE ? ESCAPE '\\'")
        qparams.append(f"%{_escape_like(tok)}%")
    rows = conn.execute(
        "SELECT * FROM lines WHERE " + " AND ".join(clauses) + " ORDER BY gidx", qparams
    ).fetchall()
    lows = [t.casefold() for t in tokens]
    rows = [r for r in rows if all(t in str(r["text"]).casefold() for t in lows)]
    total = len(rows)
    return {
        "tokens": tokens,
        "items": fetch_lines_public(conn, rows[:limit]),
        "total": total,
        "truncated": total > limit,
        "search_by": "text",
    }
