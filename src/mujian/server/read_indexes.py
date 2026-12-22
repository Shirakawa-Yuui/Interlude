"""v2 跨作品读模型：场景摘要索引与收藏台词快照。

工作库的 ``lines`` 仍是唯一事实来源；共享库里的 ``custom_scene_index`` /
``bookmark_line_cache`` 只缓存列表/摘要需要的轻量数据，并在
``games.content_revision`` 变化时按作品懒刷新。没有这两层缓存时，场景栏和
收藏栏会为每一条记录打开一个工作库（一万条 = 一万次 open + validate + ATTACH）。
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .analytics import ScopeError, compute_speaker_stats, resolve_scope
from .db import utcnow
from .store import LibraryStore, WorkDatabaseUnavailable


def _chunks(values: Sequence[str], size: int = 500) -> Iterable[Sequence[str]]:
    for i in range(0, len(values), size):
        yield values[i:i + size]


def bump_game_revision(conn: sqlite3.Connection, game_id: str) -> None:
    """递增作品内容版本，使场景索引与收藏台词快照在下次读取时懒刷新。"""
    conn.execute(
        "UPDATE games SET content_revision=COALESCE(content_revision,0)+1 WHERE id=?", (game_id,)
    )


def _refresh_scene_index_for_game(store: LibraryStore, game_id: str) -> int:
    shared = store.shared
    rows = [dict(r) for r in shared.execute(
        "SELECT * FROM custom_scenes WHERE game_id=? ORDER BY rowid", (game_id,)
    ).fetchall()]
    rev_row = shared.execute("SELECT content_revision FROM games WHERE id=?", (game_id,)).fetchone()
    if rev_row is None:
        return 0
    revision = int(rev_row[0] or 0)
    if not rows:
        shared.execute("DELETE FROM custom_scene_index WHERE game_id=?", (game_id,))
        return 0
    try:
        wconn = store.for_game(game_id)
    except WorkDatabaseUnavailable:
        return 0

    needed: set[str] = set()
    for d in rows:
        needed.add(str(d["start_line_uid"]))
        if d.get("end_line_uid"):
            needed.add(str(d["end_line_uid"]))
    anchors: Dict[str, Dict[str, Any]] = {}
    for chunk in _chunks(sorted(needed)):
        marks = ",".join("?" for _ in chunk)
        for r in wconn.execute(
            f"SELECT * FROM lines WHERE game_id=? AND line_uid IN ({marks})", [game_id, *chunk]
        ).fetchall():
            anchors[str(r["line_uid"])] = dict(r)
    max_scene = {
        str(r["scene_id"]): int(r["m"])
        for r in wconn.execute(
            "SELECT scene_id, MAX(gidx) AS m FROM lines WHERE game_id=? GROUP BY scene_id", (game_id,)
        ).fetchall()
        if r["m"] is not None
    }
    max_row = wconn.execute("SELECT MAX(gidx) AS m FROM lines WHERE game_id=?", (game_id,)).fetchone()
    max_game = int(max_row["m"]) if max_row and max_row["m"] is not None else None
    total_game = int(wconn.execute("SELECT COUNT(*) AS n FROM lines WHERE game_id=?", (game_id,)).fetchone()["n"])
    now = utcnow()
    payloads: List[Tuple[Any, ...]] = []
    for d in rows:
        start = anchors.get(str(d["start_line_uid"]))
        start_gidx: Optional[int] = None
        end_gidx: Optional[int] = None
        start_scene_id: Optional[str] = None
        end_scene_id: Optional[str] = None
        valid = False
        if start and str(start["game_id"]) == str(game_id):
            start_gidx = int(start["gidx"])
            start_scene_id = str(start["scene_id"])
            if d.get("end_line_uid"):
                end = anchors.get(str(d["end_line_uid"]))
                if end and str(end["game_id"]) == str(game_id) and int(end["gidx"]) > start_gidx:
                    end_gidx = int(end["gidx"]) - 1
                    end_scene_id = str(end["scene_id"])
                    valid = True
            elif str(d.get("end_scope") or "scene") == "game":
                if max_game is not None and max_game >= start_gidx:
                    end_gidx = max_game
                    valid = True
            else:
                mx = max_scene.get(start_scene_id or "")
                if mx is not None and mx >= start_gidx:
                    end_gidx = mx
                    valid = True

        detail_line_count = 0
        char_count = 0
        top_speakers: List[Dict[str, Any]] = []
        anchor_message = ""
        try:
            scope = resolve_scope(wconn, game_id, "custom_scene", str(d["id"]))
            lines = scope.lines
            detail_line_count = len(lines)
            char_count = sum(int(x.get("char_count") or 0) for x in lines)
            stats = compute_speaker_stats(lines)
            ranked = sorted(stats.items(), key=lambda kv: (-int(kv[1]["line_count"]), str(kv[0])))[:4]
            top_speakers = [
                {
                    "character_id": str(cid),
                    "line_count": int(st["line_count"]),
                    "share": round(int(st["line_count"]) / max(1, len(lines)), 4),
                }
                for cid, st in ranked
            ]
        except ScopeError as exc:
            valid = False
            anchor_message = str(exc)

        end_row = anchors.get(str(d["end_line_uid"])) if (valid and d.get("end_line_uid")) else None
        payloads.append((
            str(d["id"]), game_id, revision, 1 if valid else 0, anchor_message,
            start_gidx, end_gidx, start_scene_id, end_scene_id, detail_line_count, char_count,
            json.dumps(top_speakers, ensure_ascii=False),
            json.dumps(start, ensure_ascii=False) if start else None,
            json.dumps(end_row, ensure_ascii=False) if end_row else None,
            total_game, now,
        ))
    shared.execute("DELETE FROM custom_scene_index WHERE game_id=?", (game_id,))
    shared.executemany(
        """
        INSERT INTO custom_scene_index
          (scene_id, game_id, content_revision, valid, anchor_message, start_gidx, end_gidx,
           start_scene_id, end_scene_id, detail_line_count, char_count, top_speakers,
           start_line_json, end_line_json, total_lines, updated_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        payloads,
    )
    return len(payloads)


def ensure_scene_indexes(store: LibraryStore, game_ids: Optional[Sequence[str]] = None) -> int:
    """为缺失或版本过期的场景索引做按作品懒刷新；只打开被刷新作品的库。"""
    shared = store.shared
    sql = """
        SELECT DISTINCT cs.game_id FROM custom_scenes cs
        JOIN games g ON g.id=cs.game_id
        LEFT JOIN custom_scene_index si
               ON si.scene_id=cs.id AND si.content_revision=g.content_revision
        WHERE si.scene_id IS NULL
    """
    params: List[Any] = []
    if game_ids:
        marks = ",".join("?" for _ in game_ids)
        sql += f" AND cs.game_id IN ({marks})"
        params = list(game_ids)
    gids = [str(r[0]) for r in shared.execute(sql, params).fetchall()]
    changed = 0
    for gid in gids:
        changed += _refresh_scene_index_for_game(store, gid)
    if gids:
        store.commit()
    return changed


def cached_scene_bounds(store: LibraryStore, game_ids: Optional[Sequence[str]] = None) -> Dict[str, Dict[str, Any]]:
    """返回与旧 ``_scene_bounds_bulk`` 同形状的场景范围摘要，全部走共享库缓存。"""
    ensure_scene_indexes(store, game_ids)
    shared = store.shared
    params: List[Any] = []
    where = ""
    if game_ids:
        marks = ",".join("?" for _ in game_ids)
        where = f" WHERE game_id IN ({marks})"
        params = list(game_ids)
    customs = shared.execute(
        "SELECT * FROM custom_scenes" + where + " ORDER BY pinned DESC, updated_at DESC", params
    ).fetchall()
    if not customs:
        return {}
    # 场景栏只需要几何字段；不要把 start_line_json/top_speakers 等大字段整表搬进内存。
    idx_rows = shared.execute(
        "SELECT scene_id, valid, start_gidx, end_gidx, start_scene_id, end_scene_id, total_lines "
        "FROM custom_scene_index"
    ).fetchall()
    idx = {str(r["scene_id"]): dict(r) for r in idx_rows}
    scene_names = {str(r["id"]): str(r["name"] or "") for r in shared.execute("SELECT id, name FROM scenes").fetchall()}
    out: Dict[str, Dict[str, Any]] = {}
    for cs in customs:
        d = dict(cs)
        ix = idx.get(str(d["id"])) or {}
        valid_raw = bool(ix.get("valid"))
        start_gidx = ix.get("start_gidx")
        end_gidx = ix.get("end_gidx") if valid_raw else None
        start_scene_id = ix.get("start_scene_id")
        end_scene_id = ix.get("end_scene_id") if valid_raw else None
        valid = valid_raw and start_gidx is not None and end_gidx is not None
        if valid:
            line_count = int(end_gidx) - int(start_gidx) + 1
            total = max(1, int(ix.get("total_lines") or 0))
            sp = (int(start_gidx) + 1) / total * 100
            ep = (int(end_gidx) + 1) / total * 100
            sname = scene_names.get(str(start_scene_id or "")) or str(start_scene_id or "")
            ename = scene_names.get(str(end_scene_id or "")) or sname
            range_label = f"{sname} {sp:.1f}% → {ename} {ep:.1f}% · {line_count} 句"
        else:
            line_count = 0
            range_label = "锚点待确认"
        out[str(d["id"])] = {
            **d,
            "valid": valid,
            "start_gidx": int(start_gidx) if start_gidx is not None else None,
            "end_gidx": int(end_gidx) if end_gidx is not None else None,
            "start_scene_id": start_scene_id,
            "end_scene_id": end_scene_id,
            "line_count": line_count,
            "char_count": 0,
            "top_speakers": [],
            "bookmark_count": 0,
            "range": None,
            "range_label": range_label,
            "anchor_message": "" if valid else "锚点待确认",
        }
    return out


def ensure_bookmark_line_cache(store: LibraryStore, game_ids: Optional[Sequence[str]] = None) -> int:
    """为缺失/过期的收藏台词快照按作品批量刷新；每部作品只开一次工作库。"""
    shared = store.shared
    sql = """
        SELECT b.game_id, b.line_uid, g.content_revision AS rev
        FROM bookmarks b JOIN games g ON g.id=b.game_id
        LEFT JOIN bookmark_line_cache c ON c.line_uid=b.line_uid
        WHERE (c.line_uid IS NULL OR c.content_revision<>g.content_revision)
    """
    params: List[Any] = []
    if game_ids:
        marks = ",".join("?" for _ in game_ids)
        sql += f" AND b.game_id IN ({marks})"
        params = list(game_ids)
    stale = shared.execute(sql, params).fetchall()
    if not stale:
        return 0
    by_game: Dict[str, Tuple[int, List[str]]] = {}
    for r in stale:
        gid = str(r["game_id"])
        entry = by_game.get(gid)
        if entry is None:
            entry = (int(r["rev"] or 0), [])
            by_game[gid] = entry
        entry[1].append(str(r["line_uid"]))
    changed = 0
    now = utcnow()
    for gid, (revision, uids) in by_game.items():
        try:
            wconn = store.for_game(gid)
        except WorkDatabaseUnavailable:
            continue
        unique_uids = list(dict.fromkeys(uids))
        line_map: Dict[str, Dict[str, Any]] = {}
        for chunk in _chunks(unique_uids):
            marks = ",".join("?" for _ in chunk)
            for r in wconn.execute(
                f"SELECT * FROM lines WHERE game_id=? AND line_uid IN ({marks})", [gid, *chunk]
            ).fetchall():
                line_map[str(r["line_uid"])] = dict(r)
        for uid in unique_uids:
            row = line_map.get(uid)
            if row is not None:
                shared.execute(
                    """
                    INSERT INTO bookmark_line_cache
                      (line_uid, game_id, content_revision, gidx, text, kind, speaker_id, raw_speaker,
                       scene_id, line_json, updated_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(line_uid) DO UPDATE SET
                      game_id=excluded.game_id, content_revision=excluded.content_revision, gidx=excluded.gidx,
                      text=excluded.text, kind=excluded.kind, speaker_id=excluded.speaker_id,
                      raw_speaker=excluded.raw_speaker, scene_id=excluded.scene_id,
                      line_json=excluded.line_json, updated_at=excluded.updated_at
                    """,
                    (
                        uid, gid, revision, int(row["gidx"]), str(row.get("text") or ""), row.get("kind"),
                        row.get("speaker_id"), row.get("raw_speaker"), row.get("scene_id"),
                        json.dumps(row, ensure_ascii=False), now,
                    ),
                )
            else:
                # 负缓存：该收藏当前没有对应台词，避免每次查询都为它打开工作库。
                shared.execute(
                    """
                    INSERT INTO bookmark_line_cache
                      (line_uid, game_id, content_revision, gidx, text, kind, speaker_id, raw_speaker,
                       scene_id, line_json, updated_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(line_uid) DO UPDATE SET
                      game_id=excluded.game_id, content_revision=excluded.content_revision, gidx=NULL,
                      text='', kind=NULL, speaker_id=NULL, raw_speaker=NULL, scene_id=NULL,
                      line_json=NULL, updated_at=excluded.updated_at
                    """,
                    (uid, gid, revision, None, "", None, None, None, None, None, now),
                )
            changed += 1
    if changed:
        store.commit()
    return changed


def bookmark_count_in_range(store: LibraryStore, game_id: str, start_gidx: Optional[int], end_gidx: Optional[int]) -> int:
    """收藏数直接由共享库快照计算；调用前需 ensure_bookmark_line_cache。"""
    if start_gidx is None or end_gidx is None:
        return 0
    row = store.shared.execute(
        """
        SELECT COUNT(*) FROM bookmarks b JOIN bookmark_line_cache c ON c.line_uid=b.line_uid
        WHERE b.game_id=? AND c.gidx IS NOT NULL AND c.gidx>=? AND c.gidx<=?
        """,
        (game_id, int(start_gidx), int(end_gidx)),
    ).fetchone()
    return int(row[0])


def load_bookmark_line_jsons(store: LibraryStore, uids: Sequence[str]) -> Dict[str, Dict[str, Any]]:
    """按 line_uid 取缓存里的原始 line row（JSON 解码）。无对应行时返回空字典。"""
    if not uids:
        return {}
    shared = store.shared
    out: Dict[str, Dict[str, Any]] = {}
    for chunk in _chunks(list(uids)):
        marks = ",".join("?" for _ in chunk)
        for r in shared.execute(
            f"SELECT line_uid, line_json FROM bookmark_line_cache WHERE line_uid IN ({marks})", list(chunk)
        ).fetchall():
            if r["line_json"]:
                try:
                    out[str(r["line_uid"])] = json.loads(r["line_json"])
                except (TypeError, ValueError):
                    pass
    return out


def cached_rail_lines(store: LibraryStore, uids: Sequence[str]) -> Dict[str, Dict[str, Any]]:
    """把收藏台词快照组装成书签栏 ``line`` 字段；只查询共享库的字符/章节/作品表。"""
    raw = load_bookmark_line_jsons(store, uids)
    if not raw:
        return {}
    shared = store.shared
    gids = sorted({str(r["game_id"]) for r in raw.values()})
    marks = ",".join("?" for _ in gids)
    chars = {
        (str(r["game_id"]), str(r["id"])): dict(r)
        for r in shared.execute(f"SELECT * FROM characters WHERE game_id IN ({marks})", gids).fetchall()
    }
    scenes = {
        str(r["id"]): dict(r)
        for r in shared.execute(f"SELECT * FROM scenes WHERE game_id IN ({marks})", gids).fetchall()
    }
    games = {
        str(r["id"]): dict(r)
        for r in shared.execute(f"SELECT * FROM games WHERE id IN ({marks})", gids).fetchall()
    }
    out: Dict[str, Dict[str, Any]] = {}
    for uid, d in raw.items():
        gid = str(d["game_id"])
        cid = str(d.get("speaker_id") or "")
        ch = chars.get((gid, cid)) or {}
        label = ch.get("custom_name") or ch.get("canonical_name") or d.get("raw_speaker") or ""
        scene = scenes.get(str(d.get("scene_id") or "")) or {}
        game = games.get(gid) or {}
        out[uid] = {
            "line_uid": d["line_uid"], "game_id": gid, "scene_id": d["scene_id"], "gidx": d["gidx"],
            "text": d["text"], "kind": d["kind"], "speaker_label": label,
            "scene_name": scene.get("name"), "game_name": game.get("display_name"),
            "speaker": {"id": d["speaker_id"], "name": label, "color": ch.get("color") or "#7c8b82"},
        }
    return out
