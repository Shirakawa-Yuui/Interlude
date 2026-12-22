"""v0.2 阅读器轻量读模型：书架、章节、右栏分页、场景色条标记。

这些接口只返回界面当前需要的字段，避免旧 API 的逐项装配和 N+1 查询。
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Dict, Iterable, List, Optional, Sequence

from .store import LibraryStore, WorkDatabaseUnavailable, game_conn, shared_conn


def _chunks(values: Sequence[str], size: int = 500) -> Iterable[Sequence[str]]:
    for i in range(0, len(values), size):
        yield values[i:i + size]


def library_tree(conn: sqlite3.Connection) -> Dict[str, Any]:
    """一次性返回书架所需的轻量作品摘要（不包含章节、角色、书签等大对象）。"""
    rows = conn.execute(
        """
        SELECT g.id, g.display_name, g.developer, g.protagonist_name, g.is_pinned, g.created_at, g.updated_at,
               COALESCE(c.line_count, 0) AS line_count,
               COALESCE(c.char_count, 0) AS char_count,
               COALESCE(c.chapter_count, 0) AS chapter_count,
               COALESCE(c.character_count, 0) AS character_count
        FROM games g
        LEFT JOIN game_catalog c ON c.game_id=g.id
        ORDER BY g.updated_at DESC, g.id
        """
    ).fetchall()
    return {"items": [dict(r) for r in rows]}


def game_chapters(conn: sqlite3.Connection, game_id: str) -> Dict[str, Any]:
    rows = conn.execute(
        """
        SELECT s.*, cp.line_uid AS progress_line_uid, cp.updated_at AS progress_updated_at
        FROM scenes s
        LEFT JOIN chapter_progress cp ON cp.game_id=s.game_id AND cp.scene_id=s.id
        WHERE s.game_id=?
        ORDER BY s.ord, s.id
        """,
        (game_id,),
    ).fetchall()
    return {"game_id": game_id, "items": [dict(r) for r in rows]}


def _scene_bounds_bulk(source: Any, game_ids: Sequence[str]) -> Dict[str, Dict[str, Any]]:
    """批量计算自定义场景的起止范围，避免逐场景查库。

    v2 下只有真正存在自定义场景的作品才需要打开工作库；没有自定义场景时
    只查询共享库的 scenes / custom_scenes，不触碰任何 lines 表。
    """
    out: Dict[str, Dict[str, Any]] = {}
    if not game_ids:
        return out
    shared = shared_conn(source)
    marks = ",".join("?" for _ in game_ids)
    scene_rows = shared.execute(
        f"SELECT id, game_id, name, first_gidx, last_gidx FROM scenes WHERE game_id IN ({marks})", list(game_ids)
    ).fetchall()
    scene_meta = {r["id"]: dict(r) for r in scene_rows}
    custom = [
        dict(r) for r in shared.execute(
            f"SELECT * FROM custom_scenes WHERE game_id IN ({marks}) ORDER BY pinned DESC, updated_at DESC", list(game_ids)
        ).fetchall()
    ]
    if not custom:
        return out
    active_game_ids = sorted({str(sc.get("game_id")) for sc in custom})
    needed_by_game: Dict[str, set] = {}
    for sc in custom:
        gid = str(sc["game_id"])
        needed_by_game.setdefault(gid, set()).add(sc["start_line_uid"])
        if sc.get("end_line_uid"):
            needed_by_game[gid].add(sc["end_line_uid"])
    line_map: Dict[str, Dict[str, Any]] = {}
    max_scene: Dict[str, int] = {}
    max_game: Dict[str, int] = {}
    total_game: Dict[str, int] = {}
    for gid in active_game_ids:
        conn = game_conn(source, gid)
        for chunk in _chunks(sorted(needed_by_game.get(gid, ()))):
            if not chunk:
                continue
            lm = ",".join("?" for _ in chunk)
            for r in conn.execute(
                f"SELECT line_uid, game_id, scene_id, gidx FROM lines WHERE game_id=? AND line_uid IN ({lm})",
                [gid, *chunk],
            ).fetchall():
                line_map[r["line_uid"]] = dict(r)
        for r in conn.execute(
            "SELECT scene_id, MAX(gidx) AS m FROM lines WHERE game_id=? GROUP BY scene_id", (gid,)
        ).fetchall():
            if r["m"] is not None:
                max_scene[r["scene_id"]] = int(r["m"])
        row = conn.execute("SELECT MAX(gidx) AS m FROM lines WHERE game_id=?", (gid,)).fetchone()
        if row and row["m"] is not None:
            max_game[gid] = int(row["m"])
        total_game[gid] = int(conn.execute("SELECT COUNT(*) AS n FROM lines WHERE game_id=?", (gid,)).fetchone()["n"])
    for sc in custom:
        d = dict(sc)
        gid = str(d["game_id"])
        start = line_map.get(d["start_line_uid"])
        valid = False
        start_gidx: Optional[int] = None
        end_gidx: Optional[int] = None
        start_scene_id: Optional[str] = None
        end_scene_id: Optional[str] = None
        if start and str(start["game_id"]) == gid:
            start_gidx = int(start["gidx"])
            start_scene_id = str(start["scene_id"])
            if d.get("end_line_uid"):
                end = line_map.get(d["end_line_uid"])
                if end and str(end["game_id"]) == gid and int(end["gidx"]) > start_gidx:
                    end_gidx = int(end["gidx"]) - 1
                    end_scene_id = str(end["scene_id"])
                    valid = True
            elif str(d.get("end_scope") or "scene") == "game":
                mx = max_game.get(gid)
                if mx is not None and mx >= start_gidx:
                    end_gidx = mx
                    valid = True
            else:
                mx = max_scene.get(start_scene_id or "")
                if mx is not None and mx >= start_gidx:
                    end_gidx = mx
                    valid = True
        line_count = (end_gidx - start_gidx + 1) if valid and start_gidx is not None and end_gidx is not None else 0
        if valid and start_gidx is not None and end_gidx is not None:
            total = max(1, total_game.get(gid, 0))
            sp = (start_gidx + 1) / total * 100
            ep = (end_gidx + 1) / total * 100
            sname = (scene_meta.get(start_scene_id or "") or {}).get("name") or start_scene_id or ""
            ename = (scene_meta.get(end_scene_id or "") or {}).get("name") or sname
            range_label = f"{sname} {sp:.1f}% → {ename} {ep:.1f}% · {line_count} 句"
        else:
            range_label = "锚点待确认"
        out[d["id"]] = {
            **d,
            "valid": valid,
            "start_gidx": start_gidx,
            "end_gidx": end_gidx,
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


def scene_markers(conn: sqlite3.Connection, game_id: str, scene_id: str) -> Dict[str, Any]:
    chapter = conn.execute("SELECT id, first_gidx, last_gidx FROM scenes WHERE id=? AND game_id=?", (scene_id, game_id)).fetchone()
    if not chapter:
        return {"items": []}
    first = chapter["first_gidx"]
    last = chapter["last_gidx"]
    if first is None or last is None:
        return {"items": []}
    bounds = _scene_bounds_bulk(conn, [game_id])
    items = []
    for sc in bounds.values():
        if not sc["valid"] or sc["start_gidx"] is None or sc["end_gidx"] is None:
            continue
        if int(sc["start_gidx"]) <= int(last) and int(sc["end_gidx"]) >= int(first):
            items.append({
                "id": sc["id"], "name": sc["name"], "color": sc["color"],
                "start_gidx": int(sc["start_gidx"]), "end_gidx": int(sc["end_gidx"]),
                "start_line_uid": sc["start_line_uid"],
            })
    items.sort(key=lambda x: (x["start_gidx"], x["id"]))
    return {"items": items}


def quick_add_scene_markers(conn: sqlite3.Connection, game_id: str) -> Dict[str, Any]:
    return {"items": list(_scene_bounds_bulk(conn, [game_id]).values())}


def scene_gidx_range(conn: sqlite3.Connection, game_id: str, start_line: Any, end_line: Any, end_scope: str) -> tuple[int, int]:
    """由已校验的起止行计算包含首尾的 gidx 闭区间。"""
    sg = int(start_line["gidx"])
    if end_line is not None:
        return sg, int(end_line["gidx"]) - 1
    if end_scope == "game":
        mx = conn.execute("SELECT MAX(gidx) AS m FROM lines WHERE game_id=?", (game_id,)).fetchone()["m"]
    else:
        mx = conn.execute("SELECT MAX(gidx) AS m FROM lines WHERE game_id=? AND scene_id=?", (game_id, start_line["scene_id"])).fetchone()["m"]
    if mx is None or int(mx) < sg:
        raise ValueError("场景范围为空")
    return sg, int(mx)


def find_scene_overlap(conn: sqlite3.Connection, game_id: str, start_gidx: int, end_gidx: int, exclude_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    for sc in _scene_bounds_bulk(conn, [game_id]).values():
        if sc["id"] == exclude_id or not sc["valid"]:
            continue
        if sc["start_gidx"] is None or sc["end_gidx"] is None:
            continue
        if int(sc["start_gidx"]) <= int(end_gidx) and int(sc["end_gidx"]) >= int(start_gidx):
            return {"id": sc["id"], "name": sc["name"], "start_gidx": sc["start_gidx"], "end_gidx": sc["end_gidx"]}
    return None


def cleanup_overlapping_scenes(source: Any) -> int:
    """清理旧数据：按创建时间保留最早的有效场景；与已保留场景相交的旧场景直接删除。"""
    shared = shared_conn(source)
    games = [str(r["id"]) for r in shared.execute("SELECT id FROM games").fetchall()]
    if not games:
        return 0
    bounds = _scene_bounds_bulk(source, games)
    by_game: Dict[str, List[Dict[str, Any]]] = {}
    for sc in bounds.values():
        by_game.setdefault(str(sc["game_id"]), []).append(sc)
    removed = 0
    for gid, items in by_game.items():
        ordered = sorted(items, key=lambda r: (str(r.get("created_at") or ""), str(r["id"])))
        kept: List[tuple[int, int]] = []
        for sc in ordered:
            if not sc["valid"] or sc["start_gidx"] is None or sc["end_gidx"] is None:
                continue
            a, b = int(sc["start_gidx"]), int(sc["end_gidx"])
            if any(a <= kb and b >= ka for ka, kb in kept):
                shared.execute("DELETE FROM custom_scenes WHERE id=?", (sc["id"],))
                removed += 1
            else:
                kept.append((a, b))
    return removed


def _escape_like(v: str) -> str:
    return v.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _jload(value: Any, default: Any) -> Any:
    try:
        return json.loads(value) if value else default
    except Exception:
        return default


def rail_scenes(
    source: Any,
    *,
    q: str = "",
    sort: str = "work",
    limit: int = 40,
    offset: int = 0,
) -> Dict[str, Any]:
    shared = shared_conn(source)
    games = {r["id"]: r["display_name"] for r in shared.execute("SELECT id, display_name FROM games").fetchall()}
    rows = list(_scene_bounds_bulk(source, list(games)).values())
    needle = (q or "").strip().casefold()
    if needle:
        rows = [
            r for r in rows
            if needle in (
                f"{r['name']} {r.get('note','')} {' '.join(_jload(r.get('tags'), []))} {games.get(r['game_id'],'')} {r.get('range_label','')}"
            ).casefold()
        ]
    def key_name(r: Dict[str, Any]) -> str:
        return str(r.get("name") or "").casefold()
    if sort == "name-desc":
        rows.sort(key=key_name, reverse=True)
    elif sort == "name-asc":
        rows.sort(key=key_name)
    elif sort == "updated-desc":
        rows.sort(key=lambda r: str(r.get("updated_at") or ""), reverse=True)
    elif sort == "created-desc":
        rows.sort(key=lambda r: str(r.get("created_at") or ""), reverse=True)
    else:
        pinned_rows = sorted(
            [r for r in rows if int(r.get("pinned") or 0)],
            key=lambda r: str(r.get("updated_at") or ""), reverse=True,
        )
        other_rows = [r for r in rows if not int(r.get("pinned") or 0)]
        by_game: Dict[str, List[Dict[str, Any]]] = {}
        for r in other_rows:
            by_game.setdefault(r["game_id"], []).append(r)
        rows = list(pinned_rows)
        for gid in sorted(by_game, key=lambda g: games.get(g, "").casefold()):
            group = sorted(by_game[gid], key=lambda r: str(r.get("updated_at") or ""), reverse=True)
            rows.extend(group)
    if sort != "work":
        # 置顶永远优先，其余保持所选排序的稳定次序。
        rows.sort(key=lambda r: -int(r.get("pinned") or 0))
    total = len(rows)
    start = max(0, offset)
    end = min(total, start + max(1, min(100, limit)))
    items = []
    for r in rows[start:end]:
        r = dict(r)
        r["tags"] = _jload(r.get("tags"), [])
        r["game_name"] = games.get(r["game_id"], "")
        items.append(r)
    return {"items": items, "total": total, "offset": start, "limit": limit, "has_more": end < total}


def rail_bookmarks(
    source: Any,
    *,
    q: str = "",
    sort: str = "work",
    limit: int = 40,
    offset: int = 0,
) -> Dict[str, Any]:
    if isinstance(source, LibraryStore) and source.work_enabled:
        return _rail_bookmarks_v2(source, q=q, sort=sort, limit=limit, offset=offset)
    conn = shared_conn(source)
    where = ""
    params: List[Any] = []
    if (q or "").strip():
        n = "%" + _escape_like(q.strip()) + "%"
        where = """WHERE (b.note LIKE ? ESCAPE '\\' OR b.folder LIKE ? ESCAPE '\\' OR b.tags LIKE ? ESCAPE '\\'
                    OR COALESCE(l.text,'') LIKE ? ESCAPE '\\' OR COALESCE(b.fallback,'') LIKE ? ESCAPE '\\')"""
        params = [n, n, n, n, n]
    order_map = {
        "name-asc": "b.pinned DESC, COALESCE(l.text, b.fallback, '') COLLATE NOCASE ASC, b.id",
        "name-desc": "b.pinned DESC, COALESCE(l.text, b.fallback, '') COLLATE NOCASE DESC, b.id",
        "updated-desc": "b.pinned DESC, b.updated_at DESC, b.id",
        "created-desc": "b.pinned DESC, b.created_at DESC, b.id",
        "work": "b.pinned DESC, COALESCE(g.display_name,'') COLLATE NOCASE ASC, b.created_at DESC, b.id",
    }
    order = order_map.get(sort, order_map["work"])
    base = """FROM bookmarks b
              LEFT JOIN lines l ON l.game_id=b.game_id AND l.line_uid=b.line_uid
              LEFT JOIN games g ON g.id=b.game_id
              """ + where
    total = int(conn.execute("SELECT COUNT(*) " + base, params).fetchone()[0])
    start = max(0, offset)
    lim = max(1, min(100, limit))
    rows = conn.execute(
        "SELECT b.* " + base + f" ORDER BY {order} LIMIT ? OFFSET ?", [*params, lim, start]
    ).fetchall()
    uids = [r["line_uid"] for r in rows]
    line_map: Dict[str, Dict[str, Any]] = {}
    if uids:
        marks = ",".join("?" for _ in uids)
        for r in conn.execute(
            f"""SELECT l.line_uid, l.game_id, l.scene_id, l.gidx, l.text, l.kind, l.raw_speaker,
                       l.speaker_id, c.canonical_name, c.custom_name, c.color, s.name AS scene_name, g.display_name AS game_name
                FROM lines l
                LEFT JOIN characters c ON c.game_id=l.game_id AND c.id=l.speaker_id
                LEFT JOIN scenes s ON s.id=l.scene_id
                LEFT JOIN games g ON g.id=l.game_id
                WHERE l.line_uid IN ({marks})""",
            uids,
        ).fetchall():
            label = r["custom_name"] or r["canonical_name"] or r["raw_speaker"] or ""
            line_map[r["line_uid"]] = {
                "line_uid": r["line_uid"], "game_id": r["game_id"], "scene_id": r["scene_id"], "gidx": r["gidx"],
                "text": r["text"], "kind": r["kind"], "speaker_label": label, "scene_name": r["scene_name"],
                "game_name": r["game_name"], "speaker": {"id": r["speaker_id"], "name": label, "color": r["color"] or "#7c8b82"},
            }
    items = []
    for r in rows:
        d = dict(r)
        line = line_map.get(d["line_uid"])
        items.append({
            "id": d["id"], "game_id": d["game_id"], "line_uid": d["line_uid"], "folder": d["folder"],
            "note": d.get("note") or "", "tags": _jload(d.get("tags"), []),
            "fallback": _jload(d.get("fallback"), None),
            "anchor_status": "pending" if not line else (d.get("anchor_status") or "ok"),
            "pinned": bool(d.get("pinned")),
            "created_at": d["created_at"], "updated_at": d["updated_at"], "line": line,
            "member_scenes": [],
        })
    return {"items": items, "total": total, "offset": start, "limit": lim, "has_more": start + len(items) < total}


def _rail_bookmarks_v2(
    store: LibraryStore,
    *,
    q: str = "",
    sort: str = "work",
    limit: int = 40,
    offset: int = 0,
) -> Dict[str, Any]:
    """v2 收藏栏：书签在共享库，正文按 game_id 分组回各作品工作库读取。"""
    shared = store.shared
    game_names = {str(r["id"]): str(r["display_name"] or "") for r in shared.execute("SELECT id, display_name FROM games").fetchall()}
    rows = [dict(r) for r in shared.execute("SELECT * FROM bookmarks").fetchall()]
    by_game: Dict[str, List[Dict[str, Any]]] = {}
    for b in rows:
        by_game.setdefault(str(b["game_id"]), []).append(b)
    line_map: Dict[str, Dict[str, Any]] = {}
    for gid, items in by_game.items():
        try:
            conn = store.for_game(gid)
        except WorkDatabaseUnavailable:
            continue
        uids = list({b["line_uid"] for b in items})
        for chunk in _chunks(uids):
            marks = ",".join("?" for _ in chunk)
            for r in conn.execute(
                f"""SELECT l.line_uid, l.game_id, l.scene_id, l.gidx, l.text, l.kind, l.raw_speaker,
                           l.speaker_id, c.canonical_name, c.custom_name, c.color, s.name AS scene_name, g.display_name AS game_name
                    FROM lines l
                    LEFT JOIN characters c ON c.game_id=l.game_id AND c.id=l.speaker_id
                    LEFT JOIN scenes s ON s.id=l.scene_id
                    LEFT JOIN games g ON g.id=l.game_id
                    WHERE l.line_uid IN ({marks})""",
                list(chunk),
            ).fetchall():
                label = r["custom_name"] or r["canonical_name"] or r["raw_speaker"] or ""
                line_map[r["line_uid"]] = {
                    "line_uid": r["line_uid"], "game_id": r["game_id"], "scene_id": r["scene_id"], "gidx": r["gidx"],
                    "text": r["text"], "kind": r["kind"], "speaker_label": label, "scene_name": r["scene_name"],
                    "game_name": r["game_name"], "speaker": {"id": r["speaker_id"], "name": label, "color": r["color"] or "#7c8b82"},
                }

    def line_text(b: Dict[str, Any]) -> str:
        ln = line_map.get(b["line_uid"])
        return str(ln["text"]) if ln else ""

    def name_text(b: Dict[str, Any]) -> str:
        return line_text(b) if b["line_uid"] in line_map else str(b.get("fallback") or "")

    needle = (q or "").strip().casefold()
    if needle:
        rows = [
            b for b in rows
            if needle in " ".join([
                line_text(b), str(b.get("fallback") or ""), str(b.get("note") or ""),
                str(b.get("folder") or ""), str(b.get("tags") or ""),
            ]).casefold()
        ]
    # 稳定排序从次要键到主要键依次进行，结果与旧 SQL 的 ORDER BY 一致。
    rows.sort(key=lambda b: str(b["id"]))
    if sort == "name-desc":
        rows.sort(key=lambda b: name_text(b).casefold(), reverse=True)
    elif sort == "name-asc":
        rows.sort(key=lambda b: name_text(b).casefold())
    elif sort == "updated-desc":
        rows.sort(key=lambda b: str(b.get("updated_at") or ""), reverse=True)
    elif sort == "created-desc":
        rows.sort(key=lambda b: str(b.get("created_at") or ""), reverse=True)
    else:
        rows.sort(key=lambda b: str(b.get("created_at") or ""), reverse=True)
        rows.sort(key=lambda b: game_names.get(str(b.get("game_id")), "").casefold())
    rows.sort(key=lambda b: 1 if b.get("pinned") else 0, reverse=True)

    total = len(rows)
    start = max(0, offset)
    lim = max(1, min(100, limit))
    items = []
    for b in rows[start:start + lim]:
        d = dict(b)
        line = line_map.get(d["line_uid"])
        items.append({
            "id": d["id"], "game_id": d["game_id"], "line_uid": d["line_uid"], "folder": d["folder"],
            "note": d.get("note") or "", "tags": _jload(d.get("tags"), []),
            "fallback": _jload(d.get("fallback"), None),
            "anchor_status": "pending" if not line else (d.get("anchor_status") or "ok"),
            "pinned": bool(d.get("pinned")),
            "created_at": d["created_at"], "updated_at": d["updated_at"], "line": line,
            "member_scenes": [],
        })
    return {"items": items, "total": total, "offset": start, "limit": lim, "has_more": start + len(items) < total}
