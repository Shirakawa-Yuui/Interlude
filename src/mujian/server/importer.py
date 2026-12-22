"""把文本包导入 SQLite；导入不删除收藏/场景，并做启动时锚点恢复。"""

from __future__ import annotations

from difflib import SequenceMatcher
import hashlib
import json
from pathlib import Path
import sqlite3
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .analytics import rebuild_preaggregates
from .character_meta import assign_default_colors
from .db import utcnow
from .game_catalog import refresh_game_catalog
from ..normalization import count_chars, count_sentences
from ..package_files import compress_jsonl, read_jsonl, resolve_jsonl_path
from .store import LibraryStore, shared_conn
from .work_database import create_empty_work_database, is_work_database, work_database_path
from .read_indexes import bump_game_revision

IMPORT_CACHE_VERSION = "interlude-import-stat-v1"


def package_import_signature(package_dir: Path) -> str:
    """用文件大小与修改时间做轻量指纹；启动时不读取巨大的 textpack 正文。"""
    digest = hashlib.sha256(IMPORT_CACHE_VERSION.encode("utf-8"))
    for name in ("manifest.json", "characters.json", "scenes.json", "textpack.jsonl"):
        file = package_dir / name
        if name == "textpack.jsonl":
            file = resolve_jsonl_path(file) or file
        try:
            st = file.stat()
            digest.update(f"\0{name}\0{st.st_size}:{st.st_mtime_ns}".encode("utf-8"))
        except OSError:
            digest.update(f"\0{name}\0<missing>".encode("utf-8"))
    return IMPORT_CACHE_VERSION + ":" + digest.hexdigest()


def _uses_work_database(conn: sqlite3.Connection) -> bool:
    try:
        return any(str(row[1]) == "shared" for row in conn.execute("PRAGMA database_list").fetchall())
    except sqlite3.Error:
        return False


def _stamp_key(game_id: str) -> str:
    return "library_import_stamp:" + game_id


def mark_package_imported(conn: sqlite3.Connection, package_dir: Path | str, game_id: Optional[str] = None) -> Optional[str]:
    p = Path(package_dir).expanduser().resolve()
    if not game_id:
        try:
            game_id = str(json.loads((p / "manifest.json").read_text(encoding="utf-8")).get("game", {}).get("id", ""))
        except Exception:
            return None
    if not game_id:
        return None
    signature = package_import_signature(p)
    conn.execute(
        "INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (_stamp_key(game_id), signature),
    )
    return signature


def _stored_import_signature(conn: sqlite3.Connection, game_id: str) -> Optional[str]:
    row = conn.execute("SELECT value FROM meta WHERE key=?", (_stamp_key(game_id),)).fetchone()
    return str(row[0]) if row else None


def resolve_package_dir(path: Path | str) -> Path:
    """阅读器自己的包路径解析；不依赖任何清洗实现。"""
    p = Path(path).expanduser().resolve()
    if (p / "manifest.json").is_file():
        return p
    children = [c for c in p.iterdir() if c.is_dir() and (c / "manifest.json").is_file()] if p.is_dir() else []
    if len(children) == 1:
        return children[0]
    raise ValueError(f"{p} 不是标准文本包目录（未找到 manifest.json）")


def _loads(value: Any, default: Any) -> Any:
    if isinstance(value, (list, dict)):
        return value
    if value is None or value == "":
        return default
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return default


def fallback_for_line(line: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "source_path": line.get("source_path", ""),
        "order_in_file": int(line.get("order_in_file", 0)),
        "source_line_start": int(line.get("source_line_start", 0)),
        "text_prefix": str(line.get("text", ""))[:80],
        "scene_id": line.get("scene_id"),
    }


def _speaker_search_fields(conn: sqlite3.Connection, game_id: str) -> Dict[str, List[str]]:
    fields: Dict[str, List[str]] = {}
    for row in conn.execute("SELECT * FROM characters WHERE game_id=?", (game_id,)).fetchall():
        parts = [str(row["canonical_name"] or "")]
        if row["custom_name"]:
            parts.append(str(row["custom_name"]))
        fields.setdefault(str(row["id"]), []).extend(parts)
    for row in conn.execute("SELECT character_id, alias FROM character_aliases WHERE game_id=?", (game_id,)).fetchall():
        fields.setdefault(str(row["character_id"]), []).append(str(row["alias"]))
    return fields


def rebuild_fts_for_game(conn: sqlite3.Connection, game_id: str) -> None:
    ids = [int(r[0]) for r in conn.execute("SELECT id FROM lines WHERE game_id=?", (game_id,)).fetchall()]
    if ids:
        conn.executemany("DELETE FROM lines_fts WHERE rowid=?", [(i,) for i in ids])
    search_fields = _speaker_search_fields(conn, game_id)
    rows = conn.execute(
        "SELECT id, speaker_id, raw_speaker, text FROM lines WHERE game_id=?", (game_id,)
    ).fetchall()
    payload = []
    for r in rows:
        parts: List[str] = []
        if r["raw_speaker"]:
            parts.append(str(r["raw_speaker"]))
        parts.extend(search_fields.get(str(r["speaker_id"]), []))
        # FTS 以空格分词；去重后写入。
        speaker_search = " ".join(dict.fromkeys(p for p in parts if p))
        payload.append((int(r["id"]), str(r["text"]), speaker_search))
    conn.executemany("INSERT INTO lines_fts(rowid, text, speaker_search) VALUES (?,?,?)", payload)


def refresh_character_search(conn: sqlite3.Connection, game_id: str, character_id: str) -> None:
    """只刷新一个角色的 FTS speaker_search；昵称 / 别名修改不必重建整部作品。"""
    ch = conn.execute("SELECT canonical_name, custom_name FROM characters WHERE game_id=? AND id=?", (game_id, character_id)).fetchone()
    if not ch:
        return
    parts = [str(ch["canonical_name"] or "")]
    if ch["custom_name"]:
        parts.append(str(ch["custom_name"]))
    parts.extend(str(r["alias"]) for r in conn.execute("SELECT alias FROM character_aliases WHERE game_id=? AND character_id=?", (game_id, character_id)).fetchall())
    names = [p for p in dict.fromkeys(parts) if p]
    for r in conn.execute("SELECT id, raw_speaker, text FROM lines WHERE game_id=? AND speaker_id=?", (game_id, character_id)).fetchall():
        fields = ([str(r["raw_speaker"])] if r["raw_speaker"] else []) + names
        speaker_search = " ".join(dict.fromkeys(p for p in fields if p))
        conn.execute("DELETE FROM lines_fts WHERE rowid=?", (int(r["id"]),))
        conn.execute("INSERT INTO lines_fts(rowid, text, speaker_search) VALUES (?,?,?)", (int(r["id"]), str(r["text"]), speaker_search))


def _find_rebound_line(
    conn: sqlite3.Connection,
    game_id: str,
    fallback: Optional[Dict[str, Any]],
    exclude_uids: Optional[Sequence[str]] = None,
) -> Optional[str]:
    if not fallback:
        return None
    prefix = str(fallback.get("text_prefix", ""))
    path = str(fallback.get("source_path", ""))
    order = int(fallback.get("order_in_file", -1))
    excludes = set(exclude_uids or [])
    # 精确 (source_path, order_in_file)，用前缀相似度作护栏；然后把范围放宽至同路径。
    same = conn.execute(
        "SELECT line_uid, text, order_in_file FROM lines WHERE game_id=? AND source_path=? ORDER BY order_in_file",
        (game_id, path),
    ).fetchall()
    short = prefix[:40]
    best_uid: Optional[str] = None
    best_score = 0.0
    for r in same:
        if r["line_uid"] in excludes:
            continue
        text = str(r["text"])
        if short and (text.startswith(short) or short.startswith(text[:40])):
            sim = 0.98
        else:
            sim = SequenceMatcher(None, prefix[:160], text[:160], autojunk=False).ratio()
        # 相同序号的候选略加分。
        score = sim + (0.02 if int(r["order_in_file"]) == order else 0.0)
        if score > best_score:
            best_score = score
            best_uid = str(r["line_uid"])
    threshold = 0.72
    if best_uid and best_score >= threshold:
        return best_uid
    return None


def _check_line(conn: sqlite3.Connection, game_id: str, uid: Optional[str]) -> Optional[Dict[str, Any]]:
    if not uid:
        return None
    row = conn.execute("SELECT * FROM lines WHERE line_uid=? AND game_id=?", (uid, game_id)).fetchone()
    return dict(row) if row else None


def _rebind_user_anchors_conn(conn: sqlite3.Connection, game_id: Optional[str] = None) -> Dict[str, Any]:
    """Try to restore bookmark and custom scene anchors; never delete the definition."""
    changed_gids: set[str] = set()
    report: Dict[str, Any] = {
        "bookmarks_ok": 0, "bookmarks_rebound": 0, "bookmarks_pending": 0,
        "scenes_ok": 0, "scenes_rebound": 0, "scenes_pending": 0, "scenes_invalid": 0,
        "details": [],
    }
    where = " WHERE game_id=?" if game_id else ""
    args: Tuple[Any, ...] = (game_id,) if game_id else ()
    for bm in conn.execute("SELECT * FROM bookmarks" + where, args).fetchall():
        bid = str(bm["id"])
        gid = str(bm["game_id"])
        if _check_line(conn, gid, bm["line_uid"]):
            report["bookmarks_ok"] += 1
            if bm["anchor_status"] != "ok":
                conn.execute("UPDATE bookmarks SET anchor_status='ok' WHERE id=?", (bid,))
            continue
        fallback = _loads(bm["fallback"], None)
        new_uid = _find_rebound_line(conn, gid, fallback)
        if new_uid:
            conflict = conn.execute(
                "SELECT id FROM bookmarks WHERE line_uid=? AND id<>?", (new_uid, bid)
            ).fetchone()
            if not conflict:
                conn.execute(
                    "UPDATE bookmarks SET line_uid=?, anchor_status='rebound', updated_at=? WHERE id=?",
                    (new_uid, utcnow(), bid),
                )
                report["bookmarks_rebound"] += 1
                report["details"].append({"type": "bookmark", "id": bid, "old": bm["line_uid"], "new": new_uid})
                continue
        conn.execute("UPDATE bookmarks SET anchor_status='pending', updated_at=? WHERE id=?", (utcnow(), bid))
        report["bookmarks_pending"] += 1

    for scene in conn.execute("SELECT * FROM custom_scenes" + where, args).fetchall():
        sid = str(scene["id"])
        gid = str(scene["game_id"])
        changed = False
        missing = False
        start_line = _check_line(conn, gid, scene["start_line_uid"])
        if not start_line:
            new_start = _find_rebound_line(conn, gid, _loads(scene["start_fallback"], None))
            if new_start:
                conn.execute(
                    "UPDATE custom_scenes SET start_line_uid=?, updated_at=? WHERE id=?",
                    (new_start, utcnow(), sid),
                )
                changed = True
                changed_gids.add(gid)
                start_line = _check_line(conn, gid, new_start)
                report["details"].append({"type": "custom_scene_start", "id": sid, "new": new_start})
            else:
                missing = True
        end_line = _check_line(conn, gid, scene["end_line_uid"]) if scene["end_line_uid"] else None
        if scene["end_line_uid"] and not end_line:
            new_end = _find_rebound_line(conn, gid, _loads(scene["end_fallback"], None))
            if new_end:
                conn.execute(
                    "UPDATE custom_scenes SET end_line_uid=?, updated_at=? WHERE id=?",
                    (new_end, utcnow(), sid),
                )
                changed = True
                changed_gids.add(gid)
                end_line = _check_line(conn, gid, new_end)
                report["details"].append({"type": "custom_scene_end", "id": sid, "new": new_end})
            else:
                missing = True
        invalid = False
        if start_line and end_line and int(end_line["gidx"]) <= int(start_line["gidx"]):
            invalid = True
        status = "invalid" if invalid else ("pending" if missing else ("rebound" if changed else "ok"))
        if str(scene["anchor_status"] or "") != status:
            changed_gids.add(gid)
        conn.execute("UPDATE custom_scenes SET anchor_status=? WHERE id=?", (status, sid))
        if invalid:
            report["scenes_invalid"] += 1
        elif missing:
            report["scenes_pending"] += 1
        elif changed:
            report["scenes_rebound"] += 1
        else:
            report["scenes_ok"] += 1
    for gid in changed_gids:
        bump_game_revision(conn, gid)
    return report


def _empty_rebind_report() -> Dict[str, Any]:
    return {
        "bookmarks_ok": 0, "bookmarks_rebound": 0, "bookmarks_pending": 0,
        "scenes_ok": 0, "scenes_rebound": 0, "scenes_pending": 0, "scenes_invalid": 0,
        "details": [],
    }


def rebind_user_anchors(source: Any, game_id: Optional[str] = None) -> Dict[str, Any]:
    """恢复书签/自定义场景锚点。v2 下按作品打开工作库，共享布局沿用旧连接。"""
    if not isinstance(source, LibraryStore):
        return _rebind_user_anchors_conn(source, game_id)
    if game_id:
        report = _rebind_user_anchors_conn(source.for_game(game_id), game_id)
        source.commit()
        return report
    combined = _empty_rebind_report()
    for gid in source.game_ids():
        part = _rebind_user_anchors_conn(source.for_game(gid), gid)
        # 每个工作库连接都可能通过附加共享库写入 anchor_status；逐部提交，
        # 否则下一部作品或共享连接写 meta 时会撞上同进程的写锁。
        source.commit()
        for key, value in part.items():
            if key == "details":
                combined["details"].extend(value)
            else:
                combined[key] += int(value)
    return combined


def _apply_overrides(conn: sqlite3.Connection, game_id: str) -> int:
    count = 0
    rows = conn.execute(
        """
        SELECT o.* FROM line_overrides o
        JOIN lines l ON l.line_uid=o.line_uid
        WHERE l.game_id=?
        """,
        (game_id,),
    ).fetchall()
    for ov in rows:
        target = conn.execute(
            "SELECT 1 FROM characters WHERE game_id=? AND id=?", (game_id, ov["speaker_id"])
        ).fetchone()
        if not target:
            continue
        text_sql = ""
        text_params: List[Any] = []
        if ov["text"] is not None:
            new_text = str(ov["text"])
            text_sql = ", text=?, char_count=?, sentence_count=?, ruby='[]'"
            text_params = [new_text, count_chars(new_text), count_sentences(new_text)]
        if ov["kind"]:
            conn.execute(
                "UPDATE lines SET speaker_id=?, kind=?, needs_review=0, review_reasons='[]', overridden=1, override_note=?" + text_sql + " WHERE line_uid=?",
                (ov["speaker_id"], ov["kind"], ov["note"], *text_params, ov["line_uid"]),
            )
        else:
            conn.execute(
                "UPDATE lines SET speaker_id=?, needs_review=0, review_reasons='[]', overridden=1, override_note=?" + text_sql + " WHERE line_uid=?",
                (ov["speaker_id"], ov["note"], *text_params, ov["line_uid"]),
            )
        count += 1
    return count


def import_textpack(conn: sqlite3.Connection, package_dir: Path | str) -> Dict[str, Any]:
    p = resolve_package_dir(package_dir)
    manifest = json.loads((p / "manifest.json").read_text(encoding="utf-8"))
    characters_obj = json.loads((p / "characters.json").read_text(encoding="utf-8"))
    scenes_obj = json.loads((p / "scenes.json").read_text(encoding="utf-8"))
    lines = read_jsonl(p / "textpack.jsonl")
    work_mode = _uses_work_database(conn)
    g = manifest["game"]
    game_id = str(g["id"])
    now = utcnow()
    # dir_path 只记录服务端实际解析到的库内副本目录。manifest.game.dir_path 是包内
    # 不可信字段（曾可指向任意本机目录），永远不写入数据库。
    actual_dir = str(p)
    existing = conn.execute("SELECT * FROM games WHERE id=?", (game_id,)).fetchone()
    # 若 dir_path 被另一个 game_id 占用，保留已有行并明确报错，绝不覆盖其他作品。
    dir_conflict = conn.execute(
        "SELECT id FROM games WHERE dir_path=? AND id<>?", (actual_dir, game_id)
    ).fetchone()
    if dir_conflict:
        raise ValueError(f"目录 {actual_dir} 已关联作品 {dir_conflict['id']}，请先人工确认后再导入。")
    if existing:
        conn.execute(
            """
            UPDATE games SET dir_path=?, slug=?, developer=COALESCE(NULLIF(developer,''), ?),
              protagonist_id=?, protagonist_name=?, source_dir=?, imported_at=?, updated_at=?, manifest_json=?
            WHERE id=?
            """,
            (
                actual_dir,
                g.get("slug") or existing["slug"],
                g.get("developer") or "",
                g.get("protagonist_id"),
                g.get("protagonist_name"),
                str(p),
                now,
                now,
                json.dumps(manifest, ensure_ascii=False),
                game_id,
            ),
        )
        display_name = str(existing["display_name"])
    else:
        display_name = str(g.get("display_name") or "未命名作品")
        conn.execute(
            """
            INSERT INTO games
              (id, dir_path, display_name, slug, aliases, developer, protagonist_id, protagonist_name,
               source_dir, created_at, updated_at, imported_at, manifest_json)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                game_id, actual_dir, display_name, g.get("slug"), json.dumps(g.get("aliases") or [], ensure_ascii=False),
                g.get("developer") or "", g.get("protagonist_id"), g.get("protagonist_name"), str(p), now, now, now,
                json.dumps(manifest, ensure_ascii=False),
            ),
        )

    # 清理上一版内置结构（不影响 bookmarks / custom_scenes / reading_progress）。
    scene_pins = {r["id"]: int(r["is_pinned"] or 0) for r in conn.execute("SELECT id, is_pinned FROM scenes WHERE game_id=?", (game_id,)).fetchall()}
    old_ids = [int(r[0]) for r in conn.execute("SELECT id FROM lines WHERE game_id=?", (game_id,)).fetchall()]
    if old_ids:
        conn.executemany("DELETE FROM lines_fts WHERE rowid=?", [(i,) for i in old_ids])
    conn.execute("DELETE FROM lines WHERE game_id=?", (game_id,))
    conn.execute("DELETE FROM line_directory WHERE game_id=?", (game_id,))
    conn.execute("DELETE FROM routes WHERE game_id=?", (game_id,))
    conn.execute("DELETE FROM scenes WHERE game_id=?", (game_id,))

    # 角色：保留用户 custom_name/note/is_favorite/created_at。
    for ch in characters_obj.get("characters") or []:
        cid = str(ch["id"])
        cur = conn.execute(
            "SELECT created_at FROM characters WHERE game_id=? AND id=?", (game_id, cid)
        ).fetchone()
        if cur:
            conn.execute(
                """
                UPDATE characters SET canonical_name=?, avatar=?, is_protagonist=?, is_builtin=?, is_special=?,
                  description=?, color=CASE WHEN color_custom=1 THEN color ELSE ? END, updated_at=? WHERE game_id=? AND id=?
                """,
                (
                    ch.get("canonical_name") or cid, ch.get("avatar"), 1 if ch.get("is_protagonist") else 0,
                    1 if ch.get("is_builtin") else 0, 1 if ch.get("is_special") else 0,
                    ch.get("description") or "", ch.get("color") or "#7c8b82", now, game_id, cid,
                ),
            )
        else:
            conn.execute(
                """
                INSERT INTO characters
                  (game_id, id, canonical_name, avatar, is_protagonist, is_builtin, is_special, description, color,
                   custom_name, note, is_favorite, line_count, created_at, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    game_id, cid, ch.get("canonical_name") or cid, ch.get("avatar"),
                    1 if ch.get("is_protagonist") else 0, 1 if ch.get("is_builtin") else 0,
                    1 if ch.get("is_special") else 0, ch.get("description") or "", ch.get("color") or "#7c8b82",
                    None, "", 0, 0, now, now,
                ),
            )
    # 角色默认色：同作品尽量不重复，系统桶统一灰色；用户自定义色保留。
    assign_default_colors(conn, game_id)
    # 非用户来源的别名随文本包更新；用户别名永久保留。
    conn.execute("DELETE FROM character_aliases WHERE game_id=? AND source<>'user'", (game_id,))
    for ch in characters_obj.get("characters") or []:
        for alias in ch.get("aliases") or []:
            if not alias.get("alias"):
                continue
            if alias["alias"] == ch.get("canonical_name"):
                continue
            conn.execute(
                """
                INSERT OR IGNORE INTO character_aliases (game_id, character_id, alias, source, confidence, created_at)
                VALUES (?,?,?,?,?,?)
                """,
                (game_id, ch["id"], alias["alias"], alias.get("source", "package"), float(alias.get("confidence", 0.9)), now),
            )

    for route in scenes_obj.get("routes") or []:
        conn.execute(
            "INSERT INTO routes (id, game_id, name, ord) VALUES (?,?,?,?)",
            (route["id"], game_id, route.get("name") or "本篇", int(route.get("order", 0))),
        )
    for scene in scenes_obj.get("scenes") or []:
        conn.execute(
            """
            INSERT INTO scenes
              (id, game_id, route_id, name, ord, source_path, episode_index, line_count, char_count,
               first_gidx, last_gidx, first_line_uid, last_line_uid, is_pinned, created_at, updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                scene["id"], game_id, scene.get("route_id") or "", scene.get("name") or "未命名章节",
                int(scene.get("order", 0)), scene.get("source_path") or "", int(scene.get("episode_index", 0)),
                int(scene.get("line_count", 0)), int(scene.get("char_count", 0)), scene.get("first_gidx"),
                scene.get("last_gidx"), scene.get("first_line_uid"), scene.get("last_line_uid"),
                scene_pins.get(scene["id"], 0),
                scene.get("created_at"), scene.get("updated_at"),
            ),
        )

    insert_sql = """
        INSERT INTO lines
          (line_uid, game_id, route_id, scene_id, order_in_scene, order_in_file, gidx, speaker_id, raw_speaker,
           text, raw_text, ruby, char_count, sentence_count, kind, confidence, source_rule, source_path,
           episode_index, source_line_start, source_line_end, needs_review, review_reasons, removed_tags,
           chapter_title, raw_context, anchor_status, created_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
    """
    if work_mode:
        from .raw_context import save_context_sources

        save_context_sources(conn, game_id, lines)
    for line in lines:
        conn.execute(
            insert_sql,
            (
                line["line_uid"], game_id, line.get("route_id") or "", line.get("scene_id") or "",
                int(line.get("order_in_scene", 0)), int(line.get("order_in_file", 0)), int(line.get("gidx", 0)),
                line.get("speaker_id") or "UNKNOWN", line.get("raw_speaker"), line.get("text") or "",
                line.get("raw_text") or "", json.dumps(line.get("ruby") or [], ensure_ascii=False),
                int(line.get("char_count", 0)), int(line.get("sentence_count", 0)), line.get("kind") or "dialogue",
                float(line.get("confidence", 0.0)), line.get("source_rule") or "", line.get("source_path") or "",
                int(line.get("episode_index", 0)), int(line.get("source_line_start", 0)),
                int(line.get("source_line_end", 0)), 1 if line.get("needs_review") else 0,
                json.dumps(line.get("review_reasons") or [], ensure_ascii=False),
                json.dumps(line.get("removed_tags") or [], ensure_ascii=False), line.get("chapter_title"),
                "[]" if work_mode else json.dumps(line.get("raw_context") or [], ensure_ascii=False),
                line.get("anchor_status") or "new", now,
            ),
        )
    applied_overrides = _apply_overrides(conn, game_id)
    rebuild_fts_for_game(conn, game_id)
    rebuild_preaggregates(conn, game_id)
    conn.execute(
        """
        UPDATE characters SET line_count=COALESCE(
          (SELECT COUNT(*) FROM lines l WHERE l.game_id=characters.game_id AND l.speaker_id=characters.id), 0
        ) WHERE game_id=?
        """,
        (game_id,),
    )
    rebind = rebind_user_anchors(conn, game_id)
    if work_mode:
        # 阅读器内部库使用 gzip 存储 JSONL；导出时再还原为标准明文。
        try:
            compress_jsonl(p / "textpack.jsonl")
            if (p / "line_uid_map.jsonl").is_file():
                compress_jsonl(p / "line_uid_map.jsonl")
        except OSError:
            pass
    mark_package_imported(conn, p, game_id)
    refresh_game_catalog(conn, game_id)
    bump_game_revision(conn, game_id)
    conn.execute(
        "INSERT OR IGNORE INTO line_directory(line_uid,game_id) SELECT line_uid,game_id FROM lines WHERE game_id=?",
        (game_id,),
    )
    return {
        "game_id": game_id,
        "display_name": display_name,
        "lines": len(lines),
        "characters": len(characters_obj.get("characters") or []),
        "scenes": len(scenes_obj.get("scenes") or []),
        "overrides_applied": applied_overrides,
        "rebind": rebind,
        "package": str(p),
    }


def import_all_packages(source: Any, dist_dir: Path | str) -> Dict[str, Any]:
    store = source if isinstance(source, LibraryStore) else None
    work_mode = bool(store is not None and store.work_enabled)
    conn = shared_conn(source)
    root = Path(dist_dir).expanduser().resolve()
    imported: List[Dict[str, Any]] = []
    errors: List[Dict[str, str]] = []
    skipped: List[str] = []
    if root.exists():
        candidates = sorted(c for c in root.iterdir() if c.is_dir() and (c / "manifest.json").exists())
    else:
        candidates = []
    for c in candidates:
        try:
            manifest = json.loads((c / "manifest.json").read_text(encoding="utf-8"))
            gid = str(manifest.get("game", {}).get("id", ""))
            signature = package_import_signature(c)
            if gid:
                stored = _stored_import_signature(conn, gid)
                if stored == signature:
                    skipped.append(gid)
                    continue
                if stored is None or not stored.startswith(IMPORT_CACHE_VERSION + ":"):
                    # 升级自旧缓存格式/无缓存：库里已有该作品说明 DB 已是最新，直接采纳轻量缓存。
                    row = conn.execute("SELECT 1 FROM games WHERE id=?", (gid,)).fetchone()
                    line_count = 0
                    if row:
                        if work_mode:
                            target = work_database_path(store.library_root, gid)
                            if is_work_database(target):
                                line_count = int(store.for_game(gid).execute(
                                    "SELECT COUNT(*) FROM lines WHERE game_id=?", (gid,)
                                ).fetchone()[0])
                        else:
                            line_count = int(conn.execute("SELECT COUNT(*) FROM lines WHERE game_id=?", (gid,)).fetchone()[0])
                    if row and line_count > 0:
                        conn.execute(
                            "INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                            (_stamp_key(gid), signature),
                        )
                        conn.commit()
                        skipped.append(gid)
                        continue
            if work_mode:
                target = work_database_path(store.library_root, gid)
                if not is_work_database(target):
                    create_empty_work_database(store.library_root, gid)
                imported.append(import_textpack(store.for_game(gid), c))
                store.commit()
            else:
                imported.append(import_textpack(conn, c))
                conn.commit()
        except Exception as exc:
            if work_mode:
                source.rollback()
            else:
                conn.rollback()
            errors.append({"package": str(c), "error": str(exc)})
    combined = rebind_user_anchors(source) if (imported or errors) else _empty_rebind_report()
    combined["imported"] = [{k: v for k, v in item.items() if k != "rebind"} for item in imported]
    combined["skipped"] = skipped
    combined["errors"] = errors
    combined["at"] = utcnow()
    conn.execute(
        "INSERT INTO meta(key,value) VALUES('last_rebind_report',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (json.dumps(combined, ensure_ascii=False),),
    )
    if work_mode:
        source.commit()
    else:
        conn.commit()
    return combined
