"""Per-chapter compact analysis inputs.

Chapter selections are arbitrary combinations of scenes, so a full analysis
payload for [1,2,3] cannot generally serve [1,2].  This module stores the
compact ordered line features for each chapter (no text/raw_text) and reuses
them for every chapter combination.  Entries are validated by the work's
content_revision and rebuilt lazily.
"""

from __future__ import annotations

import json
import sqlite3
import zlib
from typing import Any, Dict, List, Sequence

from .db import utcnow
from .line_visibility import not_hidden

FEATURE_VERSION = 1

_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS analysis_chapter_inputs (
    game_id TEXT NOT NULL,
    scene_id TEXT NOT NULL,
    content_revision INTEGER NOT NULL,
    line_count INTEGER NOT NULL,
    payload BLOB NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (game_id, scene_id)
)
"""


def ensure_chapter_input_table(conn: sqlite3.Connection) -> None:
    conn.execute(_TABLE_SQL)


def _decode(payload: Any) -> Dict[str, Any]:
    return json.loads(zlib.decompress(bytes(payload)).decode("utf-8"))


def _encode(data: Dict[str, Any]) -> bytes:
    return zlib.compress(
        json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), 6
    )


def _build_chapter_input(conn: sqlite3.Connection, game_id: str, scene_id: str, revision: int) -> Dict[str, Any]:
    rows = conn.execute(
        "SELECT id, speaker_id, char_count, gidx, line_uid, kind FROM lines "
        "WHERE game_id=? AND scene_id=? AND " + not_hidden("lines") + " ORDER BY gidx ASC, id ASC",
        (game_id, scene_id),
    ).fetchall()
    data = {
        "v": FEATURE_VERSION,
        "i": [int(r["id"]) for r in rows],
        "s": [str(r["speaker_id"]) for r in rows],
        "c": [int(r["char_count"] or 0) for r in rows],
        "g": [int(r["gidx"] or 0) for r in rows],
        "u": [str(r["line_uid"]) for r in rows],
        "k": [str(r["kind"] or "") for r in rows],
    }
    conn.execute(
        """INSERT INTO analysis_chapter_inputs
           (game_id,scene_id,content_revision,line_count,payload,updated_at)
           VALUES (?,?,?,?,?,?)
           ON CONFLICT(game_id,scene_id) DO UPDATE SET
             content_revision=excluded.content_revision,line_count=excluded.line_count,
             payload=excluded.payload,updated_at=excluded.updated_at""",
        (game_id, scene_id, revision, len(rows), _encode(data), utcnow()),
    )
    return data


def load_chapter_lines(
    conn: sqlite3.Connection, game_id: str, scene_ids: Sequence[str], revision: int
) -> List[Dict[str, Any]]:
    ensure_chapter_input_table(conn)
    marks = ",".join("?" for _ in scene_ids)
    rows = conn.execute(
        "SELECT scene_id,content_revision,payload FROM analysis_chapter_inputs "
        f"WHERE game_id=? AND scene_id IN ({marks})",
        [game_id, *scene_ids],
    ).fetchall()
    cached = {str(r["scene_id"]): r for r in rows}
    decoded: List[Dict[str, Any]] = []
    for scene_id in scene_ids:
        row = cached.get(scene_id)
        if row is not None and int(row["content_revision"]) == revision:
            data = _decode(row["payload"])
            if data.get("v") == FEATURE_VERSION:
                decoded.append(data)
                continue
        decoded.append(_build_chapter_input(conn, game_id, scene_id, revision))

    # The old scope query ordered globally by gidx,id.  Usually scenes are
    # already in gidx order; sorting makes merging independent of that.
    combined: List[Dict[str, Any]] = []
    for data in decoded:
        for i, sid in enumerate(data["s"]):
            combined.append({
                "id": data["i"][i], "speaker_id": sid, "char_count": data["c"][i],
                "gidx": data["g"][i], "line_uid": data["u"][i], "kind": data["k"][i],
            })
    combined.sort(key=lambda line: (line["gidx"], line["id"]))
    return combined
