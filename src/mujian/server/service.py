"""读取模型、序列化与不依赖 FastAPI 的业务辅助。"""

from __future__ import annotations

import csv
from difflib import SequenceMatcher
from html import escape
from io import StringIO
import json
import re
import sqlite3
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .analytics import ScopeError, compute_speaker_stats, resolve_scope
from .db import utcnow
from .line_visibility import not_hidden
from .importer import fallback_for_line
from .store import LibraryStore, game_conn, shared_conn
from .read_indexes import (
    bookmark_count_in_range,
    ensure_bookmark_line_cache,
    ensure_scene_indexes,
)


def jload(value: Any, default: Any) -> Any:
    if isinstance(value, (dict, list)):
        return value
    if value is None or value == "":
        return default
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return default


def clean_tags(value: Any) -> List[str]:
    if isinstance(value, str):
        items = re.split(r"[,，、\n]+", value)
    elif isinstance(value, (list, tuple)):
        items = [str(x) for x in value]
    else:
        items = []
    out: List[str] = []
    for item in items:
        s = item.strip().lstrip("#").strip()
        if s and s not in out:
            out.append(s[:32])
    return out[:20]


def _lookup_chars(conn: sqlite3.Connection, game_ids: Optional[Sequence[str]] = None) -> Dict[Tuple[str, str], Dict[str, Any]]:
    if game_ids:
        marks = ",".join("?" for _ in game_ids)
        rows = conn.execute(f"SELECT * FROM characters WHERE game_id IN ({marks})", tuple(game_ids)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM characters").fetchall()
    return {
        (str(r["game_id"]), str(r["id"])): {
            "id": r["id"],
            "name": r["custom_name"] or r["canonical_name"],
            "canonical_name": r["canonical_name"],
            "color": r["color"] or "#7c8b82",
            "is_protagonist": bool(r["is_protagonist"]),
            "is_special": bool(r["is_special"]),
            "is_builtin": bool(r["is_builtin"]),
            "avatar": r["avatar"],
        }
        for r in rows
    }


def _lookup_scenes(conn: sqlite3.Connection, game_ids: Optional[Sequence[str]] = None) -> Dict[str, Dict[str, Any]]:
    if game_ids:
        marks = ",".join("?" for _ in game_ids)
        rows = conn.execute(f"SELECT * FROM scenes WHERE game_id IN ({marks})", tuple(game_ids)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM scenes").fetchall()
    return {str(r["id"]): dict(r) for r in rows}


def _lookup_games(conn: sqlite3.Connection, game_ids: Optional[Sequence[str]] = None) -> Dict[str, Dict[str, Any]]:
    if game_ids:
        marks = ",".join("?" for _ in game_ids)
        rows = conn.execute(f"SELECT * FROM games WHERE id IN ({marks})", tuple(game_ids)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM games").fetchall()
    return {str(r["id"]): dict(r) for r in rows}


def _lookup_chunked(fn, conn: sqlite3.Connection, game_ids: Sequence[str]):
    out = {}
    for start in range(0, len(game_ids), 500):
        out.update(fn(conn, list(game_ids[start:start + 500])))
    return out


def line_public(
    row: Any,
    chars: Optional[Dict[Tuple[str, str], Dict[str, Any]]] = None,
    scenes: Optional[Dict[str, Dict[str, Any]]] = None,
    games: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    d = dict(row)
    gid = str(d.get("game_id"))
    cid = str(d.get("speaker_id"))
    ch = (chars or {}).get((gid, cid)) or {"id": cid, "name": cid, "canonical_name": cid, "color": "#7c8b82"}
    scene = (scenes or {}).get(str(d.get("scene_id"))) or {}
    game = (games or {}).get(gid) or {}
    raw_speaker = d.get("raw_speaker")
    label = ch.get("name") or ch.get("canonical_name") or cid
    if cid in ("MULTI", "SYSTEM", "UNKNOWN") and raw_speaker:
        label = str(raw_speaker)
    return {
        "line_uid": d["line_uid"],
        "game_id": gid,
        "game_name": game.get("display_name"),
        "route_id": d["route_id"],
        "scene_id": d["scene_id"],
        "scene_name": scene.get("name"),
        "scene_order": scene.get("ord"),
        "order_in_scene": d["order_in_scene"],
        "order_in_file": d["order_in_file"],
        "gidx": d["gidx"],
        "speaker_id": cid,
        "raw_speaker": raw_speaker,
        "speaker_label": label,
        "speaker": {
            "id": cid,
            "name": ch.get("name") or label,
            "canonical_name": ch.get("canonical_name") or label,
            "color": ch.get("color") or "#7c8b82",
            "is_special": bool(ch.get("is_special", cid in ("NARRATION", "SYSTEM", "CHOICE", "UNKNOWN", "MULTI"))),
            "is_protagonist": bool(ch.get("is_protagonist", False)),
        },
        "text": d["text"],
        "raw_text": d["raw_text"],
        # 原始上下文不随台词列表/窗口下发；只有 /api/lines/{uid} 详情按需重建。
        "raw_context": [],
        "ruby": jload(d.get("ruby"), []),
        "char_count": d["char_count"],
        "sentence_count": d["sentence_count"],
        "kind": d["kind"],
        "confidence": float(d["confidence"]),
        "source_rule": d["source_rule"],
        "source_path": d["source_path"],
        "episode_index": d.get("episode_index", 0),
        "source_line_start": d["source_line_start"],
        "source_line_end": d["source_line_end"],
        "needs_review": bool(d["needs_review"]),
        "review_reasons": jload(d.get("review_reasons"), []),
        "removed_tags": jload(d.get("removed_tags"), []),
        "chapter_title": d.get("chapter_title"),
        "anchor_status": d.get("anchor_status") or "new",
        "overridden": bool(d.get("overridden", 0)),
        "override_note": d.get("override_note"),
    }


def fetch_line_public(conn: sqlite3.Connection, line_uid: str) -> Optional[Dict[str, Any]]:
    row = conn.execute("SELECT * FROM lines WHERE line_uid=?", (line_uid,)).fetchone()
    if not row:
        return None
    gid = str(row["game_id"])
    return line_public(row, _lookup_chars(conn, [gid]), _lookup_scenes(conn, [gid]), _lookup_games(conn, [gid]))


def fetch_lines_public(conn: sqlite3.Connection, rows: Sequence[Any]) -> List[Dict[str, Any]]:
    if not rows:
        return []
    gids = sorted({str(r["game_id"]) for r in rows})
    chars = _lookup_chars(conn, gids)
    scenes = _lookup_scenes(conn, gids)
    games = _lookup_games(conn, gids)
    return [line_public(r, chars, scenes, games) for r in rows]


def get_aliases(conn: sqlite3.Connection, game_id: str, character_ids: Optional[Sequence[str]] = None) -> Dict[str, List[Dict[str, Any]]]:
    if character_ids:
        marks = ",".join("?" for _ in character_ids)
        rows = conn.execute(
            f"SELECT * FROM character_aliases WHERE game_id=? AND character_id IN ({marks}) ORDER BY id",
            (game_id, *character_ids),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM character_aliases WHERE game_id=? ORDER BY id", (game_id,)
        ).fetchall()
    out: Dict[str, List[Dict[str, Any]]] = {}
    for r in rows:
        out.setdefault(str(r["character_id"]), []).append(
            {"id": r["id"], "alias": r["alias"], "source": r["source"], "confidence": float(r["confidence"])}
        )
    return out


def game_characters(
    source: Any,
    game_id: str,
    include_special: bool = True,
    stats: Optional[Dict[str, Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    conn = game_conn(source, game_id)
    rows = conn.execute(
        "SELECT * FROM characters WHERE game_id=? ORDER BY is_builtin ASC, is_protagonist DESC, line_count DESC, canonical_name ASC",
        (game_id,),
    ).fetchall()
    aliases = get_aliases(conn, game_id)
    if stats is None:
        stats = {
            str(r["character_id"]): dict(r)
            for r in conn.execute(
                "SELECT * FROM speaker_stats WHERE game_id=? AND scope_type='game' AND scope_id=?",
                (game_id, game_id),
            ).fetchall()
        }
        if not stats:
            # Hidden-line changes invalidate the preaggregate; rebuild just the
            # game-level speaker view on demand from visible lines.
            visible = resolve_scope(
                conn, game_id, "game", columns="speaker_id, char_count, gidx, line_uid, kind",
            ).lines
            stats = compute_speaker_stats(visible)
    out: List[Dict[str, Any]] = []
    for r in rows:
        cid = str(r["id"])
        if not include_special and r["is_special"]:
            continue
        st = stats.get(cid, {})
        out.append(
            {
                "id": cid,
                "game_id": game_id,
                "canonical_name": r["canonical_name"],
                "name": r["custom_name"] or r["canonical_name"],
                "custom_name": r["custom_name"],
                "aliases": aliases.get(cid, []),
                "avatar": r["avatar"],
                "is_protagonist": bool(r["is_protagonist"]),
                "is_builtin": bool(r["is_builtin"]),
                "is_special": bool(r["is_special"]),
                "is_favorite": bool(r["is_favorite"]),
                "is_pinned": bool(r["is_pinned"]),
                "pin_order": int(r["pin_order"] or 0),
                "color_custom": bool(r["color_custom"]),
                "note": r["note"] or "",
                "description": r["description"] or "",
                "color": r["color"],
                "line_count": int(r["line_count"]),
                "char_count": int(st.get("char_count", 0)),
                "turn_count": int(st.get("turn_count", 0)),
                "first_line_uid": st.get("first_line_uid"),
                "last_line_uid": st.get("last_line_uid"),
                "first_gidx": st.get("first_gidx"),
                "last_gidx": st.get("last_gidx"),
                "created_at": r["created_at"],
                "updated_at": r["updated_at"],
            }
        )
    # V0.3：置顶角色排在最前，其余保持稳定次序；旧收藏字段只为兼容旧 API 保留。
    pinned = [c for c in out if c["is_pinned"] and not c["is_builtin"]]
    rest = [c for c in out if not (c["is_pinned"] and not c["is_builtin"])]
    return pinned + rest


def single_character(source: Any, game_id: str, character_id: str) -> Optional[Dict[str, Any]]:
    """只装配一个角色；昵称 / 备注 / 颜色 / 置顶更新用它，避免重算整部作品人物列表。"""
    conn = game_conn(source, game_id)
    r = conn.execute("SELECT * FROM characters WHERE game_id=? AND id=?", (game_id, character_id)).fetchone()
    if not r:
        return None
    cid = str(r["id"])
    aliases = get_aliases(conn, game_id)
    st_row = conn.execute(
        "SELECT * FROM speaker_stats WHERE game_id=? AND scope_type='game' AND scope_id=? AND character_id=?",
        (game_id, game_id, cid),
    ).fetchone()
    if st_row:
        st = dict(st_row)
    else:
        visible = resolve_scope(
            conn, game_id, "game", columns="speaker_id, char_count, gidx, line_uid, kind",
        ).lines
        st = compute_speaker_stats(visible).get(cid, {})
    return {
        "id": cid,
        "game_id": game_id,
        "canonical_name": r["canonical_name"],
        "name": r["custom_name"] or r["canonical_name"],
        "custom_name": r["custom_name"],
        "aliases": aliases.get(cid, []),
        "avatar": r["avatar"],
        "is_protagonist": bool(r["is_protagonist"]),
        "is_builtin": bool(r["is_builtin"]),
        "is_special": bool(r["is_special"]),
        "is_favorite": bool(r["is_favorite"]),
        "is_pinned": bool(r["is_pinned"]),
        "pin_order": int(r["pin_order"] or 0),
        "color_custom": bool(r["color_custom"]),
        "note": r["note"] or "",
        "description": r["description"] or "",
        "color": r["color"],
        "line_count": int(r["line_count"]),
        "char_count": int(st.get("char_count", 0)),
        "turn_count": int(st.get("turn_count", 0)),
        "first_line_uid": st.get("first_line_uid"),
        "last_line_uid": st.get("last_line_uid"),
        "first_gidx": st.get("first_gidx"),
        "last_gidx": st.get("last_gidx"),
        "created_at": r["created_at"],
        "updated_at": r["updated_at"],
    }


def _summary_from_catalog(
    source: Any,
    row: Any,
    cat: Any,
    *,
    bookmark_count: Optional[int] = None,
    custom_scene_count: Optional[int] = None,
    progress_row: Any = None,
) -> Dict[str, Any]:
    """v2 的轻量作品摘要：计数来自共享 game_catalog，不打开工作库。

    只有确实存在阅读进度的作品才需要打开一次工作库取进度锚点的预览。
    """
    gid = str(row["id"])
    shared = shared_conn(source)
    if bookmark_count is None:
        bookmark_count = int(shared.execute("SELECT COUNT(*) FROM bookmarks WHERE game_id=?", (gid,)).fetchone()[0])
    if custom_scene_count is None:
        custom_scene_count = int(shared.execute("SELECT COUNT(*) FROM custom_scenes WHERE game_id=?", (gid,)).fetchone()[0])
    if progress_row is None:
        progress_row = shared.execute("SELECT * FROM reading_progress WHERE game_id=?", (gid,)).fetchone()
    total_lines = int(cat["line_count"])
    progress = None
    if progress_row:
        conn = game_conn(source, gid)
        pl = conn.execute(
            "SELECT l.*, c.canonical_name, c.custom_name, c.color FROM lines l "
            "LEFT JOIN characters c ON c.game_id=l.game_id AND c.id=l.speaker_id WHERE l.line_uid=?",
            (progress_row["line_uid"],),
        ).fetchone()
        if pl:
            progress = {
                "line_uid": progress_row["line_uid"],
                "updated_at": progress_row["updated_at"],
                "gidx": int(pl["gidx"]),
                "percent": round((int(pl["gidx"]) + 1) / max(1, total_lines) * 100, 1),
                "preview": str(pl["text"])[:64],
                "scene_id": pl["scene_id"],
                "scene_name": (conn.execute("SELECT name FROM scenes WHERE id=?", (pl["scene_id"],)).fetchone() or {"name": ""})["name"],
            }
        else:
            progress = {"line_uid": progress_row["line_uid"], "updated_at": progress_row["updated_at"], "gidx": None, "percent": 0.0, "preview": "", "scene_id": None}
    return {
        "id": gid,
        "display_name": row["display_name"],
        "slug": row["slug"],
        "dir_path": row["dir_path"],
        "developer": row["developer"],
        "aliases": jload(row["aliases"], []),
        "protagonist_id": row["protagonist_id"],
        "protagonist_name": row["protagonist_name"],
        "line_count": total_lines,
        "char_count": int(cat["char_count"]),
        "dialogue_lines": int(cat["dialogue_count"]),
        "narration_lines": int(cat["narration_count"]),
        "character_count": int(cat["character_count"]),
        "scene_count": int(cat["chapter_count"]),
        "bookmark_count": int(bookmark_count),
        "custom_scene_count": int(custom_scene_count),
        "review_lines": int(cat["review_count"]),
        "quality": jload(row["manifest_json"], {}).get("quality") or {},
        "progress": progress,
        "top_speakers": jload(cat["top_speakers"], []),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "imported_at": row["imported_at"],
    }


def _game_summary(source: Any, row: Any) -> Dict[str, Any]:
    gid = str(row["id"])
    if isinstance(source, LibraryStore) and source.work_enabled:
        cat = source.shared.execute("SELECT * FROM game_catalog WHERE game_id=?", (gid,)).fetchone()
        if cat is not None and int(cat["exact"] or 0) == 1:
            return _summary_from_catalog(source, row, cat)
    # 整部作品的统计都在它自己的工作库连接上完成；共享库的章节/角色/收藏
    # 通过 ATTACH 的 shared schema 解析。旧布局下这里就是共享库连接。
    conn = game_conn(source, gid)
    total_lines = int(conn.execute("SELECT COUNT(*) FROM lines WHERE game_id=?", (gid,)).fetchone()[0])
    total_chars = int(conn.execute("SELECT COALESCE(SUM(char_count),0) FROM lines WHERE game_id=?", (gid,)).fetchone()[0])
    dialogue = int(conn.execute("SELECT COUNT(*) FROM lines WHERE game_id=? AND kind='dialogue'", (gid,)).fetchone()[0])
    narration = int(conn.execute("SELECT COUNT(*) FROM lines WHERE game_id=? AND kind='narration'", (gid,)).fetchone()[0])
    review = int(conn.execute("SELECT COUNT(*) FROM lines WHERE game_id=? AND needs_review=1", (gid,)).fetchone()[0])
    char_count = int(conn.execute("SELECT COUNT(*) FROM characters WHERE game_id=? AND is_builtin=0 AND line_count>0", (gid,)).fetchone()[0])
    scene_count = int(conn.execute("SELECT COUNT(*) FROM scenes WHERE game_id=?", (gid,)).fetchone()[0])
    bookmark_count = int(conn.execute("SELECT COUNT(*) FROM bookmarks WHERE game_id=?", (gid,)).fetchone()[0])
    scene_custom_count = int(conn.execute("SELECT COUNT(*) FROM custom_scenes WHERE game_id=?", (gid,)).fetchone()[0])
    prog = conn.execute("SELECT * FROM reading_progress WHERE game_id=?", (gid,)).fetchone()
    progress = None
    if prog:
        pl = conn.execute(
            "SELECT l.*, c.canonical_name, c.custom_name, c.color FROM lines l "
            "LEFT JOIN characters c ON c.game_id=l.game_id AND c.id=l.speaker_id WHERE l.line_uid=?",
            (prog["line_uid"],),
        ).fetchone()
        if pl:
            progress = {
                "line_uid": prog["line_uid"],
                "updated_at": prog["updated_at"],
                "gidx": int(pl["gidx"]),
                "percent": round((int(pl["gidx"]) + 1) / max(1, total_lines) * 100, 1),
                "preview": str(pl["text"])[:64],
                "scene_id": pl["scene_id"],
                "scene_name": (conn.execute("SELECT name FROM scenes WHERE id=?", (pl["scene_id"],)).fetchone() or {"name": ""})["name"],
            }
        else:
            progress = {"line_uid": prog["line_uid"], "updated_at": prog["updated_at"], "gidx": None, "percent": 0.0, "preview": "", "scene_id": None}
    top = conn.execute(
        f"""
        SELECT c.id, COALESCE(NULLIF(c.custom_name,''), c.canonical_name) AS name, c.color, COUNT(*) AS line_count
        FROM lines l JOIN characters c ON c.game_id=l.game_id AND c.id=l.speaker_id
        WHERE l.game_id=? AND c.is_special=0 AND {not_hidden('l')}
        GROUP BY c.id ORDER BY line_count DESC LIMIT 4
        """,
        (gid,),
    ).fetchall()
    return {
        "id": gid,
        "display_name": row["display_name"],
        "slug": row["slug"],
        "dir_path": row["dir_path"],
        "developer": row["developer"],
        "aliases": jload(row["aliases"], []),
        "protagonist_id": row["protagonist_id"],
        "protagonist_name": row["protagonist_name"],
        "line_count": total_lines,
        "char_count": total_chars,
        "dialogue_lines": dialogue,
        "narration_lines": narration,
        "character_count": char_count,
        "scene_count": scene_count,
        "bookmark_count": bookmark_count,
        "custom_scene_count": scene_custom_count,
        "review_lines": review,
        "quality": jload(row["manifest_json"], {}).get("quality") or {},
        "progress": progress,
        "top_speakers": [dict(r) for r in top],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "imported_at": row["imported_at"],
    }


def get_games(source: Any) -> List[Dict[str, Any]]:
    shared = shared_conn(source)
    rows = shared.execute("SELECT * FROM games ORDER BY updated_at DESC").fetchall()
    if not (isinstance(source, LibraryStore) and source.work_enabled):
        return [_game_summary(source, r) for r in rows]
    # v2：批量预取目录摘要与其他轻量计数，避免 10,000 部作品时逐部开库。
    cats = {str(r["game_id"]): r for r in shared.execute("SELECT * FROM game_catalog").fetchall()}
    bm_counts = {str(r[0]): int(r[1]) for r in shared.execute("SELECT game_id, COUNT(*) FROM bookmarks GROUP BY game_id").fetchall()}
    cs_counts = {str(r[0]): int(r[1]) for r in shared.execute("SELECT game_id, COUNT(*) FROM custom_scenes GROUP BY game_id").fetchall()}
    progs = {str(r["game_id"]): r for r in shared.execute("SELECT * FROM reading_progress").fetchall()}
    out: List[Dict[str, Any]] = []
    for r in rows:
        gid = str(r["id"])
        cat = cats.get(gid)
        if cat is not None and int(cat["exact"] or 0) == 1:
            out.append(_summary_from_catalog(
                source, r, cat, bookmark_count=bm_counts.get(gid, 0),
                custom_scene_count=cs_counts.get(gid, 0), progress_row=progs.get(gid),
            ))
        else:
            # 还没有精确目录行（刚升级、后台尚未刷新）时回退到慢路径，保证数值正确。
            out.append(_game_summary(source, r))
    return out


def get_game_detail(source: Any, game_id: str) -> Optional[Dict[str, Any]]:
    shared = shared_conn(source)
    row = shared.execute("SELECT * FROM games WHERE id=?", (game_id,)).fetchone()
    if not row:
        return None
    summary = _game_summary(source, row)
    manifest = jload(row["manifest_json"], {})
    summary["quality"] = manifest.get("quality") or {}
    summary["layout"] = manifest.get("layout") or {}
    summary["profile"] = manifest.get("profile") or {}
    summary["manifest_counts"] = manifest.get("counts") or {}
    summary["warnings"] = manifest.get("warnings") or []
    summary["source_dir"] = row["source_dir"]
    summary["scenes"] = [dict(r) for r in shared.execute("SELECT * FROM scenes WHERE game_id=? ORDER BY ord", (game_id,)).fetchall()]
    summary["routes"] = [dict(r) for r in shared.execute("SELECT * FROM routes WHERE game_id=? ORDER BY ord", (game_id,)).fetchall()]
    summary["has_report"] = bool(row["source_dir"] and __import__("pathlib").Path(row["source_dir"], "report.html").exists())
    return summary


def _custom_bounds(source: Any, scene: Any) -> Optional[Tuple[int, int]]:
    d = dict(scene)
    gid = str(d["game_id"])
    conn = game_conn(source, gid)
    start = conn.execute("SELECT gidx, scene_id, game_id FROM lines WHERE line_uid=? AND game_id=?", (d["start_line_uid"], gid)).fetchone()
    if not start:
        return None
    sg = int(start["gidx"])
    if d.get("end_line_uid"):
        end = conn.execute("SELECT gidx, game_id FROM lines WHERE line_uid=? AND game_id=?", (d["end_line_uid"], gid)).fetchone()
        if not end or int(end["gidx"]) <= sg:
            return None
        return sg, int(end["gidx"]) - 1
    if str(d.get("end_scope") or "scene") == "game":
        row = conn.execute("SELECT MAX(gidx) AS m FROM lines WHERE game_id=?", (gid,)).fetchone()
    else:
        row = conn.execute("SELECT MAX(gidx) AS m FROM lines WHERE game_id=? AND scene_id=?", (gid, start["scene_id"])).fetchone()
    return (sg, int(row["m"])) if row and row["m"] is not None else None


def _cached_custom_scene_public(store: LibraryStore, d: Dict[str, Any], idx: Dict[str, Any]) -> Dict[str, Any]:
    """v2 场景详情：从共享库的场景摘要/台词快照组装，不再打开工作库。"""
    shared = store.shared
    gid = str(d["game_id"])
    chars = _lookup_chars(shared, [gid])
    scenes = _lookup_scenes(shared, [gid])
    games = _lookup_games(shared, [gid])
    base: Dict[str, Any] = {
        "id": d["id"],
        "game_id": gid,
        "name": d["name"],
        "note": d["note"] or "",
        "tags": jload(d.get("tags"), []),
        "color": d["color"] or "#c15f3f",
        "pinned": bool(d["pinned"]),
        "start_line_uid": d["start_line_uid"],
        "end_line_uid": d["end_line_uid"],
        "end_scope": d["end_scope"],
        "start_fallback": jload(d.get("start_fallback"), None),
        "end_fallback": jload(d.get("end_fallback"), None),
        "anchor_status": d.get("anchor_status") or "ok",
        "valid": False,
        "anchor_message": "",
        "line_count": 0,
        "char_count": 0,
        "top_speakers": [],
        "bookmark_count": 0,
        "range": None,
        "range_label": "",
        "created_at": d["created_at"],
        "updated_at": d["updated_at"],
    }
    if not bool(idx.get("valid")):
        base["anchor_message"] = str(idx.get("anchor_message") or "")
        start_raw = jload(idx.get("start_line_json"), None)
        base["range"] = {
            "start_line": line_public(start_raw, chars, scenes, games) if start_raw else None,
            "end_line": None,
        }
        base["range_label"] = "锚点待确认"
        return base
    start_raw = jload(idx.get("start_line_json"), None)
    end_raw = jload(idx.get("end_line_json"), None) if d.get("end_line_uid") else None
    base["valid"] = True
    base["line_count"] = int(idx.get("detail_line_count") or 0)
    base["char_count"] = int(idx.get("char_count") or 0)
    top_out = []
    for item in jload(idx.get("top_speakers"), []):
        cid = str(item.get("character_id"))
        ch = chars.get((gid, cid)) or {}
        top_out.append({
            "character_id": cid,
            "name": ch.get("name") or cid,
            "color": ch.get("color") or "#7c8b82",
            "line_count": int(item.get("line_count") or 0),
            "share": float(item.get("share") or 0.0),
        })
    base["top_speakers"] = top_out
    base["bookmark_count"] = bookmark_count_in_range(store, gid, idx.get("start_gidx"), idx.get("end_gidx"))
    start_pub = line_public(start_raw, chars, scenes, games) if start_raw else None
    end_pub = line_public(end_raw, chars, scenes, games) if end_raw else None
    start_scene = scenes.get(str(start_raw["scene_id"])) if start_raw else {}
    end_scene = scenes.get(str(end_raw["scene_id"])) if end_raw else {}

    def position(line: Any, scene: Dict[str, Any]) -> str:
        name = scene.get("name") or ""
        total = max(1, int(scene.get("line_count") or 1))
        pct = round(int(line["order_in_scene"]) / total * 100, 1)
        pct_text = f"{pct:.1f}".rstrip("0").rstrip(".")
        return f"{name} {pct_text}%"

    if start_raw:
        start_label = position(start_raw, start_scene or {})
        if end_raw:
            end_label = position(end_raw, end_scene or {})
        elif str(d.get("end_scope")) == "game":
            end_label = "作品末尾"
        else:
            end_label = f"{start_scene.get('name') or ''} 末尾"
        base["range_label"] = f"{start_label} → {end_label}"
        base["range"] = {
            "start_label": start_label,
            "end_label": end_label,
            "start_line": start_pub,
            "end_line": end_pub,
            "start_percent": float(start_label.rsplit(" ", 1)[-1].rstrip("%")) if start_label.endswith("%") else 0.0,
            "end_percent": float(end_label.rsplit(" ", 1)[-1].rstrip("%")) if end_label.endswith("%") else 100.0,
            "start_gidx": int(start_raw["gidx"]),
            "end_gidx": int(idx["end_gidx"]) if idx.get("end_gidx") is not None else None,
        }
    return base


def custom_scene_public(source: Any, row: Any) -> Dict[str, Any]:
    d = dict(row)
    gid = str(d["game_id"])
    if isinstance(source, LibraryStore) and source.work_enabled:
        ensure_scene_indexes(source, [gid])
        ensure_bookmark_line_cache(source, [gid])
        idx_row = source.shared.execute(
            "SELECT * FROM custom_scene_index WHERE scene_id=?", (d["id"],)
        ).fetchone()
        if idx_row is not None:
            return _cached_custom_scene_public(source, d, dict(idx_row))
    conn = game_conn(source, gid)
    chars = _lookup_chars(conn, [gid])
    scenes = _lookup_scenes(conn, [gid])
    games = _lookup_games(conn, [gid])
    base: Dict[str, Any] = {
        "id": d["id"],
        "game_id": gid,
        "name": d["name"],
        "note": d["note"] or "",
        "tags": jload(d.get("tags"), []),
        "color": d["color"] or "#c15f3f",
        "pinned": bool(d["pinned"]),
        "start_line_uid": d["start_line_uid"],
        "end_line_uid": d["end_line_uid"],
        "end_scope": d["end_scope"],
        "start_fallback": jload(d.get("start_fallback"), None),
        "end_fallback": jload(d.get("end_fallback"), None),
        "anchor_status": d.get("anchor_status") or "ok",
        "valid": False,
        "anchor_message": "",
        "line_count": 0,
        "char_count": 0,
        "top_speakers": [],
        "bookmark_count": 0,
        "range": None,
        "range_label": "",
        "created_at": d["created_at"],
        "updated_at": d["updated_at"],
    }
    try:
        scope = resolve_scope(conn, gid, "custom_scene", d["id"])
        lines = scope.lines
        base["valid"] = True
        base["line_count"] = len(lines)
        base["char_count"] = sum(int(x.get("char_count") or 0) for x in lines)
        stats = compute_speaker_stats(lines)
        ranked = sorted(stats.items(), key=lambda kv: (-int(kv[1]["line_count"]), str(kv[0])))[:4]
        base["top_speakers"] = [
            {
                "character_id": cid,
                "name": (chars.get((gid, cid)) or {}).get("name") or cid,
                "color": (chars.get((gid, cid)) or {}).get("color") or "#7c8b82",
                "line_count": int(st["line_count"]),
                "share": round(int(st["line_count"]) / max(1, len(lines)), 4),
            }
            for cid, st in ranked
        ]
        if lines:
            uids = [x["line_uid"] for x in lines]
            marks = ",".join("?" for _ in uids)
            base["bookmark_count"] = int(
                conn.execute(f"SELECT COUNT(*) FROM bookmarks WHERE line_uid IN ({marks})", uids).fetchone()[0]
            )
        start = conn.execute("SELECT * FROM lines WHERE line_uid=?", (d["start_line_uid"],)).fetchone()
        end = conn.execute("SELECT * FROM lines WHERE line_uid=?", (d["end_line_uid"],)).fetchone() if d["end_line_uid"] else None
        start_pub = line_public(start, chars, scenes, games) if start else None
        end_pub = line_public(end, chars, scenes, games) if end else None
        start_scene = scenes.get(str(start["scene_id"])) if start else {}
        end_scene = scenes.get(str(end["scene_id"])) if end else {}

        def position(line: Any, scene: Dict[str, Any]) -> str:
            name = scene.get("name") or ""
            total = max(1, int(scene.get("line_count") or 1))
            pct = round(int(line["order_in_scene"]) / total * 100, 1)
            pct_text = f"{pct:.1f}".rstrip("0").rstrip(".")
            return f"{name} {pct_text}%"

        if start:
            start_label = position(start, start_scene or {})
            if end:
                end_label = position(end, end_scene or {})
            elif str(d.get("end_scope")) == "game":
                end_label = "作品末尾"
            else:
                end_label = f"{start_scene.get('name') or ''} 末尾"
            base["range_label"] = f"{start_label} → {end_label}"
            base["range"] = {
                "start_label": start_label,
                "end_label": end_label,
                "start_line": start_pub,
                "end_line": end_pub,
                "start_percent": float(start_label.rsplit(" ", 1)[-1].rstrip("%")) if start_label.endswith("%") else 0.0,
                "end_percent": float(end_label.rsplit(" ", 1)[-1].rstrip("%")) if end_label.endswith("%") else 100.0,
                "start_gidx": int(start["gidx"]),
                "end_gidx": int(end["gidx"]) - 1 if end else (lines[-1]["gidx"] if lines else None),
            }
    except ScopeError as exc:
        base["valid"] = False
        base["anchor_message"] = str(exc)
        start = conn.execute("SELECT * FROM lines WHERE line_uid=?", (d["start_line_uid"],)).fetchone()
        base["range"] = {
            "start_line": line_public(start, chars, scenes, games) if start else None,
            "end_line": None,
        }
        base["range_label"] = "锚点待确认"
    return base


def get_custom_scenes(
    source: Any, game_id: Optional[str] = None, *, _limit: Optional[int] = None, _offset: int = 0
) -> List[Dict[str, Any]]:
    shared = shared_conn(source)
    if game_id:
        sql = "SELECT * FROM custom_scenes WHERE game_id=? ORDER BY pinned DESC, updated_at DESC"
        params: List[Any] = [game_id]
    else:
        sql = "SELECT * FROM custom_scenes ORDER BY pinned DESC, updated_at DESC"
        params = []
    if _offset or _limit is not None:
        sql += " LIMIT ? OFFSET ?"
        params.extend([int(_limit) if _limit is not None else -1, max(0, int(_offset or 0))])
    rows = shared.execute(sql, params).fetchall()
    if isinstance(source, LibraryStore) and source.work_enabled:
        gids = sorted({str(r["game_id"]) for r in rows})
        if gids:
            ensure_scene_indexes(source, gids)
            ensure_bookmark_line_cache(source, gids)
            idx_map: Dict[str, Dict[str, Any]] = {}
            scene_ids = [str(r["id"]) for r in rows]
            for pos in range(0, len(scene_ids), 500):
                chunk = scene_ids[pos:pos + 500]
                marks = ",".join("?" for _ in chunk)
                for r in shared.execute(
                    f"SELECT * FROM custom_scene_index WHERE scene_id IN ({marks})", chunk
                ).fetchall():
                    idx_map[str(r["scene_id"])] = dict(r)
            result: List[Dict[str, Any]] = []
            for r in rows:
                d = dict(r)
                idx = idx_map.get(str(d["id"]))
                if idx is None:
                    result.append(custom_scene_public(source, r))
                else:
                    result.append(_cached_custom_scene_public(source, d, idx))
            return result
    return [custom_scene_public(source, r) for r in rows]


def _get_bookmarks_v2(
    store: LibraryStore,
    folder: Optional[str] = None,
    tag: Optional[str] = None,
    q: Optional[str] = None,
    _limit: Optional[int] = None,
    _facets: bool = True,
) -> Dict[str, Any]:
    """v2 收藏列表：全部读取共享库快照；工作库只在缓存失效刷新时批量打开。"""
    shared = store.shared
    early_limit = _limit is not None and not folder and not tag and not q
    folder_counts: Dict[str, int] = {}
    tag_counts: Dict[str, int] = {}
    total_override: Optional[int] = None
    if early_limit and not _facets:
        # overview 只要 top4 与 total，不构造全量 facets 数组；直接 SQL LIMIT/COUNT。
        total_override = int(shared.execute("SELECT COUNT(*) FROM bookmarks").fetchone()[0])
        if total_override == 0:
            return {"items": [], "total": 0, "folders": [], "tags": []}
        rows = shared.execute(
            "SELECT * FROM bookmarks ORDER BY created_at DESC LIMIT ?", (int(_limit),)
        ).fetchall()
    else:
        all_rows = shared.execute("SELECT * FROM bookmarks ORDER BY created_at DESC").fetchall()
        if not all_rows:
            return {"items": [], "total": 0, "folders": [], "tags": []}
        for bm in all_rows:
            d = dict(bm)
            tags = jload(d.get("tags"), [])
            folder_counts[d["folder"]] = folder_counts.get(d["folder"], 0) + 1
            for t in tags:
                tag_counts[t] = tag_counts.get(t, 0) + 1
        # 无筛选且给了 limit 时（overview 只要最近 4 条）先截断再装配，避免为了 4 条构造 10k 个对象。
        rows = all_rows[:_limit] if early_limit else all_rows
    gids = sorted({str(r["game_id"]) for r in rows})
    if gids:
        ensure_scene_indexes(store, gids)
        ensure_bookmark_line_cache(store, gids)
    cache_rows: Dict[str, Dict[str, Any]] = {}
    uids = [str(r["line_uid"]) for r in rows]
    for start in range(0, len(uids), 500):
        chunk = uids[start:start + 500]
        marks = ",".join("?" for _ in chunk)
        for r in shared.execute(
            f"SELECT line_uid, game_id, gidx, line_json FROM bookmark_line_cache WHERE line_uid IN ({marks})", chunk
        ).fetchall():
            cache_rows[str(r["line_uid"])] = dict(r)
    chars = _lookup_chunked(_lookup_chars, shared, gids) if gids else {}
    scenes = _lookup_chunked(_lookup_scenes, shared, gids) if gids else {}
    games = _lookup_chunked(_lookup_games, shared, gids) if gids else {}
    if gids:
        marks = ",".join("?" for _ in gids)
        scene_rows = shared.execute(
            f"""
            SELECT cs.id, cs.game_id, cs.name, cs.color, si.start_gidx, si.end_gidx, si.valid
            FROM custom_scenes cs LEFT JOIN custom_scene_index si ON si.scene_id=cs.id
            WHERE cs.game_id IN ({marks}) ORDER BY cs.rowid
            """,
            gids,
        ).fetchall()
    else:
        scene_rows = []
    scenes_by_game: Dict[str, List[Tuple[str, str, str, int, int]]] = {}
    for r in scene_rows:
        if r["valid"] and r["start_gidx"] is not None and r["end_gidx"] is not None:
            scenes_by_game.setdefault(str(r["game_id"]), []).append(
                (str(r["id"]), str(r["name"]), r["color"], int(r["start_gidx"]), int(r["end_gidx"]))
            )
    items: List[Dict[str, Any]] = []
    for bm in rows:
        d = dict(bm)
        tags = jload(d.get("tags"), [])
        cache_row = cache_rows.get(str(d["line_uid"]))
        raw_line = jload(cache_row.get("line_json"), None) if cache_row else None
        line = line_public(raw_line, chars, scenes, games) if raw_line else None
        pending = line is None
        member_scenes: List[Dict[str, Any]] = []
        if line:
            gidx = int(line["gidx"])
            for sid, sname, color, a, b in scenes_by_game.get(str(d["game_id"]), ()):
                if a <= gidx <= b:
                    member_scenes.append({"id": sid, "name": sname, "color": color})
        item = {
            "id": d["id"],
            "game_id": d["game_id"],
            "line_uid": d["line_uid"],
            "folder": d["folder"],
            "note": d["note"] or "",
            "tags": tags,
            "fallback": jload(d.get("fallback"), None),
            "anchor_status": "pending" if pending else (d.get("anchor_status") or "ok"),
            "pinned": bool(d.get("pinned")),
            "created_at": d["created_at"],
            "updated_at": d["updated_at"],
            "line": line,
            "member_scenes": member_scenes,
        }
        if folder and d["folder"] != folder:
            continue
        if tag and tag not in tags:
            continue
        if q:
            needle = q.casefold()
            hay = " ".join(
                [str(line["text"]) if line else "", d["note"] or "", d["folder"], " ".join(tags)]
            ).casefold()
            if needle not in hay:
                continue
        items.append(item)
    if total_override is not None:
        total = total_override
    elif early_limit:
        total = len(all_rows)
    else:
        total = len(items)
    if _limit is not None and not early_limit:
        items = items[:_limit]
    return {
        "items": items,
        "total": total,
        "folders": [{"name": k, "count": v} for k, v in sorted(folder_counts.items(), key=lambda x: (-x[1], x[0]))],
        "tags": [{"name": k, "count": v} for k, v in sorted(tag_counts.items(), key=lambda x: (-x[1], x[0]))],
    }


def get_bookmarks(
    source: Any, folder: Optional[str] = None, tag: Optional[str] = None, q: Optional[str] = None,
    *, _limit: Optional[int] = None, _facets: bool = True,
) -> Dict[str, Any]:
    if isinstance(source, LibraryStore) and source.work_enabled:
        return _get_bookmarks_v2(source, folder=folder, tag=tag, q=q, _limit=_limit, _facets=_facets)
    shared = shared_conn(source)
    rows = shared.execute("SELECT * FROM bookmarks ORDER BY created_at DESC").fetchall()
    all_scenes = shared.execute("SELECT * FROM custom_scenes").fetchall()
    bounds_cache: Dict[str, Optional[Tuple[int, int]]] = {}
    items: List[Dict[str, Any]] = []
    folder_counts: Dict[str, int] = {}
    tag_counts: Dict[str, int] = {}
    for bm in rows:
        d = dict(bm)
        conn = game_conn(source, str(d["game_id"]))
        tags = jload(d.get("tags"), [])
        folder_counts[d["folder"]] = folder_counts.get(d["folder"], 0) + 1
        for t in tags:
            tag_counts[t] = tag_counts.get(t, 0) + 1
        line = fetch_line_public(conn, d["line_uid"])
        pending = line is None
        if pending and d.get("anchor_status") != "pending":
            # 不写库：读时如实报告，真正恢复由启动 rebind 完成。
            pass
        member_scenes: List[Dict[str, Any]] = []
        if line:
            gidx = int(line["gidx"])
            for sc in all_scenes:
                if str(sc["game_id"]) != str(d["game_id"]):
                    continue
                sid = str(sc["id"])
                if sid not in bounds_cache:
                    bounds_cache[sid] = _custom_bounds(conn, sc)
                b = bounds_cache[sid]
                if b and b[0] <= gidx <= b[1]:
                    member_scenes.append({"id": sid, "name": sc["name"], "color": sc["color"]})
        item = {
            "id": d["id"],
            "game_id": d["game_id"],
            "line_uid": d["line_uid"],
            "folder": d["folder"],
            "note": d["note"] or "",
            "tags": tags,
            "fallback": jload(d.get("fallback"), None),
            "anchor_status": "pending" if pending else (d.get("anchor_status") or "ok"),
            "pinned": bool(d.get("pinned")),
            "created_at": d["created_at"],
            "updated_at": d["updated_at"],
            "line": line,
            "member_scenes": member_scenes,
        }
        if folder and d["folder"] != folder:
            continue
        if tag and tag not in tags:
            continue
        if q:
            needle = q.casefold()
            hay = " ".join(
                [str(line["text"]) if line else "", d["note"] or "", d["folder"], " ".join(tags)]
            ).casefold()
            if needle not in hay:
                continue
        items.append(item)
    total = len(items)
    if _limit is not None:
        items = items[:_limit]
    return {
        "items": items,
        "total": total,
        "folders": [{"name": k, "count": v} for k, v in sorted(folder_counts.items(), key=lambda x: (-x[1], x[0]))],
        "tags": [{"name": k, "count": v} for k, v in sorted(tag_counts.items(), key=lambda x: (-x[1], x[0]))],
    }


def export_bookmarks(source: Any, fmt: str, folder: Optional[str] = None, tag: Optional[str] = None) -> Tuple[str, str, str]:
    data = get_bookmarks(source, folder=folder, tag=tag)
    items = data["items"]
    fmt = (fmt or "md").lower()
    if fmt in ("md", "markdown"):
        lines = ["# 幕间 · 台词收藏", "", f"> 共 {len(items)} 条 · 导出时间 {utcnow()}", ""]
        for folder_name in sorted({x["folder"] for x in items}):
            lines += [f"## {folder_name}", ""]
            for it in [x for x in items if x["folder"] == folder_name]:
                ln = it.get("line")
                if ln:
                    lines += [f"> {ln['text']}", ""]
                    lines.append(f"— **{ln['speaker_label']}** · 《{ln['game_name'] or ''}》{ln['scene_name'] or ''}")
                    if it["note"]:
                        lines += ["", f"笔记：{it['note']}"]
                    if it["tags"]:
                        lines += ["", "标签：" + " ".join("#" + t for t in it["tags"])]
                    lines += ["", f"<sub>{ln['source_path']}:{ln['source_line_start']} · {it['line_uid']}</sub>", ""]
                else:
                    lines += [f"> 锚点待确认（{it['line_uid']}）", "", it.get("note") or "", ""]
        return "\n".join(lines), "text/markdown; charset=utf-8", "mujian-bookmarks.md"
    if fmt == "json":
        return json.dumps({"exported_at": utcnow(), "bookmarks": items}, ensure_ascii=False, indent=2), "application/json; charset=utf-8", "mujian-bookmarks.json"
    if fmt == "csv":
        buf = StringIO()
        w = csv.writer(buf)
        w.writerow(["game", "scene", "speaker", "text", "note", "folder", "tags", "source_path", "order_in_file", "line_uid"])
        for it in items:
            ln = it.get("line") or {}
            w.writerow([
                ln.get("game_name", ""), ln.get("scene_name", ""), ln.get("speaker_label", ""), ln.get("text", ""),
                it["note"], it["folder"], " ".join(it["tags"]), ln.get("source_path", ""), ln.get("order_in_file", ""), it["line_uid"],
            ])
        return "\ufeff" + buf.getvalue(), "text/csv; charset=utf-8", "mujian-bookmarks.csv"
    if fmt in ("anki", "tsv"):
        buf = StringIO()
        buf.write("#separator:tab\n#html:false\n#tags column:3\n")
        for it in items:
            ln = it.get("line")
            if not ln:
                continue
            front = ln["text"].replace("\t", " ").replace("\n", "<br>")
            back = f"{ln['speaker_label']} · {ln['game_name'] or ''} / {ln['scene_name'] or ''}"
            if it["note"]:
                back += f"<br>{it['note']}"
            tags = " ".join(re.sub(r"\s+", "_", t) for t in (["幕间"] + it["tags"]))
            buf.write(f"{front}\t{back}\t{tags}\n")
        return buf.getvalue(), "text/tab-separated-values; charset=utf-8", "mujian-anki.tsv"
    raise ValueError("不支持的导出格式")


def _scene_export_rows(source: Any, scene_id: str, fmt: str) -> Tuple[str, str, str]:
    shared = shared_conn(source)
    row = shared.execute("SELECT * FROM custom_scenes WHERE id=?", (scene_id,)).fetchone()
    if not row:
        raise LookupError("场景不存在")
    conn = game_conn(source, str(row["game_id"]))
    scope = resolve_scope(conn, str(row["game_id"]), "custom_scene", scene_id)
    lines = fetch_lines_public(conn, scope.lines)
    name = str(row["name"])
    fmt = (fmt or "txt").lower()
    if fmt == "jsonl":
        content = "\n".join(json.dumps(x, ensure_ascii=False) for x in lines) + ("\n" if lines else "")
        return content, "application/x-ndjson; charset=utf-8", f"{name}.jsonl"
    if fmt == "txt":
        parts = [name, f"共 {len(lines)} 行 / {sum(x['char_count'] for x in lines)} 字", "=" * 30, ""]
        for x in lines:
            if x["kind"] == "narration":
                parts += [x["text"], ""]
            else:
                parts += [f"【{x['speaker_label']}】", f"「{x['text']}」", ""]
        return "\n".join(parts), "text/plain; charset=utf-8", f"{name}.txt"
    if fmt == "csv":
        buf = StringIO()
        w = csv.writer(buf)
        w.writerow(["character", "lines", "chars", "share"])
        stats = compute_speaker_stats(scope.lines)
        chars = _lookup_chars(conn, [scope.game_id])
        for cid, st in sorted(stats.items(), key=lambda kv: (-int(kv[1]["line_count"]), kv[0])):
            w.writerow([(chars.get((scope.game_id, cid)) or {}).get("name", cid), st["line_count"], st["char_count"], round(int(st["line_count"]) / max(1, len(scope.lines)), 4)])
        return buf.getvalue(), "text/csv; charset=utf-8", f"{name}-stats.csv"
    if fmt == "html":
        stats = compute_speaker_stats(scope.lines)
        chars = _lookup_chars(conn, [scope.game_id])
        html = [
            "<!doctype html><meta charset='utf-8'><title>", escape(name), "</title>",
            "<style>body{font-family:Georgia,'Microsoft YaHei',serif;max-width:820px;margin:40px auto;padding:0 24px;line-height:1.9;background:#f7f3ea;color:#222}.meta{color:#777;border-bottom:1px solid #ddd;padding-bottom:16px}table{border-collapse:collapse;width:100%;margin:24px 0}td,th{padding:6px 10px;border-bottom:1px solid #e4dfd3;text-align:left}.sp{color:#a34f35;font-weight:700;font-size:13px;margin-top:18px}.nar{color:#555}blockquote{margin:0 0 16px}</style>",
            "<h1>", escape(name), "</h1><div class='meta'>", escape(scope.name), f" · {len(lines)} 行 · {sum(x['char_count'] for x in lines)} 字 · 幕间</div>",
        ]
        if row["note"]:
            html.append("<p>" + escape(str(row["note"])) + "</p>")
        html += ["<h2>说话人统计</h2><table><tr><th>角色</th><th>行数</th><th>字数</th></tr>"]
        for cid, st in sorted(stats.items(), key=lambda kv: (-int(kv[1]["line_count"]), kv[0])):
            html.append(f"<tr><td>{escape(str((chars.get((scope.game_id, cid)) or {}).get('name', cid)))}</td><td>{st['line_count']}</td><td>{st['char_count']}</td></tr>")
        html.append("</table><h2>台词</h2>")
        for x in lines:
            if x["kind"] == "narration":
                html.append("<p class='nar'>" + escape(x["text"]) + "</p>")
            else:
                html.append("<div class='sp'>" + escape(x["speaker_label"]) + "</div><blockquote>" + escape(x["text"]) + "</blockquote>")
        return "\n".join(html), "text/html; charset=utf-8", f"{name}.html"
    raise ValueError("不支持的场景导出格式")


# ---------------------------------------------------------------------------
# 搜索

_LOW_VALUE = set(" \t\r\n")


def _text_spans(text: str, query: str) -> List[List[int]]:
    if not query:
        return []
    spans: List[List[int]] = []
    rx = re.compile(re.escape(query), re.IGNORECASE)
    for m in rx.finditer(text):
        spans.append([m.start(), m.end()])
        if len(spans) >= 60:
            break
    return spans


def _fuzzy_scan(text: str, query: str) -> Optional[List[List[int]]]:
    if not query:
        return []
    low_text = text.casefold()
    spans: List[List[int]] = []
    pos = 0
    for ch in query.casefold():
        idx = low_text.find(ch, pos)
        if idx < 0:
            return None
        # casefold 可能改变长度（极少数字符）；这里只高亮匹配到的原字符位置。
        spans.append([idx, idx + 1])
        pos = idx + 1
    merged: List[List[int]] = []
    for s in spans:
        if merged and s[0] <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], s[1])
        else:
            merged.append(s)
    return merged


def _fuzzy_like_pattern(query: str) -> str:
    parts = [p.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") for p in query]
    return "%" + "%".join(parts) + "%"


def _search_filters(
    game_id: Optional[str], speaker_id: Optional[str], scene_id: Optional[str], route_id: Optional[str],
    custom_scene_id: Optional[str], kind: Optional[str], bookmark_tag: Optional[str], folder: Optional[str],
) -> Dict[str, str]:
    return {
        k: v for k, v in {
            "game_id": game_id, "speaker_id": speaker_id, "scene_id": scene_id, "route_id": route_id,
            "custom_scene_id": custom_scene_id, "kind": kind, "bookmark_tag": bookmark_tag, "folder": folder,
        }.items() if v
    }


def _record_search_history(conn: sqlite3.Connection, q: str, mode: str, filters: Dict[str, str]) -> None:
    """写入搜索历史（连接可以是共享库，也可以是附加了共享库的工作库）。"""
    encoded = json.dumps(filters, ensure_ascii=False, sort_keys=True)
    prev = conn.execute(
        "SELECT id FROM search_history WHERE query=? AND mode=? AND filters=? ORDER BY id DESC LIMIT 1",
        (q, mode, encoded),
    ).fetchone()
    if prev:
        conn.execute("DELETE FROM search_history WHERE id=?", (prev["id"],))
    conn.execute(
        "INSERT INTO search_history(query, mode, filters, created_at) VALUES (?,?,?,?)",
        (q, mode, encoded, utcnow()),
    )
    conn.execute("DELETE FROM search_history WHERE id NOT IN (SELECT id FROM search_history ORDER BY id DESC LIMIT 40)")


def _search_lines_conn(
    conn: sqlite3.Connection,
    q: str = "",
    mode: str = "text",
    game_id: Optional[str] = None,
    speaker_id: Optional[str] = None,
    scene_id: Optional[str] = None,
    route_id: Optional[str] = None,
    custom_scene_id: Optional[str] = None,
    kind: Optional[str] = None,
    bookmark_tag: Optional[str] = None,
    folder: Optional[str] = None,
    needs_review: Optional[bool] = None,
    page: int = 1,
    page_size: int = 30,
    record_history: bool = True,
    _max_page_size: int = 200,
) -> Dict[str, Any]:
    import time as _time
    t0 = _time.perf_counter()
    q = (q or "").strip()
    mode = (mode or "text").lower()
    if mode not in ("text", "regex", "fuzzy"):
        raise ValueError("mode 只能是 text / regex / fuzzy")
    page = max(1, int(page or 1))
    page_size = max(1, min(_max_page_size, int(page_size or 30)))
    where: List[str] = []
    params: List[Any] = []
    where.append(not_hidden("l"))
    if game_id:
        where.append("l.game_id=?")
        params.append(game_id)
    if speaker_id:
        where.append("l.speaker_id=?")
        params.append(speaker_id)
    if scene_id:
        where.append("l.scene_id=?")
        params.append(scene_id)
    if route_id:
        where.append("l.route_id=?")
        params.append(route_id)
    if kind:
        where.append("l.kind=?")
        params.append(kind)
    if needs_review is not None:
        where.append("l.needs_review=?")
        params.append(1 if needs_review else 0)
    if bookmark_tag:
        where.append(
            "EXISTS (SELECT 1 FROM bookmarks b, json_each(b.tags) jt WHERE b.line_uid=l.line_uid AND jt.value=?)"
        )
        params.append(bookmark_tag)
    if folder:
        where.append("EXISTS (SELECT 1 FROM bookmarks b WHERE b.line_uid=l.line_uid AND b.folder=?)")
        params.append(folder)
    needle = q
    if custom_scene_id:
        scene_row = conn.execute("SELECT * FROM custom_scenes WHERE id=?", (custom_scene_id,)).fetchone()
        if not scene_row:
            raise ValueError("自定义场景不存在")
        bounds = _custom_bounds(conn, scene_row)
        if not bounds:
            raise ValueError("自定义场景锚点失效，无法作为搜索范围")
        where.append("l.game_id=? AND l.gidx>=? AND l.gidx<=?")
        params.extend([scene_row["game_id"], bounds[0], bounds[1]])
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""

    # regex 编译结果单独验证，给出可读错误。
    compiled = None
    if mode == "regex" and q:
        try:
            compiled = re.compile(q)
        except re.error as exc:
            raise ValueError(f"正则表达式无效：{exc}") from exc

    # 角色的显示名、自定义昵称与别名都参与检索；命中角色名时，该角色的台词
    # 即使正文不含关键词也返回（高亮仅标正文中真实出现的片段）。
    speaker_matches: List[Tuple[str, str]] = []
    if q:
        aliases_by_pair: Dict[Tuple[str, str], List[str]] = {}
        alias_sql = "SELECT game_id, character_id, alias FROM character_aliases"
        char_sql = "SELECT game_id, id, canonical_name, custom_name FROM characters"
        match_params: Tuple[Any, ...] = ()
        if game_id:
            alias_sql += " WHERE game_id=?"
            char_sql += " WHERE game_id=?"
            match_params = (game_id,)
        for ar in conn.execute(alias_sql, match_params).fetchall():
            aliases_by_pair.setdefault((str(ar["game_id"]), str(ar["character_id"])), []).append(str(ar["alias"]))
        for cr in conn.execute(char_sql, match_params).fetchall():
            pair = (str(cr["game_id"]), str(cr["id"]))
            names = [str(cr["canonical_name"] or "")]
            if cr["custom_name"]:
                names.append(str(cr["custom_name"]))
            names.extend(aliases_by_pair.get(pair, []))
            blob = " ".join(n for n in names if n)
            is_match = False
            if mode == "regex":
                is_match = bool(compiled and compiled.search(blob))
            elif mode == "fuzzy":
                is_match = _fuzzy_scan(blob, q) is not None
            else:
                is_match = q.casefold() in blob.casefold()
            if is_match:
                speaker_matches.append(pair)
    speaker_match_set = set(speaker_matches)

    total = 0
    rows: List[sqlite3.Row] = []
    if not q:
        total = int(conn.execute("SELECT COUNT(*) FROM lines l" + where_sql, params).fetchone()[0])
        rows = conn.execute(
            f"SELECT l.* FROM lines l{where_sql} ORDER BY l.game_id, l.gidx LIMIT ? OFFSET ?",
            [*params, page_size, (page - 1) * page_size],
        ).fetchall()
    elif mode == "text":
        text_clauses = list(where)
        text_params = list(params)
        if len(q) >= 3:
            text_clauses.append("l.id IN (SELECT rowid FROM lines_fts WHERE lines_fts MATCH ?)")
            escaped = q.replace('"', '""')
            text_params.append(f'"{escaped}"')
        else:
            esc = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            text_clauses.append("l.text LIKE ? ESCAPE '\\'")
            text_params.append(f"%{esc}%")
        if speaker_matches:
            speaker_or = " OR ".join("(l.game_id=? AND l.speaker_id=?)" for _ in speaker_matches)
            text_clauses[-1] = f"({text_clauses[-1]} OR {speaker_or})"
            for pair in speaker_matches:
                text_params.extend(pair)
        wsql = " WHERE " + " AND ".join(text_clauses)
        # 不足 3 字时用 LIKE（trigram 索引不适用的回退），并限制在已筛范围内。
        total = int(conn.execute("SELECT COUNT(*) FROM lines l" + wsql, text_params).fetchone()[0])
        rows = conn.execute(
            f"SELECT l.* FROM lines l{wsql} ORDER BY l.game_id, l.gidx LIMIT ? OFFSET ?",
            [*text_params, page_size, (page - 1) * page_size],
        ).fetchall()
    elif mode == "regex":
        candidates = conn.execute(
            f"SELECT l.* FROM lines l{where_sql} ORDER BY l.game_id, l.gidx", params
        ).fetchall()
        matched = [
            r for r in candidates
            if compiled.search(str(r["text"])) or (str(r["game_id"]), str(r["speaker_id"])) in speaker_match_set
        ]
        total = len(matched)
        rows = matched[(page - 1) * page_size: page * page_size]
    else:  # fuzzy ordered subsequence
        fuzzy_clauses = list(where)
        fuzzy_params = list(params)
        # 若关键词同时命中角色名/别名，则不能先用正文 LIKE 把该角色的台词筛掉。
        if not speaker_matches:
            fuzzy_clauses.append("l.text LIKE ? ESCAPE '\\'")
            fuzzy_params.append(_fuzzy_like_pattern(q))
        wsql = " WHERE " + " AND ".join(fuzzy_clauses)
        try:
            candidates = conn.execute(
                f"SELECT l.* FROM lines l{wsql} ORDER BY l.game_id, l.gidx", fuzzy_params
            ).fetchall()
        except sqlite3.OperationalError:
            candidates = conn.execute(f"SELECT l.* FROM lines l{where_sql} ORDER BY l.game_id, l.gidx", params).fetchall()
        matched = [
            r for r in candidates
            if _fuzzy_scan(str(r["text"]), q) is not None
            or (str(r["game_id"]), str(r["speaker_id"])) in speaker_match_set
        ]
        total = len(matched)
        rows = matched[(page - 1) * page_size: page * page_size]

    gids = sorted({str(r["game_id"]) for r in rows})
    chars = _lookup_chars(conn, gids) if gids else {}
    scenes = _lookup_scenes(conn, gids) if gids else {}
    games = _lookup_games(conn, gids) if gids else {}
    bookmark_map: Dict[str, Dict[str, Any]] = {}
    if rows:
        uids = [r["line_uid"] for r in rows]
        marks = ",".join("?" for _ in uids)
        for bm in conn.execute(f"SELECT * FROM bookmarks WHERE line_uid IN ({marks})", uids).fetchall():
            bookmark_map[str(bm["line_uid"])] = {"id": bm["id"], "folder": bm["folder"], "tags": jload(bm["tags"], [])}

    results: List[Dict[str, Any]] = []
    for r in rows:
        text = str(r["text"])
        spans: List[List[int]] = []
        if q:
            if mode == "regex":
                spans = [[m.start(), m.end()] for m in compiled.finditer(text)][:60]
            elif mode == "fuzzy":
                spans = _fuzzy_scan(text, q) or []
            else:
                spans = _text_spans(text, q)
        before = conn.execute(
            "SELECT l.* FROM lines l WHERE l.game_id=? AND l.gidx<? AND " + not_hidden("l") + " ORDER BY l.gidx DESC LIMIT 1",
            (r["game_id"], r["gidx"]),
        ).fetchone()
        after = conn.execute(
            "SELECT l.* FROM lines l WHERE l.game_id=? AND l.gidx>? AND " + not_hidden("l") + " ORDER BY l.gidx ASC LIMIT 1",
            (r["game_id"], r["gidx"]),
        ).fetchone()
        results.append(
            {
                "line": line_public(r, chars, scenes, games),
                "highlights": spans,
                "before": line_public(before, chars, scenes, games) if before else None,
                "after": line_public(after, chars, scenes, games) if after else None,
                "bookmark": bookmark_map.get(r["line_uid"]),
            }
        )
    elapsed = round((_time.perf_counter() - t0) * 1000, 2)
    if q and record_history:
        _record_search_history(
            conn, q, mode,
            _search_filters(game_id, speaker_id, scene_id, route_id, custom_scene_id, kind, bookmark_tag, folder),
        )
    return {
        "query": q,
        "mode": mode,
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": max(1, (total + page_size - 1) // page_size) if total else 0,
        "elapsed_ms": elapsed,
        "engine": (
            "fts5-trigram" if mode == "text" and len(q) >= 3 else
            "like-fallback" if mode == "text" and q else
            "python-regex" if mode == "regex" else
            "sql-like-subsequence" if mode == "fuzzy" else "filter-only"
        ),
        "results": results,
    }


def _search_lines_across_works(
    store: LibraryStore,
    q: str = "",
    mode: str = "text",
    game_id: Optional[str] = None,
    speaker_id: Optional[str] = None,
    scene_id: Optional[str] = None,
    route_id: Optional[str] = None,
    custom_scene_id: Optional[str] = None,
    kind: Optional[str] = None,
    bookmark_tag: Optional[str] = None,
    folder: Optional[str] = None,
    needs_review: Optional[bool] = None,
    page: int = 1,
    page_size: int = 30,
) -> Dict[str, Any]:
    """v2 的跨作品搜索：逐部作品走各自 FTS/索引，再按 (game_id, gidx) 合并分页。"""
    import time as _time
    t0 = _time.perf_counter()
    q = (q or "").strip()
    mode = (mode or "text").lower()
    if mode not in ("text", "regex", "fuzzy"):
        raise ValueError("mode 只能是 text / regex / fuzzy")
    page = max(1, int(page or 1))
    page_size = max(1, min(200, int(page_size or 30)))
    gids = [str(g) for g in store.game_ids()]
    if custom_scene_id:
        row = store.shared.execute("SELECT game_id FROM custom_scenes WHERE id=?", (custom_scene_id,)).fetchone()
        if not row:
            raise ValueError("自定义场景不存在")
        gids = [g for g in gids if g == str(row["game_id"])]
    needed = page * page_size
    total = 0
    merged: List[Dict[str, Any]] = []
    for gid in gids:
        conn = store.for_game(gid)
        chunk = _search_lines_conn(
            conn, q=q, mode=mode, game_id=gid, speaker_id=speaker_id, scene_id=scene_id,
            route_id=route_id, custom_scene_id=custom_scene_id, kind=kind, bookmark_tag=bookmark_tag,
            folder=folder, needs_review=needs_review, page=1, page_size=needed,
            record_history=False, _max_page_size=max(200, needed),
        )
        total += int(chunk["total"])
        merged.extend(chunk["results"])
    start = (page - 1) * page_size
    results = merged[start:start + page_size]
    elapsed = round((_time.perf_counter() - t0) * 1000, 2)
    if q:
        _record_search_history(
            store.shared, q, mode,
            _search_filters(game_id, speaker_id, scene_id, route_id, custom_scene_id, kind, bookmark_tag, folder),
        )
    return {
        "query": q,
        "mode": mode,
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": max(1, (total + page_size - 1) // page_size) if total else 0,
        "elapsed_ms": elapsed,
        "engine": (
            "fts5-trigram" if mode == "text" and len(q) >= 3 else
            "like-fallback" if mode == "text" and q else
            "python-regex" if mode == "regex" else
            "sql-like-subsequence" if mode == "fuzzy" else "filter-only"
        ),
        "results": results,
    }


def search_lines(
    source: Any,
    q: str = "",
    mode: str = "text",
    game_id: Optional[str] = None,
    speaker_id: Optional[str] = None,
    scene_id: Optional[str] = None,
    route_id: Optional[str] = None,
    custom_scene_id: Optional[str] = None,
    kind: Optional[str] = None,
    bookmark_tag: Optional[str] = None,
    folder: Optional[str] = None,
    needs_review: Optional[bool] = None,
    page: int = 1,
    page_size: int = 30,
) -> Dict[str, Any]:
    """搜索入口：接受 LibraryStore（v2 路由）或旧的裸连接。"""
    kwargs = dict(
        q=q, mode=mode, game_id=game_id, speaker_id=speaker_id, scene_id=scene_id, route_id=route_id,
        custom_scene_id=custom_scene_id, kind=kind, bookmark_tag=bookmark_tag, folder=folder,
        needs_review=needs_review, page=page, page_size=page_size,
    )
    if isinstance(source, LibraryStore) and source.work_enabled:
        if game_id:
            if not source.shared.execute("SELECT 1 FROM games WHERE id=?", (game_id,)).fetchone():
                # 不存在的作品仍按旧行为返回空结果并记录历史，不抛工作库缺失错误。
                return _search_lines_conn(source.shared, **kwargs)
            return _search_lines_conn(source.for_game(game_id), **kwargs)
        return _search_lines_across_works(source, **kwargs)
    conn = source.shared if isinstance(source, LibraryStore) else source
    return _search_lines_conn(conn, **kwargs)
